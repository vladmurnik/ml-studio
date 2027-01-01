from __future__ import annotations

import json
import math
import sqlite3
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sklearn.datasets import make_classification
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import r2_score, roc_auc_score

from mlstudio.evaluation import (
    MAX_CURVE_POINTS,
    MAX_REGRESSION_POINTS,
    build_report,
)
from mlstudio.graph import Graph, validate_graph
from mlstudio.main import create_app
from mlstudio.storage import Store
from mlstudio.worker import execute_run

BOOTSTRAP = "evaluation-bootstrap-token-123"
PASSWORD = "very-long-password-123"


def _assert_strict_json(value, path: str = "report") -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            assert isinstance(key, str), f"{path}: key is not str: {key!r}"
            _assert_strict_json(item, f"{path}.{key}")
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            _assert_strict_json(item, f"{path}[{idx}]")
    elif isinstance(value, float):
        assert math.isfinite(value), f"{path}: non-finite float {value!r}"
    elif value is None:
        return
    elif isinstance(value, bool):
        return
    elif isinstance(value, (int, str)):
        assert not isinstance(value, np.generic), f"{path}: numpy scalar leaked"
    else:
        raise AssertionError(f"{path}: unexpected type {type(value).__name__}")
    text = json.dumps(value, allow_nan=False)
    assert "NaN" not in text and "Infinity" not in text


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


