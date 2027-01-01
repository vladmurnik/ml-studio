from __future__ import annotations

import base64
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mlstudio.main import create_app
from mlstudio.remote import RemoteError, SshTransport, validate_filename, validate_host_fields
from mlstudio.storage import Store


def test_host_validation_blocks_injection_and_bad_keys(tmp_path: Path):
    key = tmp_path / "id_ed25519"
    key.write_text("dummy")
    key.chmod(0o644)
    base = {
        "name": "Trainer",
        "host": "gpu.example.org",
        "port": 22,
        "username": "ml",
        "identity_file": str(key),
        "remote_dir": "/srv/mlstudio/runs",
        "description": "",
    }
    with pytest.raises(RemoteError, match="ключ"):
        validate_host_fields(base)
    key.chmod(0o600)
    ok = validate_host_fields(base)
    assert ok["host"] == "gpu.example.org"
    for bad in ("-oProxyCommand=calc", "host; rm -rf /", "host name"):
        with pytest.raises(RemoteError):
            validate_host_fields({**base, "host": bad})
    with pytest.raises(RemoteError):
        validate_host_fields({**base, "remote_dir": "/srv/ml;rm"})
    with pytest.raises(RemoteError):
        validate_host_fields({**base, "username": "root$(id)"})
    for bad in ("../secret", "a/b", ".hidden", "-rf", "a b"):
        with pytest.raises(RemoteError):
            validate_filename(bad)


def test_ssh_transport_uses_strict_host_key_and_argument_lists(tmp_path: Path):
    kh = tmp_path / "known_hosts"
    kh.write_text("gpu.example.org ssh-ed25519 AAAA\n")
    key = tmp_path / "id"
    key.write_text("k")
    key.chmod(0o600)
    host = {
        "host": "gpu.example.org",
        "port": 2222,
        "username": "ml",
        "identity_file": str(key),
        "remote_dir": "/srv/data",
    }
    tr = SshTransport(host, known_hosts=kh)
    args = tr.ssh_args(["python3", "/srv/data/script.py"])
    assert args[0] == "ssh"
    assert "BatchMode=yes" in args and "StrictHostKeyChecking=yes" in args
    assert f"UserKnownHostsFile={kh}" in args
    assert args[-3:] == ["--", "python3", "/srv/data/script.py"]
    assert "ml@gpu.example.org" in args
    scp = tr.scp_args("upload", "/tmp/local.py", "/srv/data/local.py")
    assert scp[0] == "scp" and scp[1] == "-q" and scp[-1] == "ml@gpu.example.org:/srv/data/local.py"
    missing = SshTransport(host, known_hosts=tmp_path / "missing")
    with pytest.raises(RemoteError, match="known_hosts"):
        missing.test()


