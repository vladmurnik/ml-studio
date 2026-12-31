from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from .storage import Store, now_iso
from .worker import max_log_bytes, run_timeout_seconds

DEFAULT_SCHEDULER_POLL_SECONDS = 10.0
SCHEDULER_WARNING = "Планировщик не запущен: расписания не выполняются"

_CRON_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
_CRON_NAMES = ("минута", "час", "день", "месяц", "день_недели")


@dataclass(frozen=True)
class CronSpec:
    minute: frozenset[int]
    hour: frozenset[int]
    day: frozenset[int]
    month: frozenset[int]
    weekday: frozenset[int]
    day_restricted: bool
    weekday_restricted: bool


def _parse_int(raw: str, field_name: str) -> int:
    if not raw or not raw.strip().isdigit():
        raise ValueError(f"Некорректное значение поля cron «{field_name}»: {raw!r}")
    return int(raw.strip())


def _parse_cron_field(raw: str, index: int, *, weekday: bool = False) -> set[int]:
    lo, hi = _CRON_RANGES[index]
    name = _CRON_NAMES[index]
    result: set[int] = set()
    text = raw.strip()
    if not text:
        raise ValueError(f"Пустое поле cron «{name}»")
    for item in text.split(","):
        piece = item.strip()
        if not piece:
            raise ValueError(f"Пустое значение в поле cron «{name}»")
        step = 1
        has_step = "/" in piece
        if has_step:
            base, step_raw = piece.split("/", 1)
            if "/" in step_raw:
                raise ValueError(f"Некорректный шаг в поле cron «{name}»: {piece}")
            step = _parse_int(step_raw, name)
            if step <= 0:
                raise ValueError(f"Шаг cron должен быть положительным: {piece}")
        else:
            base = piece
        base = base.strip()
        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            start_raw, end_raw = base.split("-", 1)
            start = _parse_int(start_raw, name)
            end = _parse_int(end_raw, name)
            if start > end:
                raise ValueError(f"Диапазон cron указан в обратном порядке: {base}")
        else:
            start = _parse_int(base, name)
            end = hi if has_step else start
        if start < lo or end > hi:
            raise ValueError(f"Значение поля cron «{name}» вне диапазона {lo}-{hi}: {piece}")
        for value in range(start, end + 1, step):
            if weekday and value == 7:
                value = 0
            result.add(value)
    if not result:
        raise ValueError(f"Пустое поле cron «{name}»")
    return result


def parse_cron(expression: str) -> CronSpec:
    if not isinstance(expression, str):
        raise ValueError("Cron-выражение должно быть строкой")
    fields = expression.strip().split()
    if len(fields) != 5:
        raise ValueError("Cron-выражение должно состоять из 5 полей: минута час день месяц день_недели")
    minute = _parse_cron_field(fields[0], 0)
    hour = _parse_cron_field(fields[1], 1)
    day = _parse_cron_field(fields[2], 2)
    month = _parse_cron_field(fields[3], 3)
    weekday = _parse_cron_field(fields[4], 4, weekday=True)
    return CronSpec(
        minute=frozenset(minute),
        hour=frozenset(hour),
        day=frozenset(day),
        month=frozenset(month),
        weekday=frozenset(weekday),
        day_restricted=fields[2].strip() != "*",
        weekday_restricted=fields[4].strip() != "*",
    )


def validate_cron(expression: str) -> str:
    if not isinstance(expression, str):
        raise ValueError("Cron-выражение должно быть строкой")
    normalized = " ".join(expression.strip().split())
    parse_cron(normalized)
    return normalized


def validate_timezone(name: str | None) -> str:
    text = (name or "UTC").strip() if isinstance(name, str) or name is None else str(name).strip()
    if not text:
        raise ValueError("Укажите часовой пояс")
    try:
        ZoneInfo(text)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"Неизвестный часовой пояс: {text}") from exc
    return text


def parse_utc_timestamp(value: str | datetime | None) -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    if value is None:
        return datetime.now(timezone.utc)
    text = str(value).strip()
    if not text:
        raise ValueError("Пустая отметка времени")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"Некорректная отметка времени: {text}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _day_matches(spec: CronSpec, day: date) -> bool:
    if day.month not in spec.month:
        return False
    cron_weekday = (day.weekday() + 1) % 7
    dom_ok = day.day in spec.day
    dow_ok = cron_weekday in spec.weekday
    if spec.day_restricted and spec.weekday_restricted:
        return dom_ok or dow_ok
    return dom_ok and dow_ok


