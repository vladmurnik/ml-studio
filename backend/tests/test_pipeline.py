from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pandas as pd
from fastapi.testclient import TestClient

from mlstudio.compiler import compile_graph
from mlstudio.graph import Graph, validate_graph
from mlstudio.main import create_app
from mlstudio.storage import Store
from mlstudio.worker import execute_run


def _demo(store: Store):
    project = store.get_project("demo")
    return project, Graph.model_validate(project["graph"])


def test_demo_run_cache_and_export(tmp_path: Path):
    store = Store(tmp_path)
    project, graph = _demo(store)
    validation = validate_graph(graph, store)
    assert validation["ok"], validation["errors"]

    r1 = store.create_run("demo", project["graph"])
    assert execute_run(r1["id"], store) == 0
    run1 = store.get_run(r1["id"])
    assert run1["status"] == "success", run1["error"]
    assert all(n["status"] == "success" for n in run1["nodes"].values())
    eval_id = "evaluate_model"
    metrics = run1["nodes"][eval_id]["metrics"]
    assert metrics["accuracy"] > 0.5
    assert "f1" in metrics and "roc_auc" in metrics

    # untouched graph: every node comes from cache
    r2 = store.create_run("demo", project["graph"])
    assert execute_run(r2["id"], store) == 0
    run2 = store.get_run(r2["id"])
    assert run2["status"] == "success"
    assert all(n["status"] == "cached" for n in run2["nodes"].values())

    # export is standalone and reproducible
    code = compile_graph(graph, validation, store)["code"]
    compile(code, "pipeline.py", "exec")
    script = tmp_path / "exported_pipeline.py"
    script.write_text(code, encoding="utf-8")
    workdir = tmp_path / "export_run"
    workdir.mkdir()
    proc = subprocess.run([sys.executable, str(script)], cwd=workdir, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    exported_metrics = list((workdir / "out").glob("*evaluate_model_out.parquet.metrics.json"))
    assert exported_metrics, list((workdir / "out").iterdir())
    exported = json.loads(exported_metrics[0].read_text())
    assert abs(exported["accuracy"] - metrics["accuracy"]) < 1e-9

    # change split seed: upstream cached, split and downstream recomputed
    changed = project["graph"]
    for node in changed["nodes"]:
        if node["id"] == "split_data":
            node["params"]["seed"] = 7
    r3 = store.create_run("demo", changed)
    assert execute_run(r3["id"], store) == 0
    run3 = store.get_run(r3["id"])
    statuses = {nid: n["status"] for nid, n in run3["nodes"].items()}
    for nid in ("src_customers", "src_orders", "fill_age", "agg_orders", "join_orders", "fill_amount"):
        assert statuses[nid] == "cached", (nid, statuses)
    for nid in ("split_data", "train_model", "evaluate_model"):
        assert statuses[nid] == "success", (nid, statuses)


def test_checkpoint_pin_stale_refresh_and_model_input(tmp_path: Path):
    store = Store(tmp_path)
    project, base_graph = _demo(store)
    graph_dict = project["graph"]
    nodes = graph_dict["nodes"] + [
        {"id": "cp1", "type": "checkpoint", "params": {}, "position": {"x": 1000, "y": 600}}
    ]
    edges = [e for e in graph_dict["edges"] if e["id"] != "e6"]
    edges += [
        {"id": "e_cp1", "source": "fill_amount", "sourceHandle": "out", "target": "cp1", "targetHandle": "in"},
        {"id": "e_cp2", "source": "cp1", "sourceHandle": "out", "target": "split_data", "targetHandle": "in"},
    ]
    cp_graph = {"nodes": nodes, "edges": edges}
    graph = Graph.model_validate(cp_graph)
    validation = validate_graph(graph, store)
    assert validation["ok"], validation["errors"]

    r1 = store.create_run("demo", cp_graph)
    assert execute_run(r1["id"], store) == 0
    run1 = store.get_run(r1["id"])
    assert run1["status"] == "success", run1["error"]
    assert run1["nodes"]["cp1"]["status"] == "success"

    # pin freezes upstream
    r2 = store.create_run("demo", cp_graph)
    assert execute_run(r2["id"], store) == 0
    run2 = store.get_run(r2["id"])
    assert run2["nodes"]["cp1"]["status"] == "cached"
    assert not run2["nodes"]["cp1"]["stale"]
    for nid in ("src_customers", "src_orders", "fill_age", "agg_orders", "join_orders", "fill_amount"):
        assert run2["nodes"][nid]["status"] == "skipped", (nid, run2["nodes"][nid]["status"])
    for nid in ("split_data", "train_model", "evaluate_model"):
        assert run2["nodes"][nid]["status"] == "cached"

    # downstream param change: checkpoint and upstream untouched
    modified = json.loads(json.dumps(cp_graph))
    for node in modified["nodes"]:
        if node["id"] == "train_model":
            node["params"]["seed"] = 99
    r3 = store.create_run("demo", modified)
    assert execute_run(r3["id"], store) == 0
    run3 = store.get_run(r3["id"])
    assert run3["nodes"]["cp1"]["status"] == "cached"
    assert run3["nodes"]["split_data"]["status"] == "cached"
    assert run3["nodes"]["train_model"]["status"] == "success"
    assert run3["nodes"]["evaluate_model"]["status"] == "success"

    # upstream param change marks pin stale, but keeps using pinned snapshot
    changed_upstream = json.loads(json.dumps(cp_graph))
    for node in changed_upstream["nodes"]:
        if node["id"] == "fill_amount":
            node["params"]["value"] = "1"
    r4 = store.create_run("demo", changed_upstream)
    assert execute_run(r4["id"], store) == 0
    run4 = store.get_run(r4["id"])
    assert run4["nodes"]["cp1"]["status"] == "cached"
    assert run4["nodes"]["cp1"]["stale"] is True
    assert run4["nodes"]["split_data"]["status"] == "cached"

    # explicit checkpoint refresh recomputes it and downstream
    r5 = store.create_run("demo", changed_upstream, target_node_id="cp1", refresh_checkpoints=["cp1"])
    assert execute_run(r5["id"], store) == 0
    run5 = store.get_run(r5["id"])
    assert run5["nodes"]["cp1"]["status"] == "success"
    assert not run5["nodes"]["cp1"]["stale"]
    assert run5["nodes"]["fill_amount"]["status"] == "success"
    assert run5["nodes"]["split_data"]["status"] == "skipped"  # target cp1: downstream not executed
    # full run after refresh executes new downstream branch
    r6 = store.create_run("demo", changed_upstream)
    assert execute_run(r6["id"], store) == 0
    run6 = store.get_run(r6["id"])
    assert run6["nodes"]["cp1"]["status"] == "cached"
    assert not run6["nodes"]["cp1"]["stale"]
    assert run6["nodes"]["split_data"]["status"] == "success"

    # saved model can be loaded and used in another pipeline
    models = store.list_models("demo")
    assert models, "train must register a saved model"
    model_id = models[0]["id"]
    predict_graph = {
        "nodes": [
            {
                "id": "src_predict",
                "type": "sql_source",
                "params": {
                    "connection_id": store.list_connections()[0]["id"],
                    "query": (
                        "WITH o AS (SELECT customer_id, SUM(amount) AS total_amount, COUNT(*) AS orders "
                        "FROM orders GROUP BY customer_id) "
                        "SELECT c.customer_id, COALESCE(c.age, 40) AS age, COALESCE(o.total_amount, 0) AS total_amount, "
                        "COALESCE(o.orders, 0) AS orders FROM customers c LEFT JOIN o ON c.customer_id = o.customer_id"
                    ),
                },
                "position": {"x": 0, "y": 0},
            },
            {"id": "loaded", "type": "model_input", "params": {"model_id": model_id}, "position": {"x": 0, "y": 200}},
            {
                "id": "pred",
                "type": "predict",
                "params": {"prediction_column": "prediction"},
                "position": {"x": 300, "y": 100},
            },
        ],
        "edges": [
            {"id": "ep1", "source": "loaded", "sourceHandle": "model", "target": "pred", "targetHandle": "model"},
            {"id": "ep2", "source": "src_predict", "sourceHandle": "out", "target": "pred", "targetHandle": "data"},
        ],
    }
    pg = Graph.model_validate(predict_graph)
    pv = validate_graph(pg, store)
    assert pv["ok"], pv["errors"]
    rp = store.create_run("demo", predict_graph)
    assert execute_run(rp["id"], store) == 0
    runp = store.get_run(rp["id"])
    assert runp["status"] == "success", runp["error"]
    pred_path = runp["nodes"]["pred"]["outputs"]["out"]
    df = pd.read_parquet(pred_path)
    assert "prediction" in df.columns and len(df) > 0


def test_sqlite_leading_nulls_and_transform_blocks(tmp_path: Path):
    import sqlite3

    import numpy as np

    store = Store(tmp_path)
    db = tmp_path / "transforms.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE items (id INTEGER, value REAL, extra REAL, dt TEXT, target INTEGER)")
    rng = np.random.default_rng(1)
    rows = []
    for i in range(200):
        value = float(rng.normal(10, 5)) if i % 17 else None
        extra = float(i % 7) if i % 13 else None
        rows.append((i, value, extra, f"2025-01-{(i % 28) + 1:02d}", 1 if i % 2 == 0 else 0))
    con.executemany("INSERT INTO items VALUES (?,?,?,?,?)", rows)
    con.commit()
    con.close()
    cid = store.add_connection(
        {"name": "Test", "kind": "sqlite", "database": str(db), "host": None, "port": None, "username": None, "password_env": None}
    )["id"]
    nodes = [{"id": "src", "type": "sql_source", "params": {"connection_id": cid, "query": "SELECT * FROM items"}, "position": {"x": 0, "y": 0}}]
    edges: list[dict] = []

    def add(nid, typ, params=None):
        nodes.append({"id": nid, "type": typ, "params": params or {}, "position": {"x": 0, "y": 0}})

    def link(s, sp, t, tp):
        edges.append({"id": f"e{len(edges)}", "source": s, "sourceHandle": sp, "target": t, "targetHandle": tp})

    for nid, typ, params in [
        ("filter", "filter", {"expression": "value IS NOT NULL AND extra IS NOT NULL"}),
        ("derive", "derive", {"column": "doubled", "expression": "value * 2"}),
        ("drop", "drop_nulls", {"columns": "value, extra"}),
        ("fill", "fill_missing", {"columns": "extra", "strategy": "median"}),
        ("sample", "sample", {"mode": "random", "percent": 90, "seed": 3}),
        ("split", "split", {"test_percent": 30, "seed": 5, "stratify": "target"}),
        ("train", "train", {"model_type": "logistic_regression", "target": "target", "features": "value,doubled,extra", "hyperparams": '{"max_iter": 500}', "seed": 5}),
        ("eval", "evaluate", {"prediction_column": "prediction"}),
    ]:
        add(nid, typ, params)
    link("src", "out", "filter", "in")
    link("filter", "out", "derive", "in")
    link("derive", "out", "drop", "in")
    link("drop", "out", "fill", "in")
    link("fill", "out", "sample", "in")
    link("sample", "out", "split", "in")
    link("split", "train", "train", "train")
    link("train", "model", "eval", "model")
    link("split", "test", "eval", "data")
    for idx, expr in enumerate(["value > 10", "value <= 10"]):
        add(f"uf{idx}", "filter", {"expression": expr})
        link("src", "out", f"uf{idx}", "in")
    add("union", "union")
    link("uf0", "out", "union", "left")
    link("uf1", "out", "union", "right")
    add("date_sample", "sample", {"mode": "date", "date_column": "dt", "date_from": "2025-01-05", "date_to": "2025-01-20"})
    link("union", "out", "date_sample", "in")
    add("first_sample", "sample", {"mode": "first", "percent": 10})
    link("date_sample", "out", "first_sample", "in")

    graph_dict = {"nodes": nodes, "edges": edges}
    graph = Graph.model_validate(graph_dict)
    validation = validate_graph(graph, store)
    assert validation["ok"], validation["errors"]
    run = store.create_run("demo", graph_dict)
    assert execute_run(run["id"], store) == 0
    result = store.get_run(run["id"])
    assert result["status"] == "success", result["error"]
    for nid, node in result["nodes"].items():
        assert node["status"] in ("success", "cached"), (nid, node)
    metrics = result["nodes"]["eval"]["metrics"]
    assert 0 <= metrics["accuracy"] <= 1 and "roc_auc" in metrics
    date_df = pd.read_parquet(result["nodes"]["date_sample"]["outputs"]["out"])
    assert date_df["dt"].min() >= "2025-01-05" and date_df["dt"].max() <= "2025-01-20"
    first_df = pd.read_parquet(result["nodes"]["first_sample"]["outputs"]["out"])
    assert len(first_df) == max(1, (len(date_df) + 9) // 10)


def test_edge_row_and_column_selection_duckdb_sort_rename_and_svc(tmp_path: Path):
    import duckdb

    store = Store(tmp_path)
    db = tmp_path / "analytics.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE items (id INTEGER, grp VARCHAR, val DOUBLE, target INTEGER)")
    rows = [(i, "a" if i % 2 == 0 else "b", float(i) * 1.5, i % 2) for i in range(1, 101)]
    con.executemany("INSERT INTO items VALUES (?, ?, ?, ?)", rows)
    con.close()
    cid = store.add_connection(
        {"name": "Local DuckDB", "kind": "duckdb", "database": str(db)}
    )["id"]

    nodes = [
        {"id": "src", "type": "sql_source", "params": {"connection_id": cid, "query": "SELECT * FROM items"}, "position": {"x": 0, "y": 0}},
        {"id": "renamed", "type": "rename", "params": {"mappings": "val = amount"}, "position": {"x": 0, "y": 0}},
        {"id": "split", "type": "split", "params": {"test_percent": 25, "seed": 42, "stratify": "target"}, "position": {"x": 0, "y": 0}},
        {"id": "train", "type": "train", "params": {"model_type": "svc", "target": "target", "features": "id,amount", "hyperparams": "{}", "seed": 42}, "position": {"x": 0, "y": 0}},
        {"id": "eval", "type": "evaluate", "params": {"prediction_column": "prediction"}, "position": {"x": 0, "y": 0}},
        {"id": "sorted", "type": "sort", "params": {"columns": "id DESC", "limit": 3}, "position": {"x": 0, "y": 0}},
    ]
    edges = [
        {"id": "e_src_rename", "source": "src", "sourceHandle": "out", "target": "renamed", "targetHandle": "in", "rows_mode": "filter", "row_filter": "id <= 60"},
        {"id": "e_rename_split", "source": "renamed", "sourceHandle": "out", "target": "split", "targetHandle": "in"},
        {"id": "e_split_train", "source": "split", "sourceHandle": "train", "target": "train", "targetHandle": "train"},
        {"id": "e_model_eval", "source": "train", "sourceHandle": "model", "target": "eval", "targetHandle": "model"},
        {"id": "e_split_eval", "source": "split", "sourceHandle": "test", "target": "eval", "targetHandle": "data", "rows_mode": "first", "row_limit": 5},
        {"id": "e_src_sorted", "source": "src", "sourceHandle": "out", "target": "sorted", "targetHandle": "in", "columns": ["id", "val"], "rows_mode": "range", "row_limit": 5, "row_offset": 2},
    ]
    graph_dict = {"nodes": nodes, "edges": edges}
    graph = Graph.model_validate(graph_dict)
    validation = validate_graph(graph, store)
    assert validation["ok"], validation["errors"]
    run = store.create_run("demo", graph_dict)
    assert execute_run(run["id"], store) == 0
    result = store.get_run(run["id"])
    assert result["status"] == "success", result["error"]

    renamed_df = pd.read_parquet(result["nodes"]["renamed"]["outputs"]["out"])
    assert len(renamed_df) == 60
    assert "amount" in renamed_df.columns and "val" not in renamed_df.columns
    sorted_df = pd.read_parquet(result["nodes"]["sorted"]["outputs"]["out"])
    assert list(sorted_df.columns) == ["id", "val"]
    assert sorted_df["id"].tolist() == [7, 6, 5]
    assert result["nodes"]["eval"]["metrics"]["accuracy"] >= 0

    bad_graph = {"nodes": nodes, "edges": [dict(e) for e in edges]}
    bad_graph["edges"][0]["row_filter"] = "no_such_column > 1"
    bad_validation = validate_graph(Graph.model_validate(bad_graph), store)
    assert not bad_validation["ok"]
    assert any(e.get("edge_id") == "e_src_rename" for e in bad_validation["errors"])