def test_hosts_api_crud_and_safe_file_exchange_and_remote_run(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MLSTUDIO_AUTH_REQUIRED", "0")
    store = Store(tmp_path / "data")
    (store.data_dir / "known_hosts").write_text("gpu.example.org ssh-ed25519 AAAA\n")
    key = tmp_path / "id"
    key.write_text("k")
    key.chmod(0o600)
    client = TestClient(create_app(store))
    host_body = {
        "name": "GPU trainer",
        "host": "gpu.example.org",
        "port": 22,
        "username": "ml",
        "identity_file": str(key),
        "remote_dir": "/srv/mlstudio",
        "description": "training box",
    }
    bad = client.post("/api/hosts", json={**host_body, "host": "-oProxyCommand=x"})
    assert bad.status_code == 400
    created = client.post("/api/hosts", json=host_body)
    assert created.status_code == 200, created.text
    host_id = created.json()["id"]
    assert client.get("/api/hosts").json()[0]["name"] == "GPU trainer"

    calls: list[list[str]] = []

    def fake_run(args, **kwargs):
        calls.append(args)
        assert kwargs.get("shell") in (None, False)
        if args[0] == "scp":
            if args[-2].startswith("ml@gpu.example.org:") and args[-1].endswith(("download_",)) is False:
                # download goes remote -> local (last arg is local path)
                Path(args[-1]).write_bytes(b"remote-data")
            return subprocess.CompletedProcess(args, 0, "", "")
        remote = args[args.index("--") + 1:]
        if remote[0] == "ls":
            return subprocess.CompletedProcess(args, 0, "model.joblib\n../evil\nreport.txt\n", "")
        if remote[0] == "python3":
            return subprocess.CompletedProcess(args, 0, "trained ok\n", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr("mlstudio.remote.subprocess.run", fake_run)
    tested = client.post(f"/api/hosts/{host_id}/test")
    assert tested.status_code == 200 and tested.json()["ok"] is True
    assert calls[-1][0] == "ssh" and "--" in calls[-1]

    uploaded = client.post(
        f"/api/hosts/{host_id}/files",
        json={"filename": "dataset.csv", "content_base64": base64.b64encode(b"a,b\n1,2\n").decode()},
    )
    assert uploaded.status_code == 200 and uploaded.json()["size"] == 8
    assert calls[-1][0] == "scp" and calls[-1][-1] == "ml@gpu.example.org:/srv/mlstudio/dataset.csv"
    assert client.post(f"/api/hosts/{host_id}/files", json={"filename": "../x", "content_base64": ""}).status_code == 400
    files = client.get(f"/api/hosts/{host_id}/files")
    assert files.status_code == 200 and files.json() == ["model.joblib", "report.txt"]
    downloaded = client.get(f"/api/hosts/{host_id}/files/report.txt")
    assert downloaded.status_code == 200 and downloaded.content == b"remote-data"
    assert client.get(f"/api/hosts/{host_id}/files/..%2Fetc").status_code in (400, 404)

    ran = client.post(f"/api/hosts/{host_id}/run-script", json={"project_id": "demo", "timeout_seconds": 60})
    assert ran.status_code == 200, ran.text
    body = ran.json()
    assert body["exit_code"] == 0 and "trained ok" in body["stdout"]
    assert calls[-3][0] == "scp" and calls[-2][0] == "ssh" and calls[-1][0] == "ssh"
    remote_cmd = calls[-2][calls[-2].index("--") + 1:]
    assert remote_cmd[0] == "python3" and remote_cmd[1].startswith("/srv/mlstudio/mlstudio_")
    assert body["script"] == remote_cmd[1].split("/")[-1]
    cleanup_cmd = calls[-1][calls[-1].index("--") + 1:]
    assert cleanup_cmd[0] == "rm" and cleanup_cmd[-1].endswith(body["script"])
    assert client.post(f"/api/hosts/{host_id}/run-script", json={"project_id": "demo", "timeout_seconds": 5}).status_code == 400

    assert client.put(f"/api/hosts/{host_id}", json={**host_body, "name": "GPU 2"}).json()["name"] == "GPU 2"
    assert client.delete(f"/api/hosts/{host_id}").status_code == 200
    assert client.get("/api/hosts").json() == []


def test_hosts_are_scoped_to_team_roles(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MLSTUDIO_AUTH_REQUIRED", "1")
    monkeypatch.setenv("MLSTUDIO_BOOTSTRAP_TOKEN", "host-scope-bootstrap-token")
    store = Store(tmp_path / "data")
    (store.data_dir / "known_hosts").write_text("gpu.example.org ssh-ed25519 AAAA\n")
    key = tmp_path / "id"
    key.write_text("k")
    key.chmod(0o600)
    admin = TestClient(create_app(store))
    setup = admin.post(
        "/api/auth/setup",
        json={"username": "root", "password": "very-long-password-123", "bootstrap_token": "host-scope-bootstrap-token"},
    )
    assert setup.status_code == 200
    ah = {"X-CSRF-Token": setup.json()["csrf_token"]}
    alpha = admin.post("/api/teams", json={"name": "Alpha"}, headers=ah).json()["id"]
    beta = admin.post("/api/teams", json={"name": "Beta"}, headers=ah).json()["id"]
    for username, team, role in (("alpha_ed", alpha, "editor"), ("alpha_view", alpha, "viewer"), ("beta_ed", beta, "editor")):
        r = admin.post(
            "/api/users",
            json={"username": username, "password": "very-long-password-123", "role": "member", "team_id": team, "team_role": role},
            headers=ah,
        )
        assert r.status_code == 200, r.text

    body = {
        "name": "Alpha GPU",
        "host": "gpu.example.org",
        "port": 22,
        "username": "ml",
        "identity_file": str(key),
        "remote_dir": "/srv/mlstudio",
        "team_id": alpha,
    }
    created = admin.post("/api/hosts", json=body, headers=ah)
    assert created.status_code == 200 and created.json()["team_id"] == alpha
    host_id = created.json()["id"]
    assert admin.post("/api/hosts", json={**body, "team_id": "no-such-team"}, headers=ah).status_code == 404

    def login(username: str) -> tuple[TestClient, dict[str, str]]:
        c = TestClient(create_app(store))
        r = c.post("/api/auth/login", json={"username": username, "password": "very-long-password-123"})
        assert r.status_code == 200
        return c, {"X-CSRF-Token": r.json()["csrf_token"]}

    alpha_ed, aeh = login("alpha_ed")
    alpha_view, avh = login("alpha_view")
    beta_ed, beh = login("beta_ed")

    assert [h["id"] for h in alpha_ed.get("/api/hosts").json()] == [host_id]
    assert alpha_ed.get("/api/hosts").json()[0]["my_role"] == "editor"
    assert alpha_ed.get("/api/hosts").json()[0]["team_name"] == "Alpha"
    assert alpha_view.get("/api/hosts").json()[0]["my_role"] == "viewer"
    assert beta_ed.get("/api/hosts").json() == []
    assert beta_ed.post(f"/api/hosts/{host_id}/test", headers=beh).status_code == 403
    assert beta_ed.get(f"/api/hosts/{host_id}/files").status_code == 403
    assert beta_ed.delete(f"/api/hosts/{host_id}", headers=beh).status_code == 403
    # viewer sees metadata, but cannot touch files or test the host
    assert alpha_view.post(f"/api/hosts/{host_id}/test", headers=avh).status_code == 403
    assert alpha_view.get(f"/api/hosts/{host_id}/files").status_code == 403
    # non-admin cannot add or edit hosts even in own team
    assert alpha_ed.post("/api/hosts", json=body, headers=aeh).status_code == 403
    assert alpha_ed.put(f"/api/hosts/{host_id}", json=body, headers=aeh).status_code == 403
