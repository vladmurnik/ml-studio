from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from mlstudio.main import create_app
from mlstudio.storage import Store

BOOTSTRAP = "tokens-bootstrap-token-123"
PASS = "very-long-password-123"


def test_personal_api_tokens_lifecycle_and_scope(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MLSTUDIO_AUTH_REQUIRED", "1")
    monkeypatch.setenv("MLSTUDIO_BOOTSTRAP_TOKEN", BOOTSTRAP)
    store = Store(tmp_path / "data")
    admin = TestClient(create_app(store))
    setup = admin.post("/api/auth/setup", json={"username": "root", "password": PASS, "bootstrap_token": BOOTSTRAP})
    assert setup.status_code == 200, setup.text
    ah = {"X-CSRF-Token": setup.json()["csrf_token"]}

    # validation
    assert admin.post("/api/auth/tokens", json={"name": "  "}, headers=ah).status_code == 400
    assert admin.post("/api/auth/tokens", json={"name": "x" * 81}, headers=ah).status_code == 400
    assert admin.post("/api/auth/tokens", json={"name": "CI", "expires_days": 0}, headers=ah).status_code == 400
    assert admin.post("/api/auth/tokens", json={"name": "CI", "expires_days": 731}, headers=ah).status_code == 400
    assert admin.post("/api/auth/tokens", json={"name": "CI"}).status_code == 403  # missing CSRF cookie session

    created = admin.post("/api/auth/tokens", json={"name": "CI pipeline", "expires_days": 90}, headers=ah)
    assert created.status_code == 200, created.text
    payload = created.json()
    token = payload["token"]
    assert token.startswith("mlst_")
    record = payload["api_token"]
    assert record["name"] == "CI pipeline" and record["expires_at"] and record["revoked_at"] is None
    assert "token_hash" not in record and token not in str(record)

    # list never exposes the secret nor its hash
    listing = admin.get("/api/auth/tokens").json()
    assert [t["id"] for t in listing] == [record["id"]]
    assert "token_hash" not in listing[0]
    audit = store.list_audit(200)
    assert any(e["action"] == "auth.api_token_created" for e in audit)
    assert token not in str(audit)

    # bearer API token authenticates without CSRF, including mutations
    script = TestClient(create_app(store))
    bearer = {"Authorization": f"Bearer {token}"}
    me = script.get("/api/auth/me", headers=bearer)
    assert me.status_code == 200 and me.json()["user"]["username"] == "root"
    proj = script.post("/api/projects", json={"name": "From CI"}, headers=bearer)
    assert proj.status_code == 200, proj.text
    assert script.get("/api/projects", headers=bearer).status_code == 200
    # API token cannot be used as a cookie session
    cookie_client = TestClient(create_app(store))
    cookie_client.cookies.set("mlstudio_session", token)
    assert cookie_client.get("/api/auth/me").status_code == 401
    # API tokens cannot manage sessions, passwords or mint more tokens
    assert script.get("/api/auth/sessions", headers=bearer).status_code == 403
    assert script.post("/api/auth/sessions/revoke-others", headers=bearer).status_code == 403
    assert script.get("/api/auth/tokens", headers=bearer).status_code == 403
    assert script.post("/api/auth/tokens", json={"name": "escalate"}, headers=bearer).status_code == 403
    assert script.post(
        "/api/auth/change-password",
        json={"current_password": PASS, "new_password": "escalated-password-123"},
        headers=bearer,
    ).status_code == 403
    assert hash(script.get("/api/auth/me", headers=bearer).json()["user"]["id"]) == hash(me.json()["user"]["id"])
    # the token is not itself a browser session
    assert len(store.list_user_sessions(me.json()["user"]["id"])) == 0 or all(
        not s["is_current"] for s in store.list_user_sessions(me.json()["user"]["id"])
    )
    # last_used_at is tracked
    assert admin.get("/api/auth/tokens").json()[0]["last_used_at"] is not None

    # expiry is enforced
    with store.connect() as conn:
        conn.execute("UPDATE api_tokens SET expires_at = '2000-01-01T00:00:00+00:00' WHERE id = ?", (record["id"],))
    assert script.get("/api/projects", headers=bearer).status_code == 401
    with store.connect() as conn:
        conn.execute("UPDATE api_tokens SET expires_at = NULL WHERE id = ?", (record["id"],))
    assert script.get("/api/projects", headers=bearer).status_code == 200

    # another user cannot revoke someone else's token or see it
    other = admin.post(
        "/api/users",
        json={"username": "dev1", "password": PASS, "role": "member", "team_id": "default", "team_role": "editor"},
        headers=ah,
    )
    assert other.status_code == 200
    other_client = TestClient(create_app(store))
    login = other_client.post("/api/auth/login", json={"username": "dev1", "password": PASS})
    oh = {"X-CSRF-Token": login.json()["csrf_token"]}
    assert other_client.get("/api/auth/tokens").json() == []
    assert other_client.delete(f"/api/auth/tokens/{record['id']}", headers=oh).status_code == 404
    assert script.get("/api/projects", headers=bearer).status_code == 200

    # revocation kills the token; second revocation is 404
    assert admin.delete(f"/api/auth/tokens/{record['id']}", headers=ah).status_code == 200
    assert admin.delete(f"/api/auth/tokens/{record['id']}", headers=ah).status_code == 404
    assert script.get("/api/projects", headers=bearer).status_code == 401
    assert any(e["action"] == "auth.api_token_revoked" for e in store.list_audit(200))

    # changing password revokes existing personal API tokens
    change_token = admin.post("/api/auth/tokens", json={"name": "password-rotate"}, headers=ah)
    assert change_token.status_code == 200
    old_password_token = change_token.json()["token"]
    assert script.get("/api/projects", headers={"Authorization": f"Bearer {old_password_token}"}).status_code == 200
    # login session already has CSRF token; change password twice back to original so later checks use PASS
    changed = admin.post(
        "/api/auth/change-password",
        json={"current_password": PASS, "new_password": "rotated-long-password-123"},
        headers=ah,
    )
    assert changed.status_code == 200, changed.text
    new_csrf = changed.json()["csrf_token"]
    ah = {"X-CSRF-Token": new_csrf}
    assert script.get("/api/projects", headers={"Authorization": f"Bearer {old_password_token}"}).status_code == 401
    tokens_after = admin.get("/api/auth/tokens").json()
    assert any(t["name"] == "password-rotate" and t["revoked_at"] for t in tokens_after)
    rotated_back = admin.post(
        "/api/auth/change-password",
        json={"current_password": "rotated-long-password-123", "new_password": PASS},
        headers=ah,
    )
    assert rotated_back.status_code == 200, rotated_back.text
    ah = {"X-CSRF-Token": rotated_back.json()["csrf_token"]}

    # disabled user's tokens stop working
    second_token = admin.post("/api/auth/tokens", json={"name": "second"}, headers=ah)
    assert second_token.status_code == 200
    st2 = second_token.json()["token"]
    assert script.get("/api/projects", headers={"Authorization": f"Bearer {st2}"}).status_code == 200
    root_id = setup.json()["user"]["id"]
    # cannot disable self, so create a second admin to disable root
    admin2 = admin.post(
        "/api/users",
        json={"username": "admin2", "password": PASS, "role": "admin", "team_id": "default", "team_role": "owner"},
        headers=ah,
    )
    assert admin2.status_code == 200
    c2 = TestClient(create_app(store))
    l2 = c2.post("/api/auth/login", json={"username": "admin2", "password": PASS})
    h2 = {"X-CSRF-Token": l2.json()["csrf_token"]}
    disabled = c2.patch(f"/api/users/{root_id}", json={"disabled": True}, headers=h2)
    assert disabled.status_code == 200, disabled.text
    assert script.get("/api/projects", headers={"Authorization": f"Bearer {st2}"}).status_code == 401