def test_api_flow(tmp_path: Path):
    store = Store(tmp_path)
    app = create_app(store)
    client = TestClient(app)

    assert client.get("/api/health").json()["status"] == "ok"
    blocks = client.get("/api/blocks").json()
    assert any(b["type"] == "train" for b in blocks)

    projects = client.get("/api/projects").json()
    assert any(p["id"] == "demo" for p in projects)
    detail = client.get("/api/projects/demo").json()
    assert detail["validation"]["ok"]

    resp = client.post("/api/projects/demo/run", json={})
    assert resp.status_code == 200, resp.text
    run_id = resp.json()["run_id"]
    run = None
    for _ in range(120):
        run = client.get(f"/api/runs/{run_id}").json()
        if run["status"] in ("success", "failed", "cancelled"):
            break
        time.sleep(0.2)
    assert run["status"] == "success", run.get("error")

    # node results are cached in the next API run
    resp2 = client.post("/api/projects/demo/run", json={})
    run2_id = resp2.json()["run_id"]
    for _ in range(120):
        run2 = client.get(f"/api/runs/{run2_id}").json()
        if run2["status"] in ("success", "failed", "cancelled"):
            break
        time.sleep(0.2)
    assert run2["status"] == "success", run2.get("error")
    assert all(n["status"] == "cached" for n in run2["nodes"].values())

    preview = client.get(f"/api/projects/demo/nodes/fill_age/preview?run_id={run_id}&limit=5").json()
    assert preview["kind"] == "table"
    assert preview["total_rows"] == 260
    assert len(preview["rows"]) == 5
    assert preview["columns"][0]["name"] == "customer_id"

    eval_preview = client.get(f"/api/projects/demo/nodes/evaluate_model/preview?run_id={run_id}").json()
    assert eval_preview["metrics"]["accuracy"] > 0.5
    assert "prediction" in [c["name"] for c in eval_preview["columns"]]

    runs = client.get("/api/projects/demo/runs").json()
    assert len(runs) >= 2
    assert any(r["metrics"] for r in runs)

    export = client.get("/api/projects/demo/export")
    assert export.status_code == 200
    assert "def main(output_dir=\"out\")" in export.text

    # connections CRUD (password is only referenced by env var name)
    conn = client.post(
        "/api/connections",
        json={"name": "Tmp SQLite", "kind": "sqlite", "database": str(tmp_path / "demo.sqlite")},
    )
    assert conn.status_code == 200
    conn_id = conn.json()["id"]
    assert any(c["id"] == conn_id for c in client.get("/api/connections").json())
    assert client.delete(f"/api/connections/{conn_id}").json()["ok"] is True

    # save a new project with a validation error and verify rejection
    created = client.post("/api/projects", json={"name": "Bad"}).json()
    pid = created["project"]["id"]
    bad_graph = {
        "nodes": [{"id": "f1", "type": "filter", "params": {"expression": "1=1"}, "position": {"x": 0, "y": 0}}],
        "edges": [],
    }
    saved = client.put(f"/api/projects/{pid}/graph", json=bad_graph).json()
    assert saved["validation"]["ok"] is False
    bad_run = client.post(f"/api/projects/{pid}/run", json={})
    assert bad_run.status_code == 400


