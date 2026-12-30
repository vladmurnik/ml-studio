from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from mlstudio.main import create_app
from mlstudio.storage import Store

BOOTSTRAP = "audit-bootstrap-token-12345"
PASS = "very-long-password-123"


def test_audit_filters_export_and_permissions(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MLSTUDIO_AUTH_REQUIRED", "1")
    monkeypatch.setenv("MLSTUDIO_BOOTSTRAP_TOKEN", BOOTSTRAP)
    store = Store(tmp_path / "data")
    admin = TestClient(create_app(store))
    setup = admin.post("/api/auth/setup", json={"username": "root", "password": PASS, "bootstrap_token": BOOTSTRAP})
    assert setup.status_code == 200
    ah = {"X-CSRF-Token": setup.json()["csrf_token"]}
    created = admin.post(
        "/api/users",
        json={"username": "dev1", "password": PASS, "role": "member", "team_role": "editor"},
        headers=ah,
    )
    assert created.status_code == 200
    team = admin.post("/api/teams", json={"name": "Core"}, headers=ah)
    assert team.status_code == 200

    # filters
    by_action = admin.get("/api/audit", params={"action": "user."}).json()
    assert by_action and all(e["action"].startswith("user.") for e in by_action)
    by_actor = admin.get("/api/audit", params={"actor": "root", "q": "Core"}).json()
    assert any(e["action"] == "team.created" and e["actor"] == "root" for e in by_actor)
    assert all("Core" in (str(e["target"]) + str(e["detail"]) + str(e["actor"]) + str(e["action"])) for e in by_actor)
    # wildcard characters are literal in query/action filters
    assert admin.get("/api/audit", params={"action": "%"}).json() == []
    assert admin.get("/api/audit", params={"q": "%"}).json() == []

    csv_resp = admin.get("/api/audit/export.csv", params={"action": "team."})
    assert csv_resp.status_code == 200
    assert csv_resp.headers["content-type"].startswith("text/csv")
    text = csv_resp.content.decode("utf-8-sig")
    lines = [line for line in text.splitlines() if line]
    assert lines[0] == "created_at,actor,action,target,detail,ip"
    assert any("team.created" in line and "Core" in line for line in lines[1:])
    assert all("team.created" in line for line in lines[1:])

    # non-admin users cannot read or export audit
    monkeypatch.setenv("MLSTUDIO_AUTH_REQUIRED", "1")
    dev = TestClient(create_app(store))
    login = dev.post("/api/auth/login", json={"username": "dev1", "password": PASS})
    assert login.status_code == 200
    assert dev.get("/api/audit").status_code == 403
    assert dev.get("/api/audit/export.csv").status_code == 403
