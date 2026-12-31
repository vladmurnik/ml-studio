from __future__ import annotations

import json
import random
import sqlite3
import subprocess
import sys
from pathlib import Path

import joblib
import pandas as pd

from mlstudio.blocks import build_tune_candidates, normalize_params
from mlstudio.compiler import compile_graph
from mlstudio.graph import Graph, validate_graph
from mlstudio.storage import Store
from mlstudio.worker import execute_run


def _setup_store(tmp_path: Path) -> tuple[Store, str]:
    store = Store(tmp_path / "store")
    db = tmp_path / "cv.sqlite"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE data (id INTEGER, x1 REAL, x2 REAL, y_cls INTEGER, y_reg REAL, cat TEXT)"
    )
    rng = random.Random(7)
    rows = []
    for i in range(150):
        x1 = rng.gauss(0.0, 1.0)
        x2 = rng.gauss(0.0, 1.0)
        y_cls = 1 if x1 + 0.5 * x2 > 0 else 0
        y_reg = 2.0 * x1 - 3.0 * x2 + rng.gauss(0.0, 0.1)
        rows.append((i, x1, x2, y_cls, y_reg, ["a", "b"][i % 2]))
    con.executemany("INSERT INTO data VALUES (?,?,?,?,?,?)", rows)
    con.commit()
    con.close()
    cid = store.add_connection(
        {"name": "CV", "kind": "sqlite", "database": str(db)}
    )["id"]
    return store, cid


def _graph(cid: str, block_type: str, params: dict) -> dict:
    return {
        "nodes": [
            {
                "id": "src",
                "type": "sql_source",
                "params": {
                    "connection_id": cid,
                    "query": "SELECT id, x1, x2, y_cls, y_reg, cat FROM data",
                },
                "position": {"x": 0, "y": 0},
            },
            {
                "id": "node",
                "type": block_type,
                "params": params,
                "position": {"x": 300, "y": 0},
            },
        ],
        "edges": [
            {
                "id": "e1",
                "source": "src",
                "sourceHandle": "out",
                "target": "node",
                "targetHandle": "train",
            }
        ],
    }


def _run(store: Store, graph_dict: dict) -> dict:
    graph = Graph.model_validate(graph_dict)
    validation = validate_graph(graph, store)
    assert validation["ok"], validation["errors"]
    run = store.create_run("demo", graph_dict)
    assert execute_run(run["id"], store) == 0
    result = store.get_run(run["id"])
    assert result["status"] == "success", result["error"]
    return result


def _node_metrics(result: dict, node_id: str = "node") -> dict:
    node = result["nodes"][node_id]
    metrics = node.get("metrics")
    if not metrics:
        sidecar = Path(node["outputs"]["model"] + ".metrics.json")
        assert sidecar.exists(), sidecar
        metrics = json.loads(sidecar.read_text(encoding="utf-8"))
    return metrics


