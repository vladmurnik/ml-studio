from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from mlstudio.main import create_app
from mlstudio.storage import Store

BOOTSTRAP = "comments-bootstrap-token-123"
PASS = "very-long-password-123"


def test_project_comments_roles_validation_and_delete(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MLSTUDIO_AUTH_REQUIRED", "1")
    monkeypatch.setenv("MLSTUDIO_BOOTSTRAP_TOKEN", BOOTSTRAP)
    store = Store(tmp_path / "data")
    admin = TestClient(create_app(store))
    setup = admin.post("/api/auth/setup", json={"username": "root", "password": PASS, "bootstrap_token": BOOTSTRAP})
    assert setup.status_code == 200
    ah = {"X-CSRF-Token": setup.json()["csrf_token"]}
    alpha = admin.post("/api/teams", json={"name": "Alpha"}, headers=ah).json()["id"]
    beta = admin.post("/api/teams", json={"name": "Beta"}, headers=ah).json()["id"]

    def user(name: str, team: str, role: str) -> dict[str, str]:
        r = admin.post(
            "/api/users",
            json={"username": name, "password": PASS, "role": "member", "team_id": team, "team_role": role},
            headers=ah,
        )
        assert r.status_code == 200, r.text
        c = TestClient(create_app(store))
        login = c.post("/api/auth/login", json={"username": name, "password": PASS})
        assert login.status_code == 200
        return {"client": c, "headers": {"X-CSRF-Token": login.json()["csrf_token"]}}

    owner = user("owner1", alpha, "owner")
    editor = user("editor1", alpha, "editor")
    viewer = user("viewer1", alpha, "viewer")
    outsider = user("outsider", beta, "editor")

    project = owner["client"].post("/api/projects", json={"name": "Discuss", "team_id": alpha}, headers=owner["headers"])
    assert project.status_code == 200
    pid = project.json()["project"]["id"]

    # viewer can read and comment but cannot edit the graph
    first = viewer["client"].post(f"/api/projects/{pid}/comments", json={"text": "  Выглядит хорошо  "}, headers=viewer["headers"])
    assert first.status_code == 200, first.text
    assert first.json()["text"] == "Выглядит хорошо"
    assert first.json()["author"] == "viewer1"
    assert viewer["client"].put(f"/api/projects/{pid}/graph", json={"nodes": [], "edges": []}, headers=viewer["headers"]).status_code == 403

    second = editor["client"].post(f"/api/projects/{pid}/comments", json={"text": "Проверил данные"}, headers=editor["headers"])
    assert second.status_code == 200
    # validation
    assert viewer["client"].post(f"/api/projects/{pid}/comments", json={"text": "   "}, headers=viewer["headers"]).status_code == 400
    assert viewer["client"].post(f"/api/projects/{pid}/comments", json={"text": "x" * 2001}, headers=viewer["headers"]).status_code == 400

    listing = owner["client"].get(f"/api/projects/{pid}/comments")
    assert listing.status_code == 200
    assert [c["text"] for c in listing.json()] == ["Выглядит хорошо", "Проверил данные"]

    # outsider has no access at all
    assert outsider["client"].get(f"/api/projects/{pid}/comments").status_code == 403
    assert outsider["client"].post(f"/api/projects/{pid}/comments", json={"text": "hi"}, headers=outsider["headers"]).status_code == 403
    assert outsider["client"].delete(f"/api/projects/{pid}/comments/{first.json()['id']}", headers=outsider["headers"]).status_code == 403

    # another editor cannot delete somebody else's comment; author can; owner can moderate
    assert editor["client"].delete(f"/api/projects/{pid}/comments/{first.json()['id']}", headers=editor["headers"]).status_code == 403
    assert viewer["client"].delete(f"/api/projects/{pid}/comments/{first.json()['id']}", headers=viewer["headers"]).status_code == 200
    assert owner["client"].delete(f"/api/projects/{pid}/comments/{second.json()['id']}", headers=owner["headers"]).status_code == 200
    assert owner["client"].get(f"/api/projects/{pid}/comments").json() == []
    assert owner["client"].delete(f"/api/projects/{pid}/comments/99999", headers=owner["headers"]).status_code == 404

    # deleting the project removes comments
    editor["client"].post(f"/api/projects/{pid}/comments", json={"text": "tmp"}, headers=editor["headers"])
    assert owner["client"].delete(f"/api/projects/{pid}", headers=owner["headers"]).status_code == 200
    assert store.list_comments(pid) == []