def test_sql_validation_comments_leading_nulls_and_types(tmp_path: Path):
    import sqlite3

    store = Store(tmp_path)
    db = tmp_path / "types.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE items (num REAL, y REAL, txt TEXT)")
    rows = [(None, float(i), None if i % 2 else "N/A") for i in range(700)]
    rows += [(float(i), float(i), None) for i in range(50)]
    con.executemany("INSERT INTO items VALUES (?,?,?)", rows)
    con.commit()
    con.close()
    cid = store.add_connection({"name": "Types", "kind": "sqlite", "database": str(db)})["id"]
    query = "SELECT num, y, txt FROM items; -- trailing comment"
    nodes = [
        {"id": "src", "type": "sql_source", "params": {"connection_id": cid, "query": query}, "position": {"x": 0, "y": 0}},
        {
            "id": "train",
            "type": "train",
            "params": {
                "model_type": "linear_regression",
                "target": "y",
                "features": "num",
                "hyperparams": "{}",
                "seed": 1,
            },
            "position": {"x": 0, "y": 0},
        },
    ]
    graph = {
        "nodes": nodes,
        "edges": [{"id": "e1", "source": "src", "sourceHandle": "out", "target": "train", "targetHandle": "train"}],
    }
    validation = validate_graph(Graph.model_validate(graph), store)
    assert validation["ok"], validation["errors"]

    bad_key = json.loads(json.dumps(graph))
    bad_key["nodes"][1]["params"]["hyperparams"] = '{"n-estimators": 5}'
    assert not validate_graph(Graph.model_validate(bad_key), store)["ok"]
    unknown = json.loads(json.dumps(graph))
    unknown["nodes"][1]["params"]["hyperparams"] = '{"bogus_param": 5}'
    assert not validate_graph(Graph.model_validate(unknown), store)["ok"]

    fill_graph = {
        "nodes": [
            nodes[0],
            {
                "id": "fill",
                "type": "fill_missing",
                "params": {"columns": "txt", "strategy": "constant", "value": "00123"},
                "position": {"x": 0, "y": 0},
            },
        ],
        "edges": [{"id": "e1", "source": "src", "sourceHandle": "out", "target": "fill", "targetHandle": "in"}],
    }
    assert validate_graph(Graph.model_validate(fill_graph), store)["ok"]
    r = store.create_run("demo", fill_graph)
    assert execute_run(r["id"], store) == 0
    run = store.get_run(r["id"])
    assert run["status"] == "success", run["error"]
    out = pd.read_parquet(run["nodes"]["fill"]["outputs"]["out"])
    assert set(out["txt"]) == {"N/A", "00123"}
    assert not out["txt"].isna().any()


