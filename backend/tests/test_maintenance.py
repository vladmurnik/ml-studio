from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from mlstudio import maintenance
from mlstudio.main import create_app
from mlstudio.maintenance import run_cleanup
from mlstudio.storage import Store, now_iso
from mlstudio.storage import safe_path_component

BOOTSTRAP = "maintenance-bootstrap-token-12345"
PASS = "very-long-password-123"


def _old_iso(days: int = 60) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")


def _create_run(
    store: Store,
    *,
    status: str,
    created_at: str,
    finished_at: str | None = None,
    fingerprints: dict[str, str] | None = None,
) -> dict:
    graph = {"nodes": [{"id": node_id} for node_id in (fingerprints or {})], "edges": []}
    run = store.create_run("demo", graph)
    fields: dict = {"status": status, "created_at": created_at}
    if finished_at is not None:
        fields["finished_at"] = finished_at
    store.update_run(run["id"], **fields)
    node_status = "success" if status in ("success", "failed", "cancelled") else status
    for node_id, fingerprint in (fingerprints or {}).items():
        store.update_run_node(run["id"], node_id, status=node_status, fingerprint=fingerprint)
    return run


def _cache_entry(store: Store, fingerprint: str, payload: bytes) -> Path:
    directory = store.cache_dir(fingerprint)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "out.bin").write_bytes(payload)
    return directory


def test_cleanup_deletes_expired_runs_cache_and_caps_logs(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MLSTUDIO_RUN_RETENTION_DAYS", "30")
    monkeypatch.setenv("MLSTUDIO_CACHE_MAX_GB", "10")
    monkeypatch.setenv("MLSTUDIO_MAX_LOG_BYTES", "100")
    store = Store(tmp_path / "data")

    old_run = _create_run(
        store,
        status="success",
        created_at=_old_iso(),
        finished_at=_old_iso(),
        fingerprints={"n1": "oldfp"},
    )
    store.add_run_metrics(old_run["id"], "demo", "n1", {"accuracy": 0.9})
    recent_run = _create_run(
        store,
        status="success",
        created_at=now_iso(),
        finished_at=now_iso(),
        fingerprints={"n1": "keepfp"},
    )
    queued_run = _create_run(store, status="queued", created_at=_old_iso())
    running_run = _create_run(
        store,
        status="running",
        created_at=_old_iso(),
        fingerprints={"n1": "activefp"},
    )

    old_cache = _cache_entry(store, "oldfp", b"old" * 10)
    orphan_cache = _cache_entry(store, "orphan_fp", b"orphan" * 5)
    keep_cache = _cache_entry(store, "keepfp", b"keep" * 10)
    active_cache = _cache_entry(store, "activefp", b"active" * 5)
    loose_cache = store.cache_root / "loose.bin"
    loose_cache.write_bytes(b"loose" * 4)

    old_log = store.run_dir(old_run["id"]) / "worker.log"
    old_log.write_bytes(b"old" * 500)
    recent_log = store.run_dir(recent_run["id"]) / "worker.log"
    recent_content = b"r" * 300 + b"RECENT-TAIL"
    recent_log.write_bytes(recent_content)
    active_log = store.run_dir(running_run["id"]) / "worker.log"
    active_content = b"a" * 150 + b"ACTIVE-TAIL"
    active_log.write_bytes(active_content)

    expected_cache_bytes = len(b"old" * 10) + len(b"orphan" * 5) + len(b"loose" * 4)
    expected_log_bytes = (len(recent_content) - 100) + (len(active_content) - 100)

    stats = run_cleanup(store)

    assert stats["dry_run"] is False
    assert stats["runs_deleted"] == 1
    assert stats["run_ids"] == [old_run["id"]]
    assert stats["cache_dirs_deleted"] == 2
    assert stats["cache_files_deleted"] == 3
    assert stats["cache_bytes_freed"] == expected_cache_bytes
    assert stats["logs_truncated"] == 2
    assert stats["log_bytes_freed"] == expected_log_bytes
    assert stats["bytes_freed"] == expected_cache_bytes + expected_log_bytes

    # Old finished run and its rows/dir are gone; recent and active runs remain.
    assert store.get_run(old_run["id"]) is None
    assert not old_cache.exists()
    assert not orphan_cache.exists()
    assert not loose_cache.exists()
    assert store.get_run(recent_run["id"]) is not None
    assert store.get_run(queued_run["id"]) is not None
    assert store.get_run(running_run["id"]) is not None
    assert keep_cache.is_dir()
    assert active_cache.is_dir()
    with store.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM run_nodes WHERE run_id = ?", (old_run["id"],)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM run_metrics WHERE run_id = ?", (old_run["id"],)).fetchone()[0] == 0
    assert not (store.runs_root / safe_path_component(old_run["id"])).exists()

    # Logs are capped to their last MLSTUDIO_MAX_LOG_BYTES bytes.
    assert recent_log.stat().st_size == 100
    assert recent_log.read_bytes() == recent_content[-100:]
    assert active_log.stat().st_size == 100
    assert active_log.read_bytes() == active_content[-100:]

    events = [event for event in store.list_audit(200) if event["action"] == "maintenance.cleanup"]
    assert len(events) == 1
    assert events[0]["actor"] == "maintenance"
    detail = json.loads(events[0]["detail"])
    assert detail["runs"] == stats["runs_deleted"]
    assert detail["files"] == stats["cache_files_deleted"]
    assert detail["bytes"] == stats["bytes_freed"]
    assert detail["logs"] == stats["logs_truncated"]

    # CLI dry-run performs no changes and does not add another cleanup audit.
    assert maintenance.main(["cleanup", "--dry-run"]) == 0
    assert len([event for event in store.list_audit(200) if event["action"] == "maintenance.cleanup"]) == 1


