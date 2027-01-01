from __future__ import annotations

import base64
import subprocess
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mlstudio.main import create_app
from mlstudio.remote import (
    RemoteError,
    SshTransport,
    safe_remote_path,
    validate_filename,
    validate_host_fields,
)
from mlstudio.storage import Store

BOOTSTRAP = "host-runs-bootstrap-token-123"
PASS = "very-long-password-123"


def _host_key(tmp_path: Path) -> Path:
    key = tmp_path / "id_ed25519"
    key.write_text("key", encoding="utf-8")
    key.chmod(0o600)
    return key


def _create_host(client: TestClient, key: Path, headers: dict[str, str] | None = None, **extra):
    body = {
        "name": "GPU trainer",
        "host": "gpu.example.org",
        "port": 22,
        "username": "ml",
        "identity_file": str(key),
        "remote_dir": "/srv/mlstudio",
        "description": "training box",
        **extra,
    }
    return client.post("/api/hosts", json=body, headers=headers or {})


def _fake_remote(state: dict[str, str], calls: list[list[str]] | None = None):
    def fake_run(args, **kwargs):
        if calls is not None:
            calls.append(args)
        assert kwargs.get("shell") in (None, False)
        if args[0] == "scp":
            # download goes remote -> local (last arg is local path)
            if len(args) >= 2 and str(args[-2]).startswith("ml@gpu.example.org:"):
                Path(args[-1]).write_bytes(b"remote-data")
            return subprocess.CompletedProcess(args, 0, "", "")
        remote = args[args.index("--") + 1:]
        if remote[0] == "ls":
            return subprocess.CompletedProcess(args, 0, "model.joblib\n../evil\nreport.txt\n", "")
        if remote[0] == "python3":
            mode = state.get("mode", "ok")
            if mode == "timeout":
                raise subprocess.TimeoutExpired(args, timeout=kwargs.get("timeout") or 300)
            if mode == "fail":
                return subprocess.CompletedProcess(args, 1, "", "boom\n")
            return subprocess.CompletedProcess(args, 0, "trained ok SECRET_STDOUT\n", "")
        if remote[0] == "rm":
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(f"unexpected command: {args}")

    return fake_run


