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

    @app.get("/api/auth/status", tags=["auth"], summary="Состояние аутентификации")
    def auth_status() -> dict[str, Any]:
        return {
            "auth_required": auth_required,
            "setup_required": auth_required and store.count_users() == 0,
        }

    @app.post("/api/auth/setup", tags=["auth"], summary="Создать первого администратора")
    def auth_setup(body: SetupBody, request: Request, response: Response) -> dict[str, Any]:
        if not auth_required:
            raise HTTPException(400, "Аутентификация отключена")
        if store.count_users() > 0:
            raise HTTPException(409, "Администратор уже создан")
        key = "setup:" + client_ip(request.scope)
        wait = login_limiter.retry_after(key)
        if wait:
            raise HTTPException(429, f"Слишком много попыток, повторите через {wait} с")
        expected = ensure_bootstrap_token(store)
        if not body.bootstrap_token or not hmac.compare_digest(body.bootstrap_token.strip(), expected):
            login_limiter.fail(key)
            store.add_audit(None, "auth.setup_failed", detail="неверный bootstrap-токен", ip=client_ip(request.scope))
            raise HTTPException(403, "Неверный bootstrap-токен")
        try:
            username = validate_username(body.username)
            validate_password(body.password, username)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        user = store.create_user(username, hash_password(body.password), role="admin")
        remove_bootstrap_token(store)
        login_limiter.reset(key)
        token, csrf, _ = create_session(
            store, user["id"], ip=client_ip(request.scope),
            user_agent=request.headers.get("user-agent", ""),
        )
        set_session_cookie(response, token, request)
        store.add_audit(username, "auth.setup", target=user["id"], ip=client_ip(request.scope))
        return {"user": user, "csrf_token": csrf}

    @app.post("/api/auth/login", tags=["auth"], summary="Войти")
    def auth_login(body: LoginBody, request: Request, response: Response) -> dict[str, Any]:
        if not auth_required:
            raise HTTPException(400, "Аутентификация отключена")
        ip = client_ip(request.scope)
        username = (body.username or "").strip()
        key = f"login:{ip}:{username.lower()}"
        wait = login_limiter.retry_after(key)
        if wait:
            raise HTTPException(429, f"Слишком много попыток входа, повторите через {wait} с")
        user = store.get_user_by_username(username)
        password_ok = verify_password(body.password, user["password_hash"]) if user else False
        if not user:
            verify_password(body.password, DUMMY_HASH)
        if not user or not password_ok or user.get("disabled"):
            login_limiter.fail(key)
            store.add_audit(username or None, "auth.login_failed", ip=ip)
            raise HTTPException(401, "Неверный логин или пароль")
        login_limiter.reset(key)
        store.touch_last_login(user["id"])
        token, csrf, _ = create_session(
            store, user["id"], ip=client_ip(request.scope),
            user_agent=request.headers.get("user-agent", ""),
        )
        set_session_cookie(response, token, request)
        store.add_audit(user["username"], "auth.login", target=user["id"], ip=ip)
        return {"user": store.get_user(user["id"]), "csrf_token": csrf}

    @app.get("/api/auth/me", tags=["auth"], summary="Текущий пользователь")
    def auth_me(request: Request) -> dict[str, Any]:
        user = _request_user(request)
        session = getattr(request.state, "session", None) or {}
        return {"user": user, "csrf_token": session.get("csrf_token", "")}

    @app.get("/api/auth/sessions", tags=["auth"], summary="Активные сеансы текущего пользователя")
    def auth_sessions(request: Request) -> list[dict[str, Any]]:
        user = _require_session(request)
        session = getattr(request.state, "session", None) or {}
        return store.list_user_sessions(user["id"], session.get("token_hash"))

    @app.post("/api/auth/sessions/revoke-others", tags=["auth"], summary="Завершить все другие сеансы")
    def auth_revoke_other_sessions(request: Request) -> dict[str, Any]:
        user = _require_session(request)
        session = getattr(request.state, "session", None) or {}
        revoked = store.revoke_other_user_sessions(user["id"], session.get("token_hash"))
        store.add_audit(
            user.get("username"), "auth.sessions_revoked", target=user["id"],
            detail=f"count={revoked}", ip=client_ip(request.scope),
        )
        return {"ok": True, "revoked": revoked}

    @app.delete("/api/auth/sessions/{session_id}", tags=["auth"], summary="Завершить сеанс")
    def auth_revoke_session(session_id: str, request: Request, response: Response) -> dict[str, Any]:
        user = _require_session(request)
        session = getattr(request.state, "session", None) or {}
        listed = store.list_user_sessions(user["id"], session.get("token_hash"))
        target = next((item for item in listed if item["id"] == session_id), None)
        if not target:
            raise HTTPException(404, "Сеанс не найден")
        store.revoke_user_session(user["id"], session_id)
        if target.get("is_current"):
            clear_session_cookie(response)
        store.add_audit(
            user.get("username"), "auth.session_revoked", target=session_id,
            detail="current" if target.get("is_current") else "other",
            ip=client_ip(request.scope),
        )
        return {"ok": True, "current": bool(target.get("is_current"))}

    @app.get("/api/auth/tokens", tags=["auth"], summary="Личные API-токены")
    def auth_list_tokens(request: Request) -> list[dict[str, Any]]:
        user = _require_session(request)
        return store.list_api_tokens(user["id"])

    @app.post("/api/auth/tokens", tags=["auth"], summary="Создать личный API-токен")
    def auth_create_token(body: ApiTokenCreate, request: Request) -> dict[str, Any]:
        user = _require_session(request)
        name = (body.name or "").strip()
        if not name:
            raise HTTPException(400, "Укажите название токена")
        if len(name) > 80:
            raise HTTPException(400, "Название токена слишком длинное (максимум 80 символов)")
        expires_at = None
        if body.expires_days is not None:
            if not 1 <= int(body.expires_days) <= 730:
                raise HTTPException(400, "Срок действия токена: от 1 до 730 дней или пусто")
            expires_at = (
                datetime.now(timezone.utc) + timedelta(days=int(body.expires_days))
            ).isoformat(timespec="seconds")
        token = "mlst_" + secrets.token_urlsafe(32)
        record = store.create_api_token(user["id"], name, hash_token(token), expires_at)
        store.add_audit(
            user.get("username"), "auth.api_token_created", target=record["id"],
            detail=f"name={name} expires_at={expires_at or 'never'}", ip=client_ip(request.scope),
        )
        return {"token": token, "api_token": record}

    @app.delete("/api/auth/tokens/{token_id}", tags=["auth"], summary="Отозвать личный API-токен")
    def auth_revoke_token(token_id: str, request: Request) -> dict[str, Any]:
        user = _require_session(request)
        if not store.revoke_api_token(user["id"], token_id):
            raise HTTPException(404, "Токен не найден или уже отозван")
        store.add_audit(
            user.get("username"), "auth.api_token_revoked", target=token_id,
            ip=client_ip(request.scope),
        )
        return {"ok": True}

    @app.post("/api/auth/logout", tags=["auth"], summary="Выйти")
    def auth_logout(request: Request, response: Response) -> dict[str, Any]:
        session = getattr(request.state, "session", None)
        user = _request_user(request)
        if session:
            store.delete_session(session["token_hash"])
        clear_session_cookie(response)
        store.add_audit(user.get("username"), "auth.logout", ip=client_ip(request.scope))
        return {"ok": True}

    @app.post("/api/auth/change-password", tags=["auth"], summary="Сменить пароль")
    def auth_change_password(body: ChangePasswordBody, request: Request, response: Response) -> dict[str, Any]:
        if not auth_required:
            raise HTTPException(400, "Аутентификация отключена")
        user = _require_session(request)
        full = store.get_user(user["id"], include_hash=True)
        if not full or not verify_password(body.current_password, full["password_hash"]):
            raise HTTPException(400, "Текущий пароль неверен")
        try:
            validate_password(body.new_password, full["username"])
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        store.update_user(user["id"], password_hash=hash_password(body.new_password))
        store.delete_user_sessions(user["id"])
        store.revoke_all_api_tokens(user["id"])
        token, csrf, _ = create_session(
            store, user["id"], ip=client_ip(request.scope),
            user_agent=request.headers.get("user-agent", ""),
        )
        set_session_cookie(response, token, request)
        store.add_audit(user["username"], "auth.password_changed", target=user["id"], ip=client_ip(request.scope))
        return {"ok": True, "csrf_token": csrf}
