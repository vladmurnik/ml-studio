from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from .storage import Store, safe_path_component

DEFAULT_RUN_RETENTION_DAYS = 30.0
DEFAULT_CACHE_MAX_GB = 10.0
DEFAULT_MAX_LOG_BYTES = 5_000_000

FINISHED_RUN_STATUSES = ("success", "failed", "cancelled")


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    if not math.isfinite(value) or value < 0:
        return default
    return value


def run_retention_days() -> float:
    return _env_float("MLSTUDIO_RUN_RETENTION_DAYS", DEFAULT_RUN_RETENTION_DAYS)


def cache_max_gb() -> float:
    return _env_float("MLSTUDIO_CACHE_MAX_GB", DEFAULT_CACHE_MAX_GB)


def max_log_bytes() -> int:
    raw = os.environ.get("MLSTUDIO_MAX_LOG_BYTES")
    if raw is None or not raw.strip():
        return DEFAULT_MAX_LOG_BYTES
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_MAX_LOG_BYTES
    return value if value >= 0 else DEFAULT_MAX_LOG_BYTES


def _parse_timestamp(value: Any) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _expired_run_ids(store: Store, retention_days: float, now: datetime) -> list[str]:
    cutoff = now - timedelta(days=retention_days)
    with store.connect() as conn:
        rows = conn.execute(
            "SELECT id, finished_at, created_at FROM runs "
            "WHERE status IN ('success', 'failed', 'cancelled')"
        ).fetchall()
    expired: list[str] = []
    for row in rows:
        stamp = row["finished_at"] if row["finished_at"] else row["created_at"]
        parsed = _parse_timestamp(stamp)
        if parsed is not None and parsed < cutoff:
            expired.append(row["id"])
    return expired


