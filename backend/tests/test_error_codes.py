from __future__ import annotations

from pathlib import Path

from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.routing import Route

from mlstudio.main import create_app
from mlstudio.storage import Store

BOOTSTRAP = "error-codes-bootstrap-token"
PASSWORD = "correct-horse-battery"


def _secure_client(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MLSTUDIO_AUTH_REQUIRED", "1")
    monkeypatch.setenv("MLSTUDIO_BOOTSTRAP_TOKEN", BOOTSTRAP)
    store = Store(tmp_path / "data")
    return store, TestClient(create_app(store))


def _setup_admin(client: TestClient) -> str:
    resp = client.post(
        "/api/auth/setup",
        json={"username": "root", "password": PASSWORD, "bootstrap_token": BOOTSTRAP},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["csrf_token"]


def test_auth_middleware_and_login_errors_include_codes(tmp_path: Path, monkeypatch):
    _, client = _secure_client(tmp_path, monkeypatch)

    unauth = client.get("/api/projects")
    assert unauth.status_code == 401
    assert unauth.json() == {"detail": "Требуется вход", "code": "AUTH_REQUIRED"}

    csrf = _setup_admin(client)
    no_csrf = client.post("/api/projects", json={"name": "No CSRF"})
    assert no_csrf.status_code == 403
    assert no_csrf.json() == {
        "detail": "Неверный или отсутствующий CSRF-токен",
        "code": "CSRF",
    }
    ok = client.post("/api/projects", json={"name": "With CSRF"}, headers={"X-CSRF-Token": csrf})
    assert ok.status_code == 200

    service = client.get("/api/projects", headers={"Authorization": "Bearer mlsvc_invalid"})
    assert service.status_code == 401
    assert service.json()["code"] == "AUTH_REQUIRED"
    assert service.json()["detail"] == "Неверный или просроченный сервисный токен"

    for _ in range(5):
        failed = client.post("/api/auth/login", json={"username": "ghost", "password": "wrong-password"})
        assert failed.status_code == 401
        assert failed.json()["code"] == "AUTH_REQUIRED"
        assert failed.json()["detail"] == "Неверный логин или пароль"
    limited = client.post("/api/auth/login", json={"username": "ghost", "password": "wrong-password"})
    assert limited.status_code == 429
    assert limited.json()["code"] == "RATE_LIMITED"
    assert "Слишком много попыток" in limited.json()["detail"]


def test_forbidden_and_not_found_include_codes(tmp_path: Path, monkeypatch):
    store, admin = _secure_client(tmp_path, monkeypatch)
    csrf = _setup_admin(admin)
    created = admin.post(
        "/api/users",
        json={"username": "member1", "password": PASSWORD, "role": "member"},
        headers={"X-CSRF-Token": csrf},
    )
    assert created.status_code == 200, created.text

    member = TestClient(create_app(store))
    login = member.post("/api/auth/login", json={"username": "member1", "password": PASSWORD})
    assert login.status_code == 200, login.text
    forbidden = member.get("/api/audit")
    assert forbidden.status_code == 403
    assert forbidden.json() == {"detail": "Недостаточно прав", "code": "FORBIDDEN"}

    missing = admin.get("/api/projects/no-such-project")
    assert missing.status_code == 404
    assert missing.json()["code"] == "NOT_FOUND"
    assert missing.json()["detail"] == "Проект не найден"
    unknown = admin.get("/api/does-not-exist")
    assert unknown.status_code == 404
    assert unknown.json()["code"] == "NOT_FOUND"
    assert unknown.json()["detail"] == "Not Found"


def test_project_conflict_validation_and_internal_error_codes(tmp_path: Path):
    store = Store(tmp_path / "data")
    app = create_app(store)
    client = TestClient(app)

    created = client.post("/api/projects", json={"name": "Versioned"})
    assert created.status_code == 200, created.text
    pid = created.json()["project"]["id"]

    saved = client.put(f"/api/projects/{pid}/graph?version=1", json={"nodes": [], "edges": []})
    assert saved.status_code == 200, saved.text
    stale = client.put(f"/api/projects/{pid}/graph?version=1", json={"nodes": [], "edges": []})
    assert stale.status_code == 409
    assert stale.json()["code"] == "PROJECT_VERSION_CONFLICT"
    assert "Проект изменён другим участником" in stale.json()["detail"]

    bad_import = client.post("/api/projects/import", json={"format": "bad"})
    assert bad_import.status_code == 400
    assert bad_import.json()["code"] == "VALIDATION_ERROR"
    assert "Некорректный файл импорта" in bad_import.json()["detail"]

    bad_graph = client.put(
        f"/api/projects/{pid}/graph?version=2",
        json={"nodes": [{"id": "bad", "type": "no_such_block", "params": {}}], "edges": []},
    )
    assert bad_graph.status_code == 200, bad_graph.text
    invalid_run = client.post(f"/api/projects/{pid}/run", json={})
    assert invalid_run.status_code == 400
    body = invalid_run.json()
    assert body["code"] == "VALIDATION_ERROR"
    assert isinstance(body["detail"], dict)
    assert body["detail"]["message"] == "Граф невалиден"
    assert body["detail"]["errors"]
    assert "code" not in body["detail"]

    invalid_query = client.get(f"/api/projects/{pid}/runs?limit=0")
    assert invalid_query.status_code == 422
    body = invalid_query.json()
    assert body["code"] == "VALIDATION_ERROR"
    assert isinstance(body["detail"], list) and body["detail"]

    def error_500(request):
        raise HTTPException(500, "Сбой обработчика")

    def error_crash(request):
        raise RuntimeError("unexpected crash")

    app.router.routes.insert(0, Route("/api/_error_test_crash", error_crash))
    app.router.routes.insert(0, Route("/api/_error_test_500", error_500))

    error_500_resp = client.get("/api/_error_test_500")
    assert error_500_resp.status_code == 500
    assert error_500_resp.json() == {"detail": "Сбой обработчика", "code": "INTERNAL_ERROR"}

    crash_client = TestClient(app, raise_server_exceptions=False)
    crash_resp = crash_client.get("/api/_error_test_crash")
    assert crash_resp.status_code == 500
    assert crash_resp.json()["code"] == "INTERNAL_ERROR"
    assert "unexpected crash" not in crash_resp.text
