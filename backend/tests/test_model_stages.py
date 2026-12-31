from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from mlstudio.main import create_app
from mlstudio.storage import Store

BOOTSTRAP = "stages-bootstrap-token-123"
PASS = "very-long-password-123"


def _app(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MLSTUDIO_AUTH_REQUIRED", "1")
    monkeypatch.setenv("MLSTUDIO_BOOTSTRAP_TOKEN", BOOTSTRAP)
    store = Store(tmp_path / "data")
    return store, TestClient(create_app(store))


def _setup(client: TestClient):
    resp = client.post("/api/auth/setup", json={"username": "root", "password": PASS, "bootstrap_token": BOOTSTRAP})
    assert resp.status_code == 200, resp.text
    return resp.json()["user"], {"X-CSRF-Token": resp.json()["csrf_token"]}


def _login(client: TestClient, username: str, password: str = PASS) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return {"X-CSRF-Token": resp.json()["csrf_token"]}


def _add_model(store: Store, model_id: str, team_id: str, name: str = "Model") -> dict:
    path = store.artifacts_root / "models" / f"{model_id}.joblib"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"artifact-" + model_id.encode())
    return store.add_model(
        {
            "id": model_id,
            "name": name,
            "model_type": "logistic_regression",
            "task": "classification",
            "target": "y",
            "features": ["x"],
            "meta": {},
            "path": str(path),
            "team_id": team_id,
        }
    )


def test_model_versions_stages_lineage_permissions_and_delete_guard(tmp_path: Path, monkeypatch):
    store, admin = _app(tmp_path, monkeypatch)
    root, ah = _setup(admin)
    team_id = admin.post("/api/teams", json={"name": "Alpha"}, headers=ah).json()["id"]
    beta_id = admin.post("/api/teams", json={"name": "Beta"}, headers=ah).json()["id"]
    for username, team, role in (
        ("alpha_ed", team_id, "editor"),
        ("alpha_view", team_id, "viewer"),
        ("beta_ed", beta_id, "editor"),
    ):
        resp = admin.post(
            "/api/users",
            json={"username": username, "password": PASS, "role": "member", "team_id": team, "team_role": role},
            headers=ah,
        )
        assert resp.status_code == 200, resp.text
    ed = TestClient(create_app(store))
    eh = _login(ed, "alpha_ed")
    viewer = TestClient(create_app(store))
    vh = _login(viewer, "alpha_view")
    beta = TestClient(create_app(store))
    bh = _login(beta, "beta_ed")

    base_row = _add_model(store, "model_base", team_id, "Base")
    assert base_row["version"] == 1
    assert base_row["parent_model_id"] is None
    assert base_row["stage"] == "development"
    assert base_row["archived_at"] is None

    detail = ed.get("/api/models/model_base")
    assert detail.status_code == 200
    data = detail.json()
    assert data["version"] == 1 and data["stage"] == "development" and data["archived_at"] is None
    assert data["parent_model_id"] is None
    listing = ed.get("/api/models").json()
    assert listing[0]["version"] == 1 and listing[0]["stage"] == "development"
    assert "archived_at" in listing[0] and "parent_model_id" in listing[0]
    exported = next(m for m in ed.get("/api/models/export/json").json()["models"] if m["id"] == "model_base")
    assert exported["version"] == 1 and exported["stage"] == "development"

    # stage validation and permissions
    assert ed.patch("/api/models/model_base", json={"stage": "qa"}, headers=eh).status_code == 400
    assert viewer.patch("/api/models/model_base", json={"stage": "production"}, headers=vh).status_code == 403
    assert beta.patch("/api/models/model_base", json={"stage": "production"}, headers=bh).status_code == 403
    patched = ed.patch(
        "/api/models/model_base",
        json={"stage": "production", "name": "Base Prod", "description": "prod", "tags": ["live"]},
        headers=eh,
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["stage"] == "production" and body["name"] == "Base Prod"
    assert body["version"] == 1 and body["parent_model_id"] is None and body["archived_at"] is None
    events = store.list_audit(200)
    stage_event = next(e for e in events if e["action"] == "model.stage_changed")
    assert "old=development" in stage_event["detail"] and "new=production" in stage_event["detail"]
    assert ed.get("/api/models/model_base").json()["stage"] == "production"

    # duplicate increments version and records parent column
    copy_resp = ed.post("/api/models/model_base/duplicate", headers=eh)
    assert copy_resp.status_code == 200, copy_resp.text
    copy_id = copy_resp.json()["model"]["id"]
    assert copy_resp.json()["model"]["version"] == 2
    copy_detail = ed.get(f"/api/models/{copy_id}").json()
    assert copy_detail["version"] == 2 and copy_detail["parent_model_id"] == "model_base"
    assert copy_detail["stage"] == "development"
    copy2 = ed.post(f"/api/models/{copy_id}/duplicate", headers=eh).json()["model"]
    assert copy2["version"] == 3 and copy2["parent_model_id"] == copy_id
    with store.connect() as conn:
        row = conn.execute("SELECT version, parent_model_id FROM models WHERE id = ?", (copy_id,)).fetchone()
    assert row["version"] == 2 and row["parent_model_id"] == "model_base"

    # lineage: ancestors root-first, direct children, descendants
    base_lineage = ed.get("/api/models/model_base/lineage")
    assert base_lineage.status_code == 200
    lb = base_lineage.json()
    assert lb["model"]["id"] == "model_base" and lb["root"]["id"] == "model_base"
    assert lb["ancestors"] == []
    assert [c["id"] for c in lb["children"]] == [copy_id]
    assert {d["id"] for d in lb["descendants"]} == {copy_id, copy2["id"]}
    mid_lineage = viewer.get(f"/api/models/{copy_id}/lineage").json()
    assert [a["id"] for a in mid_lineage["ancestors"]] == ["model_base"]
    assert mid_lineage["root"]["id"] == "model_base"
    assert [c["id"] for c in mid_lineage["children"]] == [copy2["id"]]
    leaf_lineage = ed.get(f"/api/models/{copy2['id']}/lineage").json()
    assert [a["id"] for a in leaf_lineage["ancestors"]] == ["model_base", copy_id]
    assert leaf_lineage["descendants"] == [] and leaf_lineage["children"] == []
    assert ed.get("/api/models/missing/lineage").status_code == 404
    assert beta.get("/api/models/model_base/lineage").status_code == 403

    # production model cannot be deleted without explicit confirmation
    assert ed.delete("/api/models/model_base", headers=eh).status_code == 409
    assert ed.get("/api/models/model_base").status_code == 200
    # staging change makes normal delete possible
    assert ed.patch("/api/models/model_base", json={"stage": "staging"}, headers=eh).status_code == 200
    assert ed.delete("/api/models/model_base", headers=eh).status_code == 200
    assert ed.get("/api/models/model_base").status_code == 404

    # explicit confirmation allows production deletion
    assert ed.patch(f"/api/models/{copy2['id']}", json={"stage": "production"}, headers=eh).status_code == 200
    assert ed.delete(f"/api/models/{copy2['id']}", headers=eh).status_code == 409
    confirmed = ed.delete(f"/api/models/{copy2['id']}?confirm_production=true", headers=eh)
    assert confirmed.status_code == 200, confirmed.text
    assert ed.get(f"/api/models/{copy2['id']}").status_code == 404
    assert any(e["action"] == "model.deleted" for e in store.list_audit(200))
    assert root["id"]