def test_path_traversal_node_ids_are_safe(tmp_path: Path):
    import sqlite3

    store = Store(tmp_path / "data")
    db = tmp_path / "p.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE t (x INTEGER)")
    con.execute("INSERT INTO t VALUES (1)")
    con.commit()
    con.close()
    cid = store.add_connection({"name": "P", "kind": "sqlite", "database": str(db)})["id"]
    graph = {
        "nodes": [
            {"id": "src", "type": "sql_source", "params": {"connection_id": cid, "query": "SELECT x FROM t"}, "position": {"x": 0, "y": 0}},
            {"id": "../../escape", "type": "checkpoint", "params": {}, "position": {"x": 0, "y": 0}},
        ],
        "edges": [
            {"id": "e1", "source": "src", "sourceHandle": "out", "target": "../../escape", "targetHandle": "in"}
        ],
    }
    assert validate_graph(Graph.model_validate(graph), store)["ok"]
    r = store.create_run("demo", graph)
    assert execute_run(r["id"], store) == 0
    assert not (tmp_path / "escape").exists()
    assert store.get_pin("../../escape") is not None
    assert list((tmp_path / "data" / "checkpoints").rglob("pin.json"))


def test_run_order_and_cancelled_worker_guard(tmp_path: Path):
    store = Store(tmp_path)
    project = store.get_project("demo")
    r1 = store.create_run("demo", project["graph"])
    r2 = store.create_run("demo", project["graph"])
    assert [r["id"] for r in store.list_runs("demo")[:2]] == [r2["id"], r1["id"]]
    store.update_run(r1["id"], status="success")
    store.update_run(r2["id"], status="success")
    assert store.latest_run_success("demo") == r2["id"]

    r3 = store.create_run("demo", project["graph"])
    client = TestClient(create_app(store))
    assert client.post(f"/api/runs/{r3['id']}/cancel").json()["status"] == "cancelled"
    assert execute_run(r3["id"], store) == 0
    run = store.get_run(r3["id"])
    assert run["status"] == "cancelled"
    assert all(n["status"] == "cancelled" for n in run["nodes"].values())