def test_cross_validate_classification_metrics_meta_and_export(tmp_path: Path):
    store, cid = _setup_store(tmp_path)
    graph_dict = _graph(
        cid,
        "cross_validate",
        {
            "model_type": "logistic_regression",
            "target": "y_cls",
            "features": "x1, x2",
            "hyperparams": '{"max_iter": 500}',
            "cv": 3,
            "seed": 42,
        },
    )
    graph = Graph.model_validate(graph_dict)
    validation = validate_graph(graph, store)
    assert validation["ok"], validation["errors"]
    assert validation["schemas"]["node"]["model"]["features"] == ["x1", "x2"]
    assert validation["schemas"]["node"]["model"]["task"] == "classification"

    result = _run(store, graph_dict)
    outputs = result["nodes"]["node"]["outputs"]
    model_path = Path(outputs["model"])
    assert model_path.exists()
    model = joblib.load(model_path)
    assert hasattr(model, "predict")
    meta = json.loads(Path(str(model_path) + ".meta.json").read_text(encoding="utf-8"))
    assert meta["operation"] == "cross_validate"
    assert meta["model_type"] == "logistic_regression"
    assert meta["task"] == "classification"
    assert meta["target"] == "y_cls"
    assert meta["features"] == ["x1", "x2"]
    assert meta["cv"] == 3
    cv_metrics = meta["cv_metrics"]
    for name in ("accuracy", "f1", "roc_auc"):
        assert name in cv_metrics
        assert isinstance(cv_metrics[name]["mean"], float)
        assert isinstance(cv_metrics[name]["std"], float)
        assert 0.0 <= cv_metrics[name]["mean"] <= 1.0
    assert cv_metrics["accuracy"]["mean"] > 0.75
    assert meta["metrics"]["accuracy"] == cv_metrics["accuracy"]["mean"]

    metrics = _node_metrics(result)
    for name in ("accuracy", "f1", "roc_auc"):
        assert metrics[f"{name}_mean"] == cv_metrics[name]["mean"]
        assert metrics[f"{name}_std"] == cv_metrics[name]["std"]

    # Standalone export computes the same artifacts without backend.
    code = compile_graph(graph, validation, store)["code"]
    compile(code, "pipeline.py", "exec")
    script = tmp_path / "cv_pipeline.py"
    script.write_text(code, encoding="utf-8")
    workdir = tmp_path / "cv_run"
    workdir.mkdir()
    proc = subprocess.run(
        [sys.executable, str(script)],
        cwd=workdir,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    exported_models = list((workdir / "out").glob("*node_model.joblib"))
    assert exported_models, list((workdir / "out").iterdir())
    exported_meta = json.loads(
        Path(str(exported_models[0]) + ".meta.json").read_text(encoding="utf-8")
    )
    assert exported_meta["cv_metrics"] == cv_metrics
    assert Path(str(exported_models[0]) + ".metrics.json").exists()


def test_cross_validate_regression_metrics(tmp_path: Path):
    store, cid = _setup_store(tmp_path)
    graph_dict = _graph(
        cid,
        "cross_validate",
        {
            "model_type": "linear_regression",
            "target": "y_reg",
            "features": "x1, x2",
            "cv": 4,
            "seed": 7,
        },
    )
    result = _run(store, graph_dict)
    model_path = Path(result["nodes"]["node"]["outputs"]["model"])
    meta = json.loads(Path(str(model_path) + ".meta.json").read_text(encoding="utf-8"))
    assert meta["task"] == "regression"
    cv_metrics = meta["cv_metrics"]
    assert set(cv_metrics) == {"r2", "rmse", "mae"}
    assert cv_metrics["r2"]["mean"] > 0.95
    assert cv_metrics["rmse"]["mean"] > 0
    assert cv_metrics["mae"]["mean"] > 0
    assert "roc_auc" not in cv_metrics
    metrics = _node_metrics(result)
    assert set(["r2_mean", "r2_std", "rmse_mean", "rmse_std", "mae_mean", "mae_std"]) <= set(metrics)


def test_cross_validate_invalid_params(tmp_path: Path):
    store, cid = _setup_store(tmp_path)
    base = {
        "model_type": "logistic_regression",
        "target": "y_cls",
        "features": "x1, x2",
        "cv": 3,
    }
    cases = [
        ({"cv": 1}, None),
        ({"cv": 11}, None),
        ({"model_type": "bogus"}, "Неизвестная модель"),
        ({"target": "missing"}, "не найдена"),
        ({"target": ""}, "Укажите целевую колонку"),
        ({"features": "cat"}, "нечисловой тип"),
        ({"hyperparams": '{"bogus": 1}'}, "Неизвестные гиперпараметры"),
        ({"hyperparams": '{"C": '}, "некорректный JSON"),
    ]
    for patch, expected in cases:
        params = dict(base)
        params.update(patch)
        graph = Graph.model_validate(_graph(cid, "cross_validate", params))
        result = validate_graph(graph, store)
        assert not result["ok"], patch
        if expected:
            msgs = " ".join(e["message"] for e in result["errors"])
            assert expected in msgs, (patch, msgs)


def test_tune_model_grid_artifact_report_library_and_metrics(tmp_path: Path):
    store, cid = _setup_store(tmp_path)
    graph_dict = _graph(
        cid,
        "tune_model",
        {
            "method": "grid",
            "model_type": "logistic_regression",
            "target": "y_cls",
            "features": "x1, x2",
            "param_grid": '{"C": [0.01, 1.0, 10.0]}',
            "cv": 2,
            "scoring": "accuracy",
            "seed": 42,
        },
    )
    graph = Graph.model_validate(graph_dict)
    validation = validate_graph(graph, store)
    assert validation["ok"], validation["errors"]
    result = _run(store, graph_dict)
    outputs = result["nodes"]["node"]["outputs"]
    model_path = Path(outputs["model"])
    assert model_path.exists()
    model = joblib.load(model_path)
    assert hasattr(model, "predict")
    meta = json.loads(Path(str(model_path) + ".meta.json").read_text(encoding="utf-8"))
    assert meta["operation"] == "tune_model"
    assert meta["model_type"] == "logistic_regression"
    assert meta["task"] == "classification"
    assert meta["target"] == "y_cls"
    assert meta["features"] == ["x1", "x2"]
    assert meta["method"] == "grid"
    assert meta["scoring"] == "accuracy"
    assert meta["cv"] == 2
    assert meta["n_iter"] == 3
    assert meta["planned_n_iter"] == 3
    assert meta["elapsed"] >= 0
    assert meta["time_limit_reached"] is False
    assert meta["best_params"]["C"] in (0.01, 1.0, 10.0)
    assert meta["hyperparams"]["C"] == meta["best_params"]["C"]
    assert isinstance(meta["best_score"], float)
    assert len(meta["candidates"]) == 3
    report = meta["tuning_report"]
    for key in ("best_params", "best_score", "scores", "n_iter", "elapsed", "cv", "scoring"):
        assert key in report
    assert report["n_iter"] == 3
    assert report["best_params"] == meta["best_params"]
    assert meta["metrics"]["accuracy"] == meta["best_score"]
    assert meta["metrics"]["best_score"] == meta["best_score"]

    metrics = _node_metrics(result)
    assert metrics["best_score"] == meta["best_score"]
    assert metrics["n_iter"] == 3
    assert metrics["accuracy"] == meta["best_score"]
    assert metrics["elapsed"] >= 0

    # Existing worker _register_model accepts the emitted meta schema.
    models = store.list_models("demo")
    if not models:
        from mlstudio.worker import _register_model

        _register_model(store, "demo", "node", result["id"], str(model_path))
        models = store.list_models("demo")
    assert models
    registered = models[0]
    assert registered["model_type"] == "logistic_regression"
    assert registered["task"] == "classification"
    assert registered["meta"]["operation"] == "tune_model"
    assert registered["meta"]["best_params"] == meta["best_params"]


def test_tune_model_random_regression_deterministic_and_invalid(tmp_path: Path):
    store, cid = _setup_store(tmp_path)
    params = {
        "method": "random",
        "model_type": "ridge",
        "target": "y_reg",
        "features": "x1, x2",
        "param_grid": '{"alpha": [0.1, 1.0, 10.0], "fit_intercept": [true, false]}',
        "cv": 2,
        "n_iter": 2,
        "scoring": "rmse",
        "seed": 123,
    }
    candidates = build_tune_candidates(params, "ridge")
    assert len(candidates) == 2
    assert candidates == build_tune_candidates(params, "ridge")

    result = _run(store, _graph(cid, "tune_model", params))
    model_path = Path(result["nodes"]["node"]["outputs"]["model"])
    meta = json.loads(Path(str(model_path) + ".meta.json").read_text(encoding="utf-8"))
    assert meta["task"] == "regression"
    assert meta["method"] == "random"
    assert meta["scoring"] == "rmse"
    assert meta["n_iter"] == 2
    assert meta["planned_n_iter"] == 6
    assert [entry["params"] for entry in meta["candidates"]] == candidates
    assert meta["best_score"] == min(entry["score"] for entry in meta["candidates"])
    assert meta["best_score"] >= 0
    assert "r2" not in meta["cv_metrics"] if "cv_metrics" in meta else True

    # Alias time_limit accepted and normalized.
    normalized = normalize_params("tune_model", {"time_limit": 0.5})
    assert normalized["max_seconds"] == 0.5

    invalid_cases = [
        ({"method": "bogus"}, "Неизвестный метод"),
        ({"param_grid": "{bad"}, "некорректный JSON"),
        ({"param_grid": "[]"}, "JSON-объект"),
        ({"param_grid": "{}"}, "хотя бы один параметр"),
        ({"param_grid": '{"bogus_param": [1]}'}, "Неизвестные гиперпараметры"),
        ({"param_grid": '{"C": []}'}, "пустой список"),
        ({"param_grid": '{"C": [[]]}'}, "скаляром"),
        ({"param_grid": json.dumps({"C": list(range(1001))})}, "Слишком много"),
        ({"param_grid": '{"alpha": [0.1]}', "model_type": "ridge", "target": "y_reg", "scoring": "accuracy"}, "Неизвестная метрика"),
        ({"param_grid": '{"C": [1.0]}', "model_type": "logistic_regression", "target": "y_cls", "scoring": "rmse"}, "Неизвестная метрика"),
        ({"param_grid": '{"C": [1.0]}', "model_type": "logistic_regression", "target": "y_cls", "scoring": "bogus"}, "Неизвестная метрика"),
        ({"param_grid": '{"C": [1.0]}', "model_type": "logistic_regression", "target": "y_cls", "cv": 1}, None),
        ({"param_grid": '{"C": [1.0]}', "model_type": "logistic_regression", "target": "y_cls", "cv": 11}, None),
        ({"param_grid": '{"C": [1.0]}', "model_type": "logistic_regression", "target": "y_cls", "n_iter": 0}, None),
        ({"param_grid": '{"C": [1.0]}', "model_type": "logistic_regression", "target": "y_cls", "max_seconds": -1}, None),
    ]
    for patch, expected in invalid_cases:
        p = {
            "method": "grid",
            "model_type": "logistic_regression",
            "target": "y_cls",
            "features": "x1, x2",
            "param_grid": '{"C": [1.0]}',
            "cv": 2,
            "scoring": "accuracy",
        }
        p.update(patch)
        graph = Graph.model_validate(_graph(cid, "tune_model", p))
        res = validate_graph(graph, store)
        assert not res["ok"], patch
        if expected:
            msgs = " ".join(e["message"] for e in res["errors"])
            assert expected in msgs, (patch, msgs)


def test_tune_model_time_limit_partial_result(tmp_path: Path):
    store, cid = _setup_store(tmp_path)
    graph_dict = _graph(
        cid,
        "tune_model",
        {
            "method": "grid",
            "model_type": "random_forest_classifier",
            "target": "y_cls",
            "features": "x1, x2",
            "param_grid": '{"n_estimators": [1, 2, 3, 4]}',
            "cv": 2,
            "scoring": "accuracy",
            "max_seconds": 1e-6,
            "seed": 42,
        },
    )
    result = _run(store, graph_dict)
    model_path = Path(result["nodes"]["node"]["outputs"]["model"])
    meta = json.loads(Path(str(model_path) + ".meta.json").read_text(encoding="utf-8"))
    assert meta["operation"] == "tune_model"
    assert 1 <= meta["n_iter"] < 4
    assert meta["planned_n_iter"] == 4
    assert meta["time_limit_reached"] is True
    assert meta["stopped_early"] is True
    assert meta["tuning_report"]["time_limit_reached"] is True
    assert meta["best_params"]["n_estimators"] in (1, 2, 3, 4)
    assert len(meta["candidates"]) == meta["n_iter"]
    assert joblib.load(model_path)


def test_tune_model_standalone_export(tmp_path: Path):
    store, cid = _setup_store(tmp_path)
    graph_dict = _graph(
        cid,
        "tune_model",
        {
            "method": "grid",
            "model_type": "linear_regression",
            "target": "y_reg",
            "features": "x1, x2",
            "param_grid": '{"fit_intercept": [true, false]}',
            "cv": 2,
            "scoring": "r2",
            "seed": 42,
        },
    )
    graph = Graph.model_validate(graph_dict)
    validation = validate_graph(graph, store)
    assert validation["ok"], validation["errors"]
    code = compile_graph(graph, validation, store)["code"]
    compile(code, "pipeline.py", "exec")
    script = tmp_path / "tune_pipeline.py"
    script.write_text(code, encoding="utf-8")
    workdir = tmp_path / "tune_run"
    workdir.mkdir()
    proc = subprocess.run(
        [sys.executable, str(script)],
        cwd=workdir,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    models = list((workdir / "out").glob("*node_model.joblib"))
    assert models, list((workdir / "out").iterdir())
    meta = json.loads(Path(str(models[0]) + ".meta.json").read_text(encoding="utf-8"))
    assert meta["operation"] == "tune_model"
    assert meta["n_iter"] == 2
    assert meta["scoring"] == "r2"
    assert meta["best_params"]["fit_intercept"] in (True, False)
    assert meta["best_score"] > 0.9
    assert Path(str(models[0]) + ".metrics.json").exists()
    assert joblib.load(models[0])
