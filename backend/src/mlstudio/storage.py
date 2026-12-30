from __future__ import annotations

import hashlib
import json
import math
import os
import random
import signal
import shutil
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def safe_path_component(value: str) -> str:
    raw = str(value)
    encoded = quote(raw, safe="")
    if (
        not raw
        or encoded in (".", "..")
        or "/" in raw
        or "\\" in raw
        or "\x00" in raw
        or len(encoded) > 150
    ):
        return "h_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
    return encoded


class Store:
    def __init__(self, data_dir: str | Path | None = None):
        if data_dir is None:
            root = Path(__file__).resolve().parents[3]
            data_dir = os.environ.get("MLSTUDIO_DATA_DIR", root / "data")
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "app.db"
        self.cache_root = self.data_dir / "cache"
        self.checkpoint_root = self.data_dir / "checkpoints"
        self.artifacts_root = self.data_dir / "artifacts"
        self.runs_root = self.data_dir / "runs"
        for path in (self.cache_root, self.checkpoint_root, self.artifacts_root / "models", self.runs_root):
            path.mkdir(parents=True, exist_ok=True)
        self.init_db()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def init_db(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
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
                    last_seen_at TEXT
                );
                CREATE TABLE IF NOT EXISTS audit_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    actor TEXT,
                    action TEXT NOT NULL,
                    target TEXT,
                    detail TEXT,
                    ip TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_events(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
                """
            )
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(connections)").fetchall()}
            if "options" not in cols:
                conn.execute("ALTER TABLE connections ADD COLUMN options TEXT")
            count = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
        if count == 0:
            self._seed_demo()

    # ---------- users, sessions, audit ----------
    def _public_user(self, row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        data = dict(row)
        return {
            "id": data["id"],
            "username": data["username"],
            "role": data["role"],
            "disabled": bool(data.get("disabled")),
            "created_at": data.get("created_at"),
            "last_login_at": data.get("last_login_at"),
        }

    def count_users(self) -> int:
        with self.connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])

    def count_active_admins(self, exclude_user_id: str | None = None) -> int:
        with self.connect() as conn:
            if exclude_user_id:
                row = conn.execute(
                    "SELECT COUNT(*) FROM users WHERE role = 'admin' AND disabled = 0 AND id != ?",
                    (exclude_user_id,),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT COUNT(*) FROM users WHERE role = 'admin' AND disabled = 0"
                ).fetchone()
            return int(row[0])

    def create_user(self, username: str, password_hash: str, role: str = "member") -> dict[str, Any]:
        user_id = "usr_" + uuid.uuid4().hex[:10]
        ts = now_iso()
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO users (id, username, password_hash, role, disabled, created_at) VALUES (?, ?, ?, ?, 0, ?)",
                (user_id, username, password_hash, role, ts),
            )
        return self.get_user(user_id)  # type: ignore[return-value]

    def _user_row(self, row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["disabled"] = bool(data.get("disabled"))
        return data

    def get_user(self, user_id: str, include_hash: bool = False) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            return None
        user = self._user_row(row)
        if not include_hash:
            user.pop("password_hash", None)
        return user

    def get_user_by_username(self, username: str, include_hash: bool = True) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        if row is None:
            return None
        user = self._user_row(row)
        if not include_hash:
            user.pop("password_hash", None)
        return user

    def list_users(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM users ORDER BY created_at, rowid").fetchall()
        return [self._public_user(r) for r in rows]

    def update_user(
        self,
        user_id: str,
        *,
        role: str | None = None,
        disabled: bool | None = None,
        password_hash: str | None = None,
    ) -> dict[str, Any] | None:
        fields: dict[str, Any] = {}
        if role is not None:
            fields["role"] = role
        if disabled is not None:
            fields["disabled"] = int(bool(disabled))
        if password_hash is not None:
            fields["password_hash"] = password_hash
        if not fields:
            return self.get_user(user_id)
        cols = ", ".join(f"{k} = ?" for k in fields)
        with self.connect() as conn:
            cur = conn.execute(f"UPDATE users SET {cols} WHERE id = ?", (*fields.values(), user_id))
            if cur.rowcount == 0:
                return None
        return self.get_user(user_id)

    def touch_last_login(self, user_id: str) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (now_iso(), user_id))

    def add_session(self, token_hash: str, user_id: str, csrf_token: str, expires_at: str) -> None:
        ts = now_iso()
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO sessions (token_hash, user_id, csrf_token, created_at, expires_at, last_seen_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (token_hash, user_id, csrf_token, ts, expires_at, ts),
            )

    def get_session(self, token_hash: str) -> dict[str, Any] | None:
        ts = now_iso()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT s.token_hash, s.user_id, s.csrf_token, s.created_at, s.expires_at, "
                "u.id, u.username, u.role, u.disabled, u.created_at AS user_created_at, u.last_login_at "
                "FROM sessions s JOIN users u ON u.id = s.user_id "
                "WHERE s.token_hash = ? AND s.expires_at > ? AND u.disabled = 0",
                (token_hash, ts),
            ).fetchone()
            if row is None:
                return None
            conn.execute("UPDATE sessions SET last_seen_at = ? WHERE token_hash = ?", (ts, token_hash))
        return {
            "token_hash": row["token_hash"],
            "user_id": row["user_id"],
            "csrf_token": row["csrf_token"],
            "created_at": row["created_at"],
            "expires_at": row["expires_at"],
            "user": {
                "id": row["user_id"],
                "username": row["username"],
                "role": row["role"],
                "disabled": bool(row["disabled"]),
                "created_at": row["user_created_at"],
                "last_login_at": row["last_login_at"],
            },
        }

    def delete_session(self, token_hash: str) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))

    def delete_user_sessions(self, user_id: str) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))

    def purge_expired_sessions(self) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now_iso(),))

    def add_audit(
        self,
        actor: str | None,
        action: str,
        target: str | None = None,
        detail: str | None = None,
        ip: str | None = None,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO audit_events (actor, action, target, detail, ip, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (actor, action, target, detail, ip, now_iso()),
            )

    def list_audit(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_events ORDER BY id DESC LIMIT ?", (max(1, min(int(limit), 500)),)
            ).fetchall()
        return [dict(r) for r in rows]

    # ---------- projects ----------
    def list_projects(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM projects ORDER BY updated_at DESC, rowid DESC").fetchall()
        result = []
        for row in rows:
            graph = json.loads(row["graph_json"])
            result.append(
                {
                    "id": row["id"],
                    "name": row["name"],
                    "node_count": len(graph.get("nodes", [])),
                    "edge_count": len(graph.get("edges", [])),
                    "created_at": row["created_at"],
                    "updated_at": row["updated_at"],
                }
            )
        return result

    def create_project(self, name: str, graph: dict[str, Any] | None = None, project_id: str | None = None) -> dict[str, Any]:
        project_id = project_id or "p_" + uuid.uuid4().hex[:10]
        graph = graph or {"nodes": [], "edges": []}
        ts = now_iso()
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO projects (id, name, graph_json, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                (project_id, name, json.dumps(graph, ensure_ascii=False), ts, ts),
            )
        return self.get_project(project_id)

    def get_project(self, project_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        if row is None:
            return None
        return {
            "id": row["id"],
            "name": row["name"],
            "graph": json.loads(row["graph_json"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def update_project_graph(self, project_id: str, graph: dict[str, Any]) -> dict[str, Any] | None:
        ts = now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE projects SET graph_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(graph, ensure_ascii=False), ts, project_id),
            )
            if cur.rowcount == 0:
                return None
        return self.get_project(project_id)

    def rename_project(self, project_id: str, name: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            conn.execute("UPDATE projects SET name = ?, updated_at = ? WHERE id = ?", (name, now_iso(), project_id))
        return self.get_project(project_id)

    def duplicate_project(self, project_id: str, name: str | None = None) -> dict[str, Any] | None:
        source = self.get_project(project_id)
        if not source:
            return None
        title = (name or "").strip() or f"{source['name']} (копия)"
        return self.create_project(title[:200], json.loads(json.dumps(source["graph"])))

    def _stop_run_process(self, pid: int | None) -> None:
        if not pid or int(pid) == os.getpid():
            return
        pid = int(pid)
        try:
            pgid = os.getpgid(pid)
        except Exception:
            pgid = None
        try:
            if pgid is not None:
                os.killpg(pgid, signal.SIGTERM)
            else:
                os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        except Exception:
            try:
                os.kill(pid, signal.SIGTERM)
            except Exception:
                return
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            except Exception:
                break
            time.sleep(0.05)
        try:
            if pgid is not None:
                os.killpg(pgid, signal.SIGKILL)
            else:
                os.kill(pid, signal.SIGKILL)
        except Exception:
            pass

    def delete_project(self, project_id: str) -> None:
        with self.connect() as conn:
            active_rows = conn.execute(
                "SELECT id, pid FROM runs WHERE project_id = ? AND status IN ('queued', 'running')",
                (project_id,),
            ).fetchall()
        for row in active_rows:
            self._stop_run_process(row["pid"])
        with self.connect() as conn:
            run_rows = conn.execute("SELECT id FROM runs WHERE project_id = ?", (project_id,)).fetchall()
            conn.execute("DELETE FROM run_nodes WHERE run_id IN (SELECT id FROM runs WHERE project_id = ?)", (project_id,))
            conn.execute("DELETE FROM run_metrics WHERE project_id = ?", (project_id,))
            # Saved models form a global reusable library; keep artifacts for other projects.
            conn.execute("UPDATE models SET project_id = NULL WHERE project_id = ?", (project_id,))
            conn.execute("DELETE FROM runs WHERE project_id = ?", (project_id,))
            conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        for row in run_rows:
            shutil.rmtree(self.runs_root / safe_path_component(row["id"]), ignore_errors=True)
        shutil.rmtree(self.checkpoint_root / safe_path_component(project_id), ignore_errors=True)

    # ---------- connections ----------
    def list_connections(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM connections ORDER BY created_at").fetchall()
        return [dict(row) for row in rows]

    def get_connection(self, connection_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM connections WHERE id = ?", (connection_id,)).fetchone()
        return dict(row) if row else None

    def add_connection(self, data: dict[str, Any], connection_id: str | None = None) -> dict[str, Any]:
        from .blocks import connection_options_json, validate_connection_port, validate_password_env

        conn_id = connection_id or "conn_" + uuid.uuid4().hex[:8]
        options = connection_options_json(data.get("options"))
        port = validate_connection_port(data.get("port"))
        password_env = validate_password_env(data.get("password_env"))
        with self.connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO connections (id, name, kind, host, port, database, username, password_env, options, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    conn_id,
                    data.get("name") or "Без имени",
                    data.get("kind") or "sqlite",
                    data.get("host") or None,
                    port,
                    data.get("database") or None,
                    data.get("username") or None,
                    password_env,
                    options,
                    now_iso(),
                ),
            )
        return self.get_connection(conn_id)  # type: ignore[return-value]

    def update_connection(self, connection_id: str, data: dict[str, Any]) -> dict[str, Any] | None:
        from .blocks import connection_options_json, validate_connection_port, validate_password_env

        options = connection_options_json(data.get("options"))
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE connections SET name = ?, kind = ?, host = ?, port = ?, database = ?, "
                "username = ?, password_env = ?, options = ? WHERE id = ?",
                (
                    data.get("name") or "Без имени",
                    data.get("kind") or "sqlite",
                    data.get("host") or None,
                    validate_connection_port(data.get("port")),
                    data.get("database") or None,
                    data.get("username") or None,
                    validate_password_env(data.get("password_env")),
                    options,
                    connection_id,
                ),
            )
            if cur.rowcount == 0:
                return None
        return self.get_connection(connection_id)

    def delete_connection(self, connection_id: str) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM connections WHERE id = ?", (connection_id,))

    # ---------- runs ----------
    def create_run(
        self,
        project_id: str,
        graph: dict[str, Any],
        target_node_id: str | None = None,
        refresh_sources: bool = False,
        refresh_checkpoints: list[str] | None = None,
    ) -> dict[str, Any]:
        run_id = "run_" + uuid.uuid4().hex[:10]
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO runs (id, project_id, status, target_node_id, refresh_sources, refresh_checkpoints, graph_json, created_at) "
                "VALUES (?, ?, 'queued', ?, ?, ?, ?, ?)",
                (
                    run_id,
                    project_id,
                    target_node_id,
                    int(refresh_sources),
                    json.dumps(refresh_checkpoints or []),
                    json.dumps(graph, ensure_ascii=False),
                    now_iso(),
                ),
            )
            for node in graph.get("nodes", []):
                if node.get("draft"):
                    continue
                conn.execute(
                    "INSERT OR IGNORE INTO run_nodes (run_id, node_id, status) VALUES (?, ?, 'pending')",
                    (run_id, node["id"]),
                )
        return self.get_run(run_id)  # type: ignore[return-value]

    def update_run(self, run_id: str, **fields: Any) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k} = ?" for k in fields)
        values = list(fields.values()) + [run_id]
        with self.connect() as conn:
            conn.execute(f"UPDATE runs SET {cols} WHERE id = ?", values)

    def mark_run_running(self, run_id: str, started_at: str, pid: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE runs SET status = 'running', started_at = ?, pid = ? WHERE id = ? AND status = 'queued'",
                (started_at, pid, run_id),
            )
            return cur.rowcount > 0

    def recover_interrupted_runs(self) -> int:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT id, pid, status FROM runs WHERE status IN ('queued', 'running')"
            ).fetchall()
            recovered = 0
            for row in rows:
                pid = row["pid"]
                alive = False
                if pid and int(pid) > 1:
                    try:
                        os.kill(int(pid), 0)
                        alive = True
                    except ProcessLookupError:
                        alive = False
                    except PermissionError:
                        alive = True
                    except OSError:
                        alive = False
                if alive:
                    continue
                # A queued run without a worker pid may still be started/cancelled by the current process.
                if row["status"] == "queued" and not pid:
                    continue
                conn.execute(
                    "UPDATE runs SET status = 'failed', error = ?, finished_at = ? WHERE id = ?",
                    ("Worker-процесс прерван: сервер был перезапущен", now_iso(), row["id"]),
                )
                conn.execute(
                    "UPDATE run_nodes SET status = 'failed', error = ? "
                    "WHERE run_id = ? AND status IN ('pending', 'running')",
                    ("Запуск прерван", row["id"]),
                )
                recovered += 1
        return recovered

    def update_run_node(self, run_id: str, node_id: str, **fields: Any) -> None:
        if "outputs" in fields:
            fields["outputs_json"] = json.dumps(fields.pop("outputs"), ensure_ascii=False)
        if "metrics" in fields:
            fields["metrics_json"] = json.dumps(fields.pop("metrics"), ensure_ascii=False)
        if not fields:
            return
        cols = ", ".join(f"{k} = ?" for k in fields)
        values = list(fields.values()) + [run_id, node_id]
        with self.connect() as conn:
            conn.execute(f"UPDATE run_nodes SET {cols} WHERE run_id = ? AND node_id = ?", values)

    def add_run_metrics(self, run_id: str, project_id: str, node_id: str, metrics: dict[str, Any]) -> None:
        with self.connect() as conn:
            for key, value in metrics.items():
                if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                    conn.execute(
                        "INSERT OR REPLACE INTO run_metrics (run_id, project_id, node_id, metric, value) VALUES (?, ?, ?, ?, ?)",
                        (run_id, project_id, node_id, key, float(value)),
                    )

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                return None
            nodes = conn.execute("SELECT * FROM run_nodes WHERE run_id = ?", (run_id,)).fetchall()
            metrics = conn.execute("SELECT * FROM run_metrics WHERE run_id = ?", (run_id,)).fetchall()
        data = dict(row)
        data["refresh_sources"] = bool(data["refresh_sources"])
        data["refresh_checkpoints"] = json.loads(data.pop("refresh_checkpoints") or "[]")
        data.pop("graph_json", None)
        node_map = {}
        for n in nodes:
            nd = dict(n)
            nd["outputs"] = json.loads(nd.pop("outputs_json") or "null")
            nd["metrics"] = json.loads(nd.pop("metrics_json") or "null")
            nd["stale"] = bool(nd["stale"])
            node_map[nd["node_id"]] = nd
        data["nodes"] = node_map
        data["metrics"] = {}
        for m in metrics:
            data["metrics"].setdefault(m["node_id"], {})[m["metric"]] = m["value"]
        return data

    def get_run_graph(self, run_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT graph_json FROM runs WHERE id = ?", (run_id,)).fetchone()
        return json.loads(row["graph_json"]) if row else None

    def list_runs(self, project_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM runs WHERE project_id = ? ORDER BY created_at DESC, rowid DESC LIMIT ?", (project_id, limit)
            ).fetchall()
            metrics_rows = conn.execute(
                "SELECT run_id, node_id, metric, value FROM run_metrics WHERE project_id = ?", (project_id,)
            ).fetchall()
        metrics_by_run: dict[str, dict[str, dict[str, float]]] = {}
        for m in metrics_rows:
            metrics_by_run.setdefault(m["run_id"], {}).setdefault(m["node_id"], {})[m["metric"]] = m["value"]
        result = []
        for row in rows:
            result.append(
                {
                    "id": row["id"],
                    "project_id": row["project_id"],
                    "status": row["status"],
                    "target_node_id": row["target_node_id"],
                    "refresh_sources": bool(row["refresh_sources"]),
                    "created_at": row["created_at"],
                    "started_at": row["started_at"],
                    "finished_at": row["finished_at"],
                    "error": row["error"],
                    "metrics": metrics_by_run.get(row["id"], {}),
                }
            )
        return result

    def delete_run(self, run_id: str) -> bool:
        with self.connect() as conn:
            row = conn.execute("SELECT id, status FROM runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                return False
            if row["status"] in ("queued", "running"):
                raise ValueError("Нельзя удалить активный запуск")
            conn.execute("DELETE FROM run_nodes WHERE run_id = ?", (run_id,))
            conn.execute("DELETE FROM run_metrics WHERE run_id = ?", (run_id,))
            conn.execute("DELETE FROM runs WHERE id = ?", (run_id,))
        shutil.rmtree(self.runs_root / safe_path_component(run_id), ignore_errors=True)
        return True

    def latest_run_success(self, project_id: str) -> str | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT id FROM runs WHERE project_id = ? AND status = 'success' ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (project_id,),
            ).fetchone()
        return row["id"] if row else None

    # ---------- models ----------
    def add_model(self, data: dict[str, Any]) -> dict[str, Any]:
        model_id = data.get("id") or "model_" + uuid.uuid4().hex[:8]
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO models (id, project_id, node_id, run_id, name, model_type, task, target, features_json, meta_json, path, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    model_id,
                    data.get("project_id"),
                    data.get("node_id"),
                    data.get("run_id"),
                    data.get("name") or data.get("model_type") or "model",
                    data["model_type"],
                    data["task"],
                    data["target"],
                    json.dumps(data.get("features", [])),
                    json.dumps(data.get("meta", {})),
                    data["path"],
                    now_iso(),
                ),
            )
        return self.get_model(model_id)  # type: ignore[return-value]

    def _model_row(self, row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["features"] = json.loads(data.pop("features_json") or "[]")
        data["meta"] = json.loads(data.pop("meta_json") or "{}")
        return data

    def get_model(self, model_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM models WHERE id = ?", (model_id,)).fetchone()
        return self._model_row(row) if row else None

    def list_models(self, project_id: str | None = None) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if project_id:
                rows = conn.execute("SELECT * FROM models WHERE project_id = ? ORDER BY created_at DESC, rowid DESC", (project_id,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM models ORDER BY created_at DESC, rowid DESC").fetchall()
        return [self._model_row(r) for r in rows]

    def rename_model(self, model_id: str, name: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            cur = conn.execute("UPDATE models SET name = ? WHERE id = ?", (name, model_id))
            if cur.rowcount == 0:
                return None
        return self.get_model(model_id)

    def update_model_meta(self, model_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM models WHERE id = ?", (model_id,)).fetchone()
            if row is None:
                return None
            record = self._model_row(row)
            meta = dict(record.get("meta") or {})
            meta.update(updates)
            conn.execute(
                "UPDATE models SET meta_json = ? WHERE id = ?",
                (json.dumps(meta, ensure_ascii=False), model_id),
            )
        return self.get_model(model_id)

    def duplicate_model(self, model_id: str) -> dict[str, Any] | None:
        record = self.get_model(model_id)
        if not record:
            return None
        source = Path(str(record.get("path") or ""))
        if not source.is_file():
            raise FileNotFoundError("Файл модели не найден")
        new_id = "model_" + uuid.uuid4().hex[:8]
        models_dir = self.artifacts_root / "models"
        models_dir.mkdir(parents=True, exist_ok=True)
        dest = models_dir / f"{new_id}.joblib"
        shutil.copy2(source, dest)
        meta = dict(record.get("meta") or {})
        meta["parent_model_id"] = record["id"]
        Path(str(dest) + ".meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        name = f"{record['name']} (копия)"[:200]
        return self.add_model(
            {
                "id": new_id,
                "project_id": record.get("project_id"),
                "node_id": record.get("node_id"),
                "run_id": record.get("run_id"),
                "name": name,
                "model_type": record["model_type"],
                "task": record["task"],
                "target": record["target"],
                "features": record.get("features", []),
                "meta": meta,
                "path": str(dest),
            }
        )

    def delete_model(self, model_id: str) -> bool:
        record = self.get_model(model_id)
        if not record:
            return False
        with self.connect() as conn:
            conn.execute("DELETE FROM models WHERE id = ?", (model_id,))
        path = Path(str(record.get("path") or ""))
        models_dir = (self.artifacts_root / "models").resolve()
        try:
            resolved = path.resolve()
            if resolved.parent == models_dir:
                for p in (resolved, Path(str(resolved) + ".meta.json")):
                    if p.is_file():
                        p.unlink()
        except OSError:
            pass
        return True

    # ---------- checkpoints & paths ----------
    def cache_dir(self, fingerprint: str) -> Path:
        return self.cache_root / safe_path_component(fingerprint)

    def _checkpoint_base(self, node_id: str, project_id: str | None) -> Path:
        scope = safe_path_component(project_id or "_default")
        return self.checkpoint_root / scope / safe_path_component(node_id)

    def checkpoint_dir(self, node_id: str, output_fingerprint: str, project_id: str | None = None) -> Path:
        return self._checkpoint_base(node_id, project_id) / safe_path_component(output_fingerprint)

    def get_pin(self, node_id: str, project_id: str | None = None) -> dict[str, Any] | None:
        path = self._checkpoint_base(node_id, project_id) / "pin.json"
        if not path.exists():
            return None
        try:
            pin = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(pin, dict):
            return None
        if not isinstance(pin.get("source_fingerprint"), str) or not isinstance(pin.get("output_fingerprint"), str):
            return None
        output_dir = self.checkpoint_dir(node_id, pin["output_fingerprint"], project_id)
        if not output_dir.exists() or not (output_dir / ".complete").exists():
            return None
        return pin

    def save_pin(
        self,
        node_id: str,
        source_fingerprint: str,
        output_fingerprint: str,
        project_id: str | None = None,
    ) -> None:
        if project_id and self.get_project(project_id) is None:
            return
        path = self._checkpoint_base(node_id, project_id)
        path.mkdir(parents=True, exist_ok=True)
        (path / "pin.json").write_text(
            json.dumps({"source_fingerprint": source_fingerprint, "output_fingerprint": output_fingerprint, "updated_at": now_iso()}),
            encoding="utf-8",
        )

    def run_dir(self, run_id: str) -> Path:
        path = self.runs_root / safe_path_component(run_id)
        path.mkdir(parents=True, exist_ok=True)
        return path

    # ---------- demo ----------
    def _seed_demo(self) -> None:
        demo_db = self.data_dir / "demo.sqlite"
        if not demo_db.exists():
            self._create_demo_db(demo_db)
        conn = self.add_connection(
            {
                "name": "Demo SQLite (churn)",
                "kind": "sqlite",
                "database": str(demo_db),
            }
        )
        conn_id = conn["id"]
        graph = {
            "nodes": [
                {
                    "id": "src_customers",
                    "type": "sql_source",
                    "params": {
                        "connection_id": conn_id,
                        "query": "SELECT customer_id, age, region, churn FROM customers",
                    },
                    "position": {"x": 20, "y": 30},
                },
                {
                    "id": "fill_age",
                    "type": "fill_missing",
                    "params": {"columns": "age", "strategy": "mean", "value": ""},
                    "position": {"x": 244, "y": 30},
                },
                {
                    "id": "src_orders",
                    "type": "sql_source",
                    "params": {
                        "connection_id": conn_id,
                        "query": "SELECT customer_id, amount FROM orders",
                    },
                    "position": {"x": 20, "y": 250},
                },
                {
                    "id": "agg_orders",
                    "type": "group_by",
                    "params": {
                        "group_columns": "customer_id",
                        "aggregations": "total_amount = sum(amount)\norders = count(*)",
                    },
                    "position": {"x": 244, "y": 250},
                },
                {
                    "id": "join_orders",
                    "type": "join",
                    "params": {"how": "left", "left_on": "customer_id", "right_on": "customer_id"},
                    "position": {"x": 468, "y": 140},
                },
                {
                    "id": "fill_amount",
                    "type": "fill_missing",
                    "params": {"columns": "total_amount, orders", "strategy": "constant", "value": "0"},
                    "position": {"x": 692, "y": 140},
                },
                {
                    "id": "split_data",
                    "type": "split",
                    "params": {"test_percent": 25, "seed": 42, "stratify": "churn"},
                    "position": {"x": 916, "y": 140},
                },
                {
                    "id": "train_model",
                    "type": "train",
                    "params": {
                        "model_type": "random_forest_classifier",
                        "target": "churn",
                        "features": "age, total_amount, orders",
                        "hyperparams": "{}",
                        "seed": 42,
                    },
                    "position": {"x": 1140, "y": 30},
                },
                {
                    "id": "evaluate_model",
                    "type": "evaluate",
                    "params": {"prediction_column": "prediction"},
                    "position": {"x": 1364, "y": 140},
                },
            ],
            "edges": [
                {"id": "e1", "source": "src_customers", "sourceHandle": "out", "target": "fill_age", "targetHandle": "in"},
                {"id": "e2", "source": "fill_age", "sourceHandle": "out", "target": "join_orders", "targetHandle": "left"},
                {"id": "e3", "source": "src_orders", "sourceHandle": "out", "target": "agg_orders", "targetHandle": "in"},
                {"id": "e4", "source": "agg_orders", "sourceHandle": "out", "target": "join_orders", "targetHandle": "right"},
                {"id": "e5", "source": "join_orders", "sourceHandle": "out", "target": "fill_amount", "targetHandle": "in"},
                {"id": "e6", "source": "fill_amount", "sourceHandle": "out", "target": "split_data", "targetHandle": "in"},
                {"id": "e7", "source": "split_data", "sourceHandle": "train", "target": "train_model", "targetHandle": "train"},
                {"id": "e8", "source": "train_model", "sourceHandle": "model", "target": "evaluate_model", "targetHandle": "model"},
                {"id": "e9", "source": "split_data", "sourceHandle": "test", "target": "evaluate_model", "targetHandle": "data"},
            ],
        }
        self.create_project("Demo: churn prediction", graph, project_id="demo")

    @staticmethod
    def _create_demo_db(path: Path) -> None:
        rng = random.Random(7)
        con = sqlite3.connect(path)
        con.executescript(
            """
            CREATE TABLE customers (
                customer_id INTEGER PRIMARY KEY,
                name TEXT,
                age REAL,
                region TEXT,
                churn INTEGER
            );
            CREATE TABLE orders (
                order_id INTEGER PRIMARY KEY AUTOINCREMENT,
                customer_id INTEGER,
                amount REAL,
                order_date TEXT
            );
            """
        )
        regions = ["North", "South", "East", "West"]
        customers = []
        orders = []
        for cid in range(1, 261):
            age = rng.randint(18, 70)
            age_db = None if rng.random() < 0.06 else float(age)
            n_orders = rng.choice([0, 1, 1, 2, 2, 3, 4, 5])
            total = 0.0
            for _ in range(n_orders):
                amount = round(rng.uniform(10, 200), 2)
                total += amount
                day = rng.randint(1, 28)
                month = rng.randint(1, 12)
                orders.append((cid, amount, f"2025-{month:02d}-{day:02d}"))
            logit = -0.6 + 0.04 * age - 0.22 * n_orders - 0.003 * total
            p = 1 / (1 + math.exp(-logit))
            churn = 1 if rng.random() < p else 0
            customers.append((cid, f"Customer {cid}", age_db, rng.choice(regions), churn))
        con.executemany("INSERT INTO customers (customer_id, name, age, region, churn) VALUES (?, ?, ?, ?, ?)", customers)
        con.executemany("INSERT INTO orders (customer_id, amount, order_date) VALUES (?, ?, ?)", orders)
        con.commit()
        con.close()