def test_preview_project_scope_and_project_delete_cleanup(tmp_path: Path):
    import sqlite3

    store = Store(tmp_path)
    db = tmp_path / "scoped.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE t (x INTEGER)")
    con.executemany("INSERT INTO t VALUES (?)", [(1,), (2,)])
    con.commit()
    con.close()
    cid = store.add_connection({"name": "Scoped", "kind": "sqlite", "database": str(db)})["id"]
    graph = {
        "nodes": [
            {"id": "src", "type": "sql_source", "params": {"connection_id": cid, "query": "SELECT x FROM t"}, "position": {"x": 0, "y": 0}}
        ],
        "edges": [],
    }
    store.create_project("Scoped", graph, project_id="p_scoped")
    other = store.create_project("Other", project_id="p_other")
    r = store.create_run("p_scoped", graph)
    assert execute_run(r["id"], store) == 0

    client = TestClient(create_app(store))
    cross = client.get(f"/api/projects/{other['id']}/nodes/src/preview?run_id={r['id']}")
    assert cross.status_code == 404
    ok = client.get(f"/api/projects/p_scoped/nodes/src/preview?run_id={r['id']}")
    assert ok.status_code == 200
    assert ok.json()["total_rows"] == 2

    run_dir = store.run_dir(r["id"])
    assert run_dir.exists()
    assert client.delete("/api/projects/p_scoped").json()["ok"] is True
    assert store.get_run(r["id"]) is None
    assert store.list_runs("p_scoped") == []
    assert not run_dir.exists()


