from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from mlstudio.main import create_app
from mlstudio.storage import Store

BOOTSTRAP = "test-bootstrap-token-123456"


def _secure_app(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MLSTUDIO_AUTH_REQUIRED", "1")
    monkeypatch.setenv("MLSTUDIO_BOOTSTRAP_TOKEN", BOOTSTRAP)
    store = Store(tmp_path / "data")
    return store, TestClient(create_app(store))


def _setup(client: TestClient, username: str = "admin", password: str = "correct-horse-battery") -> tuple[dict, str]:
    resp = client.post(
        "/api/auth/setup",
        json={"username": username, "password": password, "bootstrap_token": BOOTSTRAP},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    return body, body["csrf_token"]


def test_setup_login_csrf_bearer_logout_and_security_headers(tmp_path: Path, monkeypatch):
    store, client = _secure_app(tmp_path, monkeypatch)

    status = client.get("/api/auth/status").json()
    assert status == {"auth_required": True, "setup_required": True}
    assert client.get("/api/projects").status_code == 401

    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.headers["x-content-type-options"] == "nosniff"
    assert health.headers["x-frame-options"] == "DENY"
    assert "default-src 'self'" in health.headers["content-security-policy"]
    assert health.headers["cache-control"] == "no-store"
    assert "data_dir" not in health.json()

    bad = client.post(
        "/api/auth/setup",
        json={"username": "admin", "password": "correct-horse-battery", "bootstrap_token": "wrong"},
    )
    assert bad.status_code == 403
    weak = client.post(
        "/api/auth/setup",
        json={"username": "admin", "password": "short", "bootstrap_token": BOOTSTRAP},
    )
    assert weak.status_code == 400
    assert store.count_users() == 0

    body, csrf = _setup(client)
    assert body["user"]["username"] == "admin"
    assert body["user"]["role"] == "admin"
    assert client.get("/api/auth/status").json()["setup_required"] is False
    assert client.get("/api/audit").status_code == 200
    assert not (store.data_dir / "bootstrap_token").exists()

    cookies = client.cookies
    token = cookies.get("mlstudio_session")
    assert token
    set_cookie = None
    resp_login = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "correct-horse-battery"},
    )
    assert resp_login.status_code == 200
    set_cookie = resp_login.headers.get("set-cookie", "")
    assert "httponly" in set_cookie.lower() and "samesite=strict" in set_cookie.lower()
    csrf = resp_login.json()["csrf_token"]

    assert client.get("/api/projects").status_code == 200
    assert client.post("/api/projects", json={"name": "No CSRF"}).status_code == 403
    assert (
        client.post("/api/projects", json={"name": "Wrong CSRF"}, headers={"X-CSRF-Token": "nope"}).status_code
        == 403
    )
    created = client.post(
        "/api/projects",
        json={"name": "Team project"},
        headers={"X-CSRF-Token": csrf},
    )
    assert created.status_code == 200, created.text

    events = client.get("/api/audit").json()
    actions = {e["action"] for e in events}
    assert {"auth.setup", "auth.login", "api.post"} <= actions

    # Bearer tokens are supported for scripts and do not require CSRF.
    api_client = TestClient(create_app(store))
    bearer = {"Authorization": f"Bearer {token}"}
    assert api_client.get("/api/projects", headers=bearer).status_code == 200
    assert api_client.post("/api/projects", json={"name": "From script"}, headers=bearer).status_code == 200

    logout = client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf})
    assert logout.status_code == 200
    assert client.get("/api/projects").status_code == 401
    assert client.get("/api/auth/me").status_code == 401


def test_roles_user_management_oidc_and_audit(tmp_path: Path, monkeypatch):
    store, admin = _secure_app(tmp_path, monkeypatch)
    _, csrf = _setup(admin)
    h = {"X-CSRF-Token": csrf}

    created = admin.post(
        "/api/users",
        json={"username": "dev1", "password": "developer-password-1", "role": "member"},
        headers=h,
    )
    assert created.status_code == 200, created.text
    dev_id = created.json()["id"]
    assert admin.post(
        "/api/users",
        json={"username": "dev1", "password": "developer-password-2"},
        headers=h,
    ).status_code == 409
    assert admin.post(
        "/api/users",
        json={"username": "x", "password": "developer-password-2"},
        headers=h,
    ).status_code == 400

    member = TestClient(create_app(store))
    login = member.post(
        "/api/auth/login",
        json={"username": "dev1", "password": "developer-password-1"},
    )
    assert login.status_code == 200
    member_csrf = login.json()["csrf_token"]
    assert member.get("/api/projects").status_code == 200
    assert member.get("/api/users").status_code == 403
    assert member.get("/api/audit").status_code == 403
    assert member.post("/api/projects", json={"name": "Member project"}, headers={"X-CSRF-Token": member_csrf}).status_code == 200

    disabled = admin.patch(f"/api/users/{dev_id}", json={"disabled": True}, headers=h)
    assert disabled.status_code == 200 and disabled.json()["disabled"] is True
    assert member.get("/api/projects").status_code == 401
    assert TestClient(create_app(store)).post(
        "/api/auth/login",
        json={"username": "dev1", "password": "developer-password-1"},
    ).status_code == 401

    me = admin.get("/api/auth/me").json()["user"]
    assert admin.patch(f"/api/users/{me['id']}", json={"disabled": True}, headers=h).status_code == 400
    assert admin.patch(f"/api/users/{me['id']}", json={"role": "member"}, headers=h).status_code == 400

    changed = admin.post(
        "/api/auth/change-password",
        json={"current_password": "correct-horse-battery", "new_password": "new-very-long-password"},
        headers=h,
    )
    assert changed.status_code == 200
    new_csrf = changed.json()["csrf_token"]
    assert new_csrf != csrf
    assert admin.get("/api/projects").status_code == 200
    assert admin.post("/api/auth/logout", headers={"X-CSRF-Token": new_csrf}).status_code == 200
    assert admin.post(
        "/api/auth/login",
        json={"username": "admin", "password": "correct-horse-battery"},
    ).status_code == 401
    relogin = admin.post(
        "/api/auth/login",
        json={"username": "admin", "password": "new-very-long-password"},
    )
    assert relogin.status_code == 200
    actions = {e["action"] for e in admin.get("/api/audit").json()}
    assert {"user.created", "user.updated", "auth.password_changed", "auth.logout"} <= actions


def test_login_lockout_and_audit_of_failures(tmp_path: Path, monkeypatch):
    store, client = _secure_app(tmp_path, monkeypatch)
    _setup(client)
    client.post("/api/auth/logout", headers={"X-CSRF-Token": client.get("/api/auth/me").json()["csrf_token"]})
    for _ in range(5):
        r = client.post("/api/auth/login", json={"username": "admin", "password": "wrong-password-123"})
        assert r.status_code == 401
    locked = client.post("/api/auth/login", json={"username": "admin", "password": "wrong-password-123"})
    assert locked.status_code == 429
    events = store.list_audit(50)
    assert sum(1 for e in events if e["action"] == "auth.login_failed") >= 5
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/auth/status").json() == {"auth_required": True, "setup_required": False}


def test_auth_disabled_local_mode_exposes_local_admin(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MLSTUDIO_AUTH_REQUIRED", "0")
    store = Store(tmp_path / "data")
    client = TestClient(create_app(store))
    assert client.get("/api/auth/status").json() == {"auth_required": False, "setup_required": False}
    me = client.get("/api/auth/me").json()
    assert me["user"]["username"] == "local" and me["user"]["role"] == "admin"
    assert client.get("/api/projects").status_code == 200