def _pin_fingerprints(store: Store) -> set[str]:
    names: set[str] = set()
    root = store.checkpoint_root
    if not root.is_dir():
        return names
    for pin_path in root.rglob("pin.json"):
        if pin_path.is_symlink() or not pin_path.is_file():
            continue
        try:
            pin = json.loads(pin_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(pin, dict):
            continue
        for key in ("source_fingerprint", "output_fingerprint"):
            value = pin.get(key)
            if isinstance(value, str) and value:
                names.add(safe_path_component(value))
    return names


def _referenced_cache_names(store: Store, excluded_run_ids: set[str]) -> set[str]:
    with store.connect() as conn:
        rows = conn.execute(
            "SELECT run_id, fingerprint FROM run_nodes "
            "WHERE fingerprint IS NOT NULL AND fingerprint != '' AND status != 'skipped'"
        ).fetchall()
    names: set[str] = set()
    for row in rows:
        if row["run_id"] in excluded_run_ids:
            continue
        names.add(safe_path_component(row["fingerprint"]))
    names.update(_pin_fingerprints(store))
    return names


def _path_stats(path: Path) -> tuple[int, int, float]:
    if path.is_symlink() or path.is_file():
        try:
            st = path.lstat()
        except OSError:
            return 0, 0, 0.0
        return 1, int(st.st_size), float(st.st_mtime)
    files = 0
    total = 0
    newest = 0.0
    if path.is_dir():
        for root, _dirs, names in os.walk(path, followlinks=False):
            for name in names:
                item = Path(root) / name
                try:
                    st = item.lstat()
                except OSError:
                    continue
                files += 1
                total += int(st.st_size)
                newest = max(newest, float(st.st_mtime))
        if newest == 0.0:
            try:
                newest = float(path.stat().st_mtime)
            except OSError:
                newest = 0.0
    return files, total, newest


def _remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        shutil.rmtree(path, ignore_errors=True)


def _cap_log_file(path: Path, limit: int) -> int:
    try:
        size = path.stat().st_size
    except OSError:
        return 0
    if size <= limit:
        return 0
    freed = size - limit
    with open(path, "rb") as handle:
        handle.seek(freed)
        tail = handle.read(limit)
    tmp = path.with_name(f".{path.name}.cleanup-{uuid4().hex[:8]}")
    try:
        tmp.write_bytes(tail)
        os.replace(tmp, path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return freed


def run_cleanup(store: Store, *, dry_run: bool = False) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    retention_days = run_retention_days()
    cache_limit_gb = cache_max_gb()
    log_limit = max_log_bytes()

    runs_deleted = 0
    deleted_run_ids: list[str] = []
    expired = _expired_run_ids(store, retention_days, now)
    for run_id in expired:
        if dry_run:
            runs_deleted += 1
            deleted_run_ids.append(run_id)
            continue
        try:
            removed = store.delete_run(run_id)
        except ValueError:
            continue
        if removed:
            runs_deleted += 1
            deleted_run_ids.append(run_id)

    excluded_run_ids = set(deleted_run_ids)
    referenced = _referenced_cache_names(store, excluded_run_ids)

    cache_dirs_deleted = 0
    cache_files_deleted = 0
    cache_bytes_freed = 0

    cache_entries: list[tuple[float, Path, int, int]] = []
    total_cache_bytes = 0
    if store.cache_root.is_dir():
        for child in sorted(store.cache_root.iterdir(), key=lambda p: p.name):
            files, size, mtime = _path_stats(child)
            is_dir = child.is_dir() and not child.is_symlink()
            if child.name not in referenced:
                if not dry_run:
                    _remove_path(child)
                cache_files_deleted += files
                cache_bytes_freed += size
                if is_dir:
                    cache_dirs_deleted += 1
                continue
            cache_entries.append((mtime, child, files, size))
            total_cache_bytes += size

        cache_limit_bytes = int(cache_limit_gb * 1024 * 1024 * 1024) if cache_limit_gb > 0 else 0
        if cache_limit_bytes > 0 and total_cache_bytes > cache_limit_bytes:
            cache_entries.sort(key=lambda item: (item[0], item[1].name))
            for _mtime, child, files, size in cache_entries:
                if total_cache_bytes <= cache_limit_bytes:
                    break
                is_dir = child.is_dir() and not child.is_symlink()
                if not dry_run:
                    _remove_path(child)
                total_cache_bytes -= size
                cache_files_deleted += files
                cache_bytes_freed += size
                if is_dir:
                    cache_dirs_deleted += 1

    logs_truncated = 0
    log_bytes_freed = 0
    if log_limit > 0 and store.runs_root.is_dir():
        excluded_run_dirs = {safe_path_component(run_id) for run_id in deleted_run_ids}
        log_files = sorted(
            path
            for path in store.runs_root.rglob("*.log")
            if path.is_file() and not path.is_symlink()
        )
        for path in log_files:
            try:
                relative = path.relative_to(store.runs_root)
            except ValueError:
                continue
            if relative.parts and relative.parts[0] in excluded_run_dirs:
                continue
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if size <= log_limit:
                continue
            logs_truncated += 1
            log_bytes_freed += size - log_limit
            if not dry_run:
                _cap_log_file(path, log_limit)

    stats: dict[str, Any] = {
        "dry_run": bool(dry_run),
        "runs_deleted": runs_deleted,
        "run_ids": deleted_run_ids,
        "cache_dirs_deleted": cache_dirs_deleted,
        "cache_files_deleted": cache_files_deleted,
        "cache_bytes_freed": cache_bytes_freed,
        "logs_truncated": logs_truncated,
        "log_bytes_freed": log_bytes_freed,
        "bytes_freed": cache_bytes_freed + log_bytes_freed,
        "retention_days": retention_days,
        "cache_max_gb": cache_limit_gb,
        "max_log_bytes": log_limit,
    }

    if not dry_run:
        detail = json.dumps(
            {
                "runs": runs_deleted,
                "files": cache_files_deleted,
                "bytes": stats["bytes_freed"],
                "cache_bytes": cache_bytes_freed,
                "logs": logs_truncated,
                "log_bytes": log_bytes_freed,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        store.add_audit("maintenance", "maintenance.cleanup", target="maintenance", detail=detail)
    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m mlstudio.maintenance", description="Обслуживание данных ML Studio")
    sub = parser.add_subparsers(dest="command", required=True)
    cleanup_parser = sub.add_parser("cleanup", help="Удалить старые запуски, лишний кэш и обрезать логи")
    cleanup_parser.add_argument("--dry-run", action="store_true", help="Показать статистику без изменений")
    cleanup_parser.add_argument("--data-dir", default=None, help="Каталог данных (по умолчанию MLSTUDIO_DATA_DIR или data/)")
    args = parser.parse_args(argv)
    store = Store(args.data_dir) if args.data_dir is not None else Store()
    stats = run_cleanup(store, dry_run=args.dry_run)
    print(json.dumps(stats, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
