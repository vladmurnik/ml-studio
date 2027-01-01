from __future__ import annotations

import sqlite3
from pathlib import Path

import duckdb
import pytest
from fastapi.testclient import TestClient

from mlstudio.auth import client_ip
from mlstudio.graph import Graph, validate_graph
from mlstudio.main import create_app
from mlstudio.storage import Store

BOOTSTRAP = "security-regressions-bootstrap-123"
PASS = "very-long-password-123"


def _setup_auth(tmp_path: Path, monkeypatch, name: str = "data"):
    monkeypatch.setenv("MLSTUDIO_AUTH_REQUIRED", "1")
    monkeypatch.setenv("MLSTUDIO_BOOTSTRAP_TOKEN", BOOTSTRAP)
    store = Store(tmp_path / name)
    admin = TestClient(create_app(store))
    setup = admin.post(
        "/api/auth/setup",
        json={"username": "root", "password": PASS, "bootstrap_token": BOOTSTRAP},
    )
    assert setup.status_code == 200, setup.text
    return store, admin, setup.json(), {"X-CSRF-Token": setup.json()["csrf_token"]}


def _login(store: Store, username: str) -> tuple[TestClient, dict[str, str]]:
    client = TestClient(create_app(store))
    resp = client.post("/api/auth/login", json={"username": username, "password": PASS})
    assert resp.status_code == 200, resp.text
    return client, {"X-CSRF-Token": resp.json()["csrf_token"]}


def test_request_body_limit_middleware(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MLSTUDIO_MAX_REQUEST_BYTES", "200")
    store = Store(tmp_path / "data")
    client = TestClient(create_app(store))
    too_big = client.post(
        "/api/projects",
        content=b'{"name":"' + b"x" * 400 + b'"}',
        headers={"Content-Type": "application/json"},
    )
    assert too_big.status_code == 413
    assert too_big.json()["code"] == "PAYLOAD_TOO_LARGE"
    assert client.post("/api/projects", json={"name": "small"}).status_code == 200


def test_local_db_connections_block_app_database(tmp_path: Path):
    store = Store(tmp_path / "data")
    client = TestClient(create_app(store))
    for blocked in (store.db_path, store.data_dir / "app.db-wal"):
        resp = client.post(
            "/api/connections",
            json={"name": "Blocked", "kind": "sqlite", "database": str(blocked)},
        )
        assert resp.status_code == 400
        assert "внутреннюю базу" in resp.json()["detail"]
    link = tmp_path / "link.sqlite"
    link.symlink_to(store.db_path)
    resp = client.post(
        "/api/connections",
        json={"name": "Symlink", "kind": "sqlite", "database": str(link)},
    )
    assert resp.status_code == 400
    allowed = client.post(
        "/api/connections",
        json={"name": "Demo", "kind": "sqlite", "database": str(store.data_dir / "demo.sqlite")},
    )
    assert allowed.status_code == 200, allowed.text
    cid = store.add_connection(
        {"name": "Direct", "kind": "sqlite", "database": str(store.db_path)}
    )["id"]
    graph = Graph.model_validate(
        {
            "nodes": [
                {
                    "id": "src",
                    "type": "sql_source",
                    "params": {"connection_id": cid, "query": "SELECT username FROM users"},
                }
            ],
            "edges": [],
        }
    )
    validation = validate_graph(graph, store)
    assert validation["ok"] is False
    assert "внутреннюю базу" in str(validation["errors"])


def test_duckdb_external_file_access_disabled(tmp_path: Path):
    store = Store(tmp_path / "data")
    outside = tmp_path / "external"
    outside.mkdir()
    db = outside / "analytics.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE items (id INTEGER)")
    con.execute("INSERT INTO items VALUES (1)")
    con.close()
    cid = store.add_connection(
        {"name": "DuckDB", "kind": "duckdb", "database": str(db)}
    )["id"]
    secret = outside / "secret.txt"
    secret.write_text("TOP-SECRET", encoding="utf-8")
    blocked = Graph.model_validate(
        {
            "nodes": [
                {
                    "id": "src",
                    "type": "sql_source",
                    "params": {"connection_id": cid, "query": f"SELECT * FROM read_text('{secret}')"},
                }
            ],
            "edges": [],
        }
    )
    validation = validate_graph(blocked, store)
    assert validation["ok"] is False
    assert "Ошибка SQL" in str(validation["errors"])
    allowed = Graph.model_validate(
        {
            "nodes": [
                {
                    "id": "src",
                    "type": "sql_source",
                    "params": {"connection_id": cid, "query": "SELECT * FROM items"},
                }
            ],
            "edges": [],
        }
    )
    ok = validate_graph(allowed, store)
    assert ok["ok"], ok["errors"]


