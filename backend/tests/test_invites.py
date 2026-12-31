from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from mlstudio.auth import hash_token
from mlstudio.main import create_app
from mlstudio.storage import Store

BOOTSTRAP = "invites-bootstrap-token-123"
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


def _make_user(admin: TestClient, headers: dict[str, str], username: str, team_id: str, role: str) -> str:
    resp = admin.post(
        "/api/users",
        json={"username": username, "password": PASS, "role": "member", "team_id": team_id, "team_role": role},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["id"]


def test_invite_lifecycle_permissions_and_one_time(tmp_path: Path, monkeypatch):
    store, admin = _app(tmp_path, monkeypatch)
    root, ah = _setup(admin)
    team_id = admin.post("/api/teams", json={"name": "Alpha"}, headers=ah).json()["id"]
    beta_id = admin.post("/api/teams", json={"name": "Beta"}, headers=ah).json()["id"]
    owner_id = _make_user(admin, ah, "owner1", team_id, "owner")
    _make_user(admin, ah, "editor1", team_id, "editor")
    _make_user(admin, ah, "viewer1", team_id, "viewer")
    _make_user(admin, ah, "outsider", beta_id, "editor")
    newbie_id = _make_user(admin, ah, "newbie", "default", "viewer")
    assert owner_id and newbie_id

    owner = TestClient(create_app(store))
    oh = _login(owner, "owner1")
    editor = TestClient(create_app(store))
    eh = _login(editor, "editor1")
    viewer = TestClient(create_app(store))
    vh = _login(viewer, "viewer1")
    outsider = TestClient(create_app(store))
    xh = _login(outsider, "outsider")
    newbie = TestClient(create_app(store))
    nh = _login(newbie, "newbie")

    # validation and permissions
    assert owner.post(f"/api/teams/{team_id}/invites", json={"role": "admin"}, headers=oh).status_code == 400
    assert owner.post(f"/api/teams/{team_id}/invites", json={"role": "editor", "expires_in_days": 0}, headers=oh).status_code == 400
    assert owner.post(f"/api/teams/{team_id}/invites", json={"role": "editor", "expires_in_days": 366}, headers=oh).status_code == 400
    assert editor.post(f"/api/teams/{team_id}/invites", json={"role": "editor"}, headers=eh).status_code == 403
    assert viewer.post(f"/api/teams/{team_id}/invites", json={"role": "editor"}, headers=vh).status_code == 403
    assert outsider.post(f"/api/teams/{team_id}/invites", json={"role": "editor"}, headers=xh).status_code == 403

    created = owner.post(f"/api/teams/{team_id}/invites", json={"role": "editor", "expires_in_days": 3}, headers=oh)
    assert created.status_code == 200, created.text
    payload = created.json()
    token = payload["token"]
    invite = payload["invite"]
    assert token and token not in str(invite)
    assert invite["team_id"] == team_id and invite["role"] == "editor"
    assert "token_hash" not in invite and "token" not in invite

    # only the hash is stored
    with store.connect() as conn:
        row = conn.execute("SELECT token_hash FROM team_invites WHERE id = ?", (invite["id"],)).fetchone()
    assert row["token_hash"] == hash_token(token) and row["token_hash"] != token

    # list hides token and hash; only owner/admin
    listing = owner.get(f"/api/teams/{team_id}/invites")
    assert listing.status_code == 200
    item = next(i for i in listing.json() if i["id"] == invite["id"])
    assert "token" not in item and "token_hash" not in item and token not in str(listing.json())
    assert admin.get(f"/api/teams/{team_id}/invites").status_code == 200
    assert editor.get(f"/api/teams/{team_id}/invites").status_code == 403
    assert viewer.get(f"/api/teams/{team_id}/invites").status_code == 403

    # public invite info without auth, no secrets
    anon = TestClient(create_app(store))
    info = anon.get(f"/api/invites/{token}")
    assert info.status_code == 200, info.text
    body = info.json()
    assert body["team_id"] == team_id and body["team_name"] == "Alpha" and body["role"] == "editor"
    assert body["valid"] is True and body["used"] is False and body["revoked"] is False
    assert token not in str(body) and "token_hash" not in body
    assert anon.get("/api/invites/nope").status_code == 404

    # unauthenticated accept rejected
    assert anon.post("/api/invites/accept", json={"token": token}).status_code == 401

    # accept as existing user; one-time semantics
    accepted = newbie.post("/api/invites/accept", json={"token": token}, headers=nh)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["role"] == "editor" and accepted.json()["team"]["id"] == team_id
    assert store.user_team_roles(newbie_id).get(team_id) == "editor"
    # existing default membership is preserved, invite team added
    assert newbie.get("/api/projects").status_code == 200
    again = editor.post("/api/invites/accept", json={"token": token}, headers=eh)
    assert again.status_code == 410
    info_used = anon.get(f"/api/invites/{token}").json()
    assert info_used["used"] is True and info_used["valid"] is False

    # revoke
    second = owner.post(f"/api/teams/{team_id}/invites", json={"role": "viewer"}, headers=oh).json()
    second_token = second["token"]
    second_id = second["invite"]["id"]
    assert editor.delete(f"/api/teams/{team_id}/invites/{second_id}", headers=eh).status_code == 403
    assert owner.delete(f"/api/teams/{beta_id}/invites/{second_id}", headers=oh).status_code in (403, 404)
    assert owner.delete(f"/api/teams/{team_id}/invites/missing", headers=oh).status_code == 404
    revoked = owner.delete(f"/api/teams/{team_id}/invites/{second_id}", headers=oh)
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["invite"]["revoked_at"]
    assert anon.get(f"/api/invites/{second_token}").json()["revoked"] is True
    assert newbie.post("/api/invites/accept", json={"token": second_token}, headers=nh).status_code == 410

    # expired
    third = owner.post(f"/api/teams/{team_id}/invites", json={"role": "viewer"}, headers=oh).json()
    with store.connect() as conn:
        conn.execute(
            "UPDATE team_invites SET expires_at = '2000-01-01T00:00:00+00:00' WHERE id = ?",
            (third["invite"]["id"],),
        )
    assert anon.get(f"/api/invites/{third['token']}").json()["expired"] is True
    assert newbie.post("/api/invites/accept", json={"token": third["token"]}, headers=nh).status_code == 410

    # accepting again as an existing member does not downgrade the role
    owner_invite = owner.post(f"/api/teams/{team_id}/invites", json={"role": "viewer"}, headers=oh).json()
    owner_accept = owner.post("/api/invites/accept", json={"token": owner_invite["token"]}, headers=oh)
    assert owner_accept.status_code == 200
    assert store.user_team_roles(owner_id).get(team_id) == "owner"

    # audit contains actions and never tokens
    events = store.list_audit(500)
    actions = {e["action"] for e in events}
    assert {"team.invite_created", "team.invite_accepted", "team.invite_revoked"} <= actions
    for secret in (token, second_token, third["token"], owner_invite["token"]):
        assert secret not in str(events)


def test_invite_signup_flow(tmp_path: Path, monkeypatch):
    store, admin = _app(tmp_path, monkeypatch)
    root, ah = _setup(admin)
    team_id = admin.post("/api/teams", json={"name": "Alpha"}, headers=ah).json()["id"]
    _make_user(admin, ah, "owner1", team_id, "owner")
    owner = TestClient(create_app(store))
    oh = _login(owner, "owner1")
    created = owner.post(f"/api/teams/{team_id}/invites", json={"role": "editor"}, headers=oh).json()
    token = created["token"]
    anon = TestClient(create_app(store))

    # disabled by default
    assert (
        anon.post(f"/api/invites/{token}/register", json={"username": "signup1", "password": PASS}).status_code
        == 403
    )

    monkeypatch.setenv("MLSTUDIO_INVITE_SIGNUP", "1")
    assert (
        anon.post(f"/api/invites/{token}/register", json={"username": "x", "password": "short"}).status_code
        == 400
    )
    assert (
        anon.post(f"/api/invites/{token}/register", json={"username": "root", "password": PASS}).status_code
        == 409
    )
    registered = anon.post(f"/api/invites/{token}/register", json={"username": "signup1", "password": PASS})
    assert registered.status_code == 200, registered.text
    user = registered.json()["user"]
    assert user["username"] == "signup1" and user["role"] == "member"
    assert store.user_team_roles(user["id"]) == {team_id: "editor"}
    # invite is one-time
    assert (
        anon.post(f"/api/invites/{token}/register", json={"username": "signup2", "password": PASS}).status_code
        == 410
    )
    # created user can log in and sees the team
    signup_client = TestClient(create_app(store))
    _login(signup_client, "signup1")
    teams = signup_client.get("/api/teams").json()
    assert any(t["id"] == team_id and t["my_role"] == "editor" for t in teams)
    events = store.list_audit(500)
    assert any(e["action"] == "team.invite_accepted" for e in events)
    assert token not in str(events)
    assert root["id"]


def test_concurrent_accept_succeeds_once(tmp_path: Path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    store, admin = _app(tmp_path, monkeypatch)
    root, ah = _setup(admin)
    team_id = admin.post("/api/teams", json={"name": "Alpha"}, headers=ah).json()["id"]
    owner_id = _make_user(admin, ah, "owner1", team_id, "owner")
    user_a = _make_user(admin, ah, "usera", "default", "viewer")
    user_b = _make_user(admin, ah, "userb", "default", "viewer")
    owner = TestClient(create_app(store))
    oh = _login(owner, "owner1")
    token = owner.post(f"/api/teams/{team_id}/invites", json={"role": "editor"}, headers=oh).json()["token"]
    token_hash = hash_token(token)

    def attempt(user_id: str) -> bool:
        return bool(store.accept_team_invite(token_hash, user_id).get("ok"))

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, [user_a, user_b]))
    assert sorted(results) == [False, True]
    assert owner_id
