from __future__ import annotations

from pathlib import Path

import joblib
from fastapi.testclient import TestClient
from sklearn.linear_model import LogisticRegression

from mlstudio.auth import hash_token
from mlstudio.main import create_app
from mlstudio.storage import Store

BOOTSTRAP = "svc-bootstrap-token-123"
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


def _add_model(store: Store, model_id: str, team_id: str) -> dict:
    path = store.artifacts_root / "models" / f"{model_id}.joblib"
    path.parent.mkdir(parents=True, exist_ok=True)
    clf = LogisticRegression().fit([[0.0, 0.0], [1.0, 1.0], [2.0, 2.0], [3.0, 3.0]], [0, 0, 1, 1])
    joblib.dump(clf, path)
    return store.add_model(
        {
            "id": model_id,
            "name": model_id,
            "model_type": "logistic_regression",
            "task": "classification",
            "target": "label",
            "features": ["x1", "x2"],
            "meta": {"has_proba": True},
            "path": str(path),
            "team_id": team_id,
        }
    )


def test_service_token_lifecycle_and_prediction_scope(tmp_path: Path, monkeypatch):
    store, admin = _app(tmp_path, monkeypatch)
    root, ah = _setup(admin)
    alpha = admin.post("/api/teams", json={"name": "Alpha"}, headers=ah).json()["id"]
    beta = admin.post("/api/teams", json={"name": "Beta"}, headers=ah).json()["id"]
    for username, team, role in (
        ("alpha_ed", alpha, "editor"),
        ("alpha_view", alpha, "viewer"),
        ("beta_ed", beta, "editor"),
    ):
        resp = admin.post(
            "/api/users",
            json={"username": username, "password": PASS, "role": "member", "team_id": team, "team_role": role},
            headers=ah,
        )
        assert resp.status_code == 200, resp.text
    alpha_model = _add_model(store, "model_alpha", alpha)
    beta_model = _add_model(store, "model_beta", beta)

    ed = TestClient(create_app(store))
    eh = _login(ed, "alpha_ed")
    viewer = TestClient(create_app(store))
    vh = _login(viewer, "alpha_view")
    beta_client = TestClient(create_app(store))
    bh = _login(beta_client, "beta_ed")

    # management validation and permissions
    assert ed.post("/api/service-tokens", json={"team_id": alpha, "name": " "}, headers=eh).status_code == 400
    assert ed.post(
        "/api/service-tokens",
        json={"team_id": alpha, "name": "bad days", "expires_in_days": 0},
        headers=eh,
    ).status_code == 400
    assert ed.post(
        "/api/service-tokens",
        json={"team_id": alpha, "name": "bad date", "expires_at": "not-a-date"},
        headers=eh,
    ).status_code == 400
    assert ed.post(
        "/api/service-tokens",
        json={"team_id": alpha, "name": "other model", "model_id": "model_beta"},
        headers=eh,
    ).status_code == 400
    assert ed.post(
        "/api/service-tokens",
        json={"team_id": alpha, "name": "missing model", "model_id": "nope"},
        headers=eh,
    ).status_code == 404
    assert viewer.post("/api/service-tokens", json={"team_id": alpha, "name": "v"}, headers=vh).status_code == 403
    assert beta_client.post("/api/service-tokens", json={"team_id": alpha, "name": "b"}, headers=bh).status_code == 403

    created = ed.post("/api/service-tokens", json={"team_id": alpha, "name": "predictor"}, headers=eh)
    assert created.status_code == 200, created.text
    payload = created.json()
    token = payload["token"]
    record = payload["service_token"]
    assert token.startswith("mlsvc_")
    assert "token_hash" not in record and token not in str(record)
    assert record["team_id"] == alpha and record["model_id"] is None
    with store.connect() as conn:
        row = conn.execute("SELECT token_hash FROM service_tokens WHERE id = ?", (record["id"],)).fetchone()
    assert row["token_hash"] == hash_token(token) and row["token_hash"] != token
    assert token not in str(store.list_audit(200))

    # list is scoped and hides secret/hash
    listing = ed.get(f"/api/service-tokens?team_id={alpha}")
    assert listing.status_code == 200
    assert [i["id"] for i in listing.json()] == [record["id"]]
    assert "token" not in listing.json()[0] and "token_hash" not in listing.json()[0]
    assert token not in str(listing.json())
    assert viewer.get(f"/api/service-tokens?team_id={alpha}").status_code == 200
    assert beta_client.get(f"/api/service-tokens?team_id={alpha}").status_code == 403
    assert beta_client.get("/api/service-tokens").json() == []
    assert admin.get("/api/service-tokens").json()
    assert ed.get(f"/api/service-tokens?team_id=missing").status_code == 404
    assert ed.get(f"/api/service-tokens?team_id={alpha}&model_id=model_alpha").json() == []

    # team-bound token predicts for models of its team only
    svc = TestClient(create_app(store))
    bearer = {"Authorization": f"Bearer {token}"}
    pred = svc.post("/api/models/model_alpha/predict", json={"x1": 1.0, "x2": 2.0}, headers=bearer)
    assert pred.status_code == 200, pred.text
    assert len(pred.json()["predictions"]) == 1
    batch = svc.post(
        "/api/models/model_alpha/predict/csv",
        content="x1,x2\n1,2\n3,1\n",
        headers={**bearer, "Content-Type": "text/csv"},
    )
    assert batch.status_code == 200, batch.text
    assert "prediction" in batch.text
    assert svc.post("/api/models/model_beta/predict", json={"x1": 1, "x2": 2}, headers=bearer).status_code == 403
    # last_used_at and audit updated
    listed = ed.get(f"/api/service-tokens?team_id={alpha}").json()[0]
    assert listed["last_used_at"] is not None
    used_events = [e for e in store.list_audit(500) if e["action"] == "service_token.used"]
    assert used_events and all(e["target"] == "model_alpha" for e in used_events)
    assert token not in str(used_events)

    # service tokens cannot touch anything else
    for method, path, kwargs in (
        ("get", "/api/models", {}),
        ("get", "/api/models/model_alpha", {}),
        ("get", "/api/projects", {}),
        ("post", "/api/projects", {"json": {"name": "no"}}),
        ("get", "/api/users", {}),
        ("get", "/api/teams", {}),
        ("post", "/api/teams/model_alpha/invites", {"json": {"role": "viewer"}}),
        ("get", "/api/auth/me", {}),
        ("get", "/api/service-tokens", {}),
        ("post", "/api/service-tokens", {"json": {"team_id": alpha, "name": "x"}}),
        ("get", "/api/models/model_alpha/lineage", {}),
        ("get", "/api/models/model_alpha/download", {}),
    ):
        resp = getattr(svc, method)(path, headers=bearer, **kwargs)
        assert resp.status_code in (401, 403), (method, path, resp.status_code, resp.text)

    # normal session still predicts (no regression)
    assert ed.post("/api/models/model_alpha/predict", json={"x1": 1.0, "x2": 2.0}, headers=eh).status_code == 200

    # model-bound token only works for that model
    bound = ed.post(
        "/api/service-tokens",
        json={"team_id": alpha, "name": "bound", "model_id": "model_alpha"},
        headers=eh,
    ).json()
    bound_bearer = {"Authorization": f"Bearer {bound['token']}"}
    assert svc.post("/api/models/model_alpha/predict", json={"x1": 1, "x2": 2}, headers=bound_bearer).status_code == 200
    assert svc.post("/api/models/model_beta/predict", json={"x1": 1, "x2": 2}, headers=bound_bearer).status_code == 403
    assert ed.get(f"/api/service-tokens?team_id={alpha}&model_id=model_alpha").json()[0]["id"] == bound["service_token"]["id"]

    # expired token rejected
    expired = ed.post(
        "/api/service-tokens",
        json={"team_id": alpha, "name": "expired", "expires_at": "2000-01-01T00:00:00+00:00"},
        headers=eh,
    ).json()
    expired_bearer = {"Authorization": f"Bearer {expired['token']}"}
    assert svc.post("/api/models/model_alpha/predict", json={"x1": 1, "x2": 2}, headers=expired_bearer).status_code == 401

    # revocation permissions and effect
    token_id = record["id"]
    assert viewer.delete(f"/api/service-tokens/{token_id}", headers=vh).status_code == 403
    assert beta_client.delete(f"/api/service-tokens/{token_id}", headers=bh).status_code == 403
    assert ed.delete("/api/service-tokens/missing", headers=eh).status_code == 404
    revoked = ed.delete(f"/api/service-tokens/{token_id}", headers=eh)
    assert revoked.status_code == 200, revoked.text
    assert svc.post("/api/models/model_alpha/predict", json={"x1": 1, "x2": 2}, headers=bearer).status_code == 401
    assert ed.delete(f"/api/service-tokens/{token_id}", headers=eh).status_code == 404
    events = store.list_audit(500)
    assert any(e["action"] == "service_token.created" for e in events)
    assert any(e["action"] == "service_token.revoked" for e in events)
    for secret in (token, bound["token"], expired["token"]):
        assert secret not in str(events)
    assert root["id"] and alpha_model and beta_model