def next_run(cron: str | CronSpec, tz_name: str = "UTC", after: datetime | str | None = None) -> datetime:
    """Return the next cron occurrence strictly after ``after`` as a UTC-aware datetime."""
    spec = cron if isinstance(cron, CronSpec) else parse_cron(cron)
    tz = ZoneInfo(validate_timezone(tz_name))
    after_dt = parse_utc_timestamp(after)
    local_start = after_dt.astimezone(tz)
    start_date = local_start.date()
    hours = sorted(spec.hour)
    minutes = sorted(spec.minute)
    for offset in range(0, 367):
        day = start_date + timedelta(days=offset)
        if not _day_matches(spec, day):
            continue
        for hour in hours:
            for minute in minutes:
                naive = datetime.combine(day, time(hour, minute))
                candidate = naive.replace(tzinfo=tz, fold=0)
                candidate_utc = candidate.astimezone(timezone.utc)
                roundtrip = candidate_utc.astimezone(tz)
                # Skip local times that do not exist because of a DST jump.
                if (
                    roundtrip.year,
                    roundtrip.month,
                    roundtrip.day,
                    roundtrip.hour,
                    roundtrip.minute,
                ) != (day.year, day.month, day.day, hour, minute):
                    continue
                if candidate_utc > after_dt:
                    return candidate_utc
    raise ValueError("Не удалось вычислить следующее время запуска в пределах 366 дней")


def next_run_iso(cron: str | CronSpec, tz_name: str = "UTC", after: datetime | str | None = None) -> str:
    return next_run(cron, tz_name, after).isoformat(timespec="seconds")


# Backwards-friendly alias used by routers/tests.
next_run_at = next_run_iso


def _as_utc_dt(now: datetime | str | None) -> datetime:
    return parse_utc_timestamp(now)


def scheduler_poll_seconds() -> float:
    raw = (os.environ.get("MLSTUDIO_SCHEDULER_POLL_SECONDS") or "").strip()
    if not raw:
        return DEFAULT_SCHEDULER_POLL_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_SCHEDULER_POLL_SECONDS
    return value if value > 0 else DEFAULT_SCHEDULER_POLL_SECONDS


def scheduler_stale_after_seconds(poll: float | None = None) -> float:
    interval = scheduler_poll_seconds() if poll is None else max(0.0, float(poll))
    return max(interval * 3.0, 30.0)


def scheduler_health(store: Store, now: datetime | str | None = None) -> dict[str, Any]:
    state = store.get_scheduler_state()
    now_dt = _as_utc_dt(now)
    stale_after = scheduler_stale_after_seconds()
    last_seen_raw = (state or {}).get("last_seen_at")
    last_seen: datetime | None = None
    if last_seen_raw:
        try:
            last_seen = parse_utc_timestamp(last_seen_raw)
        except ValueError:
            last_seen = None
    alive = False
    if state and not state.get("stopped_at") and last_seen is not None:
        age = (now_dt - last_seen).total_seconds()
        alive = age <= stale_after
    return {
        "alive": alive,
        "last_seen_at": last_seen_raw,
        "pid": (state or {}).get("pid"),
        "started_at": (state or {}).get("started_at"),
        "stopped_at": (state or {}).get("stopped_at"),
        "stale_after_seconds": stale_after,
        "warning": None if alive else SCHEDULER_WARNING,
    }


def launch_run_worker(store: Store, run_id: str) -> int:
    """Start the existing pipeline worker process for a run and return its pid."""
    from .routers.runs import _BoundedLogWriter, _drain_worker_log, _monitor_run_timeout

    run_dir = store.run_dir(run_id)
    run_dir.mkdir(parents=True, exist_ok=True)
    log_path = run_dir / "worker.log"
    env = os.environ.copy()
    env["MLSTUDIO_DATA_DIR"] = str(store.data_dir)
    writer = _BoundedLogWriter(log_path, max_log_bytes())
    try:
        proc = subprocess.Popen(
            [sys.executable, "-m", "mlstudio.worker", run_id],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            env=env,
        )
    except Exception:
        writer.close()
        raise
    store.update_run(run_id, pid=proc.pid)
    threading.Thread(
        target=_drain_worker_log,
        args=(proc.stdout, writer),
        daemon=True,
        name=f"mlstudio-log-{run_id}",
    ).start()
    threading.Thread(
        target=_monitor_run_timeout,
        args=(proc, store, run_id, run_timeout_seconds()),
        daemon=True,
        name=f"mlstudio-run-{run_id}",
    ).start()
    return proc.pid