def test_corrupted_pin_recomputes(tmp_path: Path):
    import sqlite3

    store = Store(tmp_path)
    db = tmp_path / "pin.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE t (x INTEGER)")
    con.execute("INSERT INTO t VALUES (1)")
    con.commit()
    con.close()
    cid = store.add_connection({"name": "Pin", "kind": "sqlite", "database": str(db)})["id"]
    graph = {
        "nodes": [
            {"id": "src", "type": "sql_source", "params": {"connection_id": cid, "query": "SELECT x FROM t"}, "position": {"x": 0, "y": 0}},
            {"id": "cp", "type": "checkpoint", "params": {}, "position": {"x": 0, "y": 0}},
        ],
        "edges": [{"id": "e1", "source": "src", "sourceHandle": "out", "target": "cp", "targetHandle": "in"}],
    }
    r1 = store.create_run("demo", graph)
    assert execute_run(r1["id"], store) == 0
    cp_out = Path(store.get_run(r1["id"])["nodes"]["cp"]["outputs"]["out"])
    cp_out.unlink()

    r2 = store.create_run("demo", graph)
    assert execute_run(r2["id"], store) == 0
    run2 = store.get_run(r2["id"])
    assert run2["status"] == "success", run2["error"]
    assert run2["nodes"]["cp"]["status"] == "success"
    assert cp_out.exists()


