from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from mlstudio.main import create_app
from mlstudio.storage import Store

BOOTSTRAP = "activity-bootstrap-token-123"
PASS = "very-long-password-123"


def test_project_activity_is_team_scoped_and_complete(tmp_path: Path, monkeypatch):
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

    viewer_created = admin.post(
        "/api/users",
        json={"username": "watcher", "password": PASS, "role": "member", "team_id": "default", "team_role": "viewer"},
        headers=ah,
    )
    assert viewer_created.status_code == 200, viewer_created.text
    viewer = TestClient(create_app(store))
    login = viewer.post("/api/auth/login", json={"username": "watcher", "password": PASS})
    assert login.status_code == 200, login.text
    vh = {"X-CSRF-Token": login.json()["csrf_token"]}

    created = admin.post("/api/projects", json={"name": "Activity check"}, headers=ah)
    assert created.status_code == 200, created.text
    pid = created.json()["project"]["id"]
    assert admin.patch(f"/api/projects/{pid}", json={"name": "Activity check 2"}, headers=ah).status_code == 200
    assert admin.get(f"/api/projects/{pid}/export/json").status_code == 200

    # viewers can comment and read activity
    comment = viewer.post(f"/api/projects/{pid}/comments", json={"text": "Ничего не сломали?"}, headers=vh)
    assert comment.status_code == 200, comment.text
    assert admin.delete(f"/api/projects/{pid}/comments/{comment.json()['id']}", headers=ah).status_code == 200

    # demo run event is attached to the demo project
    demo_run = admin.post("/api/projects/demo/run", json={}, headers=ah)
    assert demo_run.status_code == 200, demo_run.text
    run_id = demo_run.json()["run_id"]
    admin.post(f"/api/runs/{run_id}/cancel", headers=ah)

    activity = viewer.get(f"/api/projects/{pid}/activity")
    assert activity.status_code == 200, activity.text
    events = activity.json()
    actions = [e["action"] for e in events]
    assert "project.created" in actions
    assert "project.renamed" in actions
    assert "project.exported_json" in actions
    assert "project.comment_added" in actions
    assert "project.comment_deleted" in actions
    assert all(e["project_id"] == pid for e in events)
    assert all("ip" not in e for e in events)
    renamed = next(e for e in events if e["action"] == "project.renamed")
    assert renamed["actor"] == "root" and renamed["detail"] == "Activity check -> Activity check 2"
    added = next(e for e in events if e["action"] == "project.comment_added")
    assert added["actor"] == "watcher"

    # action prefix filter
    only_project = viewer.get(f"/api/projects/{pid}/activity", params={"action": "project."}).json()
    assert only_project and all(e["action"].startswith("project.") for e in only_project)
    assert viewer.get(f"/api/projects/{pid}/activity", params={"action": "run."}).json() == []

    demo_activity = admin.get("/api/projects/demo/activity").json()
    assert any(e["action"] == "run.started" and e["target"] == run_id for e in demo_activity)

    # another team's project activity is hidden from this viewer
    other_team = admin.post("/api/teams", json={"name": "Other"}, headers=ah)
    assert other_team.status_code == 200, other_team.text
    other_team_id = other_team.json()["id"]
    other_project = admin.post(
        "/api/projects", json={"name": "Secret", "team_id": other_team_id}, headers=ah
    )
    assert other_project.status_code == 200, other_project.text
    other_pid = other_project.json()["project"]["id"]
    assert viewer.get(f"/api/projects/{other_pid}/activity").status_code == 403
    assert viewer.get(f"/api/projects/{other_pid}").status_code == 403
    # unknown project is 404
    assert admin.get("/api/projects/missing-project/activity").status_code == 404
