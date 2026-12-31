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

from .migrations import relative_to_data_dir, run_migrations


HOST_RUN_ACTIVE_STATUSES = ("queued", "running")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _expired(expires_at: str | None, ts: str) -> bool:
    if not expires_at:
        return False
    try:
        expires = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
        now = datetime.fromisoformat(ts)
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        return expires <= now
    except (TypeError, ValueError):
        return str(expires_at) <= ts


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


def resolve_model_path(value: str | Path, data_dir: str | Path | None = None) -> Path:
    """Resolve a stored model path against the current data directory."""
    path = Path(str(value))
    if path.is_absolute():
        return path
    if data_dir is None:
        root = Path(__file__).resolve().parents[3]
        data_dir = os.environ.get("MLSTUDIO_DATA_DIR", root / "data")
    return Path(data_dir) / path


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
        self.datasets_root = self.data_dir / "datasets"
        self.runs_root = self.data_dir / "runs"
        for path in (
            self.cache_root,
            self.checkpoint_root,
            self.artifacts_root / "models",
            self.datasets_root,
            self.runs_root,
        ):
            path.mkdir(parents=True, exist_ok=True)
        self.init_db()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def resolve_model_path(self, value: str | Path) -> Path:
        return resolve_model_path(value, self.data_dir)

    def _store_path(self, value: str | Path) -> str:
        return relative_to_data_dir(self.data_dir, str(value))

    def _expand_outputs(self, outputs: Any) -> Any:
        if not isinstance(outputs, dict):
            return outputs
        return {
            key: str(self.resolve_model_path(value)) if isinstance(value, str) and value else value
            for key, value in outputs.items()
        }

    def _shrink_outputs(self, outputs: Any) -> Any:
        if not isinstance(outputs, dict):
            return outputs
        return {
            key: self._store_path(value) if isinstance(value, str) and value else value
            for key, value in outputs.items()
        }

    def init_db(self) -> None:
        with self.connect() as conn:
            run_migrations(conn, self.data_dir)
            ts = now_iso()
            conn.execute(
                "INSERT OR IGNORE INTO teams (id, name, created_at) VALUES ('default', 'Общая команда', ?)",
                (ts,),
            )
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
            conn.execute(
                "INSERT OR IGNORE INTO team_members (team_id, user_id, role, created_at) VALUES ('default', ?, ?, ?)",
                (user_id, "owner" if role == "admin" else "editor", ts),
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

    def add_session(
        self,
        token_hash: str,
        user_id: str,
        csrf_token: str,
        expires_at: str,
        ip: str | None = None,
        user_agent: str | None = None,
    ) -> None:
        ts = now_iso()
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO sessions (token_hash, user_id, csrf_token, created_at, expires_at, last_seen_at, ip, user_agent) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (token_hash, user_id, csrf_token, ts, expires_at, ts, ip, user_agent),
            )

    @staticmethod
    def _session_public_id(token_hash: str) -> str:
        return hashlib.sha256(("mlstudio-session:" + token_hash).encode("utf-8")).hexdigest()[:24]

    def list_user_sessions(self, user_id: str, current_token_hash: str | None = None) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT token_hash, created_at, expires_at, last_seen_at, ip, user_agent FROM sessions "
                "WHERE user_id = ? AND expires_at > ? ORDER BY created_at DESC, rowid DESC",
                (user_id, now_iso()),
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            token_hash = item.pop("token_hash")
            item["id"] = self._session_public_id(token_hash)
            item["is_current"] = bool(current_token_hash and token_hash == current_token_hash)
            item["user_agent"] = (item.get("user_agent") or "")[:300]
            result.append(item)
        return result

    def revoke_user_session(self, user_id: str, public_id: str) -> str | None:
        """Delete a session owned by user_id. Returns 'current', 'other' or None."""
        with self.connect() as conn:
            rows = conn.execute("SELECT token_hash FROM sessions WHERE user_id = ?", (user_id,)).fetchall()
            for row in rows:
                if self._session_public_id(row["token_hash"]) == public_id:
                    conn.execute("DELETE FROM sessions WHERE token_hash = ?", (row["token_hash"],))
                    return "other"
        return None

    def revoke_other_user_sessions(self, user_id: str, keep_token_hash: str | None) -> int:
        with self.connect() as conn:
            if keep_token_hash:
                cur = conn.execute(
                    "DELETE FROM sessions WHERE user_id = ? AND token_hash != ?",
                    (user_id, keep_token_hash),
                )
            else:
                cur = conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
            return int(cur.rowcount or 0)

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

    # ---------- personal API tokens ----------
    def create_api_token(
        self, user_id: str, name: str, token_hash: str, expires_at: str | None = None
    ) -> dict[str, Any]:
        token_id = "tok_" + uuid.uuid4().hex[:10]
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO api_tokens (id, user_id, name, token_hash, created_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (token_id, user_id, name, token_hash, now_iso(), expires_at),
            )
            row = conn.execute(
                "SELECT id, user_id, name, created_at, expires_at, last_used_at, revoked_at FROM api_tokens WHERE id = ?",
                (token_id,),
            ).fetchone()
        return dict(row)

    def list_api_tokens(self, user_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT id, user_id, name, created_at, expires_at, last_used_at, revoked_at FROM api_tokens "
                "WHERE user_id = ? ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (user_id, max(1, min(int(limit), 200))),
            ).fetchall()
        return [dict(r) for r in rows]

    def revoke_api_token(self, user_id: str, token_id: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE api_tokens SET revoked_at = ? WHERE id = ? AND user_id = ? AND revoked_at IS NULL",
                (now_iso(), token_id, user_id),
            )
            return cur.rowcount > 0

    def revoke_all_api_tokens(self, user_id: str) -> int:
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE api_tokens SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                (now_iso(), user_id),
            )
            return int(cur.rowcount or 0)

    def use_api_token(self, token_hash: str) -> dict[str, Any] | None:
        ts = now_iso()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT t.id AS token_id, t.expires_at, t.revoked_at, "
                "u.id, u.username, u.role, u.disabled, u.created_at AS user_created_at, u.last_login_at "
                "FROM api_tokens t JOIN users u ON u.id = t.user_id WHERE t.token_hash = ?",
                (token_hash,),
            ).fetchone()
            if row is None or row["disabled"] or row["revoked_at"]:
                return None
            if row["expires_at"] and row["expires_at"] <= ts:
                return None
            conn.execute("UPDATE api_tokens SET last_used_at = ? WHERE id = ?", (ts, row["token_id"]))
        return {
            "token_id": row["token_id"],
            "user": {
                "id": row["id"],
                "username": row["username"],
                "role": row["role"],
                "disabled": bool(row["disabled"]),
                "created_at": row["user_created_at"],
                "last_login_at": row["last_login_at"],
            },
        }

    # ---------- service tokens ----------
    def create_service_token(
        self,
        team_id: str,
        name: str,
        token_hash: str,
        created_by: str | None,
        model_id: str | None = None,
        expires_at: str | None = None,
    ) -> dict[str, Any]:
        token_id = "svc_" + uuid.uuid4().hex[:10]
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO service_tokens (id, team_id, model_id, name, token_hash, created_by, created_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (token_id, team_id, model_id, name, token_hash, created_by, now_iso(), expires_at),
            )
            row = conn.execute(
                "SELECT id, team_id, model_id, name, created_by, created_at, expires_at, revoked_at, last_used_at "
                "FROM service_tokens WHERE id = ?",
                (token_id,),
            ).fetchone()
        return dict(row)

    def list_service_tokens(
        self,
        team_ids: set[str] | None = None,
        team_id: str | None = None,
        model_id: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if team_id:
            clauses.append("team_id = ?")
            params.append(team_id)
        if team_ids is not None:
            if not team_ids:
                return []
            placeholders = ",".join("?" for _ in team_ids)
            clauses.append(f"team_id IN ({placeholders})")
            params.extend(sorted(team_ids))
        if model_id:
            clauses.append("model_id = ?")
            params.append(model_id)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT id, team_id, model_id, name, created_by, created_at, expires_at, revoked_at, last_used_at "
                f"FROM service_tokens{where} ORDER BY created_at DESC, rowid DESC",
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def get_service_token(self, token_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT id, team_id, model_id, name, created_by, created_at, expires_at, revoked_at, last_used_at "
                "FROM service_tokens WHERE id = ?",
                (token_id,),
            ).fetchone()
        return dict(row) if row else None

    def get_service_token_by_hash(self, token_hash: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT id, team_id, model_id, name, created_by, created_at, expires_at, revoked_at, last_used_at "
                "FROM service_tokens WHERE token_hash = ?",
                (token_hash,),
            ).fetchone()
        return dict(row) if row else None

    def mark_service_token_used(self, token_id: str) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE service_tokens SET last_used_at = ? WHERE id = ?", (now_iso(), token_id))

    def revoke_service_token(self, token_id: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE service_tokens SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                (now_iso(), token_id),
            )
            return cur.rowcount > 0

    def add_audit(
        self,
        actor: str | None,
        action: str,
        target: str | None = None,
        detail: str | None = None,
        ip: str | None = None,
        project_id: str | None = None,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO audit_events (actor, action, target, detail, ip, project_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (actor, action, target, detail, ip, project_id, now_iso()),
            )

    def list_project_audit(
        self, project_id: str, limit: int = 100, action: str | None = None
    ) -> list[dict[str, Any]]:
        clauses = ["project_id = ?"]
        params: list[Any] = [project_id]
        if action and action.strip():
            clauses.append("action LIKE ? ESCAPE '\\'")
            escaped = action.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            params.append(escaped + "%")
        params.append(max(1, min(int(limit), 200)))
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT id, actor, action, target, detail, project_id, created_at "
                f"FROM audit_events WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ?",
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def list_audit(
        self,
        limit: int = 100,
        *,
        actor: str | None = None,
        action: str | None = None,
        query: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if actor and actor.strip():
            clauses.append("actor = ?")
            params.append(actor.strip())
        if action and action.strip():
            clauses.append("action LIKE ? ESCAPE '\\'")
            escaped = action.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            params.append(escaped + "%")
        if query and query.strip():
            clauses.append(
                "(actor LIKE ? OR action LIKE ? OR target LIKE ? OR detail LIKE ? OR ip LIKE ?)"
            )
            like = "%" + query.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            params.extend([like, like, like, like, like])
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(max(1, min(int(limit), 5000)))
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM audit_events{where} ORDER BY id DESC LIMIT ?", params
            ).fetchall()
        return [dict(r) for r in rows]

    # ---------- teams ----------
    def list_teams(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT t.id, t.name, t.created_at, "
                "(SELECT COUNT(*) FROM team_members m WHERE m.team_id = t.id) AS member_count, "
                "(SELECT COUNT(*) FROM projects p WHERE p.team_id = t.id) AS project_count "
                "FROM teams t ORDER BY CASE WHEN t.id = 'default' THEN 0 ELSE 1 END, t.created_at"
            ).fetchall()
        return [dict(r) for r in rows]

    def get_team(self, team_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM teams WHERE id = ?", (team_id,)).fetchone()
        return dict(row) if row else None

    def create_team(self, name: str, owner_id: str | None = None) -> dict[str, Any]:
        team_id = "team_" + uuid.uuid4().hex[:10]
        ts = now_iso()
        with self.connect() as conn:
            conn.execute("INSERT INTO teams (id, name, created_at) VALUES (?, ?, ?)", (team_id, name, ts))
            if owner_id:
                conn.execute(
                    "INSERT INTO team_members (team_id, user_id, role, created_at) VALUES (?, ?, 'owner', ?)",
                    (team_id, owner_id, ts),
                )
        return self.get_team(team_id)  # type: ignore[return-value]

    def rename_team(self, team_id: str, name: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            cur = conn.execute("UPDATE teams SET name = ? WHERE id = ?", (name, team_id))
            if cur.rowcount == 0:
                return None
        return self.get_team(team_id)

    def delete_team(self, team_id: str) -> bool:
        if team_id == "default":
            return False
        with self.connect() as conn:
            conn.execute("UPDATE projects SET team_id = 'default' WHERE team_id = ?", (team_id,))
            conn.execute("UPDATE models SET team_id = 'default' WHERE team_id = ?", (team_id,))
            conn.execute("UPDATE connections SET team_id = 'default' WHERE team_id = ?", (team_id,))
            conn.execute("UPDATE datasets SET team_id = 'default' WHERE team_id = ?", (team_id,))
            conn.execute("UPDATE batch_jobs SET team_id = 'default' WHERE team_id = ?", (team_id,))
            conn.execute("DELETE FROM team_members WHERE team_id = ?", (team_id,))
            conn.execute("DELETE FROM team_invites WHERE team_id = ?", (team_id,))
            conn.execute("DELETE FROM service_tokens WHERE team_id = ?", (team_id,))
            cur = conn.execute("DELETE FROM teams WHERE id = ?", (team_id,))
            return cur.rowcount > 0

    def get_team_member(self, team_id: str, user_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM team_members WHERE team_id = ? AND user_id = ?", (team_id, user_id)
            ).fetchone()
        return dict(row) if row else None

    def list_team_members(self, team_id: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT m.team_id, m.user_id, m.role, m.created_at, u.username, u.role AS global_role, u.disabled "
                "FROM team_members m JOIN users u ON u.id = m.user_id WHERE m.team_id = ? "
                "ORDER BY CASE m.role WHEN 'owner' THEN 0 WHEN 'editor' THEN 1 ELSE 2 END, u.username",
                (team_id,),
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["disabled"] = bool(item.get("disabled"))
            result.append(item)
        return result

    def upsert_team_member(self, team_id: str, user_id: str, role: str) -> dict[str, Any]:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO team_members (team_id, user_id, role, created_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(team_id, user_id) DO UPDATE SET role = excluded.role",
                (team_id, user_id, role, now_iso()),
            )
        return self.get_team_member(team_id, user_id)  # type: ignore[return-value]

    def count_team_owners(self, team_id: str, exclude_user_id: str | None = None) -> int:
        with self.connect() as conn:
            if exclude_user_id:
                row = conn.execute(
                    "SELECT COUNT(*) FROM team_members WHERE team_id = ? AND role = 'owner' AND user_id != ?",
                    (team_id, exclude_user_id),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT COUNT(*) FROM team_members WHERE team_id = ? AND role = 'owner'", (team_id,)
                ).fetchone()
            return int(row[0])

    def remove_team_member(self, team_id: str, user_id: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM team_members WHERE team_id = ? AND user_id = ?", (team_id, user_id))
            return cur.rowcount > 0

    def user_team_roles(self, user_id: str) -> dict[str, str]:
        with self.connect() as conn:
            rows = conn.execute("SELECT team_id, role FROM team_members WHERE user_id = ?", (user_id,)).fetchall()
        return {r["team_id"]: r["role"] for r in rows}

    # ---------- team invites ----------
    _INVITE_FIELDS = "id, team_id, role, created_by, created_at, expires_at, used_at, revoked_at"

    def create_team_invite(
        self, team_id: str, role: str, token_hash: str, created_by: str | None, expires_at: str
    ) -> dict[str, Any]:
        invite_id = "inv_" + uuid.uuid4().hex[:10]
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO team_invites (id, team_id, role, token_hash, created_by, created_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (invite_id, team_id, role, token_hash, created_by, now_iso(), expires_at),
            )
            row = conn.execute(
                f"SELECT {self._INVITE_FIELDS} FROM team_invites WHERE id = ?", (invite_id,)
            ).fetchone()
        return dict(row)

    def list_team_invites(self, team_id: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT {self._INVITE_FIELDS} FROM team_invites WHERE team_id = ? "
                "ORDER BY created_at DESC, rowid DESC",
                (team_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_team_invite(self, invite_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                f"SELECT {self._INVITE_FIELDS} FROM team_invites WHERE id = ?", (invite_id,)
            ).fetchone()
        return dict(row) if row else None

    def get_team_invite_by_token_hash(self, token_hash: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                f"SELECT i.id, i.team_id, i.role, i.created_by, i.created_at, i.expires_at, "
                f"i.used_at, i.revoked_at, t.name AS team_name "
                "FROM team_invites i LEFT JOIN teams t ON t.id = i.team_id WHERE i.token_hash = ?",
                (token_hash,),
            ).fetchone()
        return dict(row) if row else None

    def revoke_team_invite(self, team_id: str, invite_id: str) -> dict[str, Any] | None:
        invite = self.get_team_invite(invite_id)
        if not invite or invite.get("team_id") != team_id:
            return None
        if not invite.get("revoked_at"):
            with self.connect() as conn:
                conn.execute(
                    "UPDATE team_invites SET revoked_at = ? WHERE id = ? AND team_id = ? AND revoked_at IS NULL",
                    (now_iso(), invite_id, team_id),
                )
        return self.get_team_invite(invite_id)

    def accept_team_invite(self, token_hash: str, user_id: str) -> dict[str, Any]:
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT i.id, i.team_id, i.role, i.created_by, i.created_at, i.expires_at, i.used_at, "
                "i.revoked_at, t.name AS team_name FROM team_invites i "
                "LEFT JOIN teams t ON t.id = i.team_id WHERE i.token_hash = ?",
                (token_hash,),
            ).fetchone()
            if row is None:
                conn.rollback()
                return {"ok": False, "error": "not_found"}
            invite = dict(row)
            ts = now_iso()
            if invite["revoked_at"]:
                conn.rollback()
                return {"ok": False, "error": "revoked", "invite": invite}
            if invite["used_at"]:
                conn.rollback()
                return {"ok": False, "error": "used", "invite": invite}
            if _expired(invite["expires_at"], ts):
                conn.rollback()
                return {"ok": False, "error": "expired", "invite": invite}
            cur = conn.execute(
                "UPDATE team_invites SET used_at = ? WHERE id = ? AND used_at IS NULL AND revoked_at IS NULL",
                (ts, invite["id"]),
            )
            if cur.rowcount != 1:
                conn.rollback()
                return {"ok": False, "error": "used", "invite": invite}
            rank = {"viewer": 1, "editor": 2, "owner": 3}
            existing = conn.execute(
                "SELECT role FROM team_members WHERE team_id = ? AND user_id = ?",
                (invite["team_id"], user_id),
            ).fetchone()
            if existing:
                current = existing["role"]
                final_role = invite["role"] if rank.get(invite["role"], 0) > rank.get(current, 0) else current
                if final_role != current:
                    conn.execute(
                        "UPDATE team_members SET role = ? WHERE team_id = ? AND user_id = ?",
                        (final_role, invite["team_id"], user_id),
                    )
            else:
                final_role = invite["role"]
                conn.execute(
                    "INSERT INTO team_members (team_id, user_id, role, created_at) VALUES (?, ?, ?, ?)",
                    (invite["team_id"], user_id, final_role, ts),
                )
            invite["used_at"] = ts
            conn.commit()
            return {
                "ok": True,
                "invite": invite,
                "team": {"id": invite["team_id"], "name": invite.get("team_name")},
                "role": final_role,
            }
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def register_with_invite(self, token_hash: str, username: str, password_hash: str) -> dict[str, Any]:
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT i.id, i.team_id, i.role, i.created_by, i.created_at, i.expires_at, i.used_at, "
                "i.revoked_at, t.name AS team_name FROM team_invites i "
                "LEFT JOIN teams t ON t.id = i.team_id WHERE i.token_hash = ?",
                (token_hash,),
            ).fetchone()
            if row is None:
                conn.rollback()
                return {"ok": False, "error": "not_found"}
            invite = dict(row)
            ts = now_iso()
            if invite["revoked_at"]:
                conn.rollback()
                return {"ok": False, "error": "revoked", "invite": invite}
            if invite["used_at"]:
                conn.rollback()
                return {"ok": False, "error": "used", "invite": invite}
            if _expired(invite["expires_at"], ts):
                conn.rollback()
                return {"ok": False, "error": "expired", "invite": invite}
            existing = conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
            if existing:
                conn.rollback()
                return {"ok": False, "error": "username_taken"}
            user_id = "usr_" + uuid.uuid4().hex[:10]
            conn.execute(
                "INSERT INTO users (id, username, password_hash, role, disabled, created_at) VALUES (?, ?, ?, 'member', 0, ?)",
                (user_id, username, password_hash, ts),
            )
            conn.execute(
                "INSERT INTO team_members (team_id, user_id, role, created_at) VALUES (?, ?, ?, ?)",
                (invite["team_id"], user_id, invite["role"], ts),
            )
            cur = conn.execute(
                "UPDATE team_invites SET used_at = ? WHERE id = ? AND used_at IS NULL AND revoked_at IS NULL",
                (ts, invite["id"]),
            )
            if cur.rowcount != 1:
                conn.rollback()
                return {"ok": False, "error": "used", "invite": invite}
            conn.commit()
            invite["used_at"] = ts
            user = {
                "id": user_id,
                "username": username,
                "role": "member",
                "disabled": False,
                "created_at": ts,
                "last_login_at": None,
            }
            return {
                "ok": True,
                "invite": invite,
                "team": {"id": invite["team_id"], "name": invite.get("team_name")},
                "user": user,
                "role": invite["role"],
            }
        except sqlite3.IntegrityError:
            conn.rollback()
            return {"ok": False, "error": "username_taken"}
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ---------- project locks ----------
    def get_project_lock(self, project_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            conn.execute("DELETE FROM project_locks WHERE project_id = ? AND expires_at <= ?", (project_id, now_iso()))
            row = conn.execute("SELECT * FROM project_locks WHERE project_id = ?", (project_id,)).fetchone()
        return dict(row) if row else None

    def acquire_project_lock(
        self, project_id: str, user_id: str, username: str, ttl_seconds: int = 120
    ) -> dict[str, Any] | None:
        from datetime import timedelta

        now = datetime.now(timezone.utc)
        expires = (now + timedelta(seconds=ttl_seconds)).isoformat(timespec="seconds")
        ts = now.isoformat(timespec="seconds")
        with self.connect() as conn:
            conn.execute("DELETE FROM project_locks WHERE project_id = ? AND expires_at <= ?", (project_id, ts))
            row = conn.execute("SELECT * FROM project_locks WHERE project_id = ?", (project_id,)).fetchone()
            if row is not None and row["user_id"] != user_id:
                return None
            conn.execute(
                "INSERT INTO project_locks (project_id, user_id, username, acquired_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT(project_id) DO UPDATE SET expires_at = excluded.expires_at",
                (project_id, user_id, username, ts, expires),
            )
        return self.get_project_lock(project_id)

    def release_project_lock(self, project_id: str, user_id: str | None = None) -> None:
        with self.connect() as conn:
            if user_id:
                conn.execute("DELETE FROM project_locks WHERE project_id = ? AND user_id = ?", (project_id, user_id))
            else:
                conn.execute("DELETE FROM project_locks WHERE project_id = ?", (project_id,))

    # ---------- project comments ----------
    def list_comments(self, project_id: str, limit: int = 200) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT id, project_id, user_id, author, text, created_at FROM project_comments "
                "WHERE project_id = ? ORDER BY id DESC LIMIT ?",
                (project_id, limit),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def add_comment(self, project_id: str, user_id: str | None, author: str, text: str) -> dict[str, Any]:
        ts = now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO project_comments (project_id, user_id, author, text, created_at) VALUES (?, ?, ?, ?, ?)",
                (project_id, user_id, author, text, ts),
            )
            comment_id = cur.lastrowid
            row = conn.execute(
                "SELECT id, project_id, user_id, author, text, created_at FROM project_comments WHERE id = ?",
                (comment_id,),
            ).fetchone()
        return dict(row)

    def get_comment(self, comment_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT id, project_id, user_id, author, text, created_at FROM project_comments WHERE id = ?",
                (comment_id,),
            ).fetchone()
        return dict(row) if row else None

    def delete_comment(self, comment_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM project_comments WHERE id = ?", (comment_id,))
            return cur.rowcount > 0

    def delete_project_comments(self, project_id: str) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM project_comments WHERE project_id = ?", (project_id,))

    # ---------- remote hosts ----------
    def list_hosts(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT h.*, t.name AS team_name FROM hosts h "
                "LEFT JOIN teams t ON t.id = h.team_id "
                "ORDER BY h.name COLLATE NOCASE, h.created_at"
            ).fetchall()
        return [dict(r) for r in rows]

    def get_host(self, host_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT h.*, t.name AS team_name FROM hosts h "
                "LEFT JOIN teams t ON t.id = h.team_id WHERE h.id = ?",
                (host_id,),
            ).fetchone()
        return dict(row) if row else None

    def create_host(
        self, fields: dict[str, Any], created_by: str | None = None, team_id: str = "default"
    ) -> dict[str, Any]:
        host_id = "host_" + uuid.uuid4().hex[:10]
        ts = now_iso()
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO hosts (id, name, host, port, username, identity_file, remote_dir, description, team_id, created_by, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    host_id, fields["name"], fields["host"], int(fields["port"]), fields["username"],
                    fields.get("identity_file"), fields["remote_dir"], fields.get("description", ""),
                    team_id, created_by, ts, ts,
                ),
            )
        return self.get_host(host_id)  # type: ignore[return-value]

    def update_host(self, host_id: str, fields: dict[str, Any], team_id: str = "default") -> dict[str, Any] | None:
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE hosts SET name = ?, host = ?, port = ?, username = ?, identity_file = ?, remote_dir = ?, description = ?, team_id = ?, updated_at = ? WHERE id = ?",
                (
                    fields["name"], fields["host"], int(fields["port"]), fields["username"],
                    fields.get("identity_file"), fields["remote_dir"], fields.get("description", ""),
                    team_id, now_iso(), host_id,
                ),
            )
            if cur.rowcount == 0:
                return None
        return self.get_host(host_id)

    def delete_host(self, host_id: str) -> bool:
        with self.connect() as conn:
            conn.execute("DELETE FROM host_runs WHERE host_id = ?", (host_id,))
            cur = conn.execute("DELETE FROM hosts WHERE id = ?", (host_id,))
            return cur.rowcount > 0

    def create_host_run(
        self,
        host_id: str,
        project_id: str,
        user_id: str | None,
        filename: str,
        timeout_seconds: int,
        *,
        status: str = "running",
    ) -> dict[str, Any]:
        run_id = "hrun_" + uuid.uuid4().hex[:12]
        ts = now_iso()
        active = status in HOST_RUN_ACTIVE_STATUSES
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO host_runs "
                "(id, host_id, project_id, user_id, filename, status, timeout_seconds, "
                "stdout, stderr, exit_code, created_at, started_at, finished_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, '', '', NULL, ?, ?, ?)",
                (
                    run_id, host_id, project_id, user_id, filename, status, int(timeout_seconds),
                    ts, ts if active else None, None if active else ts,
                ),
            )
        return self.get_host_run(run_id)  # type: ignore[return-value]

    def get_host_run(self, run_id: str, host_id: str | None = None) -> dict[str, Any] | None:
        with self.connect() as conn:
            if host_id is None:
                row = conn.execute("SELECT * FROM host_runs WHERE id = ?", (run_id,)).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM host_runs WHERE id = ? AND host_id = ?", (run_id, host_id)
                ).fetchone()
        return dict(row) if row else None

    def list_host_runs(
        self, host_id: str, limit: int = 100, *, status: str | None = None
    ) -> list[dict[str, Any]]:
        clauses = ["host_id = ?"]
        params: list[Any] = [host_id]
        if status:
            clauses.append("status = ?")
            params.append(status)
        params.append(max(1, min(int(limit), 200)))
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM host_runs WHERE " + " AND ".join(clauses)
                + " ORDER BY created_at DESC, rowid DESC LIMIT ?",
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def update_host_run(self, run_id: str, **fields: Any) -> dict[str, Any] | None:
        allowed = {
            "status", "stdout", "stderr", "exit_code", "started_at",
            "finished_at", "filename", "timeout_seconds", "project_id", "user_id",
        }
        updates = {key: value for key, value in fields.items() if key in allowed}
        if "status" in updates:
            if updates["status"] in HOST_RUN_ACTIVE_STATUSES:
                updates.setdefault("started_at", now_iso())
            else:
                updates.setdefault("finished_at", now_iso())
        if updates:
            assignments = ", ".join(f"{key} = ?" for key in updates)
            values = list(updates.values()) + [run_id]
            with self.connect() as conn:
                conn.execute(f"UPDATE host_runs SET {assignments} WHERE id = ?", values)
        return self.get_host_run(run_id)

    def finish_host_run(
        self,
        run_id: str,
        status: str,
        *,
        stdout: str | None = None,
        stderr: str | None = None,
        exit_code: int | None = None,
    ) -> dict[str, Any] | None:
        updates: dict[str, Any] = {"status": status, "finished_at": now_iso()}
        if stdout is not None:
            updates["stdout"] = stdout[: 256 * 1024]
        if stderr is not None:
            updates["stderr"] = stderr[: 256 * 1024]
        if exit_code is not None:
            updates["exit_code"] = int(exit_code)
        assignments = ", ".join(f"{key} = ?" for key in updates)
        values = list(updates.values()) + [run_id]
        with self.connect() as conn:
            conn.execute(
                f"UPDATE host_runs SET {assignments} WHERE id = ? AND status != 'cancelled'",
                values,
            )
        return self.get_host_run(run_id)

    def cancel_host_run(self, run_id: str, host_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE host_runs SET status = 'cancelled', finished_at = ? "
                "WHERE id = ? AND host_id = ? AND status IN ('queued', 'running')",
                (now_iso(), run_id, host_id),
            )
            if cur.rowcount == 0:
                return None
        return self.get_host_run(run_id)

    def delete_host_run(self, run_id: str, host_id: str | None = None) -> bool:
        with self.connect() as conn:
            if host_id is None:
                cur = conn.execute("DELETE FROM host_runs WHERE id = ?", (run_id,))
            else:
                cur = conn.execute(
                    "DELETE FROM host_runs WHERE id = ? AND host_id = ?", (run_id, host_id)
                )
            return cur.rowcount > 0

    def trim_host_runs(self, host_id: str, limit: int = 100) -> int:
        limit = max(1, min(int(limit), 10000))
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT id, status FROM host_runs WHERE host_id = ? "
                "ORDER BY created_at DESC, rowid DESC",
                (host_id,),
            ).fetchall()
            excess = rows[limit:]
            to_delete = [
                row["id"] for row in excess
                if row["status"] not in HOST_RUN_ACTIVE_STATUSES
            ]
            for run_id in to_delete:
                conn.execute("DELETE FROM host_runs WHERE id = ?", (run_id,))
            return len(to_delete)

    # ---------- projects ----------
    def list_projects(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT p.*, u.username AS owner_username, t.name AS team_name "
                "FROM projects p LEFT JOIN users u ON u.id = p.owner_id "
                "LEFT JOIN teams t ON t.id = p.team_id "
                "ORDER BY p.updated_at DESC, p.rowid DESC"
            ).fetchall()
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
                    "team_id": row["team_id"] or "default",
                    "team_name": row["team_name"],
                    "owner_id": row["owner_id"],
                    "owner_username": row["owner_username"],
                    "version": int(row["version"] or 1),
                }
            )
        return result

    def create_project(
        self,
        name: str,
        graph: dict[str, Any] | None = None,
        project_id: str | None = None,
        *,
        team_id: str = "default",
        owner_id: str | None = None,
    ) -> dict[str, Any]:
        project_id = project_id or "p_" + uuid.uuid4().hex[:10]
        graph = graph or {"nodes": [], "edges": []}
        ts = now_iso()
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO projects (id, name, graph_json, created_at, updated_at, team_id, owner_id, version) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
                (project_id, name, json.dumps(graph, ensure_ascii=False), ts, ts, team_id, owner_id),
            )
        return self.get_project(project_id)  # type: ignore[return-value]

    def get_project(self, project_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT p.*, u.username AS owner_username, t.name AS team_name "
                "FROM projects p LEFT JOIN users u ON u.id = p.owner_id "
                "LEFT JOIN teams t ON t.id = p.team_id WHERE p.id = ?",
                (project_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "id": row["id"],
            "name": row["name"],
            "graph": json.loads(row["graph_json"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "team_id": row["team_id"] or "default",
            "team_name": row["team_name"],
            "owner_id": row["owner_id"],
            "owner_username": row["owner_username"],
            "version": int(row["version"] or 1),
        }

    def update_project_graph(
        self, project_id: str, graph: dict[str, Any], expected_version: int | None = None
    ) -> dict[str, Any] | None:
        ts = now_iso()
        with self.connect() as conn:
            if expected_version is None:
                cur = conn.execute(
                    "UPDATE projects SET graph_json = ?, updated_at = ?, version = version + 1 WHERE id = ?",
                    (json.dumps(graph, ensure_ascii=False), ts, project_id),
                )
            else:
                cur = conn.execute(
                    "UPDATE projects SET graph_json = ?, updated_at = ?, version = version + 1 "
                    "WHERE id = ? AND version = ?",
                    (json.dumps(graph, ensure_ascii=False), ts, project_id, int(expected_version)),
                )
            if cur.rowcount == 0:
                return None
        return self.get_project(project_id)

    def transfer_project(
        self,
        project_id: str,
        target_team: str,
        move_connection_ids: list[str] | None = None,
        move_model_ids: list[str] | None = None,
    ) -> dict[str, Any] | None:
        ts = now_iso()
        with self.connect() as conn:
            current = conn.execute("SELECT id FROM projects WHERE id = ?", (project_id,)).fetchone()
            if current is None:
                return None
            for conn_id in move_connection_ids or []:
                conn.execute("UPDATE connections SET team_id = ? WHERE id = ?", (target_team, conn_id))
            for model_id in move_model_ids or []:
                conn.execute("UPDATE models SET team_id = ? WHERE id = ?", (target_team, model_id))
            conn.execute(
                "UPDATE projects SET team_id = ?, updated_at = ?, version = version + 1 WHERE id = ?",
                (target_team, ts, project_id),
            )
        return self.get_project(project_id)

    def rename_project(self, project_id: str, name: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE projects SET name = ?, updated_at = ?, version = version + 1 WHERE id = ?",
                (name, now_iso(), project_id),
            )
        return self.get_project(project_id)

    def duplicate_project(
        self, project_id: str, name: str | None = None, *, owner_id: str | None = None
    ) -> dict[str, Any] | None:
        source = self.get_project(project_id)
        if not source:
            return None
        title = (name or "").strip() or f"{source['name']} (копия)"
        return self.create_project(
            title[:200],
            json.loads(json.dumps(source["graph"])),
            team_id=source.get("team_id") or "default",
            owner_id=owner_id if owner_id is not None else source.get("owner_id"),
        )

    def set_project_team_owner(self, project_id: str, team_id: str, owner_id: str | None) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE projects SET team_id = ?, owner_id = ? WHERE id = ?", (team_id, owner_id, project_id))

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
            conn.execute("DELETE FROM project_locks WHERE project_id = ?", (project_id,))
            conn.execute("DELETE FROM project_comments WHERE project_id = ?", (project_id,))
            conn.execute(
                "UPDATE batch_jobs SET schedule_id = NULL WHERE schedule_id IN "
                "(SELECT id FROM schedules WHERE project_id = ?)",
                (project_id,),
            )
            conn.execute("DELETE FROM schedules WHERE project_id = ?", (project_id,))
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
    def list_connections(self, team_ids: set[str] | None = None) -> list[dict[str, Any]]:
        base = (
            "SELECT c.*, t.name AS team_name FROM connections c "
            "LEFT JOIN teams t ON t.id = COALESCE(c.team_id, 'default')"
        )
        with self.connect() as conn:
            if team_ids is None:
                rows = conn.execute(base + " ORDER BY c.created_at, c.rowid").fetchall()
            elif not team_ids:
                return []
            else:
                placeholders = ",".join("?" for _ in team_ids)
                rows = conn.execute(
                    base + f" WHERE COALESCE(c.team_id, 'default') IN ({placeholders}) ORDER BY c.created_at, c.rowid",
                    tuple(sorted(team_ids)),
                ).fetchall()
        return [dict(row) for row in rows]

    def get_connection(self, connection_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT c.*, t.name AS team_name FROM connections c "
                "LEFT JOIN teams t ON t.id = COALESCE(c.team_id, 'default') WHERE c.id = ?",
                (connection_id,),
            ).fetchone()
        return dict(row) if row else None

    def add_connection(
        self,
        data: dict[str, Any],
        connection_id: str | None = None,
        *,
        team_id: str | None = None,
    ) -> dict[str, Any]:
        from .blocks import connection_options_json, validate_connection_port, validate_password_env

        conn_id = connection_id or "conn_" + uuid.uuid4().hex[:8]
        options = connection_options_json(data.get("options"))
        port = validate_connection_port(data.get("port"))
        password_env = validate_password_env(data.get("password_env"))
        team = team_id or data.get("team_id") or "default"
        with self.connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO connections (id, name, kind, host, port, database, username, password_env, options, team_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                    team,
                    now_iso(),
                ),
            )
        return self.get_connection(conn_id)  # type: ignore[return-value]

    def update_connection(
        self, connection_id: str, data: dict[str, Any], *, team_id: str | None = None
    ) -> dict[str, Any] | None:
        from .blocks import connection_options_json, validate_connection_port, validate_password_env

        options = connection_options_json(data.get("options"))
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE connections SET name = ?, kind = ?, host = ?, port = ?, database = ?, "
                "username = ?, password_env = ?, options = ?, team_id = COALESCE(?, team_id) WHERE id = ?",
                (
                    data.get("name") or "Без имени",
                    data.get("kind") or "sqlite",
                    data.get("host") or None,
                    validate_connection_port(data.get("port")),
                    data.get("database") or None,
                    data.get("username") or None,
                    validate_password_env(data.get("password_env")),
                    options,
                    team_id,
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
        schedule_id: str | None = None,
    ) -> dict[str, Any]:
        run_id = "run_" + uuid.uuid4().hex[:10]
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO runs (id, project_id, status, target_node_id, refresh_sources, refresh_checkpoints, graph_json, created_at, schedule_id) "
                "VALUES (?, ?, 'queued', ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    project_id,
                    target_node_id,
                    int(refresh_sources),
                    json.dumps(refresh_checkpoints or []),
                    json.dumps(graph, ensure_ascii=False),
                    now_iso(),
                    schedule_id,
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
        if fields.get("code_path"):
            fields["code_path"] = self._store_path(fields["code_path"])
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
            fields["outputs_json"] = json.dumps(self._shrink_outputs(fields.pop("outputs")), ensure_ascii=False)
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
        if data.get("code_path"):
            data["code_path"] = str(self.resolve_model_path(data["code_path"]))
        node_map = {}
        for n in nodes:
            nd = dict(n)
            nd["outputs"] = self._expand_outputs(json.loads(nd.pop("outputs_json") or "null"))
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
                    "schedule_id": row["schedule_id"],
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
        team_id = data.get("team_id")
        meta = dict(data.get("meta") or {})
        parent_model_id = data.get("parent_model_id") or meta.get("parent_model_id")
        parent_model_id = str(parent_model_id) if parent_model_id else None
        try:
            version = max(1, int(data.get("version") or meta.get("version") or 1))
        except (TypeError, ValueError):
            version = 1
        stage = data.get("stage") or "development"
        if stage not in ("development", "staging", "production"):
            stage = "development"
        archived_at = data.get("archived_at")
        with self.connect() as conn:
            if parent_model_id:
                parent = conn.execute(
                    "SELECT version FROM models WHERE id = ?", (parent_model_id,)
                ).fetchone()
                if parent is not None:
                    version = int(parent["version"] or 1) + 1
                meta["parent_model_id"] = parent_model_id
            meta["version"] = version
            if not team_id and data.get("project_id"):
                row = conn.execute(
                    "SELECT team_id FROM projects WHERE id = ?", (data.get("project_id"),)
                ).fetchone()
                if row and row["team_id"]:
                    team_id = row["team_id"]
            conn.execute(
                "INSERT INTO models (id, project_id, node_id, run_id, name, model_type, task, target, "
                "features_json, meta_json, path, team_id, created_at, version, parent_model_id, stage, archived_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                    json.dumps(meta),
                    self._store_path(data["path"]),
                    team_id or "default",
                    now_iso(),
                    version,
                    parent_model_id,
                    stage,
                    archived_at,
                ),
            )
        return self.get_model(model_id)  # type: ignore[return-value]

    def _model_row(self, row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["features"] = json.loads(data.pop("features_json") or "[]")
        data["meta"] = json.loads(data.pop("meta_json") or "{}")
        if data.get("path"):
            data["path"] = str(self.resolve_model_path(data["path"]))
        return data

    def get_model(self, model_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT m.*, t.name AS team_name FROM models m "
                "LEFT JOIN teams t ON t.id = COALESCE(m.team_id, 'default') WHERE m.id = ?",
                (model_id,),
            ).fetchone()
        return self._model_row(row) if row else None

    def list_models(
        self, project_id: str | None = None, team_ids: set[str] | None = None
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if project_id:
            clauses.append("m.project_id = ?")
            params.append(project_id)
        if team_ids is not None:
            if not team_ids:
                return []
            placeholders = ",".join("?" for _ in team_ids)
            clauses.append(f"COALESCE(m.team_id, 'default') IN ({placeholders})")
            params.extend(sorted(team_ids))
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT m.*, t.name AS team_name FROM models m "
                "LEFT JOIN teams t ON t.id = COALESCE(m.team_id, 'default')"
                f"{where} ORDER BY m.created_at DESC, m.rowid DESC",
                params,
            ).fetchall()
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
        meta["version"] = int(record.get("version") or 1) + 1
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
                "parent_model_id": record["id"],
                "path": str(dest),
                "team_id": record.get("team_id") or "default",
            }
        )

    def set_model_stage(self, model_id: str, stage: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            cur = conn.execute("UPDATE models SET stage = ? WHERE id = ?", (stage, model_id))
            if cur.rowcount == 0:
                return None
        return self.get_model(model_id)

    def model_lineage(self, model_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM models ORDER BY created_at, rowid").fetchall()
        records = [self._model_row(row) for row in rows]
        by_id = {record["id"]: record for record in records}
        base = by_id.get(model_id)
        if not base:
            return None
        team = base.get("team_id") or "default"

        def summary(record: dict[str, Any]) -> dict[str, Any]:
            meta = record.get("meta") or {}
            return {
                "id": record["id"],
                "name": record.get("name"),
                "version": int(record.get("version") or meta.get("version") or 1),
                "stage": record.get("stage") or "development",
                "parent_model_id": record.get("parent_model_id") or meta.get("parent_model_id"),
                "created_at": record.get("created_at"),
                "model_type": record.get("model_type"),
                "task": record.get("task"),
                "team_id": record.get("team_id") or "default",
            }

        def same_team(record: dict[str, Any]) -> bool:
            return (record.get("team_id") or "default") == team

        ancestors: list[dict[str, Any]] = []
        seen = {model_id}
        current = base
        while True:
            parent_id = current.get("parent_model_id") or (current.get("meta") or {}).get("parent_model_id")
            if not parent_id or parent_id in seen:
                break
            parent = by_id.get(parent_id)
            if not parent or not same_team(parent):
                break
            seen.add(parent_id)
            ancestors.append(summary(parent))
            current = parent
        ancestors.reverse()

        children: list[dict[str, Any]] = []
        descendants: list[dict[str, Any]] = []
        queue = [model_id]
        visited = {model_id}
        while queue:
            current_id = queue.pop(0)
            for record in records:
                if record["id"] in visited or not same_team(record):
                    continue
                parent_id = record.get("parent_model_id") or (record.get("meta") or {}).get("parent_model_id")
                if parent_id != current_id:
                    continue
                visited.add(record["id"])
                node = summary(record)
                if current_id == model_id:
                    children.append(node)
                descendants.append(node)
                queue.append(record["id"])
        return {
            "model": summary(base),
            "root": ancestors[0] if ancestors else summary(base),
            "ancestors": ancestors,
            "children": children,
            "descendants": descendants,
        }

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

    # ---------- datasets ----------
    def _dataset_row(self, row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        raw_columns = data.pop("columns_json", None)
        try:
            columns = json.loads(raw_columns or "[]")
        except (TypeError, ValueError):
            columns = []
        data["columns"] = columns if isinstance(columns, list) else []
        if data.get("path"):
            data["path"] = str(self.resolve_model_path(data["path"]))
        return data

    def add_dataset(self, data: dict[str, Any]) -> dict[str, Any]:
        dataset_id = data.get("id") or "ds_" + uuid.uuid4().hex[:10]
        team_id = data.get("team_id") or "default"
        columns = data.get("columns")
        if columns is None and isinstance(data.get("columns_json"), str):
            try:
                columns = json.loads(data["columns_json"])
            except ValueError:
                columns = []
        columns = columns if isinstance(columns, list) else []
        path = self._store_path(str(data.get("path") or ""))
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO datasets (id, name, team_id, path, format, size_bytes, rows, columns_json, "
                "created_by, created_at, file_mtime_ns) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    dataset_id,
                    str(data.get("name") or "Датасет"),
                    team_id,
                    path,
                    str(data.get("format") or "csv"),
                    int(data.get("size_bytes") or 0),
                    int(data.get("rows") or 0),
                    json.dumps(columns, ensure_ascii=False),
                    data.get("created_by"),
                    data.get("created_at") or now_iso(),
                    data.get("file_mtime_ns"),
                ),
            )
        return self.get_dataset(dataset_id)  # type: ignore[return-value]

    def get_dataset(self, dataset_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT d.*, t.name AS team_name FROM datasets d "
                "LEFT JOIN teams t ON t.id = COALESCE(d.team_id, 'default') WHERE d.id = ?",
                (dataset_id,),
            ).fetchone()
        return self._dataset_row(row) if row else None

    def list_datasets(
        self, team_ids: set[str] | None = None, team_id: str | None = None
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if team_id is not None:
            clauses.append("COALESCE(d.team_id, 'default') = ?")
            params.append(team_id)
        if team_ids is not None:
            if not team_ids:
                return []
            placeholders = ",".join("?" for _ in team_ids)
            clauses.append(f"COALESCE(d.team_id, 'default') IN ({placeholders})")
            params.extend(sorted(team_ids))
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT d.*, t.name AS team_name FROM datasets d "
                "LEFT JOIN teams t ON t.id = COALESCE(d.team_id, 'default')"
                f"{where} ORDER BY d.created_at DESC, d.rowid DESC",
                params,
            ).fetchall()
        return [self._dataset_row(row) for row in rows]

    def update_dataset_metadata(
        self,
        dataset_id: str,
        *,
        size_bytes: int | None = None,
        rows: int | None = None,
        columns: list[dict[str, Any]] | None = None,
        file_mtime_ns: int | None = None,
    ) -> dict[str, Any] | None:
        fields: list[str] = []
        values: list[Any] = []
        if size_bytes is not None:
            fields.append("size_bytes = ?")
            values.append(int(size_bytes))
        if rows is not None:
            fields.append("rows = ?")
            values.append(int(rows))
        if columns is not None:
            fields.append("columns_json = ?")
            values.append(json.dumps(columns, ensure_ascii=False))
        if file_mtime_ns is not None:
            fields.append("file_mtime_ns = ?")
            values.append(int(file_mtime_ns))
        if not fields:
            return self.get_dataset(dataset_id)
        values.append(dataset_id)
        with self.connect() as conn:
            cur = conn.execute(f"UPDATE datasets SET {', '.join(fields)} WHERE id = ?", values)
            if cur.rowcount == 0:
                return None
        return self.get_dataset(dataset_id)

    def delete_dataset(self, dataset_id: str) -> bool:
        record = self.get_dataset(dataset_id)
        if not record:
            return False
        with self.connect() as conn:
            conn.execute("DELETE FROM datasets WHERE id = ?", (dataset_id,))
        path = Path(str(record.get("path") or ""))
        try:
            resolved = path.resolve()
            if resolved.parent == self.datasets_root.resolve() and resolved.is_file():
                resolved.unlink()
        except OSError:
            pass
        return True

    # ---------- schedules ----------
    def _schedule_row(self, row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["enabled"] = bool(data.get("enabled"))
        data["refresh_sources"] = bool(data.get("refresh_sources"))
        return data

    def create_schedule(self, data: dict[str, Any]) -> dict[str, Any]:
        schedule_id = data.get("id") or "sch_" + uuid.uuid4().hex[:10]
        ts = now_iso()
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO schedules (id, project_id, cron, timezone, target_node_id, refresh_sources, "
                "enabled, created_by, created_at, updated_at, next_run_at, last_run_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    schedule_id,
                    data["project_id"],
                    data["cron"],
                    data.get("timezone") or "UTC",
                    data.get("target_node_id") or None,
                    int(bool(data.get("refresh_sources"))),
                    int(bool(data.get("enabled", True))),
                    data.get("created_by"),
                    ts,
                    ts,
                    data.get("next_run_at"),
                    data.get("last_run_id"),
                ),
            )
        return self.get_schedule(schedule_id)  # type: ignore[return-value]

    def get_schedule(self, schedule_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM schedules WHERE id = ?", (schedule_id,)).fetchone()
        return self._schedule_row(row) if row else None

    def list_schedules(self, project_id: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM schedules WHERE project_id = ? ORDER BY created_at DESC, rowid DESC",
                (project_id,),
            ).fetchall()
        return [self._schedule_row(row) for row in rows]

    def update_schedule(self, schedule_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {
            "cron", "timezone", "target_node_id", "refresh_sources", "enabled",
            "next_run_at", "last_run_id",
        }
        updates = {key: value for key, value in fields.items() if key in allowed}
        if not updates:
            return self.get_schedule(schedule_id)
        for key in ("refresh_sources", "enabled"):
            if key in updates:
                updates[key] = int(bool(updates[key]))
        updates["updated_at"] = now_iso()
        cols = ", ".join(f"{key} = ?" for key in updates)
        values = list(updates.values()) + [schedule_id]
        with self.connect() as conn:
            cur = conn.execute(f"UPDATE schedules SET {cols} WHERE id = ?", values)
            if cur.rowcount == 0:
                return None
        return self.get_schedule(schedule_id)

    def set_schedule_last_run(self, schedule_id: str, run_id: str) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE schedules SET last_run_id = ? WHERE id = ?", (run_id, schedule_id))

    def delete_schedule(self, schedule_id: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM schedules WHERE id = ?", (schedule_id,))
            conn.execute("UPDATE batch_jobs SET schedule_id = NULL WHERE schedule_id = ?", (schedule_id,))
            return cur.rowcount > 0

    def list_schedule_runs(self, schedule_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM runs WHERE schedule_id = ? ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (schedule_id, limit),
            ).fetchall()
            result = []
            for row in rows:
                nodes = conn.execute(
                    "SELECT node_id, status, error, duration_ms FROM run_nodes WHERE run_id = ?",
                    (row["id"],),
                ).fetchall()
                item = {
                    "id": row["id"],
                    "project_id": row["project_id"],
                    "schedule_id": row["schedule_id"],
                    "status": row["status"],
                    "target_node_id": row["target_node_id"],
                    "refresh_sources": bool(row["refresh_sources"]),
                    "created_at": row["created_at"],
                    "started_at": row["started_at"],
                    "finished_at": row["finished_at"],
                    "error": row["error"],
                    "nodes": {
                        n["node_id"]: {
                            "status": n["status"],
                            "error": n["error"],
                            "duration_ms": n["duration_ms"],
                        }
                        for n in nodes
                    },
                }
                result.append(item)
        return result

    # ---------- scheduler heartbeat ----------
    def touch_scheduler_heartbeat(
        self,
        pid: int | None,
        *,
        started: bool = False,
        stopped: bool = False,
    ) -> None:
        ts = now_iso()
        with self.connect() as conn:
            if started:
                conn.execute(
                    "INSERT INTO scheduler_state (id, last_seen_at, pid, started_at, stopped_at) "
                    "VALUES ('scheduler', ?, ?, ?, NULL) "
                    "ON CONFLICT(id) DO UPDATE SET last_seen_at = excluded.last_seen_at, "
                    "pid = excluded.pid, started_at = excluded.started_at, stopped_at = NULL",
                    (ts, pid, ts),
                )
            elif stopped:
                conn.execute(
                    "INSERT INTO scheduler_state (id, last_seen_at, pid, started_at, stopped_at) "
                    "VALUES ('scheduler', ?, NULL, NULL, ?) "
                    "ON CONFLICT(id) DO UPDATE SET last_seen_at = excluded.last_seen_at, pid = NULL, "
                    "stopped_at = excluded.stopped_at",
                    (ts, ts),
                )
            else:
                conn.execute(
                    "INSERT INTO scheduler_state (id, last_seen_at, pid, started_at, stopped_at) "
                    "VALUES ('scheduler', ?, ?, ?, NULL) "
                    "ON CONFLICT(id) DO UPDATE SET last_seen_at = excluded.last_seen_at, "
                    "pid = excluded.pid, stopped_at = NULL, "
                    "started_at = COALESCE(scheduler_state.started_at, excluded.started_at)",
                    (ts, pid, ts),
                )

    def get_scheduler_state(self) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM scheduler_state WHERE id = 'scheduler'").fetchone()
        return dict(row) if row else None

    # ---------- batch jobs ----------
    def _batch_job_row(self, row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        raw_errors = data.pop("errors_json", None)
        try:
            errors = json.loads(raw_errors or "[]")
        except (TypeError, ValueError):
            errors = []
        data["errors"] = errors if isinstance(errors, list) else []
        data["enabled"] = bool(data.get("enabled"))
        return data

    def _batch_job_run_row(self, row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        raw_errors = data.pop("errors_json", None)
        try:
            errors = json.loads(raw_errors or "[]")
        except (TypeError, ValueError):
            errors = []
        data["errors"] = errors if isinstance(errors, list) else []
        return data

    def create_batch_job(self, data: dict[str, Any]) -> dict[str, Any]:
        job_id = data.get("id") or "bj_" + uuid.uuid4().hex[:10]
        ts = now_iso()
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO batch_jobs (id, name, team_id, model_id, dataset_id, schedule_id, cron, timezone, "
                "enabled, next_run_at, last_run_at, status, rows_processed, error_count, errors_json, duration_ms, "
                "result_dataset_id, target_connection_id, target_table, error, created_by, created_at, updated_at, "
                "started_at, finished_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, 0, 0, '[]', NULL, NULL, ?, ?, NULL, ?, ?, ?, NULL, NULL)",
                (
                    job_id,
                    data.get("name"),
                    data.get("team_id") or "default",
                    data["model_id"],
                    data["dataset_id"],
                    data.get("schedule_id"),
                    data.get("cron"),
                    data.get("timezone") or "UTC",
                    int(bool(data.get("enabled", True))),
                    data.get("next_run_at"),
                    data.get("status") or "pending",
                    data.get("target_connection_id"),
                    data.get("target_table"),
                    data.get("created_by"),
                    ts,
                    ts,
                ),
            )
        return self.get_batch_job(job_id)  # type: ignore[return-value]

    def get_batch_job(self, job_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT b.*, t.name AS team_name FROM batch_jobs b "
                "LEFT JOIN teams t ON t.id = COALESCE(b.team_id, 'default') WHERE b.id = ?",
                (job_id,),
            ).fetchone()
        return self._batch_job_row(row) if row else None

    def list_batch_jobs(
        self,
        *,
        team_ids: set[str] | None = None,
        team_id: str | None = None,
        model_id: str | None = None,
        schedule_id: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if team_id is not None:
            clauses.append("COALESCE(b.team_id, 'default') = ?")
            params.append(team_id)
        if team_ids is not None:
            if not team_ids:
                return []
            placeholders = ",".join("?" for _ in team_ids)
            clauses.append(f"COALESCE(b.team_id, 'default') IN ({placeholders})")
            params.extend(sorted(team_ids))
        if model_id:
            clauses.append("b.model_id = ?")
            params.append(model_id)
        if schedule_id:
            clauses.append("b.schedule_id = ?")
            params.append(schedule_id)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT b.*, t.name AS team_name FROM batch_jobs b "
                "LEFT JOIN teams t ON t.id = COALESCE(b.team_id, 'default')"
                f"{where} ORDER BY b.created_at DESC, b.rowid DESC",
                params,
            ).fetchall()
        return [self._batch_job_row(row) for row in rows]

    def update_batch_job(self, job_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {
            "name", "model_id", "dataset_id", "schedule_id", "cron", "timezone", "enabled",
            "next_run_at", "target_connection_id", "target_table",
        }
        updates = {key: value for key, value in fields.items() if key in allowed}
        if not updates:
            return self.get_batch_job(job_id)
        if "enabled" in updates:
            updates["enabled"] = int(bool(updates["enabled"]))
        updates["updated_at"] = now_iso()
        cols = ", ".join(f"{key} = ?" for key in updates)
        values = list(updates.values()) + [job_id]
        with self.connect() as conn:
            cur = conn.execute(f"UPDATE batch_jobs SET {cols} WHERE id = ?", values)
            if cur.rowcount == 0:
                return None
        return self.get_batch_job(job_id)

    def mark_batch_job_running(self, job_id: str, started_at: str | None = None) -> None:
        ts = started_at or now_iso()
        with self.connect() as conn:
            conn.execute(
                "UPDATE batch_jobs SET status = 'running', started_at = ?, updated_at = ?, error = NULL WHERE id = ?",
                (ts, ts, job_id),
            )

    def delete_batch_job(self, job_id: str) -> bool:
        with self.connect() as conn:
            conn.execute("DELETE FROM batch_job_runs WHERE job_id = ?", (job_id,))
            cur = conn.execute("DELETE FROM batch_jobs WHERE id = ?", (job_id,))
            return cur.rowcount > 0

    def add_batch_job_run(self, job_id: str, data: dict[str, Any]) -> dict[str, Any]:
        run_id = data.get("id") or "bjr_" + uuid.uuid4().hex[:10]
        ts = now_iso()
        started_at = data.get("started_at")
        finished_at = data.get("finished_at") or ts
        errors = data.get("errors")
        if errors is None:
            errors = data.get("errors_json") or []
            if isinstance(errors, str):
                try:
                    errors = json.loads(errors)
                except ValueError:
                    errors = []
        errors_json = json.dumps(errors if isinstance(errors, list) else [], ensure_ascii=False)
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO batch_job_runs (id, job_id, status, rows_processed, error_count, errors_json, "
                "duration_ms, result_dataset_id, target_connection_id, target_table, error, triggered_by, "
                "created_at, started_at, finished_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    job_id,
                    data.get("status") or "failed",
                    int(data.get("rows_processed") or 0),
                    int(data.get("error_count") or 0),
                    errors_json,
                    data.get("duration_ms"),
                    data.get("result_dataset_id"),
                    data.get("target_connection_id"),
                    data.get("target_table"),
                    data.get("error"),
                    data.get("triggered_by"),
                    ts,
                    started_at or ts,
                    finished_at,
                ),
            )
            conn.execute(
                "UPDATE batch_jobs SET status = ?, rows_processed = ?, error_count = ?, errors_json = ?, "
                "duration_ms = ?, result_dataset_id = ?, error = ?, started_at = ?, finished_at = ?, "
                "last_run_at = ?, updated_at = ? WHERE id = ?",
                (
                    data.get("status") or "failed",
                    int(data.get("rows_processed") or 0),
                    int(data.get("error_count") or 0),
                    errors_json,
                    data.get("duration_ms"),
                    data.get("result_dataset_id"),
                    data.get("error"),
                    started_at or ts,
                    finished_at,
                    finished_at,
                    ts,
                    job_id,
                ),
            )
            row = conn.execute("SELECT * FROM batch_job_runs WHERE id = ?", (run_id,)).fetchone()
        return self._batch_job_run_row(row)  # type: ignore[arg-type]

    def list_batch_job_runs(self, job_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM batch_job_runs WHERE job_id = ? ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (job_id, limit),
            ).fetchall()
        return [self._batch_job_run_row(row) for row in rows]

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
