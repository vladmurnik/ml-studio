from __future__ import annotations

from pathlib import Path

import joblib
from fastapi.testclient import TestClient

from mlstudio.main import create_app
from mlstudio.storage import Store

BOOTSTRAP = "audit-coverage-bootstrap-123"
PASS = "very-long-password-123"


def test_project_run_and_model_actions_are_audited(tmp_path: Path, monkeypatch):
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

    project = admin.post("/api/projects", json={"name": "Audited"}, headers=ah).json()["project"]
    pid = project["id"]
    renamed = admin.patch(f"/api/projects/{pid}", json={"name": "Audited 2"}, headers=ah)
    assert renamed.status_code == 200, renamed.text
    saved = admin.put(
        f"/api/projects/{pid}/graph",
        json={"nodes": [], "edges": []},
        params={"version": renamed.json()["project"].get("version", 2)},
        headers=ah,
    )
    assert saved.status_code == 200, saved.text
    dup = admin.post(f"/api/projects/{pid}/duplicate", json={"name": "Audited copy"}, headers=ah)
    assert dup.status_code == 200, dup.text
    copy_id = dup.json()["project"]["id"]
    exported = admin.get(f"/api/projects/{pid}/export/json")
    assert exported.status_code == 200, exported.text
    imported = admin.post("/api/projects/import", json=exported.json(), headers=ah)
    assert imported.status_code == 200, imported.text
    imported_id = imported.json()["project"]["id"]

    # model lifecycle audit
    model_path = store.artifacts_root / "models" / "audited.joblib"
    model_path.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump({"dummy": True}, model_path)
    record = store.add_model(
        {
            "id": "model_audit01",
            "name": "Audited model",
            "model_type": "LinearRegression",
            "task": "regression",
            "target": "y",
            "features": ["x"],
            "path": str(model_path),
            "team_id": "default",
        }
    )
    updated = admin.patch(
        f"/api/models/{record['id']}",
        json={"description": "new", "tags": ["prod"]},
        headers=ah,
    )
    assert updated.status_code == 200, updated.text
    duplicated = admin.post(f"/api/models/{record['id']}/duplicate", headers=ah)
    assert duplicated.status_code == 200, duplicated.text
    dup_model_id = duplicated.json()["model"]["id"]
    deleted = admin.delete(f"/api/models/{dup_model_id}", headers=ah)
    assert deleted.status_code == 200, deleted.text

    deleted_project = admin.delete(f"/api/projects/{copy_id}", headers=ah)
    assert deleted_project.status_code == 200, deleted_project.text

    events = store.list_audit(200)
    by_action = {e["action"]: e for e in events}
    expected = {
        "project.created",
        "project.renamed",
        "project.graph_updated",
        "project.duplicated",
        "project.imported",
        "project.exported_json",
        "project.deleted",
        "model.updated",
        "model.duplicated",
        "model.deleted",
    }
    assert expected.issubset(by_action)
    assert all(by_action[a]["actor"] == "root" for a in expected)
    assert by_action["project.renamed"]["detail"] == "Audited -> Audited 2"
    assert by_action["project.renamed"]["target"] == pid
    assert by_action["project.graph_updated"]["detail"].startswith("version=")
    assert by_action["project.duplicated"]["detail"] == f"source={pid}"
    assert by_action["project.deleted"]["target"] == copy_id
    assert by_action["model.updated"]["detail"].startswith("fields=description,tags")
    assert by_action["model.deleted"]["target"] == dup_model_id
    assert imported_id and imported_id != pid

    # audit filter finds the project actions and CSV export includes them
    filtered = admin.get("/api/audit", params={"action": "project.", "actor": "root"}).json()
    assert filtered and all(e["action"].startswith("project.") for e in filtered)
    assert any(e["action"] == "project.renamed" and e["detail"] == "Audited -> Audited 2" for e in filtered)
    csv_resp = admin.get("/api/audit/export.csv", params={"action": "model."})
    assert csv_resp.status_code == 200
    text = csv_resp.content.decode("utf-8-sig")
    assert "model.duplicated" in text and "model.deleted" in text