def _classification_graph(cid: str) -> dict:
    return {
        "nodes": [
            {
                "id": "src",
                "type": "sql_source",
                "params": {"connection_id": cid, "query": "SELECT x1, x2, target FROM t"},
                "position": {"x": 0, "y": 0},
            },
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


def test_build_report_binary_classification_and_strict_json():
    y_true = [0, 0, 1, 1, 0, 1]
    y_pred = [0, 1, 1, 1, 0, 0]
    proba = np.array([0.1, 0.6, 0.8, 0.9, 0.2, 0.4])
    report = build_report(
        "classification",
        y_true,
        y_pred,
        proba=proba,
        classes=[0, 1],
        feature_importance=[
            {"feature": "b", "importance": 0.2},
            {"feature": "a", "importance": 0.8},
        ],
    )
    assert set(report) == {
        "version",
        "task",
        "n_samples",
        "metrics",
        "classes",
        "confusion_matrix",
        "per_class",
        "roc_curves",
        "pr_curves",
        "regression",
        "feature_importance",
    }
    assert report["version"] == 1
    assert report["task"] == "classification"
    assert report["n_samples"] == 6
    assert report["classes"] == ["0", "1"]
    assert report["regression"] is None
    assert report["confusion_matrix"] == {
        "labels": ["0", "1"],
        "matrix": [[2, 1], [1, 2]],
    }
    assert len(report["per_class"]) == 2
    for entry in report["per_class"]:
        assert entry["support"] == 3
        assert entry["precision"] == pytest.approx(2 / 3)
        assert entry["recall"] == pytest.approx(2 / 3)
        assert entry["f1"] == pytest.approx(2 / 3)
    assert report["metrics"]["accuracy"] == pytest.approx(4 / 6)
    assert report["metrics"]["precision"] == pytest.approx(2 / 3)
    assert report["metrics"]["recall"] == pytest.approx(2 / 3)
    assert report["metrics"]["f1"] == pytest.approx(2 / 3)
    expected_auc = roc_auc_score(np.array(y_true) == 1, proba)
    assert report["metrics"]["roc_auc"] == pytest.approx(expected_auc)
    assert len(report["roc_curves"]) == 1
    roc = report["roc_curves"][0]
    assert roc["label"] == "1"
    assert roc["auc"] == pytest.approx(expected_auc)
    assert roc["points"][0] == [0.0, 0.0]
    assert roc["points"][-1] == [1.0, 1.0]
    for fpr, tpr in roc["points"]:
        assert 0.0 <= fpr <= 1.0
        assert 0.0 <= tpr <= 1.0
    assert len(report["pr_curves"]) == 1
    pr = report["pr_curves"][0]
    assert pr["label"] == "1"
    assert 0.0 <= pr["auc"] <= 1.0
    assert pr["points"][0][0] == 0.0
    assert pr["points"][-1][0] == 1.0
    for recall, precision in pr["points"]:
        assert 0.0 <= recall <= 1.0
        assert 0.0 <= precision <= 1.0
    assert report["feature_importance"] == [
        {"feature": "a", "importance": 0.8},
        {"feature": "b", "importance": 0.2},
    ]
    _assert_strict_json(report)
    assert json.dumps(report, allow_nan=False, sort_keys=True) == json.dumps(
        build_report(
            "classification",
            y_true,
            y_pred,
            proba=proba,
            classes=[0, 1],
            feature_importance=[
                {"feature": "b", "importance": 0.2},
                {"feature": "a", "importance": 0.8},
            ],
        ),
        allow_nan=False,
        sort_keys=True,
    )


def test_build_report_curve_caps_and_multiclass():
    X, y = make_classification(
        n_samples=500,
        n_features=4,
        n_informative=3,
        n_redundant=0,
        n_classes=3,
        n_clusters_per_class=1,
        random_state=7,
    )
    model = LogisticRegression(max_iter=500).fit(X, y)
    proba = model.predict_proba(X)
    pred = model.predict(X)
    report = build_report(
        "classification", y, pred, proba=proba, classes=model.classes_
    )
    assert report["classes"] == ["0", "1", "2"]
    assert report["confusion_matrix"]["labels"] == ["0", "1", "2"]
    matrix = report["confusion_matrix"]["matrix"]
    assert len(matrix) == 3 and all(len(row) == 3 for row in matrix)
    assert sum(sum(row) for row in matrix) == 500
    assert [entry["label"] for entry in report["per_class"]] == ["0", "1", "2"]
    assert sum(entry["support"] for entry in report["per_class"]) == 500
    assert len(report["roc_curves"]) == 3
    assert len(report["pr_curves"]) == 3
    assert [curve["label"] for curve in report["roc_curves"]] == ["0", "1", "2"]
    for curve in report["roc_curves"]:
        assert 0.0 <= curve["auc"] <= 1.0
        assert len(curve["points"]) <= MAX_CURVE_POINTS
        assert len(curve["points"]) >= 2
    for curve in report["pr_curves"]:
        assert 0.0 <= curve["auc"] <= 1.0
        assert len(curve["points"]) <= MAX_CURVE_POINTS
        assert len(curve["points"]) >= 2
    assert report["metrics"]["roc_auc"] is not None
    _assert_strict_json(report)
    repeat = build_report(
        "classification", y, pred, proba=proba, classes=model.classes_
    )
    assert json.dumps(report, sort_keys=True) == json.dumps(repeat, sort_keys=True)

    rng = np.random.default_rng(5)
    y_binary = rng.integers(0, 2, size=500)
    scores = rng.random(500)
    binary_report = build_report(
        "classification",
        y_binary,
        y_binary,
        proba=scores,
        classes=[0, 1],
    )
    assert len(binary_report["roc_curves"][0]["points"]) == MAX_CURVE_POINTS
    assert len(binary_report["pr_curves"][0]["points"]) == MAX_CURVE_POINTS
    assert binary_report["roc_curves"][0]["points"][0] == [0.0, 0.0]
    assert binary_report["roc_curves"][0]["points"][-1] == [1.0, 1.0]
    assert binary_report["pr_curves"][0]["points"][0][0] == 0.0
    assert binary_report["pr_curves"][0]["points"][-1][0] == 1.0


def test_build_report_without_proba_and_degenerate_labels():
    no_proba = build_report("classification", [0, 1, 0, 1], [0, 1, 1, 1])
    assert no_proba["metrics"]["roc_auc"] is None
    assert no_proba["roc_curves"] == []
    assert no_proba["pr_curves"] == []
    assert no_proba["classes"] == ["0", "1"]
    assert no_proba["confusion_matrix"]["matrix"] == [[1, 1], [0, 2]]

    degenerate = build_report(
        "classification",
        [0, 0, 0],
        [0, 0, 0],
        proba=[0.1, 0.2, 0.3],
        classes=[0, 1],
    )
    assert degenerate["metrics"]["roc_auc"] is None
    assert degenerate["metrics"]["accuracy"] == 1.0
    assert degenerate["roc_curves"] == []
    assert degenerate["pr_curves"] == []
    assert degenerate["confusion_matrix"] == {"labels": ["0", "1"], "matrix": [[3, 0], [0, 0]]}
    _assert_strict_json(degenerate)


def test_build_report_regression_metrics_points_and_cap():
    actual = np.array([1.0, 2.0, 3.0, 4.0])
    predicted = np.array([1.0, 2.0, 2.0, 5.0])
    report = build_report("regression", actual, predicted)
    assert report["task"] == "regression"
    assert report["n_samples"] == 4
    assert report["metrics"]["mae"] == pytest.approx(0.5)
    assert report["metrics"]["rmse"] == pytest.approx(math.sqrt(0.5))
    assert report["metrics"]["r2"] == pytest.approx(r2_score(actual, predicted))
    assert report["classes"] == []
    assert report["confusion_matrix"] is None
    assert report["per_class"] == []
    assert report["roc_curves"] == []
    assert report["pr_curves"] == []
    assert report["feature_importance"] == []
    points = report["regression"]["points"]
    assert points == [
        {"actual": 1.0, "predicted": 1.0, "residual": 0.0},
        {"actual": 2.0, "predicted": 2.0, "residual": 0.0},
        {"actual": 3.0, "predicted": 2.0, "residual": 1.0},
        {"actual": 4.0, "predicted": 5.0, "residual": -1.0},
    ]
    _assert_strict_json(report)

    rng = np.random.default_rng(3)
    many_actual = rng.normal(size=700)
    many_predicted = many_actual + rng.normal(scale=0.5, size=700)
    capped = build_report("regression", many_actual, many_predicted)
    capped_points = capped["regression"]["points"]
    assert len(capped_points) == MAX_REGRESSION_POINTS
    assert all(
        math.isfinite(point["actual"])
        and math.isfinite(point["predicted"])
        and math.isfinite(point["residual"])
        for point in capped_points
    )
    _assert_strict_json(capped)
    repeat = build_report("regression", many_actual, many_predicted)
    assert json.dumps(capped, sort_keys=True) == json.dumps(repeat, sort_keys=True)


def test_feature_importance_native_and_permutation_fallback():
    rng = np.random.default_rng(11)
    X_np = rng.normal(size=(120, 2))
    y = (X_np[:, 0] > 0).astype(int)
    X = pd.DataFrame(X_np, columns=["signal", "noise"])
    model = LogisticRegression().fit(X, y)
    pred = model.predict(X)

    native = build_report(
        "classification",
        y,
        pred,
        classes=model.classes_,
        feature_importance=[
            {"feature": "noise", "importance": np.float64(0.1)},
            {"feature": "signal", "importance": np.float64(0.9)},
        ],
        estimator=model,
        X=X,
    )
    assert native["feature_importance"] == [
        {"feature": "signal", "importance": 0.9},
        {"feature": "noise", "importance": 0.1},
    ]

    fallback = build_report(
        "classification",
        y,
        pred,
        classes=model.classes_,
        feature_importance=None,
        estimator=model,
        X=X,
    )
    importance = fallback["feature_importance"]
    assert len(importance) == 2
    assert {entry["feature"] for entry in importance} == {"signal", "noise"}
    assert importance[0]["feature"] == "signal"
    assert importance[0]["importance"] > importance[1]["importance"]
    assert all(math.isfinite(entry["importance"]) for entry in importance)
    _assert_strict_json(fallback)
    repeated = build_report(
        "classification",
        y,
        pred,
        classes=model.classes_,
        feature_importance=None,
        estimator=model,
        X=X,
    )
    assert json.dumps(fallback, sort_keys=True) == json.dumps(repeated, sort_keys=True)

    empty = build_report("classification", y, pred, classes=model.classes_)
    assert empty["feature_importance"] == []


def test_pipeline_saves_classification_report_and_serves_api(tmp_path: Path):
    store, cid = _classification_store(tmp_path)
    graph = _classification_graph(cid)
    assert validate_graph(Graph.model_validate(graph), store)["ok"]
    project = store.create_project("Eval", graph)
    run = store.create_run(project["id"], graph)
    assert execute_run(run["id"], store) == 0
    run_data = store.get_run(run["id"])
    assert run_data["status"] == "success", run_data["error"]
    model = next(m for m in store.list_models() if m["node_id"] == "train")
    assert "evaluation" in model["meta"]
    report = model["meta"]["evaluation"]
    assert report["task"] == "classification"
    assert report["n_samples"] == 60
    assert report["classes"] == ["0", "1"]
    assert report["metrics"]["accuracy"] >= 0.5
    assert report["confusion_matrix"]["labels"] == ["0", "1"]
    assert report["roc_curves"] and report["roc_curves"][0]["auc"] is not None
    assert report["pr_curves"]
    assert report["feature_importance"]
    _assert_strict_json(report)

    client = TestClient(create_app(store))
    response = client.get(f"/api/models/{model['id']}/evaluation")
    assert response.status_code == 200, response.text
    assert response.json() == report

    run2 = store.create_run(project["id"], graph)
    assert execute_run(run2["id"], store) == 0
    model_after = store.get_model(model["id"])
    assert "evaluation" in model_after["meta"]
    assert model_after["meta"]["evaluation"]["metrics"] == report["metrics"]


def test_pipeline_saves_regression_report(tmp_path: Path):
    store = Store(tmp_path / "data")
    db = tmp_path / "reg.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE t (x DOUBLE, y DOUBLE)")
    rows = [(float(i), 2.0 * i + 1.0 + (i % 3) * 0.1) for i in range(24)]
    con.executemany("INSERT INTO t VALUES (?, ?)", rows)
    con.commit()
    con.close()
    cid = store.add_connection({"name": "Reg", "kind": "sqlite", "database": str(db)})["id"]
    graph = {
        "nodes": [
            {
                "id": "src",
                "type": "sql_source",
                "params": {"connection_id": cid, "query": "SELECT x, y FROM t"},
                "position": {"x": 0, "y": 0},
            },
            {
                "id": "train",
                "type": "train",
                "params": {
                    "model_type": "linear_regression",
                    "target": "y",
                    "features": "x",
                    "hyperparams": "{}",
                    "seed": 1,
                },
                "position": {"x": 0, "y": 0},
            },
            {
                "id": "eval",
                "type": "evaluate",
                "params": {"prediction_column": "pred"},
                "position": {"x": 0, "y": 0},
            },
        ],
        "edges": [
            {"id": "e1", "source": "src", "sourceHandle": "out", "target": "train", "targetHandle": "train"},
            {"id": "e2", "source": "train", "sourceHandle": "model", "target": "eval", "targetHandle": "model"},
            {"id": "e3", "source": "src", "sourceHandle": "out", "target": "eval", "targetHandle": "data"},
        ],
    }
    project = store.create_project("Reg", graph)
    run = store.create_run(project["id"], graph)
    assert execute_run(run["id"], store) == 0
    model = next(m for m in store.list_models() if m["node_id"] == "train")
    report = model["meta"]["evaluation"]
    assert report["task"] == "regression"
    assert report["n_samples"] == 24
    assert set(report["metrics"]) == {"mae", "rmse", "r2"}
    assert report["metrics"]["r2"] > 0.99
    assert report["regression"]["points"]
    assert report["classes"] == []
    assert report["confusion_matrix"] is None
    assert report["feature_importance"] == [{"feature": "x", "importance": 1.0}]
    _assert_strict_json(report)
    client = TestClient(create_app(store))
    response = client.get(f"/api/models/{model['id']}/evaluation")
    assert response.status_code == 200
    assert response.json()["task"] == "regression"


def test_pipeline_survives_evaluation_report_failure(tmp_path: Path, monkeypatch):
    store, cid = _classification_store(tmp_path)
    graph = _classification_graph(cid)
    project = store.create_project("EvalFail", graph)
    run = store.create_run(project["id"], graph)

    def broken(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr("mlstudio.worker.build_report", broken)
    assert execute_run(run["id"], store) == 0
    data = store.get_run(run["id"])
    assert data["status"] == "success", data["error"]
    assert data["nodes"]["eval"]["status"] == "success"
    model = next(m for m in store.list_models() if m["node_id"] == "train")
    assert "evaluation" not in model["meta"]


def test_evaluation_api_permissions_and_missing_report(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MLSTUDIO_AUTH_REQUIRED", "1")
    monkeypatch.setenv("MLSTUDIO_BOOTSTRAP_TOKEN", BOOTSTRAP)
    store = Store(tmp_path / "data")
    admin = TestClient(create_app(store))
    setup = admin.post(
        "/api/auth/setup",
        json={"username": "root", "password": PASSWORD, "bootstrap_token": BOOTSTRAP},
    )
    assert setup.status_code == 200, setup.text
    ah = {"X-CSRF-Token": setup.json()["csrf_token"]}
    alpha = admin.post("/api/teams", json={"name": "Alpha"}, headers=ah).json()["id"]
    beta = admin.post("/api/teams", json={"name": "Beta"}, headers=ah).json()["id"]
    for username, team, role in (
        ("alpha_view", alpha, "viewer"),
        ("beta_ed", beta, "editor"),
    ):
        response = admin.post(
            "/api/users",
            json={
                "username": username,
                "password": PASSWORD,
                "role": "member",
                "team_id": team,
                "team_role": role,
            },
            headers=ah,
        )
        assert response.status_code == 200, response.text

    def login(username: str) -> tuple[TestClient, dict[str, str]]:
        client = TestClient(create_app(store))
        response = client.post(
            "/api/auth/login", json={"username": username, "password": PASSWORD}
        )
        assert response.status_code == 200, response.text
        return client, {"X-CSRF-Token": response.json()["csrf_token"]}

    viewer, vh = login("alpha_view")
    beta_editor, bh = login("beta_ed")

    project = store.create_project("Alpha project", team_id=alpha)
    model_path = store.artifacts_root / "models" / "model_eval.joblib"
    model_path.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(
        LogisticRegression().fit([[0.0], [1.0], [2.0], [3.0]], [0, 0, 1, 1]),
        model_path,
    )
    report = build_report(
        "classification",
        [0, 1, 0, 1],
        [0, 1, 1, 1],
        proba=[0.1, 0.8, 0.4, 0.9],
        classes=[0, 1],
    )
    store.add_model(
        {
            "id": "model_eval",
            "project_id": project["id"],
            "node_id": "train",
            "name": "Model with report",
            "model_type": "logistic_regression",
            "task": "classification",
            "target": "label",
            "features": ["x"],
            "meta": {"has_proba": True, "evaluation": report},
            "path": str(model_path),
        }
    )
    store.add_model(
        {
            "id": "model_no_report",
            "project_id": project["id"],
            "node_id": "train",
            "name": "Model without report",
            "model_type": "logistic_regression",
            "task": "classification",
            "target": "label",
            "features": ["x"],
            "meta": {"has_proba": True},
            "path": str(model_path),
        }
    )

    assert viewer.get("/api/models/model_eval/evaluation").status_code == 200
    viewer_info = viewer.get("/api/models/model_eval/evaluation")
    assert viewer_info.json() == report
    assert beta_editor.get("/api/models/model_eval/evaluation").status_code == 403
    anonymous = TestClient(create_app(store))
    assert anonymous.get("/api/models/model_eval/evaluation").status_code == 401
    missing = viewer.get("/api/models/model_no_report/evaluation")
    assert missing.status_code == 404
    assert "не найден" in missing.json()["detail"].lower()
    assert viewer.get("/api/models/missing/evaluation").status_code == 404
    assert viewer.post("/api/models/model_eval/evaluation", headers=vh).status_code == 405
    assert viewer.delete("/api/models/model_eval/evaluation", headers=vh).status_code == 405
    assert beta_editor.put("/api/models/model_eval/evaluation", headers=bh).status_code == 405
