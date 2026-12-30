from __future__ import annotations

import sqlite3
from pathlib import Path

import joblib
from fastapi.testclient import TestClient
from sklearn.linear_model import LogisticRegression

from mlstudio.main import create_app
from mlstudio.storage import Store

BOOTSTRAP = "resources-bootstrap-token-123"
PASS = "very-long-password-123"


def test_connections_and_models_are_scoped_to_team_roles(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MLSTUDIO_AUTH_REQUIRED", "1")
    monkeypatch.setenv("MLSTUDIO_BOOTSTRAP_TOKEN", BOOTSTRAP)
    store = Store(tmp_path / "data")
    admin = TestClient(create_app(store))
    setup = admin.post("/api/auth/setup", json={"username": "root", "password": PASS, "bootstrap_token": BOOTSTRAP})
    assert setup.status_code == 200
    ah = {"X-CSRF-Token": setup.json()["csrf_token"]}
    alpha = admin.post("/api/teams", json={"name": "Alpha"}, headers=ah).json()["id"]
    beta = admin.post("/api/teams", json={"name": "Beta"}, headers=ah).json()["id"]
    for username, team, role in (
        ("alpha_ed", alpha, "editor"),
        ("alpha_view", alpha, "viewer"),
        ("beta_ed", beta, "editor"),
    ):
        r = admin.post(
            "/api/users",
            json={"username": username, "password": PASS, "role": "member", "team_id": team, "team_role": role},
            headers=ah,
        )
        assert r.status_code == 200, r.text

    def login(username: str) -> tuple[TestClient, dict[str, str]]:
        c = TestClient(create_app(store))
        r = c.post("/api/auth/login", json={"username": username, "password": PASS})
        assert r.status_code == 200, r.text
        return c, {"X-CSRF-Token": r.json()["csrf_token"]}

    alpha_ed, aeh = login("alpha_ed")
    alpha_view, avh = login("alpha_view")
    beta_ed, beh = login("beta_ed")

    db_file = tmp_path / "alpha.sqlite"
    con = sqlite3.connect(db_file)
    con.execute("CREATE TABLE t (x INTEGER)")
    con.execute("INSERT INTO t VALUES (1)")
    con.commit()
    con.close()
    conn_body = {"name": "Alpha DB", "kind": "sqlite", "database": str(db_file), "team_id": alpha}

    # creation requires editor/owner role in the target team
    denied = beta_ed.post("/api/connections", json=conn_body, headers=beh)
    assert denied.status_code == 403
    assert alpha_view.post("/api/connections", json=conn_body, headers=avh).status_code == 403
    assert alpha_ed.post("/api/connections", json={**conn_body, "team_id": "no-such"}, headers=aeh).status_code == 404
    # explicit default team is unavailable to alpha editor
    assert alpha_ed.post("/api/connections", json={**conn_body, "team_id": None}, headers=aeh).status_code == 403
    created = alpha_ed.post("/api/connections", json=conn_body, headers=aeh)
    assert created.status_code == 200, created.text
    conn_id = created.json()["id"]
    assert created.json()["team_id"] == alpha

    # visibility: only own team; viewer sees metadata but cannot act
    listing = alpha_ed.get("/api/connections").json()
    assert [c["id"] for c in listing] == [conn_id]
    assert listing[0]["team_name"] == "Alpha" and listing[0]["my_role"] == "editor"
    assert alpha_view.get("/api/connections").json()[0]["my_role"] == "viewer"
    assert beta_ed.get("/api/connections").json() == []
    assert beta_ed.post(f"/api/connections/{conn_id}/test", headers=beh).status_code == 403
    assert beta_ed.put(f"/api/connections/{conn_id}", json=conn_body, headers=beh).status_code == 403
    assert beta_ed.delete(f"/api/connections/{conn_id}", headers=beh).status_code == 403
    assert alpha_view.post(f"/api/connections/{conn_id}/test", headers=avh).status_code == 403
    assert alpha_view.put(f"/api/connections/{conn_id}", json={**conn_body, "name": "X"}, headers=avh).status_code == 403
    assert alpha_view.delete(f"/api/connections/{conn_id}", headers=avh).status_code == 403
    assert alpha_ed.post(f"/api/connections/{conn_id}/test", headers=aeh).json()["ok"] is True

    # editor cannot move a connection into a team where they have no role
    moved = alpha_ed.put(f"/api/connections/{conn_id}", json={**conn_body, "team_id": beta}, headers=aeh)
    assert moved.status_code == 403
    renamed = alpha_ed.put(f"/api/connections/{conn_id}", json={**conn_body, "name": "Alpha DB 2"}, headers=aeh)
    assert renamed.status_code == 200 and renamed.json()["name"] == "Alpha DB 2"

    # models inherit the project's team
    alpha_project = alpha_ed.post("/api/projects", json={"name": "Alpha Project", "team_id": alpha}, headers=aeh)
    assert alpha_project.status_code == 200, alpha_project.text
    alpha_pid = alpha_project.json()["project"]["id"]
    beta_project = beta_ed.post("/api/projects", json={"name": "Beta Project", "team_id": beta}, headers=beh)
    assert beta_project.status_code == 200
    beta_pid = beta_project.json()["project"]["id"]

    model_path = store.artifacts_root / "models" / "alpha_model.joblib"
    model_path.parent.mkdir(parents=True, exist_ok=True)
    clf = LogisticRegression().fit([[0.0], [1.0], [2.0], [3.0]], [0, 0, 1, 1])
    joblib.dump(clf, model_path)
    alpha_model = store.add_model(
        {
            "id": "model_alpha",
            "project_id": alpha_pid,
            "node_id": "train",
            "name": "Alpha Model",
            "model_type": "logistic_regression",
            "task": "classification",
            "target": "label",
            "features": ["x"],
            "meta": {"has_proba": True},
            "path": str(model_path),
        }
    )
    assert alpha_model["team_id"] == alpha
    model_path_beta = store.artifacts_root / "models" / "beta_model.joblib"
    joblib.dump(clf, model_path_beta)
    beta_model = store.add_model(
        {
            "id": "model_beta",
            "project_id": beta_pid,
            "name": "Beta Model",
            "model_type": "logistic_regression",
            "task": "classification",
            "target": "label",
            "features": ["x"],
            "meta": {"has_proba": True},
            "path": str(model_path_beta),
        }
    )
    assert beta_model["team_id"] == beta

    assert [m["id"] for m in alpha_ed.get("/api/models").json()] == ["model_alpha"]
    assert alpha_ed.get("/api/models").json()[0]["team_name"] == "Alpha"
    assert [m["id"] for m in beta_ed.get("/api/models").json()] == ["model_beta"]
    assert [m["id"] for m in admin.get("/api/models").json()] == ["model_beta", "model_alpha"]
    assert [m["id"] for m in alpha_ed.get("/api/models/export/json").json()["models"]] == ["model_alpha"]
    assert [m["id"] for m in beta_ed.get("/api/models/export/json").json()["models"]] == ["model_beta"]

    # reader access for viewers; cross-team access denied
    assert alpha_view.get("/api/models/model_alpha").status_code == 200
    assert alpha_view.get("/api/models/model_alpha/download").status_code == 200
    assert alpha_view.post("/api/models/model_alpha/predict", json={"x": 1.5}, headers=avh).status_code == 200
    assert beta_ed.get("/api/models/model_alpha").status_code == 403
    assert beta_ed.get("/api/models/model_alpha/download").status_code == 403
    assert beta_ed.post("/api/models/model_alpha/predict", json={"x": 1.5}, headers=beh).status_code == 403
    assert beta_ed.post(
        "/api/models/model_alpha/predict/csv",
        content="x\n1\n",
        headers={**beh, "content-type": "text/csv"},
    ).status_code == 403
    assert alpha_view.post(
        "/api/models/model_alpha/predict/csv",
        content="x\n1\n",
        headers={**avh, "content-type": "text/csv"},
    ).status_code == 200

    # mutations require editor/owner in the model's team
    assert alpha_view.patch("/api/models/model_alpha", json={"name": "X"}, headers=avh).status_code == 403
    assert alpha_view.delete("/api/models/model_alpha", headers=avh).status_code == 403
    assert alpha_view.post("/api/models/model_alpha/duplicate", headers=avh).status_code == 403
    assert beta_ed.patch("/api/models/model_alpha", json={"name": "X"}, headers=beh).status_code == 403
    assert beta_ed.delete("/api/models/model_alpha", headers=beh).status_code == 403
    assert alpha_ed.patch("/api/models/model_alpha", json={"name": "Renamed"}, headers=aeh).status_code == 200
    dup = alpha_ed.post("/api/models/model_alpha/duplicate", headers=aeh)
    assert dup.status_code == 200, dup.text
    dup_id = dup.json()["model"]["id"]
    assert store.get_model(dup_id)["team_id"] == alpha
    assert alpha_ed.delete(f"/api/models/{dup_id}", headers=aeh).status_code == 200

    # graphs cannot reference connections or models from another team
    bad_sql_graph = {
        "nodes": [
            {
                "id": "src",
                "type": "sql_source",
                "params": {"connection_id": conn_id, "query": "SELECT x FROM t"},
            }
        ],
        "edges": [],
    }
    beta_conn = admin.post(
        "/api/connections",
        json={"name": "Beta DB", "kind": "sqlite", "database": str(db_file), "team_id": beta},
        headers=ah,
    ).json()
    cross_sql = {
        "nodes": [
            {
                "id": "src",
                "type": "sql_source",
                "params": {"connection_id": beta_conn["id"], "query": "SELECT x FROM t"},
            }
        ],
        "edges": [],
    }
    saved = alpha_ed.put(f"/api/projects/{alpha_pid}/graph", json=cross_sql, headers=aeh)
    assert saved.status_code == 200
    assert saved.json()["validation"]["ok"] is False
    assert any("другой команде" in e["message"] for e in saved.json()["validation"]["errors"])
    assert alpha_ed.post(f"/api/projects/{alpha_pid}/run", json={}, headers=aeh).status_code == 400
    assert alpha_ed.get(f"/api/projects/{alpha_pid}/export", headers=aeh).status_code == 400

    cross_model = {
        "nodes": [{"id": "mi", "type": "model_input", "params": {"model_id": "model_beta"}}],
        "edges": [],
    }
    saved = alpha_ed.put(f"/api/projects/{alpha_pid}/graph", json=cross_model, headers=aeh)
    assert saved.status_code == 200
    assert saved.json()["validation"]["ok"] is False
    assert any("другой команде" in e["message"] for e in saved.json()["validation"]["errors"])
    # own references validate
    saved = alpha_ed.put(f"/api/projects/{alpha_pid}/graph", json=bad_sql_graph, headers=aeh)
    assert saved.json()["validation"]["ok"] is True
    own_model = {
        "nodes": [{"id": "mi", "type": "model_input", "params": {"model_id": "model_alpha"}}],
        "edges": [],
    }
    assert alpha_ed.put(f"/api/projects/{alpha_pid}/graph", json=own_model, headers=aeh).json()["validation"]["ok"] is True

    # import lands in the requested team and rejects foreign connection id collisions
    export_doc = alpha_ed.get(f"/api/projects/{alpha_pid}/export/json").json()
    imported = alpha_ed.post("/api/projects/import", json=export_doc, headers=aeh)
    assert imported.status_code == 200, imported.text
    assert imported.json()["project"]["team_id"] == alpha
    assert imported.json()["project"]["owner_id"] == store.get_user_by_username("alpha_ed")["id"]
    assert beta_ed.post("/api/projects/import", json=export_doc, params={"team_id": alpha}, headers=beh).status_code == 403
    assert admin.post("/api/projects/import", json=export_doc, params={"team_id": "no-such"}, headers=ah).status_code == 404

    # deleting a team moves its resources to the default team
    gamma = admin.post("/api/teams", json={"name": "Gamma"}, headers=ah).json()["id"]
    gamma_conn = admin.post(
        "/api/connections",
        json={"name": "Gamma DB", "kind": "sqlite", "database": str(db_file), "team_id": gamma},
        headers=ah,
    ).json()
    gamma_proj = admin.post("/api/projects", json={"name": "Gamma P", "team_id": gamma}, headers=ah).json()["project"]
    gamma_model = store.add_model(
        {
            "id": "model_gamma",
            "project_id": gamma_proj["id"],
            "name": "Gamma Model",
            "model_type": "logistic_regression",
            "task": "classification",
            "target": "label",
            "features": ["x"],
            "path": str(model_path_beta),
        }
    )
    assert store.delete_team(gamma) is True
    assert store.get_connection(gamma_conn["id"])["team_id"] == "default"
    assert store.get_model(gamma_model["id"])["team_id"] == "default"
    assert store.get_project(gamma_proj["id"])["team_id"] == "default"