def test_evaluate_metrics_are_strict_json(tmp_path: Path):
    import sqlite3

    store = Store(tmp_path)
    db = tmp_path / "metrics.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE t (x REAL, y REAL)")
    con.executemany("INSERT INTO t VALUES (?,?)", [(1.0, 2.0), (2.0, 4.0), (3.0, 6.0), (4.0, 8.0)])
    con.commit()
    con.close()
    cid = store.add_connection({"name": "Metrics", "kind": "sqlite", "database": str(db)})["id"]
    graph = {
        "nodes": [
            {"id": "src", "type": "sql_source", "params": {"connection_id": cid, "query": "SELECT x, y FROM t"}, "position": {"x": 0, "y": 0}},
            {"id": "split", "type": "split", "params": {"test_percent": 10, "seed": 1}, "position": {"x": 0, "y": 0}},
            {
                "id": "train",
                "type": "train",
                "params": {"model_type": "linear_regression", "target": "y", "features": "x", "hyperparams": "{}", "seed": 1},
                "position": {"x": 0, "y": 0},
            },
            {"id": "ev", "type": "evaluate", "params": {}, "position": {"x": 0, "y": 0}},
        ],
        "edges": [
            {"id": "e1", "source": "src", "sourceHandle": "out", "target": "split", "targetHandle": "in"},
            {"id": "e2", "source": "split", "sourceHandle": "train", "target": "train", "targetHandle": "train"},
            {"id": "e3", "source": "train", "sourceHandle": "model", "target": "ev", "targetHandle": "model"},
            {"id": "e4", "source": "split", "sourceHandle": "test", "target": "ev", "targetHandle": "data"},
        ],
    }
    r = store.create_run("demo", graph)
    assert execute_run(r["id"], store) == 0
    run = store.get_run(r["id"])
    assert run["status"] == "success", run["error"]
    metrics_path = Path(run["nodes"]["ev"]["outputs"]["out"] + ".metrics.json")
    text = metrics_path.read_text(encoding="utf-8")
    assert "NaN" not in text and "Infinity" not in text

    def reject(value: str) -> None:
        raise ValueError(value)

    json.loads(text, parse_constant=reject)
