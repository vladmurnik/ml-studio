from __future__ import annotations

from pathlib import Path

import joblib
from fastapi.testclient import TestClient

from mlstudio.main import create_app
from mlstudio.storage import Store

BOOTSTRAP = "transfer-bootstrap-token-123"
PASS = "very-long-password-123"


def _login(client: TestClient, username: str) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"username": username, "password": PASS})
    assert resp.status_code == 200, resp.text
    return {"X-CSRF-Token": resp.json()["csrf_token"]}


def test_transfer_project_moves_unshared_resources_and_checks_permissions(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MLSTUDIO_AUTH_REQUIRED", "1")
    monkeypatch.setenv("MLSTUDIO_BOOTSTRAP_TOKEN", BOOTSTRAP)
    store = Store(tmp_path / "data")
    admin = TestClient(create_app(store))
    setup = admin.post(
        "/api/auth/setup",
        json={"username": "root", "password": PASS, "bootstrap_token": BOOTSTRAP},
    )
    assert setup.status_code == 200, setup.text
    ah = {"X-CSRF-Token": setup.json()["csrf_token"]}
    team_b = admin.post("/api/teams", json={"name": "Beta"}, headers=ah).json()["id"]
    team_c = admin.post("/api/teams", json={"name": "Gamma"}, headers=ah).json()["id"]

    # source team member (owner) and target team viewer for permission check
    dev = admin.post(
        "/api/users",
        json={"username": "devowner", "password": PASS, "role": "member", "team_id": "default", "team_role": "owner"},
        headers=ah,
    )
    assert dev.status_code == 200, dev.text
    dev_id = dev.json()["id"]
    assert admin.post(
        f"/api/teams/{team_b}/members", json={"user_id": dev_id, "role": "viewer"}, headers=ah
    ).status_code == 200
    dev_client = TestClient(create_app(store))
    dh = _login(dev_client, "devowner")

    db_file = tmp_path / "shared.sqlite"
    db_file.write_bytes(b"")
    conn = admin.post(
        "/api/connections",
        json={"name": "Source DB", "kind": "sqlite", "database": str(db_file), "team_id": "default"},
        headers=ah,
    )
    assert conn.status_code == 200, conn.text
    conn_id = conn.json()["id"]

    def make_project(name: str, nodes: list[dict], team_id: str = "default") -> str:
        created = admin.post("/api/projects", json={"name": name, "team_id": team_id}, headers=ah)
        assert created.status_code == 200, created.text
        pid = created.json()["project"]["id"]
        version = created.json()["project"]["version"]
        saved = admin.put(
            f"/api/projects/{pid}/graph",
            json={"nodes": nodes, "edges": []},
            params={"version": version},
            headers=ah,
        )
        assert saved.status_code == 200, saved.text
        return pid

    # a project with SQL source referencing the default-team connection
    pid_one = make_project("One", [{
        "id": "src", "type": "sql_source", "params": {"connection_id": conn_id, "query": "SELECT 1"},
        "position": {"x": 0, "y": 0},
    }])
    pid_two = make_project("Two", [{
        "id": "src", "type": "sql_source", "params": {"connection_id": conn_id, "query": "SELECT 1"},
        "position": {"x": 0, "y": 0},
    }])

    # dev is owner of the source team but only viewer in Beta -> forbidden
    assert dev_client.post(f"/api/projects/{pid_one}/transfer", json={"team_id": team_b}, headers=dh).status_code == 403

    # conflict: connection also used by project Two in source team
    conflict = admin.post(f"/api/projects/{pid_one}/transfer", json={"team_id": team_b}, headers=ah)
    assert conflict.status_code == 409, conflict.text
    assert "используется проектами" in conflict.json()["detail"] or "нельзя перенести" in conflict.json()["detail"].lower()
    assert store.get_connection(conn_id)["team_id"] == "default"

    # remove the second reference, then moving auto-moves the connection
    assert admin.delete(f"/api/projects/{pid_two}", headers=ah).status_code == 200
    moved = admin.post(f"/api/projects/{pid_one}/transfer", json={"team_id": team_b}, headers=ah)
    assert moved.status_code == 200, moved.text
    assert moved.json()["project"]["team_id"] == team_b
    assert store.get_connection(conn_id)["team_id"] == team_b
    assert admin.post(f"/api/projects/{pid_one}/transfer", json={"team_id": team_b}, headers=ah).status_code == 400
    assert admin.post(f"/api/projects/{pid_one}/transfer", json={"team_id": "missing"}, headers=ah).status_code == 404

    # model resource is auto-moved when not referenced by teammates
    model_path = store.artifacts_root / "models" / "transfer.joblib"
    model_path.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump({"dummy": True}, model_path)
    model = store.add_model({
        "id": "model_transfer", "name": "Transfer model", "model_type": "LinearRegression",
        "task": "regression", "target": "y", "features": ["x"], "path": str(model_path), "team_id": "default",
    })
    pid_model = make_project("With model", [{
        "id": "mi", "type": "model_input", "params": {"model_id": model["id"]},
        "position": {"x": 0, "y": 0},
    }])
    moved_model = admin.post(f"/api/projects/{pid_model}/transfer", json={"team_id": team_c}, headers=ah)
    assert moved_model.status_code == 200, moved_model.text
    assert store.get_model(model["id"])["team_id"] == team_c

    # activity feed contains transfer event
    events = admin.get(f"/api/projects/{pid_one}/activity").json()
    transferred = next(e for e in events if e["action"] == "project.transferred")
    assert "from=default to=" + team_b in transferred["detail"]
