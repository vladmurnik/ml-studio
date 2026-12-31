from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from mlstudio.auth import SESSION_COOKIE
from mlstudio.main import create_app
from mlstudio.storage import Store

BOOTSTRAP = "audit-expansion-bootstrap-123"
PASS = "very-long-password-123"
BODY_SECRET = "BodySecretPassword-12345"


def _login(store: Store, username: str = "root") -> tuple[TestClient, dict[str, str]]:
    client = TestClient(create_app(store))
    response = client.post("/api/auth/login", json={"username": username, "password": PASS})
    assert response.status_code == 200, response.text
    return client, {"X-CSRF-Token": response.json()["csrf_token"]}


def test_audit_revocations_permission_denials_and_no_secrets(tmp_path: Path, monkeypatch):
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

    created_user = admin.post(
        "/api/users",
        json={"username": "viewer", "password": PASS, "role": "member", "team_role": "viewer"},
        headers=ah,
    )
    assert created_user.status_code == 200, created_user.text

    # single session revocation and revoke-others
    other_client, _ = _login(store)
    third_client, _ = _login(store)
    sessions = admin.get("/api/auth/sessions").json()
    other = next(s for s in sessions if not s["is_current"])
    revoke_one = admin.delete(f"/api/auth/sessions/{other['id']}", headers=ah)
    assert revoke_one.status_code == 200, revoke_one.text
    revoke_others = admin.post("/api/auth/sessions/revoke-others", headers=ah)
    assert revoke_others.status_code == 200, revoke_others.text
    assert third_client.get("/api/auth/me").status_code == 401

    # API token creation and revocation
    token_resp = admin.post("/api/auth/tokens", json={"name": "audit-check"}, headers=ah)
    assert token_resp.status_code == 200, token_resp.text
    token_value = token_resp.json()["token"]
    token_id = token_resp.json()["api_token"]["id"]
    revoked = admin.delete(f"/api/auth/tokens/{token_id}", headers=ah)
    assert revoked.status_code == 200, revoked.text

    second_token_resp = admin.post("/api/auth/tokens", json={"name": "session-only-check"}, headers=ah)
    assert second_token_resp.status_code == 200, second_token_resp.text
    second_token = second_token_resp.json()["token"]
    script = TestClient(create_app(store))
    denied_session_only = script.post(
        "/api/auth/tokens",
        json={"name": "escalate"},
        headers={"Authorization": f"Bearer {second_token}"},
    )
    assert denied_session_only.status_code == 403

    # failed permission check on mutating requests (viewer -> admin endpoints)
    viewer_client, vh = _login(store, "viewer")
    denied_user = viewer_client.post(
        "/api/users",
        json={"username": "nope", "password": BODY_SECRET, "role": "admin"},
        headers=vh,
    )
    assert denied_user.status_code == 403
    host_body = {
        "name": "Denied host",
        "host": "gpu.example.org",
        "username": "ml",
        "remote_dir": "/srv/mlstudio",
    }
    denied_host = viewer_client.post("/api/hosts", json=host_body, headers=vh)
    assert denied_host.status_code == 403
    # CSRF failure on mutating request also ends in 403 and is audited
    denied_csrf = admin.post("/api/hosts", json=host_body)
    assert denied_csrf.status_code == 403

    audit = store.list_audit(500)
    actions = {event["action"] for event in audit}
    assert {"auth.session_revoked", "auth.sessions_revoked", "auth.api_token_revoked"} <= actions
    denied = [event for event in audit if event["action"] == "auth.permission_denied"]
    assert any(
        e["target"] == "/api/users" and e["actor"] == "viewer" and e["detail"].startswith("method=POST")
        for e in denied
    )
    assert any(
        e["target"] == "/api/hosts" and e["actor"] == "viewer" and e["detail"].startswith("method=POST")
        for e in denied
    )
    assert any(
        e["target"] == "/api/hosts" and e["actor"] == "root" and "reason=csrf" in e["detail"]
        for e in denied
    )
    assert any(
        e["target"] == "/api/auth/tokens" and e["actor"] == "root" and "status=403" in e["detail"]
        for e in denied
    )
    assert all(event["ip"] for event in denied)
    # 403 mutations use only the permission_denied event, not a duplicate generic api.* event
    assert not any(
        e["action"] == "api.post" and e["target"] == "/api/users" and e["actor"] == "viewer"
        for e in audit
    )

    dump = str(audit)
    admin_cookie = admin.cookies.get(SESSION_COOKIE) or ""
    other_cookie = other_client.cookies.get(SESSION_COOKIE) or ""
    for secret in (PASS, BODY_SECRET, token_value, second_token, admin_cookie, other_cookie):
        assert secret and secret not in dump
