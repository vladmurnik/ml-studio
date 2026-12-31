from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from mlstudio.main import create_app
from mlstudio.storage import Store

BOOTSTRAP = "experiments-bootstrap-token-123456"
PASS = "very-long-password-123"


def _app(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MLSTUDIO_AUTH_REQUIRED", "1")
    monkeypatch.setenv("MLSTUDIO_BOOTSTRAP_TOKEN", BOOTSTRAP)
    store = Store(tmp_path / "data")
    return store, TestClient(create_app(store))


def _login(client: TestClient, username: str, password: str = PASS) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return {"X-CSRF-Token": resp.json()["csrf_token"]}


def test_project_experiments_metrics_models_parameters_duration_and_permissions(
    tmp_path: Path, monkeypatch
):
    store, admin = _app(tmp_path, monkeypatch)
    setup = admin.post(
        "/api/auth/setup",
        json={"username": "root", "password": PASS, "bootstrap_token": BOOTSTRAP},
    )
    assert setup.status_code == 200, setup.text
    ah = {"X-CSRF-Token": setup.json()["csrf_token"]}
    admin_id = setup.json()["user"]["id"]

    alpha_id = admin.post("/api/teams", json={"name": "Alpha"}, headers=ah).json()["id"]
    beta_id = admin.post("/api/teams", json={"name": "Beta"}, headers=ah).json()["id"]

    def make_user(username: str, team_id: str, role: str) -> None:
        resp = admin.post(
            "/api/users",
            json={
                "username": username,
                "password": PASS,
                "role": "member",
                "team_id": team_id,
                "team_role": role,
            },
            headers=ah,
        )
        assert resp.status_code == 200, resp.text

    make_user("viewer1", alpha_id, "viewer")
    make_user("outsider1", beta_id, "editor")

    graph1 = {
        "nodes": [
            {
                "id": "train_model",
                "type": "train",
                "params": {
                    "model_type": "random_forest_classifier",
                    "target": "churn",
                    "features": "age, total_amount",
                    "hyperparams": '{"n_estimators": 50, "max_depth": 4}',
                    "seed": 7,
                },
                "position": {"x": 0, "y": 0},
            },
            {
                "id": "evaluate_model",
                "type": "evaluate",
                "params": {"prediction_column": "prediction"},
                "position": {"x": 300, "y": 0},
            },
        ],
        "edges": [],
    }
    graph2 = {
        "nodes": [
            {
                "id": "meta",
                "type": "metamodel",
                "params": {
                    "ensemble": "stacking",
                    "base_models": "decision_tree_classifier,logistic_regression",
                    "meta_model": "logistic_regression",
                    "target": "churn",
                    "features": "x1, x2",
                    "meta_hyperparams": '{"C": 0.5}',
                    "cv": 3,
                    "seed": 9,
                },
                "position": {"x": 0, "y": 0},
            },
            {
                "id": "eval",
                "type": "evaluate",
                "params": {"prediction_column": "prediction"},
                "position": {"x": 300, "y": 0},
            },
        ],
        "edges": [],
    }
    store.create_project(
        "Alpha experiment", graph1, project_id="p_exp", team_id=alpha_id, owner_id=admin_id
    )
    store.create_project(
        "Beta lab", {"nodes": [], "edges": []}, project_id="p_beta", team_id=beta_id, owner_id=admin_id
    )

    run1 = store.create_run("p_exp", graph1, target_node_id="evaluate_model")
    store.update_run(
        run1["id"],
        status="success",
        error=None,
        created_at="2030-02-01T10:00:00+00:00",
        started_at="2030-02-01T10:00:05+00:00",
        finished_at="2030-02-01T10:01:05+00:00",
    )
    store.add_run_metrics(
        run1["id"], "p_exp", "evaluate_model", {"accuracy": 0.91, "f1": 0.88}
    )

    run2 = store.create_run("p_exp", graph2, target_node_id="eval")
    store.update_run(
        run2["id"],
        status="failed",
        error="meta: boom",
        created_at="2030-02-02T11:00:00+00:00",
        started_at="2030-02-02T11:00:02+00:00",
        finished_at="2030-02-02T11:00:03.500000+00:00",
    )

    valid_model = store.add_model(
        {
            "id": "model_valid",
            "project_id": "p_exp",
            "node_id": "train_model",
            "run_id": run1["id"],
            "name": "rf churn",
            "model_type": "random_forest_classifier",
            "task": "classification",
            "target": "churn",
            "features": ["age", "total_amount"],
            "meta": {
                "operation": "train",
                "hyperparams": {"n_estimators": 50, "max_depth": 4},
                "description": "Trained model",
                "tags": ["churn"],
            },
            "version": 2,
            "stage": "production",
            "path": str(tmp_path / "valid.joblib"),
        }
    )
    # Same run_id/project but a different team must not leak into the project view.
    store.add_model(
        {
            "id": "model_wrong_team",
            "project_id": "p_exp",
            "node_id": "train_model",
            "run_id": run1["id"],
            "name": "wrong team",
            "model_type": "random_forest_classifier",
            "task": "classification",
            "target": "churn",
            "features": ["age"],
            "meta": {},
            "path": str(tmp_path / "wrong_team.joblib"),
            "team_id": beta_id,
        }
    )
    # Same run_id but another project must not appear in either project's experiment view.
    store.add_model(
        {
            "id": "model_wrong_project",
            "project_id": "p_beta",
            "node_id": "train_model",
            "run_id": run1["id"],
            "name": "wrong project",
            "model_type": "random_forest_classifier",
            "task": "classification",
            "target": "churn",
            "features": ["age"],
            "meta": {},
            "path": str(tmp_path / "wrong_project.joblib"),
            "team_id": beta_id,
        }
    )

    viewer = TestClient(create_app(store))
    _login(viewer, "viewer1")
    outsider = TestClient(create_app(store))
    _login(outsider, "outsider1")

    resp = viewer.get("/api/projects/p_exp/experiments")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["project_id"] == "p_exp"
    assert data["project_name"] == "Alpha experiment"
    assert data["team_id"] == alpha_id
    assert data["experiments"] == data["runs"]
    runs = data["runs"]
    assert [r["id"] for r in runs] == [run2["id"], run1["id"]]

    r2 = runs[0]
    assert r2["status"] == "failed"
    assert r2["target_node_id"] == "eval"
    assert r2["created_at"] == "2030-02-02T11:00:00+00:00"
    assert r2["started_at"] == "2030-02-02T11:00:02+00:00"
    assert r2["finished_at"] == "2030-02-02T11:00:03.500000+00:00"
    assert r2["duration_seconds"] == 1.5
    assert r2["error"] == "meta: boom"
    assert r2["metrics"] == {}
    assert r2["overall_metrics"] == {}
    assert r2["models"] == []
    p2 = r2["parameters"]
    assert p2["model_type"] == "metamodel"
    assert p2["target"] == "churn"
    assert p2["features"] == ["x1", "x2"]
    assert p2["ensemble"] == "stacking"
    assert p2["base_models"] == ["decision_tree_classifier", "logistic_regression"]
    assert p2["meta_model"] == "logistic_regression"
    assert p2["meta_hyperparams"] == {"C": 0.5}
    assert p2["cv"] == 3
    assert p2["seed"] == 9
    assert set(r2["node_parameters"]) == {"meta", "eval"}
    assert r2["node_parameters"]["meta"]["type"] == "metamodel"
    assert (
        r2["node_parameters"]["meta"]["params"]["meta_hyperparams"] == '{"C": 0.5}'
    )

    r1 = runs[1]
    assert r1["status"] == "success"
    assert r1["target_node_id"] == "evaluate_model"
    assert r1["created_at"] == "2030-02-01T10:00:00+00:00"
    assert r1["started_at"] == "2030-02-01T10:00:05+00:00"
    assert r1["finished_at"] == "2030-02-01T10:01:05+00:00"
    assert r1["duration_seconds"] == 60.0
    assert r1["error"] is None
    assert r1["metrics"] == {"evaluate_model": {"accuracy": 0.91, "f1": 0.88}}
    assert r1["overall_metrics"] == {"accuracy": 0.91, "f1": 0.88}
    p1 = r1["parameters"]
    assert p1["model_type"] == "random_forest_classifier"
    assert p1["task"] == "classification"
    assert p1["target"] == "churn"
    assert p1["features"] == ["age", "total_amount"]
    assert p1["hyperparams"] == {"n_estimators": 50, "max_depth": 4}
    assert p1["seed"] == 7
    assert p1["prediction_column"] == "prediction"
    assert set(r1["node_parameters"]) == {"train_model", "evaluate_model"}
    assert r1["node_parameters"]["train_model"] == {
        "type": "train",
        "params": graph1["nodes"][0]["params"],
    }
    assert r1["node_parameters"]["evaluate_model"] == {
        "type": "evaluate",
        "params": {"prediction_column": "prediction"},
    }
    assert [m["id"] for m in r1["models"]] == ["model_valid"]
    model = r1["models"][0]
    assert model["id"] == valid_model["id"]
    assert model["name"] == "rf churn"
    assert model["project_id"] == "p_exp"
    assert model["node_id"] == "train_model"
    assert model["run_id"] == run1["id"]
    assert model["model_type"] == "random_forest_classifier"
    assert model["task"] == "classification"
    assert model["target"] == "churn"
    assert model["features"] == ["age", "total_amount"]
    assert model["version"] == 2
    assert model["stage"] == "production"
    assert model["hyperparams"] == {"n_estimators": 50, "max_depth": 4}
    assert model["description"] == "Trained model"
    assert model["tags"] == ["churn"]

    # Optional limit returns only newest experiments.
    limited = viewer.get("/api/projects/p_exp/experiments?limit=1")
    assert limited.status_code == 200
    assert [r["id"] for r in limited.json()["runs"]] == [run2["id"]]

    # Access rules: viewer+ can read, outsider 403, unknown 404, unauthenticated 401.
    assert admin.get("/api/projects/p_exp/experiments").status_code == 200
    assert viewer.get("/api/projects/p_beta/experiments").status_code == 403
    assert outsider.get("/api/projects/p_exp/experiments").status_code == 403
    assert viewer.get("/api/projects/missing/experiments").status_code == 404
    beta_resp = outsider.get("/api/projects/p_beta/experiments")
    assert beta_resp.status_code == 200, beta_resp.text
    assert beta_resp.json()["runs"] == []
    assert beta_resp.json()["experiments"] == []
    assert (
        TestClient(create_app(store)).get("/api/projects/p_exp/experiments").status_code
        == 401
    )