def test_personal_api_token_cannot_manage_users_or_service_tokens(tmp_path: Path, monkeypatch):
    store, admin, setup, ah = _setup_auth(tmp_path, monkeypatch)
    root_id = setup["user"]["id"]
    created = admin.post("/api/auth/tokens", json={"name": "ci"}, headers=ah)
    assert created.status_code == 200, created.text
    bearer = {"Authorization": f"Bearer {created.json()['token']}"}
    service = admin.post(
        "/api/service-tokens", json={"team_id": "default", "name": "svc"}, headers=ah
    )
    assert service.status_code == 200, service.text
    service_id = service.json()["id"]
    api = TestClient(create_app(store))
    assert api.post(
        "/api/users",
        json={"username": "escalate", "password": PASS, "role": "admin"},
        headers=bearer,
    ).status_code == 403
    assert api.patch(
        f"/api/users/{root_id}",
        json={"password": "new-password-123456"},
        headers=bearer,
    ).status_code == 403
    assert api.post(
        "/api/service-tokens", json={"team_id": "default", "name": "escalate"}, headers=bearer
    ).status_code == 403
    assert api.delete(f"/api/service-tokens/{service_id}", headers=bearer).status_code == 403
    assert api.get("/api/projects", headers=bearer).status_code == 200
    assert admin.delete(f"/api/service-tokens/{service_id}", headers=ah).status_code == 200


def test_invite_register_limiter_and_no_hash_before_invite_lookup(tmp_path: Path, monkeypatch):
    store, admin, _setup, ah = _setup_auth(tmp_path, monkeypatch)
    monkeypatch.setenv("MLSTUDIO_INVITE_SIGNUP", "1")
    created = admin.post("/api/teams/default/invites", json={"role": "editor"}, headers=ah)
    assert created.status_code == 200, created.text
    token = created.json()["token"]
    calls: list[str] = []
    import mlstudio.routers.teams as teams_router

    original_hash = teams_router.hash_password

    def counted_hash(password: str) -> str:
        calls.append(password)
        return original_hash(password)

    monkeypatch.setattr("mlstudio.routers.teams.hash_password", counted_hash)
    anon = TestClient(create_app(store))
    for idx in range(4):
        bad = anon.post(
            f"/api/invites/bogus-{idx}/register",
            json={"username": f"ghost{idx}", "password": PASS},
        )
        assert bad.status_code == 404
    assert calls == []
    registered = anon.post(
        f"/api/invites/{token}/register",
        json={"username": "invitee", "password": PASS},
    )
    assert registered.status_code == 200, registered.text
    assert len(calls) == 1
    for idx in range(5):
        bad = anon.post(
            f"/api/invites/bogus-lock-{idx}/register",
            json={"username": f"ghostx{idx}", "password": PASS},
        )
        assert bad.status_code == 404
    locked = anon.post(
        "/api/invites/bogus-final/register",
        json={"username": "ghostfinal", "password": PASS},
    )
    assert locked.status_code == 429
    assert len(calls) == 1


def test_trust_proxy_uses_rightmost_xff(monkeypatch):
    monkeypatch.setenv("MLSTUDIO_TRUST_PROXY", "1")
    scope = {
        "client": ("127.0.0.1", 1),
        "headers": [(b"x-forwarded-for", b"198.51.100.77, 203.0.113.9")],
    }
    assert client_ip(scope) == "203.0.113.9"
    scope["headers"] = [(b"x-forwarded-for", b"198.51.100.88, 203.0.113.9")]
    assert client_ip(scope) == "203.0.113.9"


