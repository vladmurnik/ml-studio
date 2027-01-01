from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from mlstudio.auth import SESSION_COOKIE, client_ip
from mlstudio.main import create_app
from mlstudio.storage import Store

BOOTSTRAP = "sessions-bootstrap-token-123"
PASS = "very-long-password-123"
NEW_PASS = "another-very-long-password-456"


def _login(store: Store, headers: dict[str, str] | None = None) -> tuple[TestClient, dict[str, str]]:
    client = TestClient(create_app(store))
    r = client.post("/api/auth/login", json={"username": "root", "password": PASS}, headers=headers or {})
    assert r.status_code == 200, r.text
    return client, {"X-CSRF-Token": r.json()["csrf_token"]}


def test_sessions_list_revoke_and_password_change(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MLSTUDIO_AUTH_REQUIRED", "1")
    monkeypatch.setenv("MLSTUDIO_BOOTSTRAP_TOKEN", BOOTSTRAP)
    monkeypatch.setenv("MLSTUDIO_TRUST_PROXY", "1")
    store = Store(tmp_path / "data")
    first = TestClient(create_app(store))
    setup = first.post(
        "/api/auth/setup",
        json={"username": "root", "password": PASS, "bootstrap_token": BOOTSTRAP},
        headers={"User-Agent": "setup-browser", "X-Forwarded-For": "198.51.100.99, 203.0.113.7"},
    )
    assert setup.status_code == 200, setup.text
    h1 = {"X-CSRF-Token": setup.json()["csrf_token"]}

    second, h2 = _login(store, {"User-Agent": "second-browser", "X-Forwarded-For": "198.51.100.4"})
    token1 = first.cookies.get(SESSION_COOKIE)
    token2 = second.cookies.get(SESSION_COOKIE)
    assert token1 and token2 and token1 != token2

    listing = first.get("/api/auth/sessions")
    assert listing.status_code == 200
    sessions = listing.json()
    assert len(sessions) == 2
    assert sum(1 for s in sessions if s["is_current"]) == 1
    assert all(set(["id", "created_at", "expires_at", "last_seen_at", "ip", "user_agent", "is_current"]).issubset(s) for s in sessions)
    assert all("token_hash" not in s and "csrf_token" not in s for s in sessions)
    ips = {s["ip"] for s in sessions}
    assert ips == {"203.0.113.7", "198.51.100.4"}
    assert {s["user_agent"] for s in sessions} == {"setup-browser", "second-browser"}
    current = next(s for s in sessions if s["is_current"])
    other = next(s for s in sessions if not s["is_current"])

    # revoking an arbitrary unknown id is a 404
    assert second.delete("/api/auth/sessions/not-a-session", headers=h2).status_code == 404

    # the second session can revoke the first (non-current) session
    revoked = second.delete(f"/api/auth/sessions/{current['id']}", headers=h2)
    assert revoked.status_code == 200 and revoked.json() == {"ok": True, "current": False}
    assert first.get("/api/auth/me").status_code == 401
    assert second.get("/api/auth/me").status_code == 200

    # revoking the current session clears the cookie and kills access
    assert second.delete(f"/api/auth/sessions/{other['id']}", headers=h2).json()["current"] is True
    assert second.get("/api/auth/me").status_code == 401

    # revoke-others keeps the current session only
    a, ha = _login(store, {"User-Agent": "device-a"})
    b, hb = _login(store, {"User-Agent": "device-b"})
    c, hc = _login(store, {"User-Agent": "device-c"})
    res = b.post("/api/auth/sessions/revoke-others", headers=hb)
    assert res.status_code == 200 and res.json()["revoked"] == 2
    assert a.get("/api/auth/me").status_code == 401
    assert c.get("/api/auth/me").status_code == 401
    assert b.get("/api/auth/me").status_code == 200
    assert len(b.get("/api/auth/sessions").json()) == 1

    # changing password invalidates other sessions and rotates the current one
    d, hd = _login(store, {"User-Agent": "device-d"})
    old_b_token = b.cookies.get(SESSION_COOKIE)
    changed = b.post(
        "/api/auth/change-password",
        json={"current_password": PASS, "new_password": NEW_PASS},
        headers=hb,
    )
    assert changed.status_code == 200, changed.text
    assert b.cookies.get(SESSION_COOKIE) != old_b_token
    new_csrf = changed.json()["csrf_token"]
    assert d.get("/api/auth/me").status_code == 401
    assert b.get("/api/auth/me").status_code == 200
    assert len(b.get("/api/auth/sessions").json()) == 1
    assert client_ip({"client": ("127.0.0.1", 1)}) == "127.0.0.1"
    monkeypatch.delenv("MLSTUDIO_TRUST_PROXY")
    assert client_ip({
        "client": ("127.0.0.1", 1),
        "headers": [(b"x-forwarded-for", b"203.0.113.7")],
    }) == "127.0.0.1"
    monkeypatch.setenv("MLSTUDIO_TRUST_PROXY", "1")
    assert client_ip({
        "client": ("127.0.0.1", 1),
        "headers": [(b"x-forwarded-for", b"garbage, 203.0.113.8")],
    }) == "203.0.113.8"

    # audit log contains session actions, but never tokens
    audit = store.list_audit(200)
    actions = {e["action"] for e in audit}
    assert {"auth.session_revoked", "auth.sessions_revoked", "auth.password_changed"}.issubset(actions)
    dump = str(audit)
    for secret in (token1, token2, old_b_token or "", new_csrf):
        assert secret and secret not in dump

    # bearer tokens can list their own session and revoke it without CSRF
    login = TestClient(create_app(store)).post("/api/auth/login", json={"username": "root", "password": NEW_PASS})
    assert login.status_code == 200
    bearer_token = login.cookies.get(SESSION_COOKIE) or ""
    assert bearer_token
    script = TestClient(create_app(store))
    bearer = {"Authorization": f"Bearer {bearer_token}"}
    own = script.get("/api/auth/sessions", headers=bearer)
    assert own.status_code == 200
    current_rows = [s for s in own.json() if s["is_current"]]
    assert len(current_rows) == 1
    assert script.delete(f"/api/auth/sessions/{current_rows[0]['id']}", headers=bearer).status_code == 200
    assert script.get("/api/auth/me", headers=bearer).status_code == 401
