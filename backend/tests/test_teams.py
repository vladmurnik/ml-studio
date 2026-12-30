from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from mlstudio.main import create_app
from mlstudio.storage import Store

BOOTSTRAP = "teams-bootstrap-token-123456"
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


def test_team_roles_version_lock_visibility_and_viewer_readonly(tmp_path: Path, monkeypatch):
    store, admin = _app(tmp_path, monkeypatch)
    setup = admin.post("/api/auth/setup", json={"username": "root", "password": PASS, "bootstrap_token": BOOTSTRAP})
    assert setup.status_code == 200
    ah = {"X-CSRF-Token": setup.json()["csrf_token"]}
    root_id = setup.json()["user"]["id"]
    team = admin.post("/api/teams", json={"name": "Alpha"}, headers=ah)
    assert team.status_code == 200, team.text
    team_id = team.json()["id"]

    def make(username: str, role: str) -> str:
        r = admin.post(
            "/api/users",
            json={"username": username, "password": PASS, "role": "member", "team_id": team_id, "team_role": role},
            headers=ah,
        )
        assert r.status_code == 200, r.text
        return r.json()["id"]

    owner_id = make("owner1", "owner")
    # leave owner1 as the only owner of Alpha for the last-owner guard test
    assert admin.delete(f"/api/teams/{team_id}/members/{root_id}", headers=ah).status_code == 200
    make("editor1", "editor")
    viewer_id = make("viewer1", "viewer")
    outsider_id = make("outsider", "editor")

    # move outsider to a separate team to test isolation
    other_team = admin.post("/api/teams", json={"name": "Beta"}, headers=ah).json()["id"]
    assert admin.post(
        "/api/teams/{}/members".format(other_team),
        json={"user_id": outsider_id, "role": "editor"},
        headers=ah,
    ).status_code == 200
    # remove outsider from Alpha, keeping only Beta membership
    assert admin.delete(f"/api/teams/{team_id}/members/{outsider_id}", headers=ah).status_code == 200
    assert all(m["user_id"] != outsider_id for m in admin.get("/api/teams/default/members").json())

    owner = TestClient(create_app(store))
    oh = _login(owner, "owner1")
    editor = TestClient(create_app(store))
    eh = _login(editor, "editor1")
    viewer = TestClient(create_app(store))
    vh = _login(viewer, "viewer1")
    outsider = TestClient(create_app(store))
    xh = _login(outsider, "outsider")

    # owner creates a project in Alpha
    created = owner.post("/api/projects", json={"name": "Team project", "team_id": team_id}, headers=oh)
    assert created.status_code == 200, created.text
    project = created.json()["project"]
    pid = project["id"]
    assert project["team_id"] == team_id
    assert project["version"] == 1
    assert project["my_role"] == "owner"

    # visibility
    assert any(p["id"] == pid for p in owner.get("/api/projects").json())
    assert any(p["id"] == pid for p in editor.get("/api/projects").json())
    assert any(p["id"] == pid for p in viewer.get("/api/projects").json())
    assert all(p["id"] != pid for p in outsider.get("/api/projects").json())
    assert outsider.get(f"/api/projects/{pid}").status_code == 403
    assert outsider.put(f"/api/projects/{pid}/graph", json={"nodes": [], "edges": []}, headers=xh).status_code == 403
    assert admin.get(f"/api/projects/{pid}").status_code == 200

    # viewer is read-only, including shared connections mutations
    assert viewer.get(f"/api/projects/{pid}").status_code == 200
    assert viewer.put(f"/api/projects/{pid}/graph", json={"nodes": [], "edges": []}, headers=vh).status_code == 403
    assert viewer.post(f"/api/projects/{pid}/run", json={}, headers=vh).status_code == 403
    assert viewer.patch(f"/api/projects/{pid}", json={"name": "Hacked"}, headers=vh).status_code == 403
    assert viewer.post("/api/connections", json={"name": "x", "kind": "sqlite", "database": str(tmp_path / "x.db")}, headers=vh).status_code == 403
    # viewer cannot delete project either
    assert viewer.delete(f"/api/projects/{pid}", headers=vh).status_code == 403

    # optimistic version lock
    saved1 = editor.put(f"/api/projects/{pid}/graph?version=1", json={"nodes": [], "edges": []}, headers=eh)
    assert saved1.status_code == 200, saved1.text
    assert saved1.json()["project"]["version"] == 2
    stale = editor.put(f"/api/projects/{pid}/graph?version=1", json={"nodes": [], "edges": []}, headers=eh)
    assert stale.status_code == 409
    assert "версия" in stale.json()["detail"].lower() or "изменён" in stale.json()["detail"]

    # edit lock held by editor blocks owner and other editors
    lock = editor.post(f"/api/projects/{pid}/lock", headers=eh)
    assert lock.status_code == 200
    blocked = owner.put(f"/api/projects/{pid}/graph?version=2", json={"nodes": [], "edges": []}, headers=oh)
    assert blocked.status_code == 409
    assert "editor1" in blocked.json()["detail"]
    assert owner.post(f"/api/projects/{pid}/lock", headers=oh).status_code == 409
    assert editor.delete(f"/api/projects/{pid}/lock", headers=eh).status_code == 200
    assert owner.put(f"/api/projects/{pid}/graph?version=2", json={"nodes": [], "edges": []}, headers=oh).status_code == 200

    # only owner may delete; owner can delete
    assert editor.delete(f"/api/projects/{pid}", headers=eh).status_code == 403
    assert owner.delete(f"/api/projects/{pid}", headers=oh).status_code == 200

    # last owner guard
    demote = admin.patch(f"/api/teams/{team_id}/members/{owner_id}", json={"role": "viewer"}, headers=ah)
    assert demote.status_code == 400
    # add second owner then demote first
    ok_add = admin.post(f"/api/teams/{team_id}/members", json={"user_id": outsider_id, "role": "owner"}, headers=ah)
    assert ok_add.status_code == 200
    assert admin.patch(f"/api/teams/{team_id}/members/{owner_id}", json={"role": "viewer"}, headers=ah).status_code == 200
    assert admin.delete(f"/api/teams/{team_id}/members/{viewer_id}", headers=ah).status_code == 200
    assert viewer.get(f"/api/projects/{pid}").status_code in (403, 404)
