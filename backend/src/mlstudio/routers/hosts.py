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
from ..storage import HOST_RUN_ACTIVE_STATUSES, Store, now_iso


TEAM_ROLES = ("owner", "editor", "viewer")
DEFAULT_HOST_RUN_HISTORY_LIMIT = 100
_ACTIVE_HOST_RUNS: dict[str, threading.Event] = {}
_ACTIVE_HOST_RUNS_LOCK = threading.Lock()


def host_run_history_limit() -> int:
    """Per-host history cap; env MLSTUDIO_HOST_RUN_HISTORY_LIMIT (default 100)."""
    raw = os.environ.get("MLSTUDIO_HOST_RUN_HISTORY_LIMIT", "").strip()
    if raw:
        try:
            return max(1, min(int(raw), 10000))
        except ValueError:
            pass
    return DEFAULT_HOST_RUN_HISTORY_LIMIT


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

    def _known_hosts() -> Path:
        return store.data_dir / "known_hosts"

    def _host_role(request: Request, host: dict[str, Any], allowed: tuple[str, ...]) -> str:
        user = _request_user(request)
        if _is_admin(user):
            role = "owner"
        else:
            role = store.user_team_roles(user["id"]).get(host.get("team_id") or "default")
        if role is None:
            raise HTTPException(403, "Нет доступа к машине")
        if role not in allowed:
            raise HTTPException(403, "Недостаточно прав: роль наблюдателя только для чтения")
        return role

    def _host_for_user(
        request: Request, host_id: str, allowed: tuple[str, ...]
    ) -> dict[str, Any]:
        host = store.get_host(host_id)
        if not host:
            raise HTTPException(404, "Машина не найдена")
        _host_role(request, host, allowed)
        return host

    def _transport(host: dict[str, Any]) -> SshTransport:
        return SshTransport(host, known_hosts=_known_hosts())

    def _validate_host_body(body: HostBody) -> dict[str, Any]:
        try:
            return validate_host_fields(body.model_dump())
        except RemoteError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/api/hosts", tags=["hosts"], summary="Внешние машины")
    def list_hosts(request: Request) -> list[dict[str, Any]]:
        user = _request_user(request)
        roles = store.user_team_roles(user["id"])
        result = []
        for host in store.list_hosts():
            if _is_admin(user):
                role = "owner"
            else:
                role = roles.get(host.get("team_id") or "default")
                if role is None:
                    continue
            item = dict(host)
            item["my_role"] = role
            if role == "viewer":
                item.pop("identity_file", None)
            result.append(item)
        return result

    @app.post("/api/hosts", tags=["hosts"], summary="Добавить внешнюю машину")
    def create_host(body: HostBody, request: Request) -> dict[str, Any]:
        actor = _require_admin(request)
        team_id = body.team_id or "default"
        if not store.get_team(team_id):
            raise HTTPException(404, "Команда не найдена")
        host = store.create_host(_validate_host_body(body), created_by=actor.get("username"), team_id=team_id)
        store.add_audit(actor.get("username"), "host.created", target=host["id"], detail=f"{host['name']} team={team_id}", ip=client_ip(request.scope))
        return host

    @app.put("/api/hosts/{host_id}", tags=["hosts"], summary="Изменить внешнюю машину")
    def update_host(host_id: str, body: HostBody, request: Request) -> dict[str, Any]:
        actor = _require_admin(request)
        old = store.get_host(host_id)
        if not old:
            raise HTTPException(404, "Машина не найдена")
        team_id = body.team_id or old.get("team_id") or "default"
        if not store.get_team(team_id):
            raise HTTPException(404, "Команда не найдена")
        host = store.update_host(host_id, _validate_host_body(body), team_id=team_id)
        store.add_audit(actor.get("username"), "host.updated", target=host_id, detail=host["name"] if host else "", ip=client_ip(request.scope))
        return host  # type: ignore[return-value]

    @app.delete("/api/hosts/{host_id}", tags=["hosts"], summary="Удалить внешнюю машину")
    def delete_host(host_id: str, request: Request) -> dict[str, Any]:
        actor = _require_admin(request)
        if not store.get_host(host_id):
            raise HTTPException(404, "Машина не найдена")
        store.delete_host(host_id)
        store.add_audit(actor.get("username"), "host.deleted", target=host_id, ip=client_ip(request.scope))
        return {"ok": True}

    @app.post("/api/hosts/{host_id}/test", tags=["hosts"], summary="Проверить SSH-подключение")
    def test_host(host_id: str, request: Request) -> dict[str, Any]:
        actor = _require_contributor(request)
        host = _host_for_user(request, host_id, ("owner", "editor"))
        try:
            result = _transport(host).test()
        except RemoteError as exc:
            raise HTTPException(400, str(exc)) from exc
        store.add_audit(actor.get("username"), "host.tested", target=host_id, detail=f"ok={result['ok']}", ip=client_ip(request.scope))
        return result

    @app.get("/api/hosts/{host_id}/files", tags=["hosts"], summary="Файлы в удалённом каталоге")
    def list_host_files(host_id: str, request: Request) -> list[str]:
        _require_contributor(request)
        host = _host_for_user(request, host_id, ("owner", "editor"))
        try:
            return _transport(host).list_files()
        except RemoteError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/hosts/{host_id}/files", tags=["hosts"], summary="Загрузить файл на внешнюю машину")
    def upload_host_file(host_id: str, body: HostFileBody, request: Request) -> dict[str, Any]:
        actor = _require_contributor(request)
        host = _host_for_user(request, host_id, ("owner", "editor"))
        try:
            filename = validate_filename(body.filename)
            data = decode_upload(body.content_base64)
        except RemoteError as exc:
            raise HTTPException(400, str(exc)) from exc
        tmp_dir = store.data_dir / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=tmp_dir, prefix="upload_", delete=False) as fh:
            fh.write(data)
            local = Path(fh.name)
        try:
            _transport(host).upload_file(local, filename)
        except RemoteError as exc:
            raise HTTPException(400, str(exc)) from exc
        finally:
            local.unlink(missing_ok=True)
        store.add_audit(
            actor.get("username"), "host.file_uploaded", target=host_id,
            detail=f"{filename} ({len(data)} bytes)", ip=client_ip(request.scope),
        )
        return {"ok": True, "filename": filename, "size": len(data)}

    @app.get("/api/hosts/{host_id}/files/{filename}", tags=["hosts"], summary="Скачать файл с внешней машины")
    def download_host_file(host_id: str, filename: str, request: Request) -> Response:
        actor = _require_contributor(request)
        host = _host_for_user(request, host_id, ("owner", "editor"))
        try:
            name = validate_filename(filename)
        except RemoteError as exc:
            raise HTTPException(400, str(exc)) from exc
        tmp_dir = store.data_dir / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=tmp_dir, prefix="download_", delete=False) as fh:
            local = Path(fh.name)
        try:
            _transport(host).download_file(name, local)
            size = local.stat().st_size
            if size > MAX_FILE_BYTES:
                raise HTTPException(413, "Файл больше 16 МБ")
            content = local.read_bytes()
        except RemoteError as exc:
            raise HTTPException(400, str(exc)) from exc
        finally:
            local.unlink(missing_ok=True)
        store.add_audit(
            actor.get("username"), "host.file_downloaded", target=host_id,
            detail=f"{name} ({len(content)} bytes)", ip=client_ip(request.scope),
        )
        return Response(
            content=content,
            media_type="application/octet-stream",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    @app.post("/api/hosts/{host_id}/run-script", tags=["hosts"], summary="Запустить standalone-скрипт проекта на внешней машине")
    def run_host_script(host_id: str, body: HostRunBody, request: Request) -> dict[str, Any]:
        actor = _require_contributor(request)
        host = _host_for_user(request, host_id, ("owner", "editor"))
        project = project_or_404(body.project_id)
        _require_project_role(request, project)
        if (host.get("team_id") or "default") != (project.get("team_id") or "default"):
            raise HTTPException(403, "Машина и проект должны принадлежать одной команде")
        if not 30 <= body.timeout_seconds <= 900:
            raise HTTPException(400, "Таймаут должен быть от 30 до 900 секунд")
        graph = Graph.model_validate(project["graph"])
        validation = validate_graph(graph, store, team_id=project.get("team_id") or "default")
        if not validation["ok"]:
            raise HTTPException(400, {"message": "Граф невалиден", "errors": validation["errors"]})
        code = compile_graph(graph, validation, store)["code"]
        script = code.encode("utf-8")
        if len(script) > MAX_SCRIPT_BYTES:
            raise HTTPException(400, "Скрипт проекта больше 64 МБ")
        safe_project = "".join(ch if ch.isalnum() else "_" for ch in body.project_id)[:40]
        filename = f"mlstudio_{safe_project}_{int(time.time())}.py"
        tmp_dir = store.data_dir / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=tmp_dir, prefix="script_", suffix=".py", delete=False) as fh:
            fh.write(script)
            local = Path(fh.name)
        run = store.create_host_run(
            host_id, body.project_id, actor.get("id"), filename, int(body.timeout_seconds)
        )
        run_id = run["id"]
        cancel_event = threading.Event()
        with _ACTIVE_HOST_RUNS_LOCK:
            _ACTIVE_HOST_RUNS[run_id] = cancel_event
        try:
            transport = _transport(host)
            transport.upload_file(local, filename)
            if cancel_event.is_set():
                store.cancel_host_run(run_id, host_id)
                status = "cancelled"
                result = {
                    "exit_code": None,
                    "stdout": "",
                    "stderr": "Запуск отменён",
                    "duration_seconds": 0.0,
                }
            else:
                result = transport.run_python_file(filename, timeout=body.timeout_seconds)
                cancelled = cancel_event.is_set() or (
                    (store.get_host_run(run_id) or {}).get("status") == "cancelled"
                )
                if cancelled:
                    store.cancel_host_run(run_id, host_id)
                    status = "cancelled"
                else:
                    exit_code = result.get("exit_code")
                    stderr = result.get("stderr") or ""
                    if exit_code == 0:
                        status = "success"
                    elif exit_code == 124 and "превысила лимит времени" in stderr:
                        status = "timeout"
                    else:
                        status = "failed"
                    store.finish_host_run(
                        run_id, status,
                        stdout=result.get("stdout") or "",
                        stderr=stderr,
                        exit_code=exit_code,
                    )
        except RemoteError as exc:
            if cancel_event.is_set():
                store.cancel_host_run(run_id, host_id)
                status = "cancelled"
            else:
                status = "failed"
                store.finish_host_run(run_id, status, stdout="", stderr=str(exc), exit_code=None)
                store.add_audit(
                    actor.get("username"), "host.remote_run_failed", target=host_id,
                    detail=f"project={body.project_id} script={filename} run={run_id} status=failed",
                    ip=client_ip(request.scope), project_id=body.project_id,
                )
            store.trim_host_runs(host_id, host_run_history_limit())
            raise HTTPException(400, str(exc)) from exc
        finally:
            with _ACTIVE_HOST_RUNS_LOCK:
                _ACTIVE_HOST_RUNS.pop(run_id, None)
            local.unlink(missing_ok=True)
            try:
                _transport(host).remove_file(filename)
            except RemoteError:
                pass
        store.trim_host_runs(host_id, host_run_history_limit())
        if status != "cancelled":
            store.add_audit(
                actor.get("username"), "host.remote_run", target=host_id,
                detail=(
                    f"project={body.project_id} script={filename} exit={result['exit_code']} "
                    f"run={run_id} status={status}"
                ),
                ip=client_ip(request.scope), project_id=body.project_id,
            )
        return {
            "host_id": host_id,
            "project_id": body.project_id,
            "script": filename,
            "run_id": run_id,
            "status": status,
            **result,
        }

    @app.get("/api/hosts/{host_id}/runs", tags=["hosts"], summary="История удалённых запусков")
    def list_host_runs(
        host_id: str,
        request: Request,
        limit: int = Query(100, ge=1, le=200),
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        _host_for_user(request, host_id, ("owner", "editor", "viewer"))
        store.trim_host_runs(host_id, host_run_history_limit())
        return store.list_host_runs(host_id, limit=limit, status=status)

    @app.delete("/api/hosts/{host_id}/runs/{run_id}", tags=["hosts"], summary="Удалить запись истории запуска")
    def delete_host_run(host_id: str, run_id: str, request: Request) -> dict[str, Any]:
        actor = _require_contributor(request)
        _host_for_user(request, host_id, ("owner", "editor"))
        run = store.get_host_run(run_id, host_id)
        if not run:
            raise HTTPException(404, "Запуск не найден")
        with _ACTIVE_HOST_RUNS_LOCK:
            cancel_event = _ACTIVE_HOST_RUNS.get(run_id)
        if cancel_event:
            cancel_event.set()
        store.delete_host_run(run_id, host_id)
        store.add_audit(
            actor.get("username"), "host.run_deleted", target=host_id,
            detail=f"run={run_id} project={run.get('project_id') or ''} status={run.get('status')}",
            ip=client_ip(request.scope), project_id=run.get("project_id"),
        )
        return {"ok": True}

    @app.post("/api/hosts/{host_id}/runs/{run_id}/cancel", tags=["hosts"], summary="Отменить удалённый запуск")
    def cancel_host_run(host_id: str, run_id: str, request: Request) -> dict[str, Any]:
        actor = _require_contributor(request)
        _host_for_user(request, host_id, ("owner", "editor"))
        run = store.get_host_run(run_id, host_id)
        if not run:
            raise HTTPException(404, "Запуск не найден")
        if run.get("status") not in HOST_RUN_ACTIVE_STATUSES:
            raise HTTPException(409, "Запуск уже завершён")
        with _ACTIVE_HOST_RUNS_LOCK:
            cancel_event = _ACTIVE_HOST_RUNS.get(run_id)
        if cancel_event:
            cancel_event.set()
        updated = store.cancel_host_run(run_id, host_id)
        if not updated:
            latest = store.get_host_run(run_id, host_id)
            if not latest or latest.get("status") != "cancelled":
                raise HTTPException(409, "Запуск уже завершён")
            updated = latest
        store.add_audit(
            actor.get("username"), "host.run_cancelled", target=host_id,
            detail=f"run={run_id} project={run.get('project_id') or ''} script={run.get('filename') or ''}",
            ip=client_ip(request.scope), project_id=run.get("project_id"),
        )
        return {"ok": True, "run": updated}
