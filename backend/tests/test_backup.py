from __future__ import annotations

import io
import json
import shutil
import tarfile
from pathlib import Path

import joblib
import pytest
from fastapi.testclient import TestClient

from mlstudio import backup
from mlstudio.auth import hash_password, verify_password
from mlstudio.backup import BackupError, restore_backup
from mlstudio.main import create_app
from mlstudio.storage import Store

BOOTSTRAP = "backup-bootstrap-token-12345"
PASS = "correct-horse-battery"


def _prepare_data(tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "data"
    monkeypatch.setenv("MLSTUDIO_DATA_DIR", str(data_dir))
    store = Store()
    store.create_user("alice", hash_password(PASS), role="admin")
    project = store.create_project("Backup project", {"nodes": [], "edges": []}, project_id="p_backup")
    payload = {"model": "test", "weights": [1, 2, 3]}
    model_path = store.artifacts_root / "models" / "model_test.joblib"
    joblib.dump(payload, model_path)
    Path(str(model_path) + ".meta.json").write_text(json.dumps({"ok": True}), encoding="utf-8")
    model = store.add_model(
        {
            "id": "model_test",
            "project_id": project["id"],
            "name": "Test model",
            "model_type": "Dummy",
            "task": "regression",
            "target": "y",
            "features": ["x"],
            "path": str(model_path),
        }
    )
    # Files that must never appear in a backup archive.
    (store.cache_root / "orphan").mkdir(parents=True, exist_ok=True)
    (store.cache_root / "orphan" / "data.bin").write_bytes(b"cache")
    (store.data_dir / "bootstrap_token").write_text("secret-token", encoding="utf-8")
    (store.run_dir("run_secret") / "worker.log").write_text("old log", encoding="utf-8")
    checkpoint = store.checkpoint_root / "proj" / "node" / "pin.json"
    checkpoint.parent.mkdir(parents=True, exist_ok=True)
    checkpoint.write_text(
        json.dumps({"source_fingerprint": "sf", "output_fingerprint": "of"}),
        encoding="utf-8",
    )
    return store, data_dir, project, model, payload, checkpoint


def test_backup_create_and_restore(tmp_path: Path, monkeypatch):
    store, data_dir, project, model, payload, checkpoint = _prepare_data(tmp_path, monkeypatch)

    archive = tmp_path / "backups" / "mlstudio-test.tar.gz"
    assert backup.main(["create", "--out", str(archive)]) == 0
    assert archive.is_file()

    with tarfile.open(archive, "r:gz") as tar:
        names = tar.getnames()
        manifest = json.loads(tar.extractfile("manifest.json").read().decode("utf-8"))
    assert "app.db" in names
    assert "manifest.json" in names
    assert "artifacts/models/model_test.joblib" in names
    assert "artifacts/models/model_test.joblib.meta.json" in names
    assert not any(name.startswith("cache/") or name == "cache" for name in names)
    assert not any(name.startswith("runs/") or name == "runs" for name in names)
    assert not any("bootstrap_token" in name for name in names)
    assert not any(name.startswith("checkpoints/") for name in names)
    assert manifest["format"] == "mlstudio-backup"
    assert manifest["with_checkpoints"] is False
    assert manifest["schema_version"] >= 1
    assert manifest["created_at"]
    assert "backup.create" in {event["action"] for event in store.list_audit(100)}

    cp_archive = tmp_path / "backups" / "mlstudio-checkpoints.tar.gz"
    assert backup.main(["create", "--out", str(cp_archive), "--with-checkpoints"]) == 0
    with tarfile.open(cp_archive, "r:gz") as tar:
        cp_names = tar.getnames()
        cp_manifest = json.loads(tar.extractfile("manifest.json").read().decode("utf-8"))
    assert "checkpoints/proj/node/pin.json" in cp_names
    assert cp_manifest["with_checkpoints"] is True

    shutil.rmtree(data_dir)
    sentinel = data_dir / "cache" / "keep.txt"
    sentinel.parent.mkdir(parents=True, exist_ok=True)
    sentinel.write_text("keep", encoding="utf-8")

    assert backup.main(["restore", str(cp_archive)]) == 0

    restored = Store()
    assert restored.count_users() == 1
    user = restored.get_user_by_username("alice", include_hash=True)
    assert user is not None and verify_password(PASS, user["password_hash"])
    restored_project = restored.get_project(project["id"])
    assert restored_project is not None and restored_project["name"] == "Backup project"
    restored_model = restored.get_model(model["id"])
    assert restored_model is not None and restored_model["name"] == "Test model"
    assert Path(restored_model["path"]).is_file()
    assert joblib.load(restored_model["path"]) == payload
    assert (restored.artifacts_root / "models" / "model_test.joblib.meta.json").is_file()
    assert (restored.checkpoint_root / "proj" / "node" / "pin.json").is_file()
    assert sentinel.read_text(encoding="utf-8") == "keep"
    assert not (data_dir / "bootstrap_token").exists()
    restored_actions = {event["action"] for event in restored.list_audit(200)}
    assert {"backup.create", "backup.restore"} <= restored_actions

    monkeypatch.setenv("MLSTUDIO_AUTH_REQUIRED", "1")
    client = TestClient(create_app(restored))
    login = client.post("/api/auth/login", json={"username": "alice", "password": PASS})
    assert login.status_code == 200, login.text


def test_restore_rejects_malicious_archive_paths(tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("MLSTUDIO_DATA_DIR", str(data_dir))
    original = data_dir / "app.db"
    original.write_bytes(b"original")

    bad = tmp_path / "bad.tar.gz"
    with tarfile.open(bad, "w:gz") as tar:
        payload = b"escaped"
        info = tarfile.TarInfo("../escaped.txt")
        info.size = len(payload)
        tar.addfile(info, io.BytesIO(payload))
        manifest = b"{}"
        info = tarfile.TarInfo("manifest.json")
        info.size = len(manifest)
        tar.addfile(info, io.BytesIO(manifest))

    assert backup.main(["restore", str(bad)]) == 1
    assert not (tmp_path / "escaped.txt").exists()
    assert original.read_bytes() == b"original"
    with pytest.raises(BackupError):
        restore_backup(bad, data_dir=data_dir)
