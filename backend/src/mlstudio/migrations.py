from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

BASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    graph_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS connections (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    host TEXT,
    port INTEGER,
    database TEXT,
    username TEXT,
    password_env TEXT,
    options TEXT,
    team_id TEXT NOT NULL DEFAULT 'default',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    status TEXT NOT NULL,
    target_node_id TEXT,
    refresh_sources INTEGER NOT NULL DEFAULT 0,
    refresh_checkpoints TEXT NOT NULL DEFAULT '[]',
    graph_json TEXT NOT NULL,
    code_path TEXT,
    error TEXT,
    pid INTEGER,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS run_nodes (
    run_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    status TEXT NOT NULL,
    fingerprint TEXT,
    outputs_json TEXT,
    metrics_json TEXT,
    error TEXT,
    duration_ms REAL,
    stale INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (run_id, node_id)
);
CREATE TABLE IF NOT EXISTS run_metrics (
    run_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    metric TEXT NOT NULL,
    value REAL NOT NULL,
    PRIMARY KEY (run_id, node_id, metric)
);
CREATE TABLE IF NOT EXISTS models (
    id TEXT PRIMARY KEY,
    project_id TEXT,
    node_id TEXT,
    run_id TEXT,
    name TEXT NOT NULL,
    model_type TEXT NOT NULL,
    task TEXT NOT NULL,
    target TEXT NOT NULL,
    features_json TEXT NOT NULL,
    meta_json TEXT NOT NULL,
    path TEXT NOT NULL,
    team_id TEXT NOT NULL DEFAULT 'default',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'member',
    disabled INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    last_login_at TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    csrf_token TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    last_seen_at TEXT,
    ip TEXT,
    user_agent TEXT
);
CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor TEXT,
    action TEXT NOT NULL,
    target TEXT,
    detail TEXT,
    ip TEXT,
    project_id TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_events(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
CREATE TABLE IF NOT EXISTS api_tokens (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    expires_at TEXT,
    last_used_at TEXT,
    revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_api_tokens_user ON api_tokens(user_id);
CREATE TABLE IF NOT EXISTS teams (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS team_members (
    team_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    role TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (team_id, user_id)
);
CREATE TABLE IF NOT EXISTS project_locks (
    project_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    username TEXT NOT NULL,
    acquired_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS project_comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    user_id TEXT,
    author TEXT NOT NULL,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_comments_project ON project_comments(project_id, id);
CREATE TABLE IF NOT EXISTS hosts (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    host TEXT NOT NULL,
    port INTEGER NOT NULL DEFAULT 22,
    username TEXT NOT NULL,
    identity_file TEXT,
    remote_dir TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    team_id TEXT NOT NULL DEFAULT 'default',
    created_by TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _add_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    if column not in _columns(conn, table):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def _migrate_001_base(conn: sqlite3.Connection, data_dir: Path) -> None:
    for statement in BASE_SCHEMA.split(";"):
        if statement.strip():
            conn.execute(statement)
    _add_column(conn, "connections", "options", "TEXT")
    _add_column(conn, "connections", "team_id", "TEXT NOT NULL DEFAULT 'default'")
    for name, ddl in (
        ("team_id", "TEXT NOT NULL DEFAULT 'default'"),
        ("owner_id", "TEXT"),
        ("version", "INTEGER NOT NULL DEFAULT 1"),
    ):
        _add_column(conn, "projects", name, ddl)
    if "team_id" not in _columns(conn, "models"):
        conn.execute("ALTER TABLE models ADD COLUMN team_id TEXT NOT NULL DEFAULT 'default'")
        conn.execute(
            "UPDATE models SET team_id = COALESCE((SELECT p.team_id FROM projects p WHERE p.id = models.project_id), 'default')"
        )
    _add_column(conn, "hosts", "team_id", "TEXT NOT NULL DEFAULT 'default'")
    _add_column(conn, "sessions", "ip", "TEXT")
    _add_column(conn, "sessions", "user_agent", "TEXT")
    _add_column(conn, "audit_events", "project_id", "TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_project ON audit_events(project_id, id DESC)")
    conn.execute(
        "UPDATE audit_events SET project_id = target "
        "WHERE project_id IS NULL AND target IS NOT NULL AND action LIKE 'project.%'"
    )


def relative_to_data_dir(data_dir: Path, value: str) -> str:
    path = Path(str(value or ""))
    if not str(path):
        return ""
    if not path.is_absolute():
        return path.as_posix()
    try:
        return path.resolve().relative_to(data_dir.resolve()).as_posix()
    except ValueError:
        return str(path)


def _migrate_002_model_paths(conn: sqlite3.Connection, data_dir: Path) -> None:
    rows = conn.execute("SELECT id, path FROM models").fetchall()
    for row in rows:
        new_path = relative_to_data_dir(data_dir, row[1])
        if new_path and new_path != row[1]:
            conn.execute("UPDATE models SET path = ? WHERE id = ?", (new_path, row[0]))


def _relativize_json_paths(data_dir: Path, outputs_json: str | None) -> str:
    import json

    if not outputs_json:
        return outputs_json or "null"
    try:
        outputs = json.loads(outputs_json)
    except (TypeError, ValueError):
        return outputs_json
    if not isinstance(outputs, dict):
        return outputs_json
    converted = {
        key: relative_to_data_dir(data_dir, value) if isinstance(value, str) and value else value
        for key, value in outputs.items()
    }
    return json.dumps(converted, ensure_ascii=False)


def _migrate_003_runtime_paths(conn: sqlite3.Connection, data_dir: Path) -> None:
    rows = conn.execute("SELECT id, code_path FROM runs WHERE code_path IS NOT NULL").fetchall()
    for row in rows:
        new_path = relative_to_data_dir(data_dir, row[1])
        if new_path and new_path != row[1]:
            conn.execute("UPDATE runs SET code_path = ? WHERE id = ?", (new_path, row[0]))
    nodes = conn.execute("SELECT run_id, node_id, outputs_json FROM run_nodes WHERE outputs_json IS NOT NULL").fetchall()
    for row in nodes:
        converted = _relativize_json_paths(data_dir, row[2])
        if converted != row[2]:
            conn.execute(
                "UPDATE run_nodes SET outputs_json = ? WHERE run_id = ? AND node_id = ?",
                (converted, row[0], row[1]),
            )


def _migrate_004_host_runs(conn: sqlite3.Connection, data_dir: Path) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS host_runs (
            id TEXT PRIMARY KEY,
            host_id TEXT NOT NULL,
            project_id TEXT,
            user_id TEXT,
            filename TEXT NOT NULL,
            status TEXT NOT NULL,
            timeout_seconds INTEGER NOT NULL DEFAULT 300,
            stdout TEXT NOT NULL DEFAULT '',
            stderr TEXT NOT NULL DEFAULT '',
            exit_code INTEGER,
            created_at TEXT NOT NULL,
            started_at TEXT,
            finished_at TEXT
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_host_runs_host_created "
        "ON host_runs(host_id, created_at DESC, id DESC)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_host_runs_status ON host_runs(status)")


def _migrate_005_model_stages(conn: sqlite3.Connection, data_dir: Path) -> None:
    _add_column(conn, "models", "version", "INTEGER NOT NULL DEFAULT 1")
    _add_column(conn, "models", "parent_model_id", "TEXT")
    _add_column(conn, "models", "stage", "TEXT NOT NULL DEFAULT 'development'")
    _add_column(conn, "models", "archived_at", "TEXT")
    rows = conn.execute("SELECT id, meta_json FROM models").fetchall()
    for row in rows:
        try:
            meta = json.loads(row[1] or "{}")
            if not isinstance(meta, dict):
                meta = {}
        except (TypeError, ValueError):
            meta = {}
        try:
            version = max(1, int(meta.get("version") or 1))
        except (TypeError, ValueError):
            version = 1
        parent = meta.get("parent_model_id")
        parent = str(parent) if parent else None
        stage = meta.get("stage") if meta.get("stage") in ("development", "staging", "production") else "development"
        conn.execute(
            "UPDATE models SET version = ?, parent_model_id = COALESCE(parent_model_id, ?), "
            "stage = ?, archived_at = COALESCE(archived_at, ?) WHERE id = ?",
            (version, parent, stage, meta.get("archived_at"), row[0]),
        )


def _migrate_006_team_invites(conn: sqlite3.Connection, data_dir: Path) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS team_invites (
            id TEXT PRIMARY KEY,
            team_id TEXT NOT NULL,
            role TEXT NOT NULL,
            token_hash TEXT NOT NULL UNIQUE,
            created_by TEXT,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used_at TEXT,
            revoked_at TEXT
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_team_invites_team ON team_invites(team_id, created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_team_invites_expires ON team_invites(expires_at)")


def _migrate_007_service_tokens(conn: sqlite3.Connection, data_dir: Path) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS service_tokens (
            id TEXT PRIMARY KEY,
            team_id TEXT NOT NULL,
            model_id TEXT,
            name TEXT NOT NULL,
            token_hash TEXT NOT NULL UNIQUE,
            created_by TEXT,
            created_at TEXT NOT NULL,
            expires_at TEXT,
            revoked_at TEXT,
            last_used_at TEXT
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_service_tokens_team ON service_tokens(team_id, created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_service_tokens_model ON service_tokens(model_id)")


def _migrate_008_datasets(conn: sqlite3.Connection, data_dir: Path) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS datasets (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            team_id TEXT NOT NULL DEFAULT 'default',
            path TEXT NOT NULL,
            format TEXT NOT NULL,
            size_bytes INTEGER NOT NULL DEFAULT 0,
            rows INTEGER NOT NULL DEFAULT 0,
            columns_json TEXT NOT NULL DEFAULT '[]',
            created_by TEXT,
            created_at TEXT NOT NULL,
            file_mtime_ns INTEGER
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_datasets_team ON datasets(team_id, created_at DESC)")


def _migrate_009_schedules(conn: sqlite3.Connection, data_dir: Path) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schedules (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            cron TEXT NOT NULL,
            timezone TEXT NOT NULL DEFAULT 'UTC',
            target_node_id TEXT,
            refresh_sources INTEGER NOT NULL DEFAULT 0,
            enabled INTEGER NOT NULL DEFAULT 1,
            created_by TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            next_run_at TEXT,
            last_run_id TEXT
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_schedules_project ON schedules(project_id, created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_schedules_due ON schedules(enabled, next_run_at)")
    _add_column(conn, "runs", "schedule_id", "TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_schedule ON runs(schedule_id, created_at DESC)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS scheduler_state (
            id TEXT PRIMARY KEY,
            last_seen_at TEXT,
            pid INTEGER,
            started_at TEXT,
            stopped_at TEXT
        )
        """
    )


def _migrate_010_batch_jobs(conn: sqlite3.Connection, data_dir: Path) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS batch_jobs (
            id TEXT PRIMARY KEY,
            name TEXT,
            team_id TEXT NOT NULL DEFAULT 'default',
            model_id TEXT NOT NULL,
            dataset_id TEXT NOT NULL,
            schedule_id TEXT,
            cron TEXT,
            timezone TEXT NOT NULL DEFAULT 'UTC',
            enabled INTEGER NOT NULL DEFAULT 1,
            next_run_at TEXT,
            last_run_at TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            rows_processed INTEGER NOT NULL DEFAULT 0,
            error_count INTEGER NOT NULL DEFAULT 0,
            errors_json TEXT NOT NULL DEFAULT '[]',
            duration_ms REAL,
            result_dataset_id TEXT,
            target_connection_id TEXT,
            target_table TEXT,
            error TEXT,
            created_by TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            started_at TEXT,
            finished_at TEXT
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_batch_jobs_team ON batch_jobs(team_id, created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_batch_jobs_due ON batch_jobs(enabled, next_run_at)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS batch_job_runs (
            id TEXT PRIMARY KEY,
            job_id TEXT NOT NULL,
            status TEXT NOT NULL,
            rows_processed INTEGER NOT NULL DEFAULT 0,
            error_count INTEGER NOT NULL DEFAULT 0,
            errors_json TEXT NOT NULL DEFAULT '[]',
            duration_ms REAL,
            result_dataset_id TEXT,
            target_connection_id TEXT,
            target_table TEXT,
            error TEXT,
            triggered_by TEXT,
            created_at TEXT NOT NULL,
            started_at TEXT,
            finished_at TEXT
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_batch_job_runs_job ON batch_job_runs(job_id, created_at DESC)")


Migration = tuple[int, str, object]
MIGRATIONS: list[Migration] = [
    (1, "base schema", _migrate_001_base),
    (2, "relative model paths", _migrate_002_model_paths),
    (3, "relative runtime paths", _migrate_003_runtime_paths),
    (4, "host runs", _migrate_004_host_runs),
    (5, "model versions and stages", _migrate_005_model_stages),
    (6, "team invites", _migrate_006_team_invites),
    (7, "service tokens", _migrate_007_service_tokens),
    (8, "datasets", _migrate_008_datasets),
    (9, "schedules and scheduler heartbeat", _migrate_009_schedules),
    (10, "batch jobs", _migrate_010_batch_jobs),
]


def run_migrations(conn: sqlite3.Connection, data_dir: Path) -> list[int]:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    conn.commit()
    applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations").fetchall()}
    newly: list[int] = []
    if all(version in applied for version, _name, _fn in MIGRATIONS):
        return newly
    conn.execute("BEGIN IMMEDIATE")
    try:
        for version, _name, fn in MIGRATIONS:
            if version in applied:
                continue
            fn(conn, data_dir)  # type: ignore[operator]
            conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (version, _now()),
            )
            newly.append(version)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return newly
