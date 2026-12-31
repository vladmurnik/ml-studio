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
from ..api_errors import api_error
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

    @app.get("/api/projects", tags=["projects"], summary="Список проектов")
    def list_projects(request: Request) -> list[dict[str, Any]]:
        user = _request_user(request)
        roles = store.user_team_roles(user["id"])
        result = []
        for project in store.list_projects():
            team_id = project.get("team_id") or "default"
            if _is_admin(user):
                role = "owner"
            else:
                role = roles.get(team_id)
                if role is None:
                    continue
            item = dict(project)
            item["my_role"] = role
            result.append(item)
        return result

    @app.post("/api/projects", tags=["projects"], summary="Создать проект")
    def create_project(body: ProjectCreate, request: Request) -> dict[str, Any]:
        user = _request_user(request)
        team_id = body.team_id or "default"
        if not store.get_team(team_id):
            raise HTTPException(404, "Команда не найдена")
        _team_role(request, team_id, ("owner", "editor"))
        name = body.name.strip() or "Новый проект"
        project = store.create_project(name, team_id=team_id, owner_id=user["id"])
        _audit_event(request, "project.created", project["id"], f"{name} team={team_id}")
        return {"project": _project_view(project, request), "validation": validate_project(project)}

    @app.get("/api/projects/{project_id}", tags=["projects"], summary="Получить проект и валидацию")
    def get_project(project_id: str, request: Request) -> dict[str, Any]:
        project = project_or_404(project_id)
        _project_role(request, project)
        return {"project": _project_view(project, request), "validation": validate_project(project)}

    @app.put("/api/projects/{project_id}/graph", tags=["projects"], summary="Сохранить граф проекта")
    def save_graph(
        project_id: str,
        graph: Graph,
        request: Request,
        version: int | None = Query(None, ge=1),
    ) -> dict[str, Any]:
        project = project_or_404(project_id)
        user = _request_user(request)
        _require_project_role(request, project)
        lock = store.get_project_lock(project_id)
        if lock and lock["user_id"] != user["id"]:
            raise HTTPException(409, f"Проект сейчас редактирует {lock['username']}")
        updated = store.update_project_graph(project_id, graph_to_payload(graph), expected_version=version)
        if not updated:
            current = project_or_404(project_id)
            raise api_error(
                409,
                f"Проект изменён другим участником (актуальная версия {current.get('version', 1)}). Обновите страницу.",
                "PROJECT_VERSION_CONFLICT",
            )
        validation = validate_project(updated)
        _audit_event(
            request, "project.graph_updated", project_id,
            f"version={updated.get('version')} nodes={len(graph.nodes)} edges={len(graph.edges)}",
        )
        return {"project": _project_view(updated, request), "validation": validation}

    @app.patch("/api/projects/{project_id}", tags=["projects"], summary="Переименовать проект")
    def rename_project(project_id: str, body: RenameBody, request: Request) -> dict[str, Any]:
        project = project_or_404(project_id)
        _require_project_role(request, project)
        new_name = body.name.strip() or "Проект"
        previous_name = project.get("name", "")
        project = store.rename_project(project_id, new_name)
        _audit_event(request, "project.renamed", project_id, f"{previous_name} -> {new_name}")
        return {"project": _project_view(project, request)}  # type: ignore[arg-type]

    @app.post("/api/projects/{project_id}/duplicate", tags=["projects"], summary="Дублировать проект")
    def duplicate_project(project_id: str, request: Request, body: DuplicateBody | None = None) -> dict[str, Any]:
        project = project_or_404(project_id)
        _require_project_role(request, project)
        user = _request_user(request)
        project = store.duplicate_project(project_id, body.name if body else None, owner_id=user["id"])
        _audit_event(request, "project.duplicated", project["id"], f"source={project_id}")
        return {"project": _project_view(project, request), "validation": validate_project(project)}  # type: ignore[arg-type]

    @app.post("/api/projects/{project_id}/transfer", tags=["projects"], summary="Перенести проект в другую команду")
    def transfer_project(project_id: str, body: ProjectTransferBody, request: Request) -> dict[str, Any]:
        project = project_or_404(project_id)
        source_team = project.get("team_id") or "default"
        target_team = (body.team_id or "").strip()
        if not target_team:
            raise HTTPException(400, "Укажите команду")
        if target_team == source_team:
            raise HTTPException(400, "Проект уже в этой команде")
        _require_project_role(request, project, ("owner",))
        if not store.get_team(target_team):
            raise HTTPException(404, "Команда не найдена")
        _team_role(request, target_team, ("owner", "editor"))

        graph = project.get("graph") or {}
        connection_ids: set[str] = set()
        model_ids: set[str] = set()
        for node in graph.get("nodes", []):
            params = node.get("params") or {}
            if node.get("type") == "sql_source":
                cid = params.get("connection_id")
                if isinstance(cid, str) and cid.strip():
                    connection_ids.add(cid.strip())
            elif node.get("type") == "model_input":
                mid = params.get("model_id")
                if isinstance(mid, str) and mid.strip():
                    model_ids.add(mid.strip())

        # Other projects of the source team must not depend on resources we would move.
        other_connection_refs: dict[str, set[str]] = {}
        other_model_refs: dict[str, set[str]] = {}
        for other in store.list_projects():
            if other["id"] == project_id or (other.get("team_id") or "default") != source_team:
                continue
            other_project = store.get_project(other["id"])
            if not other_project:
                continue
            for node in (other_project.get("graph") or {}).get("nodes", []):
                params = node.get("params") or {}
                if node.get("type") == "sql_source" and isinstance(params.get("connection_id"), str):
                    other_connection_refs.setdefault(params["connection_id"], set()).add(other["id"])
                elif node.get("type") == "model_input" and isinstance(params.get("model_id"), str):
                    other_model_refs.setdefault(params["model_id"], set()).add(other["id"])

        move_connections: list[str] = []
        move_models: list[str] = []
        conflicts: list[str] = []
        for cid in sorted(connection_ids):
            conn = store.get_connection(cid)
            if not conn:
                continue
            c_team = conn.get("team_id") or "default"
            if c_team == target_team:
                continue
            if c_team != source_team:
                conflicts.append(f"подключение {conn.get('name') or cid} принадлежит другой команде")
                continue
            users = other_connection_refs.get(cid)
            if users:
                conflicts.append(f"подключение {conn.get('name') or cid} используется проектами: {', '.join(sorted(users))}")
                continue
            move_connections.append(cid)
        for mid in sorted(model_ids):
            model = store.get_model(mid)
            if not model:
                continue
            m_team = model.get("team_id") or "default"
            if m_team == target_team:
                continue
            if m_team != source_team:
                conflicts.append(f"модель {model.get('name') or mid} принадлежит другой команде")
                continue
            users = other_model_refs.get(mid)
            if users:
                conflicts.append(f"модель {model.get('name') or mid} используется проектами: {', '.join(sorted(users))}")
                continue
            move_models.append(mid)
        if conflicts:
            raise HTTPException(
                409,
                "Проект нельзя перенести: " + "; ".join(conflicts)
                + ". Освободите ресурсы от других проектов исходной команды или перенесите их отдельно.",
            )

        updated = store.transfer_project(project_id, target_team, move_connections, move_models)
        if not updated:
            raise HTTPException(404, "Проект не найден")
        _audit_event(
            request, "project.transferred", project_id,
            f"from={source_team} to={target_team} connections={len(move_connections)} models={len(move_models)}",
            project_id=project_id,
        )
        validation = validate_graph(Graph.model_validate(updated["graph"]), store, team_id=target_team)
        return {"project": _project_view(updated, request), "validation": validation}

    @app.delete("/api/projects/{project_id}", tags=["projects"], summary="Удалить проект")
    def delete_project(project_id: str, request: Request) -> dict[str, Any]:
        project = project_or_404(project_id)
        _require_project_role(request, project, ("owner",))
        store.delete_project(project_id)
        _audit_event(
            request, "project.deleted", project_id,
            f"{project.get('name', '')} team={project.get('team_id') or 'default'}",
        )
        return {"ok": True}

    @app.post("/api/projects/{project_id}/lock", tags=["projects"], summary="Занять блокировку редактирования")
    def acquire_lock(project_id: str, request: Request) -> dict[str, Any]:
        project = project_or_404(project_id)
        _require_project_role(request, project)
        user = _request_user(request)
        lock = store.acquire_project_lock(project_id, user["id"], user["username"])
        if lock is None:
            current = store.get_project_lock(project_id)
            who = current["username"] if current else "другой участник"
            raise HTTPException(409, f"Проект сейчас редактирует {who}")
        return {"lock": lock}

    @app.delete("/api/projects/{project_id}/lock", tags=["projects"], summary="Освободить блокировку редактирования")
    def release_lock(project_id: str, request: Request) -> dict[str, Any]:
        project = project_or_404(project_id)
        _require_project_role(request, project, ("owner", "editor", "viewer"))
        user = _request_user(request)
        store.release_project_lock(project_id, None if _is_admin(user) else user["id"])
        return {"ok": True}

    @app.post("/api/projects/import", tags=["projects"], summary="Импортировать JSON-экспорт проекта")
    def import_project(
        request: Request,
        body: Any = Body(...),
        team_id: str | None = Query(None),
    ) -> dict[str, Any]:
        user = _request_user(request)
        if _is_admin(user):
            target_team = team_id or "default"
        elif team_id:
            target_team = team_id
        else:
            roles = store.user_team_roles(user["id"])
            target_team = next((tid for tid, role in roles.items() if role in ("owner", "editor")), None)
            if target_team is None:
                raise HTTPException(403, "Нужны права редактора хотя бы в одной команде")
        if not store.get_team(target_team):
            raise HTTPException(404, "Команда не найдена")
        _team_role(request, target_team, ("owner", "editor"))
        try:
            result = import_project_document(store, body, team_id=target_team, owner_id=user["id"])
        except ProjectImportError as exc:
            raise HTTPException(400, str(exc)) from exc
        project = result.get("project") or {}
        if project.get("id"):
            _audit_event(
                request, "project.imported", project["id"],
                f"{project.get('name', '')} team={target_team}",
            )
            result["project"] = _project_view(project_or_404(project["id"]), request)
        return result

    @app.get("/api/projects/{project_id}/export", tags=["projects"], summary="Экспорт standalone-скрипта")
    def export_project(project_id: str, request: Request) -> Response:
        project = project_or_404(project_id)
        _project_role(request, project)
        graph = Graph.model_validate(project["graph"])
        validation = validate_graph(graph, store, team_id=project.get("team_id") or "default")
        if not validation["ok"]:
            raise HTTPException(400, {"message": "Граф невалиден", "errors": validation["errors"]})
        code = compile_graph(graph, validation, store)["code"]
        _audit_event(request, "project.exported_python", project_id, f"bytes={len(code.encode('utf-8'))}")
        filename = f"ml_pipeline_{project_id}.py"
        return Response(
            content=code,
            media_type="text/x-python; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.get("/api/projects/{project_id}/export/json", tags=["projects"], summary="Экспорт проекта в JSON")
    def export_project_json(project_id: str, request: Request) -> Response:
        project = project_or_404(project_id)
        _project_role(request, project)
        graph = Graph.model_validate(project["graph"])
        structural = _structural_errors(graph)
        if structural:
            raise HTTPException(400, {"message": "Граф структурно невалиден", "errors": structural})
        document = export_project_document(store, project)
        _audit_event(request, "project.exported_json", project_id, f"version={document.get('version')}")
        filename = f"mlstudio_project_{project_id}.json"
        return JSONResponse(
            content=document,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