def start_schedule_run(
    store: Store,
    schedule: dict[str, Any],
    project: dict[str, Any],
    *,
    launcher: Callable[[Store, str], Any] | None = None,
) -> dict[str, Any]:
    run = store.create_run(
        project["id"],
        project["graph"],
        target_node_id=schedule.get("target_node_id"),
        refresh_sources=bool(schedule.get("refresh_sources")),
        schedule_id=schedule["id"],
    )
    run_id = run["id"]
    store.set_schedule_last_run(schedule["id"], run_id)
    launch = launcher or launch_run_worker
    try:
        launch(store, run_id)
    except Exception as exc:  # noqa: BLE001
        store.update_run(
            run_id,
            status="failed",
            error=f"Не удалось запустить worker: {exc}",
            finished_at=now_iso(),
        )
    return store.get_run(run_id)  # type: ignore[return-value]


def claim_due_schedules(store: Store, now: datetime | str | None = None) -> list[dict[str, Any]]:
    now_dt = _as_utc_dt(now)
    now_ts = now_dt.isoformat(timespec="seconds")
    conn = store.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT * FROM schedules WHERE enabled = 1 AND next_run_at IS NOT NULL ORDER BY next_run_at, id"
        ).fetchall()
        claimed: list[dict[str, Any]] = []
        for row in rows:
            schedule = dict(row)
            try:
                due_at = parse_utc_timestamp(schedule["next_run_at"])
            except ValueError:
                conn.execute(
                    "UPDATE schedules SET enabled = 0, next_run_at = NULL, updated_at = ? WHERE id = ?",
                    (now_ts, schedule["id"]),
                )
                continue
            if due_at > now_dt:
                continue
            try:
                following = next_run_iso(schedule["cron"], schedule["timezone"], now_dt)
            except ValueError:
                conn.execute(
                    "UPDATE schedules SET enabled = 0, next_run_at = NULL, updated_at = ? WHERE id = ?",
                    (now_ts, schedule["id"]),
                )
                continue
            cur = conn.execute(
                "UPDATE schedules SET next_run_at = ?, updated_at = ? WHERE id = ? AND next_run_at = ?",
                (following, now_ts, schedule["id"], schedule["next_run_at"]),
            )
            if cur.rowcount == 1:
                schedule["next_run_at"] = following
                schedule["enabled"] = bool(schedule.get("enabled"))
                schedule["refresh_sources"] = bool(schedule.get("refresh_sources"))
                claimed.append(schedule)
        conn.commit()
        return claimed
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def run_due_schedules(
    store: Store,
    now: datetime | str | None = None,
    *,
    launcher: Callable[[Store, str], Any] | None = None,
) -> list[str]:
    now_dt = _as_utc_dt(now)
    claimed = claim_due_schedules(store, now_dt)
    processed: list[str] = []
    for schedule in claimed:
        project = store.get_project(schedule["project_id"])
        if not project:
            store.update_schedule(schedule["id"], {"enabled": False, "next_run_at": None})
            continue
        try:
            start_schedule_run(store, schedule, project, launcher=launcher)
        except Exception:  # noqa: BLE001
            continue
        processed.append(schedule["id"])
    return processed


def run_due_batch_jobs(store: Store, now: datetime | str | None = None) -> list[str]:
    from .batch import run_due_batch_jobs as _run_due_batch_jobs

    return _run_due_batch_jobs(store, now)


def run_due(store: Store, now: datetime | str | None = None) -> dict[str, list[str]]:
    now_dt = _as_utc_dt(now)
    return {
        "schedules": run_due_schedules(store, now_dt),
        "batch_jobs": run_due_batch_jobs(store, now_dt),
    }


def main() -> None:
    store = Store()
    stop = threading.Event()

    def _handle_signal(signum: int, _frame: Any) -> None:
        stop.set()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    pid = os.getpid()
    store.touch_scheduler_heartbeat(pid, started=True)
    poll = scheduler_poll_seconds()
    try:
        while not stop.is_set():
            store.touch_scheduler_heartbeat(pid)
            try:
                run_due(store)
            except Exception as exc:  # noqa: BLE001
                print(f"[mlstudio.scheduler] ошибка цикла: {exc}", file=sys.stderr)
            store.touch_scheduler_heartbeat(pid)
            stop.wait(poll)
    finally:
        store.touch_scheduler_heartbeat(None, stopped=True)


if __name__ == "__main__":
    main()
