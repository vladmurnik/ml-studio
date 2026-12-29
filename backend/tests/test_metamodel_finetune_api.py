from __future__ import annotations

import io
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pandas as pd
from fastapi.testclient import TestClient

from mlstudio.compiler import compile_graph
from mlstudio.graph import Graph, validate_graph
from mlstudio.main import create_app
from mlstudio.storage import Store
from mlstudio.worker import execute_run


def _classification_store(tmp_path: Path) -> tuple[Store, str]:
    store = Store(tmp_path / "data")
    db = tmp_path / "clf.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE t (x1 DOUBLE, x2 DOUBLE, target INTEGER)")
    rows = []
    for i in range(60):
        x1 = i / 10.0
        x2 = (i % 7) - 3.0
        rows.append((x1, x2, 1 if x1 + x2 > 3.0 else 0))
    con.executemany("INSERT INTO t VALUES (?, ?, ?)", rows)
    con.commit()
    con.close()
    cid = store.add_connection({"name": "C", "kind": "sqlite", "database": str(db)})["id"]
    return store, cid


def _source(cid: str) -> dict:
    return {
        "id": "src",
        "type": "sql_source",
        "params": {"connection_id": cid, "query": "SELECT x1, x2, target FROM t"},
        "position": {"x": 0, "y": 0},
    }