def test_cleanup_enforces_cache_size_limit_and_dry_run(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MLSTUDIO_RUN_RETENTION_DAYS", "30")
    monkeypatch.setenv("MLSTUDIO_CACHE_MAX_GB", "0.000001")
    monkeypatch.setenv("MLSTUDIO_MAX_LOG_BYTES", "1000000")
    store = Store(tmp_path / "data")
    _create_run(
        store,
        status="success",
        created_at=now_iso(),
        finished_at=now_iso(),
        fingerprints={"n1": "oldfp", "n2": "newfp"},
    )
    old_cache = _cache_entry(store, "oldfp", b"x" * 600)
    new_cache = _cache_entry(store, "newfp", b"y" * 600)
    past = datetime.now(timezone.utc).timestamp() - 1000
    os.utime(old_cache / "out.bin", (past, past))

    preview = run_cleanup(store, dry_run=True)
    assert preview["dry_run"] is True
    assert preview["cache_dirs_deleted"] == 1
    assert preview["cache_bytes_freed"] == 600
    assert old_cache.exists() and new_cache.exists()
    assert [e for e in store.list_audit(200) if e["action"] == "maintenance.cleanup"] == []

    actual = run_cleanup(store)
    assert actual["cache_dirs_deleted"] == 1
    assert actual["cache_bytes_freed"] == 600
    assert not old_cache.exists()
    assert new_cache.is_dir()
    assert len([e for e in store.list_audit(200) if e["action"] == "maintenance.cleanup"]) == 1


def test_maintenance_endpoint_admin_only_and_dry_run(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MLSTUDIO_AUTH_REQUIRED", "1")
    monkeypatch.setenv("MLSTUDIO_BOOTSTRAP_TOKEN", BOOTSTRAP)
    monkeypatch.setenv("MLSTUDIO_RUN_RETENTION_DAYS", "7")
    monkeypatch.setenv("MLSTUDIO_CACHE_MAX_GB", "10")
    monkeypatch.setenv("MLSTUDIO_MAX_LOG_BYTES", "100")
    store = Store(tmp_path / "data")
    admin = TestClient(create_app(store))
    setup = admin.post(
        "/api/auth/setup",
        json={"username": "root", "password": PASS, "bootstrap_token": BOOTSTRAP},
    )
    assert setup.status_code == 200, setup.text
    admin_headers = {"X-CSRF-Token": setup.json()["csrf_token"]}
    created = admin.post(
        "/api/users",
        json={"username": "member1", "password": PASS, "role": "member", "team_role": "editor"},
        headers=admin_headers,
    )
    assert created.status_code == 200, created.text

    old_run = _create_run(store, status="success", created_at=_old_iso(), finished_at=_old_iso())

    member = TestClient(create_app(store))
    login = member.post("/api/auth/login", json={"username": "member1", "password": PASS})
    assert login.status_code == 200, login.text
    member_headers = {"X-CSRF-Token": login.json()["csrf_token"]}
    forbidden = member.post("/api/maintenance/cleanup", headers=member_headers)
    assert forbidden.status_code == 403
    assert store.get_run(old_run["id"]) is not None

    preview = admin.post(
        "/api/maintenance/cleanup",
        params={"dry_run": "true"},
        headers=admin_headers,
    )
    assert preview.status_code == 200, preview.text
    preview_body = preview.json()
    assert preview_body["dry_run"] is True
    assert preview_body["runs_deleted"] == 1
    assert store.get_run(old_run["id"]) is not None

    response = admin.post("/api/maintenance/cleanup", headers=admin_headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["dry_run"] is False
    assert body["runs_deleted"] == 1
    assert store.get_run(old_run["id"]) is None
    events = [event for event in store.list_audit(300) if event["action"] == "maintenance.cleanup"]
    assert len(events) == 1
    assert events[0]["actor"] == "maintenance"