def test_host_run_history_timeout_cancel_delete_cleanup_and_files(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MLSTUDIO_AUTH_REQUIRED", "0")
    monkeypatch.setenv("MLSTUDIO_HOST_RUN_HISTORY_LIMIT", "2")
    store = Store(tmp_path / "data")
    (store.data_dir / "known_hosts").write_text("gpu.example.org ssh-ed25519 AAAA\n", encoding="utf-8")
    key = _host_key(tmp_path)
    client = TestClient(create_app(store))
    created = _create_host(client, key)
    assert created.status_code == 200, created.text
    host_id = created.json()["id"]

    state: dict[str, str] = {"mode": "ok"}
    calls: list[list[str]] = []
    monkeypatch.setattr("mlstudio.remote.subprocess.run", _fake_remote(state, calls))

    # files listing.. and download use only validated names inside remote_dir
    files = client.get(f"/api/hosts/{host_id}/files")
    assert files.status_code == 200 and files.json() == ["model.joblib", "report.txt"]
    downloaded = client.get(f"/api/hosts/{host_id}/files/report.txt")
    assert downloaded.status_code == 200 and downloaded.content == b"remote-data"
    secret_content = b"TOP-SECRET-FILE-CONTENT-987"
    uploaded = client.post(
        f"/api/hosts/{host_id}/files",
        json={"filename": "secret.txt", "content_base64": base64.b64encode(secret_content).decode()},
    )
    assert uploaded.status_code == 200, uploaded.text
    for bad in ("../escape.txt", "/etc/passwd", "dir/file.txt", ".."):
        rejected = client.post(
            f"/api/hosts/{host_id}/files",
            json={"filename": bad, "content_base64": ""},
        )
        assert rejected.status_code == 400
    for bad_path in ("..%2Fsecret.txt", "%2e%2e%2fetc%2fpasswd", "%2Fetc%2Fpasswd"):
        assert client.get(f"/api/hosts/{host_id}/files/{bad_path}").status_code in (400, 404)

    # successful synchronous remote run persists a history row
    ran = client.post(
        f"/api/hosts/{host_id}/run-script",
        json={"project_id": "demo", "timeout_seconds": 60},
    )
    assert ran.status_code == 200, ran.text
    body = ran.json()
    first_run_id = body["run_id"]
    assert body["exit_code"] == 0 and "trained ok" in body["stdout"]
    assert body["status"] == "success"
    assert body["script"]
    assert calls[-3][0] == "scp" and calls[-2][0] == "ssh" and calls[-1][0] == "ssh"
    cleanup_remote = calls[-1][calls[-1].index("--") + 1:]
    assert cleanup_remote[:2] == ["rm", "-f"] and cleanup_remote[-1].endswith(body["script"])
    runs = client.get(f"/api/hosts/{host_id}/runs")
    assert runs.status_code == 200 and len(runs.json()) == 1
    row = runs.json()[0]
    assert row["id"] == first_run_id and row["status"] == "success"
    assert row["stdout"].startswith("trained ok") and row["exit_code"] == 0
    assert row["timeout_seconds"] == 60 and row["project_id"] == "demo"
    assert row["filename"] == body["script"]
    assert row["started_at"] and row["finished_at"]

    # timeout is captured as status=timeout, exit_code=124
    state["mode"] = "timeout"
    timed_out = client.post(
        f"/api/hosts/{host_id}/run-script",
        json={"project_id": "demo", "timeout_seconds": 30},
    )
    assert timed_out.status_code == 200, timed_out.text
    timeout_body = timed_out.json()
    assert timeout_body["exit_code"] == 124 and "превысила" in timeout_body["stderr"]
    assert timeout_body["status"] == "timeout"
    runs = client.get(f"/api/hosts/{host_id}/runs").json()
    assert len(runs) == 2 and runs[0]["status"] == "timeout"
    assert runs[0]["exit_code"] == 124 and "превысила" in runs[0]["stderr"]

    # history limit trims the oldest finished row
    state["mode"] = "ok"
    third = client.post(
        f"/api/hosts/{host_id}/run-script",
        json={"project_id": "demo", "timeout_seconds": 45},
    )
    assert third.status_code == 200, third.text
    third_id = third.json()["run_id"]
    runs = client.get(f"/api/hosts/{host_id}/runs").json()
    assert len(runs) == 2
    assert third_id in {r["id"] for r in runs}
    assert first_run_id not in {r["id"] for r in runs}

    # deleting a history row is audited and idempotently 404 afterwards
    deleted = client.delete(f"/api/hosts/{host_id}/runs/{third_id}")
    assert deleted.status_code == 200 and deleted.json() == {"ok": True}
    assert client.delete(f"/api/hosts/{host_id}/runs/{third_id}").status_code == 404

    # cancel active run and reject a repeated cancel
    active = store.create_host_run(host_id, "demo", "local", "active.py", 60)
    cancelled = client.post(f"/api/hosts/{host_id}/runs/{active['id']}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["run"]["status"] == "cancelled"
    assert client.post(f"/api/hosts/{host_id}/runs/{active['id']}/cancel").status_code == 409
    assert client.post(f"/api/hosts/{host_id}/runs/missing/cancel").status_code == 404
    assert client.delete(f"/api/hosts/{host_id}/runs/missing").status_code == 404

    audit = store.list_audit(500)
    actions = {e["action"] for e in audit}
    assert {"host.remote_run", "host.run_deleted", "host.run_cancelled"} <= actions
    remote_events = [e for e in audit if e["action"] == "host.remote_run"]
    assert any(first_run_id in (e["detail"] or "") for e in remote_events)
    assert any(third_id in (e["detail"] or "") for e in remote_events)
    upload_b64 = base64.b64encode(secret_content).decode()
    dump = str(audit)
    for secret in (secret_content.decode(), upload_b64, "SECRET_STDOUT", "remote-data"):
        assert secret not in dump
    assert client.delete(f"/api/hosts/{host_id}").status_code == 200
    assert store.list_host_runs(host_id) == []


def test_cancel_signals_running_remote_script(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MLSTUDIO_AUTH_REQUIRED", "0")
    store = Store(tmp_path / "data")
    (store.data_dir / "known_hosts").write_text("gpu.example.org ssh-ed25519 AAAA\n", encoding="utf-8")
    key = _host_key(tmp_path)
    client = TestClient(create_app(store))
    host_id = _create_host(client, key).json()["id"]
    monkeypatch.setattr("mlstudio.remote.subprocess.run", _fake_remote({"mode": "ok"}))
    started = threading.Event()
    release = threading.Event()

    def slow_run(self, filename, args=None, timeout=300):
        started.set()
        assert release.wait(5)
        return {"exit_code": 0, "stdout": "late output", "stderr": "", "duration_seconds": 0.1}

    monkeypatch.setattr(SshTransport, "run_python_file", slow_run)
    result: dict[str, object] = {}

    def do_run() -> None:
        response = client.post(
            f"/api/hosts/{host_id}/run-script",
            json={"project_id": "demo", "timeout_seconds": 60},
        )
        result["status"] = response.status_code
        result["body"] = response.json()

    read_client = TestClient(create_app(store))
    thread = threading.Thread(target=do_run, daemon=True)
    thread.start()
    assert started.wait(5)
    runs: list[dict[str, object]] = []
    for _ in range(100):
        runs = read_client.get(f"/api/hosts/{host_id}/runs").json()
        if runs:
            break
        time.sleep(0.01)
    assert runs and runs[0]["status"] == "running"
    run_id = str(runs[0]["id"])
    cancel_client = TestClient(create_app(store))
    cancelled = cancel_client.post(f"/api/hosts/{host_id}/runs/{run_id}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["run"]["status"] == "cancelled"
    release.set()
    thread.join(5)
    assert not thread.is_alive()
    assert result["status"] == 200
    assert (result["body"] or {}).get("status") == "cancelled"  # type: ignore[union-attr]
    row = store.get_host_run(run_id)
    assert row is not None and row["status"] == "cancelled"
    assert any(e["action"] == "host.run_cancelled" for e in store.list_audit(200))


def test_host_run_permissions_by_team_role(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MLSTUDIO_AUTH_REQUIRED", "1")
    monkeypatch.setenv("MLSTUDIO_BOOTSTRAP_TOKEN", BOOTSTRAP)
    store = Store(tmp_path / "data")
    (store.data_dir / "known_hosts").write_text("gpu.example.org ssh-ed25519 AAAA\n", encoding="utf-8")
    key = _host_key(tmp_path)
    admin = TestClient(create_app(store))
    setup = admin.post(
        "/api/auth/setup",
        json={"username": "root", "password": PASS, "bootstrap_token": BOOTSTRAP},
    )
    assert setup.status_code == 200, setup.text
    ah = {"X-CSRF-Token": setup.json()["csrf_token"]}
    alpha = admin.post("/api/teams", json={"name": "Alpha"}, headers=ah).json()["id"]
    beta = admin.post("/api/teams", json={"name": "Beta"}, headers=ah).json()["id"]
    for username, team, role in (
        ("alpha_ed", alpha, "editor"),
        ("alpha_view", alpha, "viewer"),
        ("beta_ed", beta, "editor"),
    ):
        response = admin.post(
            "/api/users",
            json={
                "username": username,
                "password": PASS,
                "role": "member",
                "team_id": team,
                "team_role": role,
            },
            headers=ah,
        )
        assert response.status_code == 200, response.text
    host = _create_host(admin, key, headers=ah, name="Alpha GPU", team_id=alpha)
    assert host.status_code == 200, host.text
    host_id = host.json()["id"]
    run = store.create_host_run(host_id, "demo", "usr_x", "script.py", 60)

    def login(username: str) -> tuple[TestClient, dict[str, str]]:
        client = TestClient(create_app(store))
        response = client.post("/api/auth/login", json={"username": username, "password": PASS})
        assert response.status_code == 200, response.text
        return client, {"X-CSRF-Token": response.json()["csrf_token"]}

    editor, eh = login("alpha_ed")
    viewer, vh = login("alpha_view")
    outsider, oh = login("beta_ed")

    beta_project = outsider.post(
        "/api/projects", json={"name": "Beta project", "team_id": beta}, headers=oh
    )
    assert beta_project.status_code == 200, beta_project.text
    cross_team = editor.post(
        f"/api/hosts/{host_id}/run-script",
        json={"project_id": beta_project.json()["project"]["id"], "timeout_seconds": 60},
        headers=eh,
    )
    assert cross_team.status_code == 403
    viewer_hosts = viewer.get("/api/hosts").json()
    assert viewer_hosts and "identity_file" not in viewer_hosts[0]
    assert editor.get("/api/hosts").json()[0]["identity_file"]
    assert editor.get(f"/api/hosts/{host_id}/runs").status_code == 200
    assert viewer.get(f"/api/hosts/{host_id}/runs").status_code == 200
    assert outsider.get(f"/api/hosts/{host_id}/runs").status_code == 403
    assert outsider.post(f"/api/hosts/{host_id}/runs/{run['id']}/cancel", headers=oh).status_code == 403
    assert outsider.delete(f"/api/hosts/{host_id}/runs/{run['id']}", headers=oh).status_code == 403
    assert viewer.post(f"/api/hosts/{host_id}/runs/{run['id']}/cancel", headers=vh).status_code == 403
    assert viewer.delete(f"/api/hosts/{host_id}/runs/{run['id']}", headers=vh).status_code == 403
    cancelled = editor.post(f"/api/hosts/{host_id}/runs/{run['id']}/cancel", headers=eh)
    assert cancelled.status_code == 200, cancelled.text
    deleted = editor.delete(f"/api/hosts/{host_id}/runs/{run['id']}", headers=eh)
    assert deleted.status_code == 200, deleted.text
    audit = store.list_audit(300)
    assert any(e["action"] == "host.run_cancelled" and e["actor"] == "alpha_ed" for e in audit)
    assert any(e["action"] == "host.run_deleted" and e["actor"] == "alpha_ed" for e in audit)
    assert any(e["action"] == "auth.permission_denied" for e in audit)


def test_remote_path_validation_and_known_hosts_are_strict(tmp_path: Path, monkeypatch):
    key = _host_key(tmp_path)
    base = {
        "name": "Trainer",
        "host": "gpu.example.org",
        "port": 22,
        "username": "ml",
        "identity_file": str(key),
        "remote_dir": "/srv/mlstudio",
    }
    for bad_dir in ("/srv/../etc", "/srv/ml;rm", "srv/mlstudio", "/srv/ml dir", ""):
        with pytest.raises(RemoteError):
            validate_host_fields({**base, "remote_dir": bad_dir})
    for bad_name in ("../secret", "/etc/passwd", "a/b", "a\\b", ".hidden", "-rf", "..", "a b"):
        with pytest.raises(RemoteError):
            validate_filename(bad_name)
    assert validate_filename(" report.csv ") == "report.csv"
    assert safe_remote_path("/srv/mlstudio", "report.csv") == "/srv/mlstudio/report.csv"
    with pytest.raises(RemoteError):
        safe_remote_path("/srv/../etc", "report.csv")

    kh = tmp_path / "known_hosts"
    kh.write_text("gpu.example.org ssh-ed25519 AAAA\n", encoding="utf-8")
    host = {
        "host": "gpu.example.org",
        "port": 22,
        "username": "ml",
        "identity_file": str(key),
        "remote_dir": "/srv/mlstudio",
    }
    tampered = SshTransport({**host, "remote_dir": "/srv/../etc"}, known_hosts=kh)
    monkeypatch.setattr(
        "mlstudio.remote.subprocess.run",
        lambda *a, **k: pytest.fail("SSH must not run with an unsafe remote_dir"),
    )
    for action in (
        lambda: tampered.list_files(),
        lambda: tampered.upload_file(tmp_path / "local.txt", "file.txt"),
        lambda: tampered.download_file("file.txt", tmp_path / "local.txt"),
        lambda: tampered.run_python_file("script.py"),
    ):
        with pytest.raises(RemoteError):
            action()

    missing = tmp_path / "missing_known_hosts"
    strict = SshTransport(host, known_hosts=missing)
    with pytest.raises(RemoteError, match="known_hosts"):
        strict.test()
    assert not missing.exists()

    args = SshTransport(host, known_hosts=kh).ssh_args(["python3", "/srv/mlstudio/script.py"])
    assert "StrictHostKeyChecking=yes" in args
    assert "StrictHostKeyChecking=no" not in args
    assert "UserKnownHostsFile=" + str(kh) in args
    assert "accept-new" not in " ".join(args)
    assert args[-3:] == ["--", "python3", "/srv/mlstudio/script.py"]
