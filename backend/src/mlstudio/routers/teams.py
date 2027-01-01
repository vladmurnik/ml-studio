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
from pydantic import BaseModel

from .. import __version__
from ..auth import (
    DUMMY_HASH,
    clear_session_cookie,
    client_ip,
    create_session,
    ensure_bootstrap_token,
    hash_password,
    hash_token,
    invite_signup_enabled,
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


class InviteCreateBody(BaseModel):
    role: str = "editor"
    expires_in_days: int | None = 7


class InviteAcceptBody(BaseModel):
    token: str


class InviteRegisterBody(BaseModel):
    username: str
    password: str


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

    @app.get("/api/teams", tags=["teams"], summary="Команды пользователя")
    def list_teams(request: Request) -> list[dict[str, Any]]:
        user = _request_user(request)
        roles = store.user_team_roles(user["id"])
        teams = store.list_teams()
        result = []
        for team in teams:
            if not _is_admin(user) and team["id"] not in roles:
                continue
            item = dict(team)
            item["my_role"] = "owner" if _is_admin(user) else roles[team["id"]]
            result.append(item)
        return result

    @app.post("/api/teams", tags=["teams"], summary="Создать команду")
    def create_team(body: TeamCreateBody, request: Request) -> dict[str, Any]:
        user = _require_admin(request)
        name = body.name.strip()
        if not name:
            raise HTTPException(400, "Название команды не может быть пустым")
        team = store.create_team(name[:120], owner_id=user["id"])
        store.add_audit(user.get("username"), "team.created", target=team["id"], detail=name, ip=client_ip(request.scope))
        return team

    @app.patch("/api/teams/{team_id}", tags=["teams"], summary="Переименовать команду")
    def update_team(team_id: str, body: TeamCreateBody, request: Request) -> dict[str, Any]:
        _team_role(request, team_id, ("owner",))
        name = body.name.strip()
        if not name:
            raise HTTPException(400, "Название команды не может быть пустым")
        team = store.rename_team(team_id, name[:120])
        if not team:
            raise HTTPException(404, "Команда не найдена")
        store.add_audit(_request_user(request).get("username"), "team.renamed", target=team_id, detail=name, ip=client_ip(request.scope))
        return team

    @app.delete("/api/teams/{team_id}", tags=["teams"], summary="Удалить команду")
    def delete_team(team_id: str, request: Request) -> dict[str, Any]:
        user = _require_admin(request)
        if team_id == "default":
            raise HTTPException(400, "Команду по умолчанию удалить нельзя")
        if not store.get_team(team_id):
            raise HTTPException(404, "Команда не найдена")
        store.delete_team(team_id)
        store.add_audit(user.get("username"), "team.deleted", target=team_id, ip=client_ip(request.scope))
        return {"ok": True}

    @app.get("/api/teams/{team_id}/members", tags=["teams"], summary="Участники команды")
    def list_team_members(team_id: str, request: Request) -> list[dict[str, Any]]:
        if not store.get_team(team_id):
            raise HTTPException(404, "Команда не найдена")
        _team_role(request, team_id, ("owner", "editor", "viewer"))
        return store.list_team_members(team_id)

    @app.post("/api/teams/{team_id}/members", tags=["teams"], summary="Добавить участника команды")
    def add_team_member(team_id: str, body: TeamMemberBody, request: Request) -> dict[str, Any]:
        actor = _request_user(request)
        _team_role(request, team_id, ("owner",))
        if body.role not in TEAM_ROLES:
            raise HTTPException(400, "Роль в команде: owner, editor или viewer")
        if not store.get_team(team_id):
            raise HTTPException(404, "Команда не найдена")
        target = store.get_user(body.user_id)
        if not target:
            raise HTTPException(404, "Пользователь не найден")
        member = store.upsert_team_member(team_id, body.user_id, body.role)
        store.add_audit(
            actor.get("username"), "team.member_added", target=team_id,
            detail=f"user={target['username']} role={body.role}", ip=client_ip(request.scope),
        )
        return member

    @app.patch("/api/teams/{team_id}/members/{user_id}", tags=["teams"], summary="Изменить роль участника")
    def update_team_member(team_id: str, user_id: str, body: TeamRoleBody, request: Request) -> dict[str, Any]:
        actor = _request_user(request)
        _team_role(request, team_id, ("owner",))
        if body.role not in TEAM_ROLES:
            raise HTTPException(400, "Роль в команде: owner, editor или viewer")
        member = store.get_team_member(team_id, user_id)
        if not member:
            raise HTTPException(404, "Участник не найден")
        if member["role"] == "owner" and body.role != "owner" and store.count_team_owners(team_id, exclude_user_id=user_id) == 0:
            raise HTTPException(400, "В команде должен остаться хотя бы один владелец")
        updated = store.upsert_team_member(team_id, user_id, body.role)
        store.add_audit(
            actor.get("username"), "team.member_updated", target=team_id,
            detail=f"user={user_id} role={body.role}", ip=client_ip(request.scope),
        )
        return updated

    @app.delete("/api/teams/{team_id}/members/{user_id}", tags=["teams"], summary="Удалить участника команды")
    def remove_team_member(team_id: str, user_id: str, request: Request) -> dict[str, Any]:
        actor = _request_user(request)
        _team_role(request, team_id, ("owner",))
        member = store.get_team_member(team_id, user_id)
        if not member:
            raise HTTPException(404, "Участник не найден")
        if member["role"] == "owner" and store.count_team_owners(team_id, exclude_user_id=user_id) == 0:
            raise HTTPException(400, "В команде должен остаться хотя бы один владелец")
        store.remove_team_member(team_id, user_id)
        store.add_audit(actor.get("username"), "team.member_removed", target=team_id, detail=f"user={user_id}", ip=client_ip(request.scope))
        return {"ok": True}

    # ---------- team invites ----------
    @app.post("/api/teams/{team_id}/invites", tags=["teams"], summary="Создать приглашение в команду")
    def create_team_invite(team_id: str, body: InviteCreateBody, request: Request) -> dict[str, Any]:
        actor = _request_user(request)
        if not store.get_team(team_id):
            raise HTTPException(404, "Команда не найдена")
        _team_role(request, team_id, ("owner",))
        role = (body.role or "").strip()
        if role not in TEAM_ROLES:
            raise HTTPException(400, "Роль в команде: owner, editor или viewer")
        days = 7 if body.expires_in_days is None else int(body.expires_in_days)
        if not 1 <= days <= 365:
            raise HTTPException(400, "Срок действия приглашения: от 1 до 365 дней")
        expires_at = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(timespec="seconds")
        token = secrets.token_urlsafe(32)
        record = store.create_team_invite(team_id, role, hash_token(token), actor.get("id"), expires_at)
        store.add_audit(
            actor.get("username"), "team.invite_created", target=team_id,
            detail=f"invite={record['id']} role={role} expires_at={expires_at}",
            ip=client_ip(request.scope),
        )
        return {"token": token, "invite": record, "id": record["id"]}

    @app.get("/api/teams/{team_id}/invites", tags=["teams"], summary="Приглашения команды")
    def list_team_invites(team_id: str, request: Request) -> list[dict[str, Any]]:
        if not store.get_team(team_id):
            raise HTTPException(404, "Команда не найдена")
        _team_role(request, team_id, ("owner",))
        return store.list_team_invites(team_id)

    @app.delete("/api/teams/{team_id}/invites/{invite_id}", tags=["teams"], summary="Отозвать приглашение")
    def revoke_team_invite(team_id: str, invite_id: str, request: Request) -> dict[str, Any]:
        actor = _request_user(request)
        if not store.get_team(team_id):
            raise HTTPException(404, "Команда не найдена")
        _team_role(request, team_id, ("owner",))
        invite = store.get_team_invite(invite_id)
        if not invite or invite.get("team_id") != team_id:
            raise HTTPException(404, "Приглашение не найдено")
        updated = store.revoke_team_invite(team_id, invite_id)
        store.add_audit(
            actor.get("username"), "team.invite_revoked", target=team_id,
            detail=f"invite={invite_id}", ip=client_ip(request.scope),
        )
        return {"ok": True, "invite": updated}

    @app.get("/api/invites/{token}", tags=["teams"], summary="Информация о приглашении")
    def get_invite_info(token: str) -> dict[str, Any]:
        invite = store.get_team_invite_by_token_hash(hash_token(token))
        if not invite:
            raise HTTPException(404, "Приглашение не найдено")
        now = now_iso()
        expired = bool(invite.get("expires_at")) and str(invite["expires_at"]) <= now
        used = bool(invite.get("used_at"))
        revoked = bool(invite.get("revoked_at"))
        return {
            "team_id": invite["team_id"],
            "team_name": invite.get("team_name"),
            "role": invite["role"],
            "expires_at": invite["expires_at"],
            "valid": not (expired or used or revoked),
            "used": used,
            "revoked": revoked,
            "expired": expired,
        }

    @app.post("/api/invites/accept", tags=["teams"], summary="Принять приглашение")
    def accept_invite(body: InviteAcceptBody, request: Request) -> dict[str, Any]:
        user = _request_user(request)
        token_value = (body.token or "").strip()
        if not token_value:
            raise HTTPException(400, "Укажите токен приглашения")
        result = store.accept_team_invite(hash_token(token_value), user["id"])
        if not result.get("ok"):
            error = result.get("error")
            if error == "not_found":
                raise HTTPException(404, "Приглашение не найдено")
            if error == "used":
                raise HTTPException(410, "Приглашение уже использовано")
            if error == "revoked":
                raise HTTPException(410, "Приглашение отозвано")
            if error == "expired":
                raise HTTPException(410, "Срок действия приглашения истёк")
            raise HTTPException(400, "Не удалось принять приглашение")
        invite = result["invite"]
        store.add_audit(
            user.get("username"), "team.invite_accepted", target=invite["team_id"],
            detail=f"invite={invite['id']} role={result['role']}",
            ip=client_ip(request.scope),
        )
        return {
            "ok": True,
            "team": result["team"],
            "role": result["role"],
            "invite": {
                "id": invite["id"],
                "team_id": invite["team_id"],
                "role": invite["role"],
                "used_at": invite["used_at"],
            },
        }

    @app.post("/api/invites/{token}/register", tags=["teams"], summary="Регистрация по приглашению")
    def register_invite(token: str, body: InviteRegisterBody, request: Request) -> dict[str, Any]:
        if not invite_signup_enabled():
            raise HTTPException(403, "Регистрация по приглашению отключена")
        ip = client_ip(request.scope)
        key = "invite-register:" + ip
        wait = login_limiter.retry_after(key)
        if wait:
            raise HTTPException(429, f"Слишком много попыток, повторите через {wait} с")
        def reject(status_code: int, detail: str) -> None:
            login_limiter.fail(key)
            raise HTTPException(status_code, detail)
        try:
            username = validate_username(body.username)
            validate_password(body.password, username)
        except ValueError as exc:
            reject(400, str(exc))
        token_hash = hash_token(token)
        preview = store.get_team_invite_by_token_hash(token_hash)
        if not preview:
            reject(404, "Приглашение не найдено")
        if preview.get("revoked_at"):
            reject(410, "Приглашение отозвано")
        if preview.get("used_at"):
            reject(410, "Приглашение уже использовано")
        if store.get_user_by_username(username):
            reject(409, "Пользователь с таким логином уже существует")
        result = store.register_with_invite(token_hash, username, hash_password(body.password))
        if not result.get("ok"):
            error = result.get("error")
            if error == "not_found":
                reject(404, "Приглашение не найдено")
            if error == "used":
                reject(410, "Приглашение уже использовано")
            if error == "revoked":
                reject(410, "Приглашение отозвано")
            if error == "expired":
                reject(410, "Срок действия приглашения истёк")
            if error == "username_taken":
                reject(409, "Пользователь с таким логином уже существует")
            reject(400, "Не удалось зарегистрироваться по приглашению")
        login_limiter.reset(key)
        invite = result["invite"]
        user = result["user"]
        store.add_audit(
            user["username"], "team.invite_accepted", target=invite["team_id"],
            detail=f"invite={invite['id']} role={result['role']} registered=true",
            ip=ip,
        )
        return {"ok": True, "user": user, "team": result["team"], "role": result["role"]}

    # ---------- project comments ----------
    @app.get("/api/projects/{project_id}/comments", tags=["projects"], summary="Обсуждение проекта")
    def list_comments(project_id: str, request: Request) -> list[dict[str, Any]]:
        project = project_or_404(project_id)
        _project_role(request, project)
        return store.list_comments(project_id)

    @app.post("/api/projects/{project_id}/comments", tags=["projects"], summary="Добавить комментарий")
    def add_comment(project_id: str, body: CommentBody, request: Request) -> dict[str, Any]:
        project = project_or_404(project_id)
        _project_role(request, project)
        user = _request_user(request)
        text = body.text.strip()
        if not text:
            raise HTTPException(400, "Комментарий не может быть пустым")
        if len(text) > 2000:
            raise HTTPException(400, "Комментарий слишком длинный (максимум 2000 символов)")
        comment = store.add_comment(project_id, user.get("id"), user.get("username") or "unknown", text)
        store.add_audit(
            user.get("username"), "project.comment_added", target=project_id,
            detail=f"comment={comment['id']}", ip=client_ip(request.scope),
            project_id=project_id,
        )
        return comment

    @app.delete("/api/projects/{project_id}/comments/{comment_id}", tags=["projects"], summary="Удалить комментарий")
    def delete_comment(project_id: str, comment_id: int, request: Request) -> dict[str, Any]:
        project = project_or_404(project_id)
        user = _request_user(request)
        role = _project_role(request, project)
        comment = store.get_comment(comment_id)
        if not comment or comment["project_id"] != project_id:
            raise HTTPException(404, "Комментарий не найден")
        if not _is_admin(user) and role != "owner" and comment.get("user_id") != user.get("id"):
            raise HTTPException(403, "Удалить комментарий может только автор или владелец проекта")
        store.delete_comment(comment_id)
        store.add_audit(
            user.get("username"), "project.comment_deleted", target=project_id,
            detail=f"comment={comment_id}", ip=client_ip(request.scope),
            project_id=project_id,
        )
        return {"ok": True}

    @app.get("/api/projects/{project_id}/activity", tags=["projects"], summary="Активность проекта")
    def project_activity(
        project_id: str,
        request: Request,
        limit: int = Query(100, ge=1, le=200),
        action: str | None = None,
    ) -> list[dict[str, Any]]:
        project = project_or_404(project_id)
        _project_role(request, project)
        return store.list_project_audit(project_id, limit=limit, action=action)