def test_login_lockout_cannot_be_bypassed_with_spoofed_leftmost_xff(tmp_path: Path, monkeypatch):
    store, _admin, _setup, _ah = _setup_auth(tmp_path, monkeypatch)
    monkeypatch.setenv("MLSTUDIO_TRUST_PROXY", "1")
    client = TestClient(create_app(store))
    statuses = []
    for idx in range(6):
        resp = client.post(
            "/api/auth/login",
            json={"username": "root", "password": "wrong-password-123"},
            headers={"X-Forwarded-For": f"198.51.100.{idx + 1}, 203.0.113.50"},
        )
        statuses.append(resp.status_code)
    assert statuses[:5] == [401] * 5
    assert statuses[5] == 429


def test_export_json_redacts_foreign_team_resources_and_import_is_generic(
    tmp_path: Path, monkeypatch
):
    store, admin, _setup, ah = _setup_auth(tmp_path, monkeypatch)
    alpha = admin.post("/api/teams", json={"name": "Alpha"}, headers=ah).json()["id"]
    beta = admin.post("/api/teams", json={"name": "Beta"}, headers=ah).json()["id"]
    for username, team in (("alpha_ed", alpha), ("beta_ed", beta)):
        resp = admin.post(
            "/api/users",
            json={
                "username": username,
                "password": PASS,
                "role": "member",
                "team_id": team,
                "team_role": "editor",
            },
            headers=ah,
        )
        assert resp.status_code == 200, resp.text
    beta_client, bh = _login(store, "beta_ed")
    outside = tmp_path / "external"
    outside.mkdir()
    db_file = outside / "beta.sqlite"
    con = sqlite3.connect(db_file)
    con.execute("CREATE TABLE t (x INTEGER)")
    con.commit()
    con.close()
    beta_conn = beta_client.post(
        "/api/connections",
        json={
            "name": "Beta secret DB",
            "kind": "sqlite",
            "database": str(db_file),
            "team_id": beta,
        },
        headers=bh,
    )
    assert beta_conn.status_code == 200, beta_conn.text
    beta_conn_id = beta_conn.json()["id"]
    beta_dataset = beta_client.post(
        "/api/datasets",
        data={"team_id": beta, "name": "Beta secret dataset"},
        files={"file": ("beta.csv", b"a,b\n1,2\n", "text/csv")},
        headers=bh,
    )
    assert beta_dataset.status_code == 200, beta_dataset.text
    beta_dataset_id = beta_dataset.json()["id"]
    alpha_client, aeh = _login(store, "alpha_ed")
    project = alpha_client.post(
        "/api/projects", json={"name": "Alpha project", "team_id": alpha}, headers=aeh
    )
    assert project.status_code == 200, project.text
    project_id = project.json()["project"]["id"]
    graph = {
        "nodes": [
            {
                "id": "src",
                "type": "sql_source",
                "params": {"connection_id": beta_conn_id, "query": "SELECT 1"},
            },
            {"id": "file", "type": "file_source", "params": {"dataset_id": beta_dataset_id}},
        ],
        "edges": [],
    }
    saved = alpha_client.put(f"/api/projects/{project_id}/graph", json=graph, headers=aeh)
    assert saved.status_code == 200, saved.text
    exported = alpha_client.get(f"/api/projects/{project_id}/export/json")
    assert exported.status_code == 200, exported.text
    document = exported.json()
    assert document["connections"] == []
    assert document["datasets"] == []
    text = exported.text
    for secret in ("Beta secret DB", str(db_file), "Beta secret dataset", "beta_ed", beta):
        assert secret not in text
    assert any("другой команде" in warning for warning in document["warnings"])
    payload = {
        "format": "mlstudio.project",
        "version": 1,
        "project": {"name": "Import probe", "graph": {"nodes": [], "edges": []}},
        "connections": [
            {
                "id": beta_conn_id,
                "name": "Probe",
                "kind": "sqlite",
                "database": str(db_file),
            }
        ],
        "datasets": [],
    }
    probe = alpha_client.post("/api/projects/import", json=payload, headers=aeh)
    assert probe.status_code == 400
    assert "другой команде" not in probe.text


def test_cors_wildcard_is_rejected(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MLSTUDIO_CORS_ORIGINS", "*")
    with pytest.raises(ValueError):
        create_app(Store(tmp_path / "data"))
