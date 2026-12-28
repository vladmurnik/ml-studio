from __future__ import annotations

import json
import random
import sqlite3
import subprocess
import sys
from pathlib import Path

import duckdb
from mlstudio.compiler import compile_graph
from mlstudio.graph import Graph, validate_graph
from mlstudio.storage import Store
from mlstudio.worker import execute_run


def _setup_store(tmp_path: Path) -> Store:
    store = Store(tmp_path / "store")
    db = tmp_path / "data.sqlite"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE data ("
        "id INTEGER, region TEXT, segment TEXT, amount REAL, target INTEGER)"
    )
    rnd = random.Random(42)
    regions = ["North", "South", "East", "West"]
    segments = ["A", "B", "C"]
    rows = []
    for i in range(240):
        region = regions[i % 4]
        segment = segments[i % 3]
        if i % 37 == 0:
            region = None
        amount = round(rnd.uniform(10, 100), 3)
        target = 1 if region in ("North", "East") or (region is None and segment == "A") else 0
        rows.append((i, region, segment, amount, target))
    con.executemany("INSERT INTO data VALUES (?,?,?,?,?)", rows)
    con.commit()
    con.close()
    cid = store.add_connection({"name": "Data", "kind": "sqlite", "database": str(db)})["id"]
    return store, cid


def _graph(cid: str, *, query: str | None = None, columns: str = "region, segment") -> dict:
    query = query or "SELECT id, region, segment, amount, target FROM data WHERE region IS NOT NULL"
    nodes = [
        {
            "id": "src",
            "type": "sql_source",
            "params": {"connection_id": cid, "query": query},
            "position": {"x": 0, "y": 0},
        },
        {
            "id": "enc",
            "type": "encode_categories",
            "params": {"columns": columns},
            "position": {"x": 300, "y": 0},
        },
    ]
    edges = [
        {
            "id": "e1",
            "source": "src",
            "sourceHandle": "out",
            "target": "enc",
            "targetHandle": "in",
        }
    ]
    return {"nodes": nodes, "edges": edges}


def test_encode_categories_validation_and_schema(tmp_path: Path):
    store, cid = _setup_store(tmp_path)

    graph = Graph.model_validate(_graph(cid))
    validation = validate_graph(graph, store)
    assert validation["ok"], validation["errors"]
    out_schema = validation["schemas"]["enc"]["out"]
    assert [c["name"] for c in out_schema] == ["id", "region", "segment", "amount", "target"]
    types = {c["name"]: c["type"] for c in out_schema}
    assert types["region"] == "BIGINT"
    assert types["segment"] == "BIGINT"
    assert types["amount"] == "DOUBLE"

    invalid_cases = [
        ("", "Укажите хотя бы одну колонку"),
        ("region, region", "повторно"),
        ("region, missing", "не найдена"),
        ("amount", "уже числовая"),
    ]
    for columns, expected in invalid_cases:
        bad = Graph.model_validate(_graph(cid, columns=columns))
        result = validate_graph(bad, store)
        assert not result["ok"], columns
        messages = " ".join(e["message"] for e in result["errors"])
        assert expected in messages, (columns, messages)


def test_encode_categories_sql_null_and_bigint(tmp_path: Path):
    store, cid = _setup_store(tmp_path)
    graph_dict = _graph(cid, query="SELECT id, region, segment, amount, target FROM data")
    graph = Graph.model_validate(graph_dict)
    validation = validate_graph(graph, store)
    assert validation["ok"], validation["errors"]

    run = store.create_run("demo", graph_dict)
    assert execute_run(run["id"], store) == 0
    result = store.get_run(run["id"])
    assert result["status"] == "success", result["error"]
    out_path = result["nodes"]["enc"]["outputs"]["out"]

    con = duckdb.connect()
    try:
        escaped = str(out_path).replace("'", "''")
        info = con.sql(f"DESCRIBE SELECT * FROM read_parquet('{escaped}')").fetchall()
        assert [r[0] for r in info] == ["id", "region", "segment", "amount", "target"]
        assert {r[0]: r[1] for r in info}["region"] == "BIGINT"
        rows = con.sql(
            f"SELECT id, region, segment FROM read_parquet('{escaped}') ORDER BY id"
        ).fetchall()
    finally:
        con.close()

    by_id = {row[0]: row[1] for row in rows}
    null_ids = [i for i in range(240) if i % 37 == 0]
    assert all(by_id[i] is None for i in null_ids)
    non_null = {i: v for i, v in by_id.items() if v is not None}
    assert set(non_null.values()) == {1, 2, 3, 4}
    assert len({non_null[i] for i in range(240) if i % 37 != 0 and i % 4 == 0}) == 1


def test_encode_categories_train_evaluate_and_standalone_export(tmp_path: Path):
    store, cid = _setup_store(tmp_path)
    graph_dict = _graph(cid)
    graph_dict["nodes"] += [
        {
            "id": "split",
            "type": "split",
            "params": {"test_percent": 25, "seed": 42, "stratify": "target"},
            "position": {"x": 600, "y": 0},
        },
        {
            "id": "train",
            "type": "train",
            "params": {
                "model_type": "logistic_regression",
                "target": "target",
                "features": "region, segment, amount",
                "hyperparams": '{"max_iter": 1000}',
                "seed": 42,
            },
            "position": {"x": 900, "y": 0},
        },
        {
            "id": "eval",
            "type": "evaluate",
            "params": {"prediction_column": "prediction"},
            "position": {"x": 1200, "y": 0},
        },
    ]
    graph_dict["edges"] += [
        {
            "id": "e2",
            "source": "enc",
            "sourceHandle": "out",
            "target": "split",
            "targetHandle": "in",
        },
        {
            "id": "e3",
            "source": "split",
            "sourceHandle": "train",
            "target": "train",
            "targetHandle": "train",
        },
        {
            "id": "e4",
            "source": "train",
            "sourceHandle": "model",
            "target": "eval",
            "targetHandle": "model",
        },
        {
            "id": "e5",
            "source": "split",
            "sourceHandle": "test",
            "target": "eval",
            "targetHandle": "data",
        },
    ]
    graph = Graph.model_validate(graph_dict)
    validation = validate_graph(graph, store)
    assert validation["ok"], validation["errors"]
    train_schema = validation["schemas"]["train"]["model"]
    assert train_schema["features"] == ["region", "segment", "amount"]

    run = store.create_run("demo", graph_dict)
    assert execute_run(run["id"], store) == 0
    result = store.get_run(run["id"])
    assert result["status"] == "success", result["error"]
    metrics = result["nodes"]["eval"]["metrics"]
    assert metrics, result["nodes"]["eval"]
    assert metrics["accuracy"] > 0.5
    for key in ("accuracy", "precision", "recall", "f1", "roc_auc"):
        assert key in metrics and metrics[key] is not None

    code = compile_graph(graph, validation, store)["code"]
    compile(code, "pipeline.py", "exec")
    script = tmp_path / "exported_pipeline.py"
    script.write_text(code, encoding="utf-8")
    workdir = tmp_path / "export_run"
    workdir.mkdir()
    proc = subprocess.run(
        [sys.executable, str(script)],
        cwd=workdir,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    exported_metrics = list((workdir / "out").glob("*eval*out.parquet.metrics.json"))
    assert exported_metrics, list((workdir / "out").iterdir())
    exported = json.loads(exported_metrics[0].read_text(encoding="utf-8"))
    assert abs(exported["accuracy"] - metrics["accuracy"]) < 1e-9
