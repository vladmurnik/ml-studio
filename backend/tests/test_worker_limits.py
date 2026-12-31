from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

from fastapi.testclient import TestClient

from mlstudio.main import create_app
from mlstudio.storage import Store
from mlstudio.worker import max_log_bytes, run_timeout_seconds

SLOW_HOOK = """
import os, subprocess, sys, time
if os.environ.get("MLSTUDIO_TEST_SLOW") == "1":
    def _spawn_child():
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        with open(os.environ["MLSTUDIO_TEST_PIDFILE"], "w", encoding="utf-8") as fh:
            fh.write(f"{os.getpid()} {child.pid}")
            fh.flush()
    spawned = False
    if os.environ.get("MLSTUDIO_TEST_EARLY_CHILD") == "1":
        _spawn_child()
        spawned = True
    import mlstudio.graph as graph_module
    def _slow_validate(*args, **kwargs):
        global spawned
        if not spawned:
            _spawn_child()
            spawned = True
        time.sleep(120)
    graph_module.validate_graph = _slow_validate
"""

NOISY_HOOK = """
import sys
import mlstudio.compiler as compiler
_orig_compile_graph = compiler.compile_graph
def _noisy_compile(*args, **kwargs):
    sys.stdout.write(("log-line-" * 2000) + "\\n")
    sys.stdout.flush()
    return _orig_compile_graph(*args, **kwargs)
compiler.compile_graph = _noisy_compile
"""


def _install_hook(tmp_path: Path, monkeypatch, code: str) -> None:
    overlay = tmp_path / "site_hook"
    overlay.mkdir(exist_ok=True)
    (overlay / "sitecustomize.py").write_text(textwrap.dedent(code), encoding="utf-8")
    existing = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv("PYTHONPATH", str(overlay) + (os.pathsep + existing if existing else ""))


