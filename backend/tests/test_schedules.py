from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mlstudio.main import create_app
from mlstudio.scheduler import (
    next_run,
    parse_utc_timestamp,
    run_due_schedules,
    scheduler_health,
    validate_cron,
    validate_timezone,
)
from mlstudio.storage import Store

BOOTSTRAP = "schedules-bootstrap-token-123"
PASS = "very-long-password-123"


def _secure_setup(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MLSTUDIO_AUTH_REQUIRED", "1")
    monkeypatch.setenv("MLSTUDIO_BOOTSTRAP_TOKEN", BOOTSTRAP)
    store = Store(tmp_path / "data")
    admin = TestClient(create_app(store))
    setup = admin.post("/api/auth/setup", json={"username": "root", "password": PASS, "bootstrap_token": BOOTSTRAP})
    assert setup.status_code == 200, setup.text
    ah = {"X-CSRF-Token": setup.json()["csrf_token"]}
    alpha = admin.post("/api/teams", json={"name": "Alpha"}, headers=ah).json()["id"]
    beta = admin.post("/api/teams", json={"name": "Beta"}, headers=ah).json()["id"]
    for username, team, role in (
        ("alpha_ed", alpha, "editor"),
        ("alpha_view", alpha, "viewer"),
        ("beta_ed", beta, "editor"),
    ):
        resp = admin.post(
            "/api/users",
            json={"username": username, "password": PASS, "role": "member", "team_id": team, "team_role": role},
            headers=ah,
        )
        assert resp.status_code == 200, resp.text

    def login(username: str):
        client = TestClient(create_app(store))
        resp = client.post("/api/auth/login", json={"username": username, "password": PASS})
        assert resp.status_code == 200, resp.text
        return client, {"X-CSRF-Token": resp.json()["csrf_token"]}

    return store, alpha, beta, {
        "admin": (admin, ah),
        "alpha_ed": login("alpha_ed"),
        "alpha_view": login("alpha_view"),
        "beta_ed": login("beta_ed"),
    }


def test_cron_parser_next_run_timezone_and_dst():
    assert next_run("*/5 * * * *", "UTC", datetime(2026, 1, 1, 10, 2, 30, tzinfo=timezone.utc)) == datetime(
        2026, 1, 1, 10, 5, tzinfo=timezone.utc
    )
    # Every weekday at 09:00 Moscow time (UTC+3).
    assert next_run("0 9 * * 1-5", "Europe/Moscow", datetime(2026, 1, 3, 12, 0, tzinfo=timezone.utc)) == datetime(
        2026, 1, 5, 6, 0, tzinfo=timezone.utc
    )
    # Lists, ranges, steps, Sunday as 0 or 7.
    assert next_run("0 0 * * 7", "UTC", datetime(2026, 1, 1, tzinfo=timezone.utc)) == datetime(
        2026, 1, 4, tzinfo=timezone.utc
    )
    assert next_run("10,20 1-2 * * *", "UTC", datetime(2026, 1, 1, 1, 15, tzinfo=timezone.utc)) == datetime(
        2026, 1, 1, 1, 20, tzinfo=timezone.utc
    )
    assert next_run("0 0 1 * *", "UTC", datetime(2026, 1, 15, tzinfo=timezone.utc)) == datetime(
        2026, 2, 1, tzinfo=timezone.utc
    )
    # 02:30 does not exist on 2026-03-29 in Berlin; skip to the next day.
    assert next_run("30 2 * * *", "Europe/Berlin", datetime(2026, 3, 28, 12, 0, tzinfo=timezone.utc)) == datetime(
        2026, 3, 30, 0, 30, tzinfo=timezone.utc
    )
    assert validate_cron("  */10   * * * * ") == "*/10 * * * *"
    assert validate_timezone("Europe/Moscow") == "Europe/Moscow"
    for bad in ("60 * * * *", "* * * *", "* * * * * *", "*/0 * * * *", "5-1 * * * *", "x * * * *", "* * 32 * *"):
        with pytest.raises(ValueError):
            validate_cron(bad)
    with pytest.raises(ValueError):
        validate_timezone("Mars/Olympus")
    with pytest.raises(ValueError):
        next_run("0 0 31 2 *", "UTC", datetime(2026, 1, 1, tzinfo=timezone.utc))


def test_schedule_crud_permissions_validation_and_manual_run(tmp_path: Path, monkeypatch):
    store, alpha, beta, clients = _secure_setup(tmp_path, monkeypatch)
    admin, ah = clients["admin"]
    alpha_ed, aeh = clients["alpha_ed"]
    alpha_view, avh = clients["alpha_view"]
    beta_ed, beh = clients["beta_ed"]

    project = alpha_ed.post("/api/projects", json={"name": "Alpha Project", "team_id": alpha}, headers=aeh)
    assert project.status_code == 200, project.text
    alpha_pid = project.json()["project"]["id"]
    beta_project = beta_ed.post("/api/projects", json={"name": "Beta Project", "team_id": beta}, headers=beh)
    assert beta_project.status_code == 200
    beta_pid = beta_project.json()["project"]["id"]

    # Scheduler is not running yet: API warns instead of silently skipping.
    listing = alpha_ed.get(f"/api/projects/{alpha_pid}/schedules", headers=aeh)
    assert listing.status_code == 200, listing.text
    body = listing.json()
    assert body["schedules"] == []
    assert body["scheduler_alive"] is False
    assert "Планировщик не запущен" in body["warning"]
    status = alpha_ed.get("/api/scheduler/status", headers=aeh).json()
    assert status["alive"] is False and status["scheduler_alive"] is False and status["warning"]

    base = {"cron": "*/15 * * * *", "timezone": "Europe/Moscow", "refresh_sources": True}
    # Validation and permissions.
    assert alpha_view.post(f"/api/projects/{alpha_pid}/schedules", json=base, headers=avh).status_code == 403
    assert beta_ed.post(f"/api/projects/{alpha_pid}/schedules", json=base, headers=beh).status_code == 403
    assert alpha_ed.post(f"/api/projects/{alpha_pid}/schedules", json={**base, "cron": "bad"}, headers=aeh).status_code == 400
    assert alpha_ed.post(f"/api/projects/{alpha_pid}/schedules", json={**base, "cron": "60 * * * *"}, headers=aeh).status_code == 400
    assert alpha_ed.post(f"/api/projects/{alpha_pid}/schedules", json={**base, "timezone": "No/Where"}, headers=aeh).status_code == 400
    assert alpha_ed.post(
        f"/api/projects/{alpha_pid}/schedules", json={**base, "target_node_id": "missing"}, headers=aeh
    ).status_code == 400
    assert alpha_ed.post("/api/projects/missing/schedules", json=base, headers=aeh).status_code == 404

    created = alpha_ed.post(f"/api/projects/{alpha_pid}/schedules", json=base, headers=aeh)
    assert created.status_code == 200, created.text
    schedule = created.json()
    sid = schedule["id"]
    assert schedule["project_id"] == alpha_pid
    assert schedule["cron"] == "*/15 * * * *"
    assert schedule["timezone"] == "Europe/Moscow"
    assert schedule["refresh_sources"] is True and schedule["enabled"] is True
    assert schedule["created_by"] == "alpha_ed"
    assert schedule["next_run_at"] and schedule["last_run_id"] is None
    assert schedule["next_run_at"].endswith("+00:00")
    next_dt = parse_utc_timestamp(schedule["next_run_at"])
    assert next_dt.minute in (0, 15, 30, 45)

    # Visibility: own team sees it, viewer reads, other team denied.
    assert [s["id"] for s in alpha_view.get(f"/api/projects/{alpha_pid}/schedules").json()["schedules"]] == [sid]
    assert alpha_view.get(f"/api/schedules/{sid}").json()["my_role"] == "viewer"
    assert beta_ed.get(f"/api/projects/{alpha_pid}/schedules").status_code == 403
    assert beta_ed.get(f"/api/schedules/{sid}").status_code == 403
    assert beta_ed.get(f"/api/schedules/{sid}/runs").status_code == 403
    assert beta_ed.get(f"/api/projects/{beta_pid}/schedules").json()["schedules"] == []

    # Viewer cannot mutate or run.
    assert alpha_view.patch(f"/api/schedules/{sid}", json={"enabled": False}, headers=avh).status_code == 403
    assert alpha_view.delete(f"/api/schedules/{sid}", headers=avh).status_code == 403
    assert alpha_view.post(f"/api/schedules/{sid}/run", headers=avh).status_code == 403
    assert beta_ed.patch(f"/api/schedules/{sid}", json={"enabled": False}, headers=beh).status_code == 403
    assert beta_ed.delete(f"/api/schedules/{sid}", headers=beh).status_code == 403
    assert beta_ed.post(f"/api/schedules/{sid}/run", headers=beh).status_code == 403

    # PATCH updates cron/timezone/enabled and recalculates next_run_at.
    patched = alpha_ed.patch(
        f"/api/schedules/{sid}", json={"cron": "0 3 * * *", "timezone": "UTC", "enabled": False}, headers=aeh
    )
    assert patched.status_code == 200, patched.text
    updated = patched.json()
    assert updated["cron"] == "0 3 * * *" and updated["timezone"] == "UTC" and updated["enabled"] is False
    assert updated["next_run_at"].endswith("T03:00:00+00:00")
    assert alpha_ed.patch(f"/api/schedules/{sid}", json={"cron": "nope"}, headers=aeh).status_code == 400
    assert alpha_ed.patch(f"/api/schedules/{sid}", json={"timezone": "Bad/Zone"}, headers=aeh).status_code == 400
    reenabled = alpha_ed.patch(f"/api/schedules/{sid}", json={"enabled": True}, headers=aeh)
    assert reenabled.status_code == 200 and reenabled.json()["enabled"] is True

    # Manual "now" run creates a run linked to the schedule and returns the run object.
    monkeypatch.setattr("mlstudio.scheduler.launch_run_worker", lambda store, run_id: 4242)
    manual = alpha_ed.post(f"/api/schedules/{sid}/run", headers=aeh)
    assert manual.status_code == 200, manual.text
    run = manual.json()
    assert run["id"].startswith("run_")
    assert run["schedule_id"] == sid
    assert run["project_id"] == alpha_pid
    assert run["refresh_sources"] is True
    assert run["status"] == "queued"
    assert alpha_ed.get(f"/api/schedules/{sid}").json()["last_run_id"] == run["id"]

    history = alpha_ed.get(f"/api/schedules/{sid}/runs", headers=aeh)
    assert history.status_code == 200, history.text
    runs = history.json()
    assert [item["id"] for item in runs] == [run["id"]]
    assert runs[0]["status"] == "queued" and runs[0]["schedule_id"] == sid

    # Manual run checks project target and graph still valid.
    store.delete_project(alpha_pid)
    assert alpha_ed.post(f"/api/schedules/{sid}/run", headers=aeh).status_code == 404
    assert alpha_ed.get(f"/api/schedules/{sid}", headers=aeh).status_code == 404

    # Audit actions exist without secrets.
    audit = store.list_audit(300)
    actions = {event["action"] for event in audit}
    assert {"schedule.created", "schedule.updated", "schedule.run_started"} <= actions
    dump = str(audit)
    assert PASS not in dump and BOOTSTRAP not in dump

    # Create another schedule to exercise delete.
    second_project = alpha_ed.post(
        "/api/projects", json={"name": "Alpha Second", "team_id": alpha}, headers=aeh
    )
    assert second_project.status_code == 200, second_project.text
    second_pid = second_project.json()["project"]["id"]
    created2 = alpha_ed.post(
        f"/api/projects/{second_pid}/schedules",
        json={"cron": "*/5 * * * *"},
        headers=aeh,
    )
    assert created2.status_code == 200, created2.text
    sid2 = created2.json()["id"]
    assert alpha_ed.delete(f"/api/schedules/{sid2}", headers=aeh).status_code == 200
    assert alpha_ed.delete(f"/api/schedules/{sid2}", headers=aeh).status_code == 404
    assert "schedule.deleted" in {event["action"] for event in store.list_audit(400)}


def test_schedule_claim_double_run_protection_and_due_logic(tmp_path: Path):
    store = Store(tmp_path / "data")
    client = TestClient(create_app(store))
    project = client.post("/api/projects", json={"name": "Scheduled"}).json()["project"]
    pid = project["id"]
    created = client.post(
        f"/api/projects/{pid}/schedules",
        json={"cron": "*/5 * * * *", "timezone": "UTC", "refresh_sources": False},
    )
    assert created.status_code == 200, created.text
    schedule = created.json()
    sid = schedule["id"]
    due_at = parse_utc_timestamp(schedule["next_run_at"])

    # Not due yet.
    assert run_due_schedules(store, due_at - timedelta(seconds=1), launcher=lambda s, r: None) == []
    assert store.list_schedule_runs(sid) == []

    launched: list[str] = []

    def fake_launcher(st, run_id):
        launched.append(run_id)
        return 999

    processed = run_due_schedules(store, due_at, launcher=fake_launcher)
    assert processed == [sid]
    assert launched
    runs = store.list_schedule_runs(sid)
    assert len(runs) == 1
    assert runs[0]["id"] == launched[0]
    assert runs[0]["schedule_id"] == sid
    assert store.get_schedule(sid)["last_run_id"] == launched[0]
    following = parse_utc_timestamp(store.get_schedule(sid)["next_run_at"])
    assert following == due_at + timedelta(minutes=5)

    # Same instant again: the slot was already claimed and next_run_at advanced.
    assert run_due_schedules(store, due_at, launcher=fake_launcher) == []
    assert len(store.list_schedule_runs(sid)) == 1

    # Disabled schedule is never claimed.
    second = client.post(f"/api/projects/{pid}/schedules", json={"cron": "* * * * *", "timezone": "UTC"}).json()
    sid2 = second["id"]
    assert client.patch(f"/api/schedules/{sid2}", json={"enabled": False}).status_code == 200
    sid2_next = parse_utc_timestamp(store.get_schedule(sid2)["next_run_at"])
    assert run_due_schedules(store, sid2_next, launcher=fake_launcher) == []
    assert store.list_schedule_runs(sid2) == []

    # Launch failure still records a failed linked run and advances the schedule.
    third = client.post(f"/api/projects/{pid}/schedules", json={"cron": "* * * * *", "timezone": "UTC"}).json()
    sid3 = third["id"]
    third_due = parse_utc_timestamp(third["next_run_at"])

    def broken_launcher(st, run_id):
        raise RuntimeError("boom")

    assert run_due_schedules(store, third_due, launcher=broken_launcher) == [sid3]
    failed_runs = store.list_schedule_runs(sid3)
    assert len(failed_runs) == 1
    assert failed_runs[0]["status"] == "failed"
    assert "Не удалось запустить worker" in failed_runs[0]["error"]

    # Deleted project is handled gracefully: schedule disabled, no run created.
    fourth = client.post(f"/api/projects/{pid}/schedules", json={"cron": "* * * * *", "timezone": "UTC"}).json()
    sid4 = fourth["id"]
    fourth_due = parse_utc_timestamp(fourth["next_run_at"])
    store.delete_project(pid)
    assert store.get_schedule(sid4) is None
    assert run_due_schedules(store, fourth_due, launcher=fake_launcher) == []


def test_scheduler_heartbeat_fresh_stale_and_stopped(tmp_path: Path):
    store = Store(tmp_path / "data")
    client = TestClient(create_app(store))
    project = client.post("/api/projects", json={"name": "Heartbeat"}).json()["project"]
    pid = project["id"]

    absent = scheduler_health(store)
    assert absent["alive"] is False and absent["last_seen_at"] is None and absent["warning"]
    listed = client.get(f"/api/projects/{pid}/schedules").json()
    assert listed["scheduler_alive"] is False and listed["warning"]

    store.touch_scheduler_heartbeat(4321, started=True)
    fresh = scheduler_health(store)
    assert fresh["alive"] is True and fresh["warning"] is None and fresh["pid"] == 4321
    listed = client.get(f"/api/projects/{pid}/schedules").json()
    assert listed["scheduler_alive"] is True and listed["warning"] is None and listed["last_seen_at"]
    assert client.get("/api/scheduler/status").json()["alive"] is True

    stale_ts = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(timespec="seconds")
    with store.connect() as conn:
        conn.execute("UPDATE scheduler_state SET last_seen_at = ? WHERE id = 'scheduler'", (stale_ts,))
    stale = scheduler_health(store)
    assert stale["alive"] is False and stale["last_seen_at"] == stale_ts and "Планировщик не запущен" in stale["warning"]
    assert client.get(f"/api/projects/{pid}/schedules").json()["scheduler_alive"] is False

    store.touch_scheduler_heartbeat(None, stopped=True)
    stopped = scheduler_health(store)
    assert stopped["alive"] is False and stopped["stopped_at"] and stopped["warning"]
    assert store.get_scheduler_state()["pid"] is None

    # Fresh heartbeat after restart clears stopped state.
    store.touch_scheduler_heartbeat(777, started=True)
    assert scheduler_health(store)["alive"] is True
    assert store.get_scheduler_state()["stopped_at"] is None
