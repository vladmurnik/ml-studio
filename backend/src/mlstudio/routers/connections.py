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

    @app.get("/api/connections", tags=["connections"], summary="Список подключений")
    def list_connections(request: Request) -> list[dict[str, Any]]:
        scope = _accessible_team_ids(request)
        roles = store.user_team_roles(_request_user(request)["id"])
        items = []
        for conn in store.list_connections(scope):
            safe = dict(conn)
            safe["options"] = safe_connection_options_json(conn.get("options"))
            safe["password_env"] = safe_password_env(conn.get("password_env"))
            team_id = conn.get("team_id") or "default"
            safe["my_role"] = "owner" if scope is None else roles.get(team_id, "viewer")
            items.append(safe)
        return items

    @app.post("/api/connections", tags=["connections"], summary="Добавить подключение")
    def add_connection(body: ConnectionCreate, request: Request) -> dict[str, Any]:
        _require_contributor(request)
        user = _request_user(request)
        team_id = body.team_id or "default"
        if not store.get_team(team_id):
            raise HTTPException(404, "Команда не найдена")
        _team_role(request, team_id, ("owner", "editor"))
        created = store.add_connection(
            _validated_connection(body, data_dir=store.data_dir), team_id=team_id
        )
        store.add_audit(
            user.get("username"), "connection.created", target=created["id"],
            detail=f"{created['name']} team={team_id}", ip=client_ip(request.scope),
        )
        return created

    @app.post("/api/connections/{connection_id}/test", tags=["connections"], summary="Проверить подключение")
    def test_connection(connection_id: str, request: Request) -> dict[str, Any]:
        conn = _connection_for_user(request, connection_id, ("owner", "editor"))
        return _test_connection_profile(conn, data_dir=store.data_dir)

    @app.put("/api/connections/{connection_id}", tags=["connections"], summary="Обновить подключение")
    def update_connection(connection_id: str, body: ConnectionCreate, request: Request) -> dict[str, Any]:
        _require_contributor(request)
        conn = _connection_for_user(request, connection_id, ("owner", "editor"))
        old_team = conn.get("team_id") or "default"
        team_id = body.team_id or old_team
        if not store.get_team(team_id):
            raise HTTPException(404, "Команда не найдена")
        if team_id != old_team:
            _team_role(request, team_id, ("owner", "editor"))
        updated = store.update_connection(
            connection_id, _validated_connection(body, data_dir=store.data_dir), team_id=team_id
        )
        if not updated:
            raise HTTPException(404, "Подключение не найдено")
        user = _request_user(request)
        store.add_audit(
            user.get("username"), "connection.updated", target=connection_id,
            detail=f"{updated['name']} team={team_id}", ip=client_ip(request.scope),
        )
        return updated

    @app.delete("/api/connections/{connection_id}", tags=["connections"], summary="Удалить подключение")
    def delete_connection(connection_id: str, request: Request) -> dict[str, Any]:
        _require_contributor(request)
        _connection_for_user(request, connection_id, ("owner", "editor"))
        store.delete_connection(connection_id)
        store.add_audit(
            _request_user(request).get("username"), "connection.deleted", target=connection_id,
            ip=client_ip(request.scope),
        )
        return {"ok": True}