def _is_dead(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    except OSError:
        return True
    stat = Path(f"/proc/{pid}/stat")
    try:
        data = stat.read_text(encoding="utf-8")
        return data[data.rfind(")") + 2 : data.rfind(")") + 3] == "Z"
    except OSError:
        return True


def _wait_dead(pid: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _is_dead(pid):
            return True
        time.sleep(0.05)
    return False


def _wait_pidfile(path: Path, timeout: float = 5.0) -> tuple[int, int]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            text = path.read_text(encoding="utf-8").strip()
            if text:
                worker_pid, child_pid = text.split()
                return int(worker_pid), int(child_pid)
        time.sleep(0.05)
    raise AssertionError(f"pidfile not written: {path}")


def _wait_run(client: TestClient, run_id: str, statuses: set[str], timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    run: dict = {}
    while time.monotonic() < deadline:
        run = client.get(f"/api/runs/{run_id}").json()
        if run.get("status") in statuses:
            return run
        time.sleep(0.05)
    raise AssertionError(f"run {run_id} did not reach {statuses}: {run}")


def test_worker_env_defaults_and_dynamic_overrides(tmp_path: Path, monkeypatch):  # noqa: ARG001
    monkeypatch.delenv("MLSTUDIO_RUN_TIMEOUT_SECONDS", raising=False)
    monkeypatch.delenv("MLSTUDIO_MAX_LOG_BYTES", raising=False)
    assert run_timeout_seconds() == 3600
    assert max_log_bytes() == 5_000_000
    monkeypatch.setenv("MLSTUDIO_RUN_TIMEOUT_SECONDS", "2.5")
    monkeypatch.setenv("MLSTUDIO_MAX_LOG_BYTES", "1234")
    assert run_timeout_seconds() == 2.5
    assert max_log_bytes() == 1234


def test_run_timeout_kills_process_group_and_marks_failed(tmp_path: Path, monkeypatch):
    store = Store(tmp_path / "data")
    _install_hook(tmp_path, monkeypatch, SLOW_HOOK)
    pidfile = tmp_path / "pids.txt"
    monkeypatch.setenv("MLSTUDIO_TEST_SLOW", "1")
    monkeypatch.setenv("MLSTUDIO_TEST_EARLY_CHILD", "1")
    monkeypatch.setenv("MLSTUDIO_TEST_PIDFILE", str(pidfile))
    monkeypatch.setenv("MLSTUDIO_RUN_TIMEOUT_SECONDS", "1")
    client = TestClient(create_app(store))

    resp = client.post("/api/projects/demo/run", json={})
    assert resp.status_code == 200, resp.text
    run_id = resp.json()["run_id"]
    worker_pid, child_pid = _wait_pidfile(pidfile)

    run = _wait_run(client, run_id, {"failed"}, timeout=8)
    assert run["error"] == "Run timed out after 1 seconds"
    assert run["finished_at"]
    assert all(node["status"] == "failed" for node in run["nodes"].values())
    assert _wait_dead(worker_pid)
    assert _wait_dead(child_pid)


def test_cancel_kills_process_group_and_children(tmp_path: Path, monkeypatch):
    store = Store(tmp_path / "data")
    _install_hook(tmp_path, monkeypatch, SLOW_HOOK)
    pidfile = tmp_path / "pids.txt"
    monkeypatch.setenv("MLSTUDIO_TEST_SLOW", "1")
    monkeypatch.setenv("MLSTUDIO_TEST_EARLY_CHILD", "1")
    monkeypatch.setenv("MLSTUDIO_TEST_PIDFILE", str(pidfile))
    monkeypatch.setenv("MLSTUDIO_RUN_TIMEOUT_SECONDS", "60")
    client = TestClient(create_app(store))

    resp = client.post("/api/projects/demo/run", json={})
    assert resp.status_code == 200, resp.text
    run_id = resp.json()["run_id"]
    worker_pid, child_pid = _wait_pidfile(pidfile)
    _wait_run(client, run_id, {"running"}, timeout=5)

    cancelled = client.post(f"/api/runs/{run_id}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json() == {"ok": True, "status": "cancelled"}
    run = client.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "cancelled"
    assert run["error"] == "Остановлено пользователем"
    assert all(node["status"] == "cancelled" for node in run["nodes"].values())
    assert _wait_dead(worker_pid)
    assert _wait_dead(child_pid)


def test_worker_log_size_cap_rotates(tmp_path: Path, monkeypatch):
    store = Store(tmp_path / "data")
    _install_hook(tmp_path, monkeypatch, NOISY_HOOK)
    monkeypatch.setenv("MLSTUDIO_MAX_LOG_BYTES", "512")
    client = TestClient(create_app(store))

    resp = client.post("/api/projects/demo/run", json={})
    assert resp.status_code == 200, resp.text
    run_id = resp.json()["run_id"]
    run = _wait_run(client, run_id, {"success", "failed"}, timeout=30)
    assert run["status"] == "success", run.get("error")

    log_path = store.run_dir(run_id) / "worker.log"
    rotated = log_path.with_name(log_path.name + ".1")
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if rotated.exists() and log_path.exists():
            break
        time.sleep(0.05)
    assert rotated.exists()
    assert log_path.stat().st_size <= 512
    assert rotated.stat().st_size <= 512
    log_resp = client.get(f"/api/runs/{run_id}/log")
    assert log_resp.status_code == 200
    assert len(log_resp.content) <= 512


def test_direct_worker_enforces_timeout(tmp_path: Path, monkeypatch):
    store = Store(tmp_path / "data")
    _install_hook(tmp_path, monkeypatch, SLOW_HOOK)
    pidfile = tmp_path / "pids.txt"
    monkeypatch.setenv("MLSTUDIO_TEST_SLOW", "1")
    monkeypatch.setenv("MLSTUDIO_TEST_EARLY_CHILD", "0")
    monkeypatch.setenv("MLSTUDIO_TEST_PIDFILE", str(pidfile))
    monkeypatch.setenv("MLSTUDIO_RUN_TIMEOUT_SECONDS", "2")
    monkeypatch.setenv("MLSTUDIO_DATA_DIR", str(store.data_dir))

    project = store.get_project("demo")
    run = store.create_run("demo", project["graph"])
    proc = subprocess.run(
        [sys.executable, "-m", "mlstudio.worker", run["id"]],
        env=os.environ.copy(),
        capture_output=True,
        timeout=10,
    )
    assert proc.returncode != 0
    timed_out = store.get_run(run["id"])
    assert timed_out["status"] == "failed"
    assert timed_out["error"] == "Run timed out after 2 seconds"
    assert timed_out["finished_at"]
    worker_pid, child_pid = _wait_pidfile(pidfile)
    assert _wait_dead(worker_pid)
    assert _wait_dead(child_pid)