def test_stacking_metamodel_runs_saves_serves_api_and_exports(tmp_path: Path):
    store, cid = _classification_store(tmp_path)
    graph = {
        "nodes": [
            _source(cid),
            {
                "id": "meta",
                "type": "metamodel",
                "params": {
                    "ensemble": "stacking",
                    "base_models": "decision_tree_classifier,logistic_regression",
                    "meta_model": "logistic_regression",
                    "target": "target",
                    "features": "x1,x2",
                    "meta_hyperparams": '{"max_iter": 500}',
                    "cv": 2,
                    "seed": 1,
                },
                "position": {"x": 0, "y": 0},
            },
            {
                "id": "eval",
                "type": "evaluate",
                "params": {"prediction_column": "prediction"},
                "position": {"x": 0, "y": 0},
            },
        ],
        "edges": [
            {"id": "e1", "source": "src", "sourceHandle": "out", "target": "meta", "targetHandle": "train"},
            {"id": "e2", "source": "meta", "sourceHandle": "model", "target": "eval", "targetHandle": "model"},
            {"id": "e3", "source": "src", "sourceHandle": "out", "target": "eval", "targetHandle": "data"},
        ],
    }
    graph_model = Graph.model_validate(graph)
    validation = validate_graph(graph_model, store)
    assert validation["ok"], validation["errors"]
    model_info = validation["schemas"]["meta"]["model"]
    assert model_info["model_type"] == "metamodel"
    assert model_info["has_proba"] is True

    project = store.create_project("Meta", graph)
    run = store.create_run(project["id"], graph)
    assert execute_run(run["id"], store) == 0
    result = store.get_run(run["id"])
    assert result["status"] == "success", result["error"]
    assert result["nodes"]["meta"]["status"] == "success"
    assert result["nodes"]["eval"]["metrics"]["accuracy"] >= 0.5
    assert "prediction_proba" in pd.read_parquet(result["nodes"]["eval"]["outputs"]["out"]).columns

    saved = [m for m in store.list_models() if m["node_id"] == "meta"]
    assert len(saved) == 1
    model = saved[0]
    assert model["model_type"] == "metamodel"
    assert model["meta"]["operation"] == "metamodel"
    assert model["meta"]["ensemble"] == "stacking"
    assert model["features"] == ["x1", "x2"]

    client = TestClient(create_app(store))
    info = client.get(f"/api/models/{model['id']}")
    assert info.status_code == 200
    assert info.json()["features"] == ["x1", "x2"]
    assert info.json()["classes"] == [0, 1]
    assert model["meta"]["oof_metrics"]["accuracy"] >= 0.5
    assert 0.0 <= model["meta"]["oof_metrics"]["f1"] <= 1.0
    assert info.json()["oof_metrics"]["accuracy"] == model["meta"]["oof_metrics"]["accuracy"]

    single = client.post(f"/api/models/{model['id']}/predict", json={"x1": 5.0, "x2": 2.0})
    assert single.status_code == 200, single.text
    body = single.json()
    assert body["predictions"] == [1]
    assert isinstance(body["probabilities"][0], list) and len(body["probabilities"][0]) == 2
    assert body["classes"] == [0, 1]

    batch = client.post(
        f"/api/models/{model['id']}/predict",
        json={"records": [{"x1": 5.0, "x2": 2.0}, {"x1": 0.0, "x2": -2.0}]},
    )
    assert batch.status_code == 200, batch.text
    assert len(batch.json()["predictions"]) == 2

    missing = client.post(f"/api/models/{model['id']}/predict", json={"x1": 1.0})
    assert missing.status_code == 400 and "x2" in missing.text
    bad_type = client.post(f"/api/models/{model['id']}/predict", json={"x1": "abc", "x2": 1.0})
    assert bad_type.status_code == 400
    assert client.post("/api/models/nope/predict", json={"x1": 1.0}).status_code == 404

    # Exported script is standalone and reproduces stacked evaluation.
    code = compile_graph(graph_model, validation, store)["code"]
    script = tmp_path / "meta_pipeline.py"
    script.write_text(code, encoding="utf-8")
    workdir = tmp_path / "meta_out"
    workdir.mkdir()
    proc = subprocess.run([sys.executable, str(script)], cwd=workdir, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    exported_metrics = list((workdir / "out").glob("*eval_out.parquet.metrics.json"))
    assert exported_metrics
    exported = json.loads(exported_metrics[0].read_text())
    assert abs(exported["accuracy"] - result["nodes"]["eval"]["metrics"]["accuracy"]) < 1e-9


def test_finetune_partial_fit_refit_validation_and_export(tmp_path: Path):
    store, cid = _classification_store(tmp_path)
    base_nodes = [
        _source(cid),
        {
            "id": "train",
            "type": "train",
            "params": {
                "model_type": "sgd_classifier",
                "target": "target",
                "features": "x1,x2",
                "hyperparams": '{"max_iter": 1000, "random_state": 3}',
                "seed": 1,
            },
            "position": {"x": 0, "y": 0},
        },
        {
            "id": "ft",
            "type": "finetune",
            "params": {"mode": "partial_fit"},
            "position": {"x": 0, "y": 0},
        },
        {
            "id": "eval",
            "type": "evaluate",
            "params": {"prediction_column": "prediction"},
            "position": {"x": 0, "y": 0},
        },
    ]
    edges = [
        {"id": "e1", "source": "src", "sourceHandle": "out", "target": "train", "targetHandle": "train"},
        {"id": "e2", "source": "train", "sourceHandle": "model", "target": "ft", "targetHandle": "model"},
        {"id": "e3", "source": "src", "sourceHandle": "out", "target": "ft", "targetHandle": "train"},
        {"id": "e4", "source": "ft", "sourceHandle": "model", "target": "eval", "targetHandle": "model"},
        {"id": "e5", "source": "src", "sourceHandle": "out", "target": "eval", "targetHandle": "data"},
    ]
    graph = {"nodes": base_nodes, "edges": edges}
    graph_model = Graph.model_validate(graph)
    validation = validate_graph(graph_model, store)
    assert validation["ok"], validation["errors"]
    assert validation["schemas"]["ft"]["model"]["model_type"] == "sgd_classifier"

    project = store.create_project("Finetune", graph)
    run = store.create_run(project["id"], graph)
    assert execute_run(run["id"], store) == 0
    result = store.get_run(run["id"])
    assert result["status"] == "success", result["error"]
    assert result["nodes"]["ft"]["status"] == "success"
    assert "accuracy" in result["nodes"]["eval"]["metrics"]

    saved = sorted(store.list_models(), key=lambda m: m["created_at"])
    finetuned = [m for m in saved if m["node_id"] == "ft"]
    assert len(finetuned) == 1
    assert finetuned[0]["meta"]["operation"] == "finetune"
    assert finetuned[0]["meta"]["finetune_mode"] == "partial_fit"
    assert finetuned[0]["meta"]["version"] == 2
    train_model = next(m for m in saved if m["node_id"] == "train")
    assert train_model["meta"]["version"] == 1
    ft_info = TestClient(create_app(store)).get(f"/api/models/{finetuned[0]['id']}")
    assert ft_info.json()["version"] == 2
    assert ft_info.json()["parent_model_id"] is None

    # Finetuning a saved model records lineage to the parent registry record.
    lineage_graph = {
        "nodes": [
            _source(cid),
            {"id": "loaded", "type": "model_input", "params": {"model_id": train_model["id"]}, "position": {"x": 0, "y": 0}},
            {"id": "ft2", "type": "finetune", "params": {"mode": "refit"}, "position": {"x": 0, "y": 0}},
        ],
        "edges": [
            {"id": "l1", "source": "loaded", "sourceHandle": "model", "target": "ft2", "targetHandle": "model"},
            {"id": "l2", "source": "src", "sourceHandle": "out", "target": "ft2", "targetHandle": "train"},
        ],
    }
    lg = Graph.model_validate(lineage_graph)
    lv = validate_graph(lg, store)
    assert lv["ok"], lv["errors"]
    lp = store.create_project("Lineage", lineage_graph)
    lr = store.create_run(lp["id"], lineage_graph)
    assert execute_run(lr["id"], store) == 0
    assert store.get_run(lr["id"])["status"] == "success"
    child = next(m for m in store.list_models() if m["node_id"] == "ft2")
    assert child["meta"]["parent_model_id"] == train_model["id"]
    assert child["meta"]["version"] == 2
    child_info = TestClient(create_app(store)).get(f"/api/models/{child['id']}").json()
    assert child_info["parent_model_id"] == train_model["id"]

    # Batched/epoch partial_fit writes its settings to metadata.
    batched_graph = {
        "nodes": [
            _source(cid),
            {
                "id": "train_b",
                "type": "train",
                "params": {
                    "model_type": "sgd_classifier",
                    "target": "target",
                    "features": "x1,x2",
                    "hyperparams": '{"max_iter": 1000, "random_state": 3}',
                    "seed": 1,
                },
                "position": {"x": 0, "y": 0},
            },
            {
                "id": "ft_b",
                "type": "finetune",
                "params": {"mode": "partial_fit", "batch_size": 4, "epochs": 2},
                "position": {"x": 0, "y": 0},
            },
        ],
        "edges": [
            {"id": "be1", "source": "src", "sourceHandle": "out", "target": "train_b", "targetHandle": "train"},
            {"id": "be2", "source": "train_b", "sourceHandle": "model", "target": "ft_b", "targetHandle": "model"},
            {"id": "be3", "source": "src", "sourceHandle": "out", "target": "ft_b", "targetHandle": "train"},
        ],
    }
    bg = Graph.model_validate(batched_graph)
    bv = validate_graph(bg, store)
    assert bv["ok"], bv["errors"]
    bp = store.create_project("Batched", batched_graph)
    br = store.create_run(bp["id"], batched_graph)
    assert execute_run(br["id"], store) == 0
    assert store.get_run(br["id"])["status"] == "success"
    batched_model = next(m for m in store.list_models() if m["node_id"] == "ft_b")
    assert batched_model["meta"]["finetune_batch_size"] == 4
    assert batched_model["meta"]["finetune_epochs"] == 2
    assert batched_model["meta"]["version"] == 2

    # Warm start continues training for estimators exposing warm_start.
    warm_graph = {
        "nodes": [
            _source(cid),
            {
                "id": "train_w",
                "type": "train",
                "params": {
                    "model_type": "mlp_classifier",
                    "target": "target",
                    "features": "x1,x2",
                    "hyperparams": '{"max_iter": 20, "random_state": 3}',
                    "seed": 1,
                },
                "position": {"x": 0, "y": 0},
            },
            {
                "id": "ft_w",
                "type": "finetune",
                "params": {"mode": "warm_start"},
                "position": {"x": 0, "y": 0},
            },
        ],
        "edges": [
            {"id": "we1", "source": "src", "sourceHandle": "out", "target": "train_w", "targetHandle": "train"},
            {"id": "we2", "source": "train_w", "sourceHandle": "model", "target": "ft_w", "targetHandle": "model"},
            {"id": "we3", "source": "src", "sourceHandle": "out", "target": "ft_w", "targetHandle": "train"},
        ],
    }
    wg = Graph.model_validate(warm_graph)
    wv = validate_graph(wg, store)
    assert wv["ok"], wv["errors"]
    wp = store.create_project("Warm", warm_graph)
    wr = store.create_run(wp["id"], warm_graph)
    assert execute_run(wr["id"], store) == 0
    assert store.get_run(wr["id"])["status"] == "success"
    warm_model = next(m for m in store.list_models() if m["node_id"] == "ft_w")
    assert warm_model["meta"]["finetune_mode"] == "warm_start"
    assert warm_model["meta"]["version"] == 2

    bad_warm_graph = json.loads(json.dumps(warm_graph))
    for node in bad_warm_graph["nodes"]:
        if node["id"] == "train_w":
            node["params"]["model_type"] = "decision_tree_classifier"
            node["params"]["hyperparams"] = "{}"
    bw = validate_graph(Graph.model_validate(bad_warm_graph), store)
    assert not bw["ok"]
    assert any("warm_start" in e.get("message", "") for e in bw["errors"])

    # Invalid batching parameters are rejected by block validation.
    import pytest as _pytest

    from mlstudio.blocks import BlockError, normalize_params

    with _pytest.raises(BlockError):
        normalize_params("finetune", {"batch_size": -1})
    with _pytest.raises(BlockError):
        normalize_params("finetune", {"epochs": 0})

    # Refit mode works for estimators without partial_fit.
    refit_graph = {
        "nodes": [
            _source(cid),
            {
                "id": "train",
                "type": "train",
                "params": {
                    "model_type": "logistic_regression",
                    "target": "target",
                    "features": "x1,x2",
                    "hyperparams": '{"max_iter": 500}',
                    "seed": 1,
                },
                "position": {"x": 0, "y": 0},
            },
            {"id": "ft", "type": "finetune", "params": {"mode": "refit"}, "position": {"x": 0, "y": 0}},
        ],
        "edges": [
            {"id": "e1", "source": "src", "sourceHandle": "out", "target": "train", "targetHandle": "train"},
            {"id": "e2", "source": "train", "sourceHandle": "model", "target": "ft", "targetHandle": "model"},
            {"id": "e3", "source": "src", "sourceHandle": "out", "target": "ft", "targetHandle": "train"},
        ],
    }
    rg = Graph.model_validate(refit_graph)
    rv = validate_graph(rg, store)
    assert rv["ok"], rv["errors"]
    rp = store.create_project("Refit", refit_graph)
    rr = store.create_run(rp["id"], refit_graph)
    assert execute_run(rr["id"], store) == 0
    assert store.get_run(rr["id"])["status"] == "success"

    # partial_fit is rejected early for models that do not support it.
    bad_graph = {
        "nodes": [
            _source(cid),
            {
                "id": "train",
                "type": "train",
                "params": {
                    "model_type": "random_forest_classifier",
                    "target": "target",
                    "features": "x1,x2",
                    "hyperparams": '{"n_estimators": 5}',
                    "seed": 1,
                },
                "position": {"x": 0, "y": 0},
            },
            {"id": "ft", "type": "finetune", "params": {"mode": "partial_fit"}, "position": {"x": 0, "y": 0}},
        ],
        "edges": [
            {"id": "e1", "source": "src", "sourceHandle": "out", "target": "train", "targetHandle": "train"},
            {"id": "e2", "source": "train", "sourceHandle": "model", "target": "ft", "targetHandle": "model"},
            {"id": "e3", "source": "src", "sourceHandle": "out", "target": "ft", "targetHandle": "train"},
        ],
    }
    bad_val = validate_graph(Graph.model_validate(bad_graph), store)
    assert not bad_val["ok"]
    assert any("partial_fit" in e["message"] for e in bad_val["errors"])

    # Standalone export includes finetune logic and runs.
    code = compile_graph(graph_model, validation, store)["code"]
    script = tmp_path / "ft_pipeline.py"
    script.write_text(code, encoding="utf-8")
    workdir = tmp_path / "ft_out"
    workdir.mkdir()
    proc = subprocess.run([sys.executable, str(script)], cwd=workdir, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    exported_metrics = list((workdir / "out").glob("*eval_out.parquet.metrics.json"))
    assert exported_metrics


def test_voting_metamodel_regression_runs(tmp_path: Path):
    store, cid = _classification_store(tmp_path)
    graph = {
        "nodes": [
            _source(cid),
            {
                "id": "meta",
                "type": "metamodel",
                "params": {
                    "ensemble": "voting",
                    "base_models": "linear_regression,decision_tree_regressor",
                    "meta_model": "ridge",
                    "target": "target",
                    "features": "x1,x2",
                    "seed": 2,
                },
                "position": {"x": 0, "y": 0},
            },
            {
                "id": "eval",
                "type": "evaluate",
                "params": {"prediction_column": "prediction"},
                "position": {"x": 0, "y": 0},
            },
        ],
        "edges": [
            {"id": "e1", "source": "src", "sourceHandle": "out", "target": "meta", "targetHandle": "train"},
            {"id": "e2", "source": "meta", "sourceHandle": "model", "target": "eval", "targetHandle": "model"},
            {"id": "e3", "source": "src", "sourceHandle": "out", "target": "eval", "targetHandle": "data"},
        ],
    }
    graph_model = Graph.model_validate(graph)
    validation = validate_graph(graph_model, store)
    assert validation["ok"], validation["errors"]
    info = validation["schemas"]["meta"]["model"]
    assert info["task"] == "regression" and info["has_proba"] is False
    project = store.create_project("Vote", graph)
    run = store.create_run(project["id"], graph)
    assert execute_run(run["id"], store) == 0
    result = store.get_run(run["id"])
    assert result["status"] == "success", result["error"]
    assert "rmse" in result["nodes"]["eval"]["metrics"]
    assert "prediction_proba" not in pd.read_parquet(result["nodes"]["eval"]["outputs"]["out"]).columns


def test_stacking_regression_metamodel_oof_metrics(tmp_path: Path):
    store, cid = _classification_store(tmp_path)
    graph = {
        "nodes": [
            _source(cid),
            {
                "id": "meta",
                "type": "metamodel",
                "params": {
                    "ensemble": "stacking",
                    "base_models": "linear_regression,decision_tree_regressor",
                    "meta_model": "ridge",
                    "target": "target",
                    "features": "x1,x2",
                    "cv": 2,
                    "seed": 3,
                },
                "position": {"x": 0, "y": 0},
            },
        ],
        "edges": [
            {"id": "e1", "source": "src", "sourceHandle": "out", "target": "meta", "targetHandle": "train"},
        ],
    }
    graph_model = Graph.model_validate(graph)
    validation = validate_graph(graph_model, store)
    assert validation["ok"], validation["errors"]
    project = store.create_project("StackReg", graph)
    run = store.create_run(project["id"], graph)
    assert execute_run(run["id"], store) == 0
    result = store.get_run(run["id"])
    assert result["status"] == "success", result["error"]
    model = next(m for m in store.list_models() if m["node_id"] == "meta")
    oof = model["meta"]["oof_metrics"]
    assert set(oof) == {"rmse", "mae", "r2"}
    assert all(isinstance(v, float) for v in oof.values())
    info = TestClient(create_app(store)).get(f"/api/models/{model['id']}").json()
    assert info["oof_metrics"] == oof
    pred = TestClient(create_app(store)).post(
        f"/api/models/{model['id']}/predict", json={"x1": 5.0, "x2": 2.0}
    )
    assert pred.status_code == 200, pred.text
    assert isinstance(pred.json()["predictions"][0], float)


def test_predict_block_saves_predictions_to_sqlite(tmp_path: Path):
    store, cid = _classification_store(tmp_path)
    sqlite_out = tmp_path / "out" / "predictions.sqlite"
    graph = {
        "nodes": [
            _source(cid),
            {
                "id": "train",
                "type": "train",
                "params": {
                    "model_type": "logistic_regression",
                    "target": "target",
                    "features": "x1,x2",
                    "hyperparams": '{"max_iter": 300}',
                    "seed": 1,
                },
                "position": {"x": 0, "y": 0},
            },
            {
                "id": "pred",
                "type": "predict",
                "params": {
                    "prediction_column": "prediction",
                    "sqlite_path": str(sqlite_out),
                    "sqlite_table": "scored_rows",
                },
                "position": {"x": 0, "y": 0},
            },
        ],
        "edges": [
            {"id": "e1", "source": "src", "sourceHandle": "out", "target": "train", "targetHandle": "train"},
            {"id": "e2", "source": "train", "sourceHandle": "model", "target": "pred", "targetHandle": "model"},
            {"id": "e3", "source": "src", "sourceHandle": "out", "target": "pred", "targetHandle": "data"},
        ],
    }
    graph_model = Graph.model_validate(graph)
    validation = validate_graph(graph_model, store)
    assert validation["ok"], validation["errors"]
    project = store.create_project("SqlitePred", graph)
    run = store.create_run(project["id"], graph)
    assert execute_run(run["id"], store) == 0
    result = store.get_run(run["id"])
    assert result["status"] == "success", result["error"]
    assert sqlite_out.exists()
    rows = pd.read_sql_query("SELECT * FROM scored_rows", sqlite3.connect(sqlite_out))
    assert len(rows) == 60
    assert "prediction" in rows.columns
    assert rows["prediction"].isin([0, 1]).all()

    import pytest

    from mlstudio.blocks import BlockError, normalize_params

    with pytest.raises(BlockError):
        normalize_params("predict", {"sqlite_table": "bad name; drop"})


def test_model_detail_includes_evaluation_metrics(tmp_path: Path):
    store, cid = _classification_store(tmp_path)
    graph = {
        "nodes": [
            _source(cid),
            {
                "id": "train",
                "type": "train",
                "params": {
                    "model_type": "logistic_regression",
                    "target": "target",
                    "features": "x1,x2",
                    "hyperparams": '{"max_iter": 200}',
                    "seed": 1,
                },
                "position": {"x": 0, "y": 0},
            },
            {
                "id": "eval",
                "type": "evaluate",
                "params": {"prediction_column": "prediction"},
                "position": {"x": 0, "y": 0},
            },
        ],
        "edges": [
            {"id": "e1", "source": "src", "sourceHandle": "out", "target": "train", "targetHandle": "train"},
            {"id": "e2", "source": "train", "sourceHandle": "model", "target": "eval", "targetHandle": "model"},
            {"id": "e3", "source": "src", "sourceHandle": "out", "target": "eval", "targetHandle": "data"},
        ],
    }
    graph_model = Graph.model_validate(graph)
    validation = validate_graph(graph_model, store)
    assert validation["ok"], validation["errors"]
    project = store.create_project("Metrics", graph)
    run = store.create_run(project["id"], graph)
    assert execute_run(run["id"], store) == 0
    run_data = store.get_run(run["id"])
    model = next(m for m in store.list_models() if m["node_id"] == "train")
    client = TestClient(create_app(store))
    info = client.get(f"/api/models/{model['id']}").json()
    assert info["metrics"] == run_data["nodes"]["eval"]["metrics"]
    assert "accuracy" in info["metrics"] and "f1" in info["metrics"]
    assert info["seed"] == 1
    assert info["hyperparams"].get("max_iter") == 200
    assert "metrics" not in client.get("/api/models").json()[0]


def test_model_rename_delete_endpoints(tmp_path: Path):
    store, cid = _classification_store(tmp_path)
    graph = {
        "nodes": [
            _source(cid),
            {
                "id": "train",
                "type": "train",
                "params": {
                    "model_type": "logistic_regression",
                    "target": "target",
                    "features": "x1,x2",
                    "hyperparams": '{"max_iter": 200}',
                    "seed": 1,
                },
                "position": {"x": 0, "y": 0},
            },
        ],
        "edges": [
            {"id": "e1", "source": "src", "sourceHandle": "out", "target": "train", "targetHandle": "train"},
        ],
    }
    graph_model = Graph.model_validate(graph)
    validation = validate_graph(graph_model, store)
    assert validation["ok"], validation["errors"]
    project = store.create_project("Manage", graph)
    run = store.create_run(project["id"], graph)
    assert execute_run(run["id"], store) == 0
    model = next(m for m in store.list_models() if m["node_id"] == "train")
    artifact = Path(model["path"])
    meta_path = Path(str(artifact) + ".meta.json")
    assert artifact.is_file() and meta_path.is_file()

    client = TestClient(create_app(store))
    renamed = client.patch(f"/api/models/{model['id']}", json={"name": "My churn model"})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["name"] == "My churn model"
    assert client.get(f"/api/models/{model['id']}").json()["name"] == "My churn model"
    downloaded = client.get(f"/api/models/{model['id']}/download")
    assert downloaded.status_code == 200
    assert downloaded.content == artifact.read_bytes()
    assert "My_churn_model" in downloaded.headers.get("content-disposition", "")
    assert client.get("/api/models/missing/download").status_code == 404
    exported = client.get("/api/models/export/json")
    assert exported.status_code == 200
    catalog = exported.json()
    assert catalog["version"] == 1
    item = next(m for m in catalog["models"] if m["id"] == model["id"])
    assert item["name"] == "My churn model"
    assert item["artifact_exists"] is True
    assert "path" not in item and "meta" not in item
    assert client.patch(f"/api/models/{model['id']}", json={"name": "   "}).status_code == 400
    assert client.patch(f"/api/models/{model['id']}", json={"name": "x" * 201}).status_code == 400
    assert client.patch("/api/models/missing", json={"name": "x"}).status_code == 404
    assert client.post("/api/models/missing/duplicate").status_code == 404

    copy_resp = client.post(f"/api/models/{model['id']}/duplicate")
    assert copy_resp.status_code == 200, copy_resp.text
    copy_id = copy_resp.json()["model"]["id"]
    assert copy_id != model["id"]
    copy_detail = client.get(f"/api/models/{copy_id}").json()
    assert copy_detail["name"] == "My churn model (копия)"
    assert copy_detail["parent_model_id"] == model["id"]
    assert copy_detail["features"] == client.get(f"/api/models/{model['id']}").json()["features"]
    copy_artifact = Path(next(m["path"] for m in store.list_models() if m["id"] == copy_id))
    assert copy_artifact != artifact and copy_artifact.read_bytes() == artifact.read_bytes()
    assert client.post(f"/api/models/{copy_id}/predict", json={"x1": 1, "x2": 2}).status_code == 200
    assert client.delete(f"/api/models/{copy_id}").status_code == 200
    assert not copy_artifact.exists()
    assert artifact.exists()

    deleted = client.delete(f"/api/models/{model['id']}")
    assert deleted.status_code == 200
    assert client.get(f"/api/models/{model['id']}").status_code == 404
    assert client.post(f"/api/models/{model['id']}/predict", json={"x1": 1, "x2": 2}).status_code == 404
    assert client.get(f"/api/models/{model['id']}/download").status_code == 404
    assert client.delete(f"/api/models/{model['id']}").status_code == 404
    assert not artifact.exists() and not meta_path.exists()


def test_batch_csv_jsonl_inference_and_validation(tmp_path: Path):
    store, cid = _classification_store(tmp_path)
    graph = {
        "nodes": [
            _source(cid),
            {
                "id": "train",
                "type": "train",
                "params": {
                    "model_type": "logistic_regression",
                    "target": "target",
                    "features": "x1,x2",
                    "hyperparams": '{"max_iter": 300}',
                    "seed": 1,
                },
                "position": {"x": 0, "y": 0},
            },
        ],
        "edges": [
            {"id": "e1", "source": "src", "sourceHandle": "out", "target": "train", "targetHandle": "train"},
        ],
    }
    graph_model = Graph.model_validate(graph)
    validation = validate_graph(graph_model, store)
    assert validation["ok"], validation["errors"]
    project = store.create_project("Batch", graph)
    run = store.create_run(project["id"], graph)
    assert execute_run(run["id"], store) == 0
    model = next(m for m in store.list_models() if m["node_id"] == "train")

    client = TestClient(create_app(store))
    openapi = client.get("/openapi.json").json()
    assert openapi["info"]["title"] == "ML Studio"
    assert openapi["paths"]["/api/models/{model_id}/predict/csv"]["post"]["tags"] == ["models"]
    assert "multipart" in openapi["paths"]["/api/models/{model_id}/predict/csv"]["post"]["description"]
    assert openapi["paths"]["/api/health"]["get"]["summary"] == "Проверка состояния"
    endpoint = f"/api/models/{model['id']}/predict/csv"

    csv_body = "x1,x2\n5.0,2.0\n0.0,-2.0\n"
    res = client.post(endpoint, content=csv_body, headers={"Content-Type": "text/csv"})
    assert res.status_code == 200, res.text
    assert res.headers["content-type"].startswith("text/csv")
    assert "attachment" in res.headers["content-disposition"]
    out = pd.read_csv(io.StringIO(res.text))
    assert list(out["prediction"]) == [1, 0]
    assert "proba_0" in out.columns and "proba_1" in out.columns
    assert len(out) == 2

    uploaded = client.post(endpoint, files={"file": ("rows.csv", csv_body.encode(), "text/csv")})
    assert uploaded.status_code == 200, uploaded.text
    assert len(pd.read_csv(io.StringIO(uploaded.text))) == 2

    jsonl = '{"x1": 5.0, "x2": 2.0}\n{"x1": 0.0, "x2": -2.0}\n'
    res_jsonl = client.post(endpoint, content=jsonl, headers={"Content-Type": "application/x-ndjson"})
    assert res_jsonl.status_code == 200, res_jsonl.text
    assert list(pd.read_csv(io.StringIO(res_jsonl.text))["prediction"]) == [1, 0]

    missing = client.post(endpoint, content="x1\n1.0\n", headers={"Content-Type": "text/csv"})
    assert missing.status_code == 400 and "x2" in missing.text
    non_numeric = client.post(endpoint, content="x1,x2\noops,1.0\n", headers={"Content-Type": "text/csv"})
    assert non_numeric.status_code == 400
    nan_value = client.post(endpoint, content="x1,x2\n,1.0\n", headers={"Content-Type": "text/csv"})
    assert nan_value.status_code == 400
    mixed = client.post(
        endpoint,
        content="x1,x2\n1.0,2.0\nbad,1.0\n2.0,\n3.0,inf\n",
        headers={"Content-Type": "text/csv"},
    )
    assert mixed.status_code == 400
    detail = mixed.json()["detail"]
    assert detail["message"].startswith("Некорректные значения признаков")
    assert [(e["row"], e["feature"]) for e in detail["errors"]] == [
        (2, "x1"),
        (3, "x2"),
        (4, "x2"),
    ]
    assert "строка 2, x1: не число" in detail["errors"][0]["message"]
    many = "x1,x2\n" + "\n".join(["oops,1.0"] * 25)
    capped = client.post(endpoint, content=many, headers={"Content-Type": "text/csv"})
    assert capped.status_code == 400
    capped_detail = capped.json()["detail"]
    assert len(capped_detail["errors"]) == 20
    assert "из 25" in capped_detail["message"]
    bad_body = client.post(endpoint, content="", headers={"Content-Type": "text/csv"})
    assert bad_body.status_code == 400
    assert client.post("/api/models/nope/predict/csv", content="x1\n1\n").status_code == 404

    # JSON predict rejects NaN/null numeric values too.
    nulls = client.post(f"/api/models/{model['id']}/predict", json={"x1": None, "x2": 1.0})
    assert nulls.status_code == 400


def test_voting_strategy_soft_hard_and_validation(tmp_path: Path):
    store, cid = _classification_store(tmp_path)

    def make_graph(base_models: str, voting: str):
        return {
            "nodes": [
                _source(cid),
                {
                    "id": "meta",
                    "type": "metamodel",
                    "params": {
                        "ensemble": "voting",
                        "base_models": base_models,
                        "voting": voting,
                        "target": "target",
                        "features": "x1,x2",
                        "seed": 1,
                    },
                    "position": {"x": 0, "y": 0},
                },
                {
                    "id": "eval",
                    "type": "evaluate",
                    "params": {"prediction_column": "prediction"},
                    "position": {"x": 0, "y": 0},
                },
            ],
            "edges": [
                {"id": "e1", "source": "src", "sourceHandle": "out", "target": "meta", "targetHandle": "train"},
                {"id": "e2", "source": "meta", "sourceHandle": "model", "target": "eval", "targetHandle": "model"},
                {"id": "e3", "source": "src", "sourceHandle": "out", "target": "eval", "targetHandle": "data"},
            ],
        }

    # hard voting works even with base models that do not provide probabilities
    hard_graph = make_graph("decision_tree_classifier,linear_svc", "hard")
    hard_model = Graph.model_validate(hard_graph)
    hard_val = validate_graph(hard_model, store)
    assert hard_val["ok"], hard_val["errors"]
    assert hard_val["schemas"]["meta"]["model"]["has_proba"] is False
    assert hard_val["schemas"]["meta"]["model"]["voting"] == "hard"
    project = store.create_project("HardVote", hard_graph)
    run = store.create_run(project["id"], hard_graph)
    assert execute_run(run["id"], store) == 0
    result = store.get_run(run["id"])
    assert result["status"] == "success", result["error"]
    assert "prediction_proba" not in pd.read_parquet(result["nodes"]["eval"]["outputs"]["out"]).columns

    # soft voting requires probabilities from all base models
    soft_bad = Graph.model_validate(make_graph("decision_tree_classifier,linear_svc", "soft"))
    soft_bad_val = validate_graph(soft_bad, store)
    assert not soft_bad_val["ok"]
    assert any("soft" in e["message"] and "linear_svc" in e["message"] for e in soft_bad_val["errors"])

    # soft voting with probabilistic base models yields probabilities
    soft_ok = make_graph("decision_tree_classifier,logistic_regression", "soft")
    soft_ok_val = validate_graph(Graph.model_validate(soft_ok), store)
    assert soft_ok_val["ok"], soft_ok_val["errors"]
    assert soft_ok_val["schemas"]["meta"]["model"]["has_proba"] is True
    project2 = store.create_project("SoftVote", soft_ok)
    run2 = store.create_run(project2["id"], soft_ok)
    assert execute_run(run2["id"], store) == 0
    result2 = store.get_run(run2["id"])
    assert result2["status"] == "success", result2["error"]
    assert "prediction_proba" in pd.read_parquet(result2["nodes"]["eval"]["outputs"]["out"]).columns

    # regression rejects explicit soft/hard
    reg_bad = make_graph("linear_regression,decision_tree_regressor", "soft")
    reg_val = validate_graph(Graph.model_validate(reg_bad), store)
    assert not reg_val["ok"]
    assert any("регресс" in e["message"] for e in reg_val["errors"])


def test_finetune_partial_fit_rejects_unknown_classes(tmp_path: Path):
    store, cid = _classification_store(tmp_path)
    db = tmp_path / "clf.sqlite"
    con = sqlite3.connect(db)
    con.execute("INSERT INTO t VALUES (99.0, 99.0, 2)")
    con.commit()
    con.close()
    graph = {
        "nodes": [
            {
                "id": "src_train",
                "type": "sql_source",
                "params": {"connection_id": cid, "query": "SELECT x1, x2, target FROM t WHERE target IN (0, 1)"},
                "position": {"x": 0, "y": 0},
            },
            {
                "id": "src_new",
                "type": "sql_source",
                "params": {"connection_id": cid, "query": "SELECT x1, x2, target FROM t WHERE target = 2"},
                "position": {"x": 0, "y": 0},
            },
            {
                "id": "train",
                "type": "train",
                "params": {
                    "model_type": "sgd_classifier",
                    "target": "target",
                    "features": "x1,x2",
                    "hyperparams": '{"max_iter": 500}',
                    "seed": 1,
                },
                "position": {"x": 0, "y": 0},
            },
            {
                "id": "ft",
                "type": "finetune",
                "params": {"mode": "partial_fit"},
                "position": {"x": 0, "y": 0},
            },
        ],
        "edges": [
            {"id": "e1", "source": "src_train", "sourceHandle": "out", "target": "train", "targetHandle": "train"},
            {"id": "e2", "source": "train", "sourceHandle": "model", "target": "ft", "targetHandle": "model"},
            {"id": "e3", "source": "src_new", "sourceHandle": "out", "target": "ft", "targetHandle": "train"},
        ],
    }
    graph_model = Graph.model_validate(graph)
    validation = validate_graph(graph_model, store)
    assert validation["ok"], validation["errors"]
    project = store.create_project("UnknownClasses", graph)
    run = store.create_run(project["id"], graph)
    assert execute_run(run["id"], store) != 0
    result = store.get_run(run["id"])
    assert result["status"] == "failed"
    assert "новые классы" in (result["error"] or "")


def test_model_metadata_description_and_tags(tmp_path: Path):
    store, cid = _classification_store(tmp_path)
    graph = {
        "nodes": [
            _source(cid),
            {
                "id": "train",
                "type": "train",
                "params": {
                    "model_type": "logistic_regression",
                    "target": "target",
                    "features": "x1,x2",
                    "hyperparams": '{"max_iter": 200}',
                    "seed": 1,
                },
                "position": {"x": 0, "y": 0},
            },
        ],
        "edges": [
            {"id": "e1", "source": "src", "sourceHandle": "out", "target": "train", "targetHandle": "train"},
        ],
    }
    graph_model = Graph.model_validate(graph)
    validation = validate_graph(graph_model, store)
    assert validation["ok"], validation["errors"]
    project = store.create_project("MetaEdit", graph)
    run = store.create_run(project["id"], graph)
    assert execute_run(run["id"], store) == 0
    model = next(m for m in store.list_models() if m["node_id"] == "train")

    client = TestClient(create_app(store))
    res = client.patch(
        f"/api/models/{model['id']}",
        json={
            "name": "Churn v2",
            "description": "  Модель оттока для продакшена  ",
            "tags": ["prod", " churn ", "prod", ""],
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["name"] == "Churn v2"
    assert body["description"] == "Модель оттока для продакшена"
    assert body["tags"] == ["prod", "churn"]

    info = client.get(f"/api/models/{model['id']}").json()
    assert info["name"] == "Churn v2"
    assert info["description"] == "Модель оттока для продакшена"
    assert info["tags"] == ["prod", "churn"]
    listed = next(m for m in client.get("/api/models").json() if m["id"] == model["id"])
    assert listed["tags"] == ["prod", "churn"]
    assert listed["description"] == "Модель оттока для продакшена"

    # Partial patch keeps other metadata and the original model meta.
    res2 = client.patch(f"/api/models/{model['id']}", json={"description": "Новое описание"})
    assert res2.status_code == 200
    info2 = client.get(f"/api/models/{model['id']}").json()
    assert info2["name"] == "Churn v2"
    assert info2["tags"] == ["prod", "churn"]
    assert info2["description"] == "Новое описание"
    assert info2["features"] == ["x1", "x2"]

    assert client.patch(f"/api/models/{model['id']}", json={}).status_code == 400
    assert client.patch(f"/api/models/{model['id']}", json={"description": "x" * 1001}).status_code == 400
    assert client.patch(f"/api/models/{model['id']}", json={"tags": ["t"] * 21}).status_code == 400
    assert client.patch(f"/api/models/{model['id']}", json={"tags": ["x" * 41]}).status_code == 400
    assert client.patch("/api/models/missing", json={"description": "x"}).status_code == 404

    pred = client.post(f"/api/models/{model['id']}/predict", json={"x1": 5.0, "x2": 2.0})
    assert pred.status_code == 200


def test_prediction_model_cache_invalidates_on_file_change(tmp_path: Path):
    import os

    import joblib
    from sklearn.dummy import DummyClassifier

    store, cid = _classification_store(tmp_path)
    graph = {
        "nodes": [
            _source(cid),
            {
                "id": "train",
                "type": "train",
                "params": {
                    "model_type": "logistic_regression",
                    "target": "target",
                    "features": "x1,x2",
                    "hyperparams": '{"max_iter": 300}',
                    "seed": 1,
                },
                "position": {"x": 0, "y": 0},
            },
        ],
        "edges": [
            {"id": "e1", "source": "src", "sourceHandle": "out", "target": "train", "targetHandle": "train"},
        ],
    }
    graph_model = Graph.model_validate(graph)
    validation = validate_graph(graph_model, store)
    assert validation["ok"], validation["errors"]
    project = store.create_project("Cache", graph)
    run = store.create_run(project["id"], graph)
    assert execute_run(run["id"], store) == 0
    model = next(m for m in store.list_models() if m["node_id"] == "train")
    client = TestClient(create_app(store))
    url = f"/api/models/{model['id']}/predict"

    before = client.post(url, json={"x1": 0.0, "x2": -2.0})
    assert before.status_code == 200
    assert before.json()["predictions"] == [0]

    # Replace artifact with a constant-1 dummy model; cache must reload by mtime/size.
    artifact = Path(model["path"])
    dummy = DummyClassifier(strategy="constant", constant=1).fit([[0.0, 0.0], [1.0, 1.0]], [0, 1])
    joblib.dump(dummy, artifact)
    st = artifact.stat()
    os.utime(artifact, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))

    after = client.post(url, json={"x1": 0.0, "x2": -2.0})
    assert after.status_code == 200, after.text
    assert after.json()["predictions"] == [1]

    # Deleting the artifact returns 404 even if it was cached.
    artifact.unlink()
    gone = client.post(url, json={"x1": 0.0, "x2": -2.0})
    assert gone.status_code == 404


def test_feature_importance_saved_in_meta_and_api(tmp_path: Path):
    store, cid = _classification_store(tmp_path)
    graph = {
        "nodes": [
            _source(cid),
            {
                "id": "train",
                "type": "train",
                "params": {
                    "model_type": "random_forest_classifier",
                    "target": "target",
                    "features": "x1,x2",
                    "hyperparams": '{"n_estimators": 5}',
                    "seed": 1,
                },
                "position": {"x": 0, "y": 0},
            },
        ],
        "edges": [
            {"id": "e1", "source": "src", "sourceHandle": "out", "target": "train", "targetHandle": "train"},
        ],
    }
    graph_model = Graph.model_validate(graph)
    validation = validate_graph(graph_model, store)
    assert validation["ok"], validation["errors"]
    project = store.create_project("Importance", graph)
    run = store.create_run(project["id"], graph)
    assert execute_run(run["id"], store) == 0
    model = next(m for m in store.list_models() if m["node_id"] == "train")
    importance = model["meta"]["feature_importance"]
    assert len(importance) == 2
    assert {item["feature"] for item in importance} == {"x1", "x2"}
    assert all(0 <= item["importance"] <= 1 for item in importance)
    assert abs(sum(item["importance"] for item in importance) - 1.0) < 0.01
    assert importance[0]["importance"] >= importance[1]["importance"]

    client = TestClient(create_app(store))
    info = client.get(f"/api/models/{model['id']}").json()
    assert info["feature_importance"] == importance

    # Models without importances/coef (e.g. KNN) keep an empty list, not an error.
    graph2 = {
        "nodes": [
            _source(cid),
            {
                "id": "train",
                "type": "train",
                "params": {
                    "model_type": "knn_classifier",
                    "target": "target",
                    "features": "x1,x2",
                    "hyperparams": '{"n_neighbors": 3}',
                    "seed": 1,
                },
                "position": {"x": 0, "y": 0},
            },
        ],
        "edges": [
            {"id": "e1", "source": "src", "sourceHandle": "out", "target": "train", "targetHandle": "train"},
        ],
    }
    graph2_model = Graph.model_validate(graph2)
    val2 = validate_graph(graph2_model, store)
    assert val2["ok"], val2["errors"]
    project2 = store.create_project("KNN", graph2)
    run2 = store.create_run(project2["id"], graph2)
    assert execute_run(run2["id"], store) == 0
    knn = next(m for m in store.list_models() if m["node_id"] == "train" and m["project_id"] == project2["id"])
    assert knn["meta"].get("feature_importance") is None
    knn_info = client.get(f"/api/models/{knn['id']}").json()
    assert knn_info["feature_importance"] == []
