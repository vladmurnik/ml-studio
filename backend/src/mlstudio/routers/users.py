from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import math
import os
import re
import secrets
import select
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import joblib
import numpy as np
import pandas as pd
from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from .. import __version__
from ..auth import (
    DUMMY_HASH,
    clear_session_cookie,
    client_ip,
    create_session,
    ensure_bootstrap_token,
    hash_password,
    hash_token,
    remove_bootstrap_token,
    set_session_cookie,
    validate_password,
    validate_username,
    verify_password,
)
from ..blocks import (
    BlockError,
    block_defs_for_api,
    connection_options_json,
    db_kinds_for_api,
    normalize_db_kind,
    safe_connection_options_json,
    safe_password_env,
    sql_literal,
    validate_connection_port,
    validate_password_env,
)
from ..compiler import compile_graph
from ..deps import AppContext, auth_required as _auth_required_fn, request_user, require_admin
from ..graph import Graph, graph_to_payload, validate_graph
from ..project_io import (
    ProjectImportError,
    _structural_errors,
    export_project_document,
    import_project_document,
)
from ..remote import (
    MAX_FILE_BYTES,
    MAX_SCRIPT_BYTES,
    RemoteError,
    SshTransport,
    decode_upload,
    validate_filename,
    validate_host_fields,
)
from ..schemas import *  # noqa: F403
from ..services import (
    _extract_multipart_file,
    _jsonable,
    _load_prediction_model,
    _prepare_features,
    _run_prediction,
    _test_connection_profile,
    _validated_connection,
)
from ..storage import Store, now_iso


TEAM_ROLES = ("owner", "editor", "viewer")


def build_router(app: FastAPI, ctx: AppContext) -> None:
    store = ctx.store
    auth_required = ctx.auth_required
    login_limiter = ctx.login_limiter
    _is_admin = ctx.is_admin
    _require_session = ctx.require_session
    _audit_event = ctx.audit_event
    _team_role = ctx.team_role
    _project_role = ctx.project_role
    _require_project_role = ctx.require_project_role
    _require_contributor = ctx.require_contributor
    _accessible_team_ids = ctx.accessible_team_ids
    _connection_for_user = ctx.connection_for_user
    _model_for_user = ctx.model_for_user
    _project_view = ctx.project_view
    _run_or_404 = ctx.run_or_404
    _check_run_access = ctx.check_run_access
    project_or_404 = ctx.project_or_404
    validate_project = ctx.validate_project
    model_eval_metrics = ctx.model_eval_metrics
    _request_user = request_user
    _require_admin = require_admin
    _auth_required = _auth_required_fn

    @app.get("/api/users", tags=["users"], summary="Список пользователей")
    def list_users(request: Request) -> list[dict[str, Any]]:
        _require_admin(request)
        return store.list_users()

    @app.post("/api/users", tags=["users"], summary="Создать пользователя")
    def create_user(body: UserCreateBody, request: Request) -> dict[str, Any]:
        _require_session(request)
        _require_admin(request)
        if body.role not in ("admin", "member"):
            raise HTTPException(400, "Роль должна быть admin или member")
        try:
            username = validate_username(body.username)
            validate_password(body.password, username)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if store.get_user_by_username(username):
            raise HTTPException(409, "Пользователь с таким логином уже существует")
        if body.team_role not in TEAM_ROLES:
            raise HTTPException(400, "Роль в команде: owner, editor или viewer")
        if body.team_id:
            if not store.get_team(body.team_id):
                raise HTTPException(404, "Команда не найдена")
        user = store.create_user(username, hash_password(body.password), role=body.role)
        if body.team_id:
            store.upsert_team_member(body.team_id, user["id"], body.team_role)
            if body.team_id != "default":
                store.remove_team_member("default", user["id"])
        else:
            store.upsert_team_member("default", user["id"], body.team_role)
        store.add_audit(
            _request_user(request).get("username"),
            "user.created",
            target=user["id"],
            detail=f"username={user['username']} role={user['role']}",
            ip=client_ip(request.scope),
        )
        return user

    @app.patch("/api/users/{user_id}", tags=["users"], summary="Изменить пользователя")
    def update_user(user_id: str, body: UserUpdateBody, request: Request) -> dict[str, Any]:
        _require_session(request)
        admin = _require_admin(request)
        target = store.get_user(user_id)
        if not target:
            raise HTTPException(404, "Пользователь не найден")
        fields = body.model_fields_set
        if "role" in fields and body.role not in ("admin", "member"):
            raise HTTPException(400, "Роль должна быть admin или member")
        new_role = body.role if "role" in fields else target["role"]
        new_disabled = body.disabled if "disabled" in fields else target["disabled"]
        would_remove_admin = target["role"] == "admin" and not target["disabled"] and (
            new_role != "admin" or bool(new_disabled)
        )
        if would_remove_admin and store.count_active_admins(exclude_user_id=user_id) == 0:
            raise HTTPException(400, "Нельзя отключить или разжаловать последнего администратора")
        if target["id"] == admin["id"] and (bool(new_disabled) or new_role != "admin"):
            raise HTTPException(400, "Нельзя отключить или разжаловать самого себя")
        password_hash = None
        if "password" in fields and body.password is not None:
            try:
                validate_password(body.password, target["username"])
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            password_hash = hash_password(body.password)
        updated = store.update_user(
            user_id,
            role=new_role if "role" in fields else None,
            disabled=bool(new_disabled) if "disabled" in fields else None,
            password_hash=password_hash,
        )
        if body.disabled or password_hash is not None:
            store.delete_user_sessions(user_id)
            store.revoke_all_api_tokens(user_id)
        store.add_audit(
            admin.get("username"),
            "user.updated",
            target=user_id,
            detail=",".join(sorted(fields)),
            ip=client_ip(request.scope),
        )
        return updated or target

    @app.get("/api/audit", tags=["users"], summary="Журнал аудита")
    def audit_log(
        request: Request,
        limit: int = Query(100, ge=1, le=500),
        actor: str | None = None,
        action: str | None = None,
        q: str | None = None,
    ) -> list[dict[str, Any]]:
        _require_admin(request)
        return store.list_audit(limit, actor=actor, action=action, query=q)

    @app.get("/api/audit/export.csv", tags=["users"], summary="Экспорт журнала аудита в CSV")
    def audit_export(
        request: Request,
        actor: str | None = None,
        action: str | None = None,
        q: str | None = None,
    ) -> Response:
        _require_admin(request)
        rows = store.list_audit(5000, actor=actor, action=action, query=q)
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["created_at", "actor", "action", "target", "detail", "ip"])
        for row in reversed(rows):
            writer.writerow([
                row.get("created_at") or "",
                row.get("actor") or "",
                row.get("action") or "",
                row.get("target") or "",
                row.get("detail") or "",
                row.get("ip") or "",
            ])
        data = ("\ufeff" + buf.getvalue()).encode("utf-8")
        return Response(
            content=data,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="mlstudio_audit.csv"'},
        )

    @app.get("/api/users/directory", tags=["users"], summary="Краткий справочник пользователей")
    def users_directory(request: Request) -> list[dict[str, Any]]:
        _require_contributor(request)
        return [
            {"id": u["id"], "username": u["username"], "role": u["role"], "disabled": u["disabled"]}
            for u in store.list_users()
        ]
