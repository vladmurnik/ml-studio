from __future__ import annotations

import csv
import io
import json
import threading
from collections import OrderedDict
from email.parser import BytesParser
from email.policy import default as email_default_policy
import math
import hmac
import os
import tempfile
import time
import re
import secrets
import signal
import subprocess
import sys
import traceback
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import joblib
import numpy as np
import pandas as pd
from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .blocks import (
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
from .auth import (
    AuthMiddleware,
    DUMMY_HASH,
    LoginLimiter,
    SecurityHeadersMiddleware,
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
from .compiler import compile_graph
from .graph import Graph, graph_to_payload, validate_graph
from .project_io import (
    ProjectImportError,
    _structural_errors,
    export_project_document,
    import_project_document,
)
from .remote import (
    MAX_FILE_BYTES,
    MAX_SCRIPT_BYTES,
    RemoteError,
    SshTransport,
    decode_upload,
    validate_filename,
    validate_host_fields,
)
from .storage import Store, now_iso


class ProjectCreate(BaseModel):
    name: str = "Новый проект"
    team_id: str | None = None


class RenameBody(BaseModel):
    name: str


class ProjectTransferBody(BaseModel):
    team_id: str


class DuplicateBody(BaseModel):
    name: str = ""


class RunBody(BaseModel):
    target_node_id: str | None = None
    refresh_sources: bool = False
    refresh_checkpoints: list[str] = Field(default_factory=list)


class ModelUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    tags: list[str] | None = None


class ConnectionCreate(BaseModel):
    name: str
    kind: str = "sqlite"
    host: str | None = None
    port: Any = None
    database: str | None = None
    username: str | None = None
    password_env: str | None = None
    options: Any = None
    team_id: str | None = None


class SetupBody(BaseModel):
    username: str
    password: str
    bootstrap_token: str


class LoginBody(BaseModel):
    username: str
    password: str


class ApiTokenCreate(BaseModel):
    name: str
    expires_days: int | None = None


class ChangePasswordBody(BaseModel):
    current_password: str
    new_password: str


class UserCreateBody(BaseModel):
    username: str
    password: str
    role: str = "member"
    team_id: str | None = None
    team_role: str = "editor"


class TeamCreateBody(BaseModel):
    name: str


class TeamMemberBody(BaseModel):
    user_id: str
    role: str = "editor"


class TeamRoleBody(BaseModel):
    role: str


class CommentBody(BaseModel):
    text: str


class HostBody(BaseModel):
    name: str
    host: str
    port: int = 22
    username: str
    identity_file: str | None = None
    remote_dir: str
    description: str = ""
    team_id: str | None = None


class HostFileBody(BaseModel):
    filename: str
    content_base64: str


class HostRunBody(BaseModel):
    project_id: str
    timeout_seconds: int = 300


class UserUpdateBody(BaseModel):
    role: str | None = None
    disabled: bool | None = None
    password: str | None = None


def _validated_connection(body: ConnectionCreate) -> dict[str, Any]:
    try:
        kind = normalize_db_kind(body.kind)
        options = connection_options_json(body.options) if body.options else None
        port = validate_connection_port(body.port)
        password_env = validate_password_env(body.password_env)
    except BlockError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not body.name.strip():
        raise HTTPException(400, "Укажите название подключения")
    if not (body.database or "").strip():
        raise HTTPException(400, "Укажите базу или путь к файлу БД")
    if kind not in ("sqlite", "duckdb"):
        if not body.host or not body.username:
            raise HTTPException(400, "Для сервера БД укажите host и username")
    data = body.model_dump()
    data["kind"] = kind
    data["options"] = options
    data["port"] = port
    data["password_env"] = password_env
    data["database"] = body.database.strip() if body.database else None
    return data


def _test_connection_profile(conn: dict[str, Any]) -> dict[str, Any]:
    kind = normalize_db_kind(conn.get("kind") or "sqlite")
    database = str(conn.get("database") or "").strip()
    if not database:
        return {"ok": False, "message": "Не указана база или путь к файлу БД"}
    if kind not in ("sqlite", "duckdb"):
        return {"ok": False, "message": "Локальная проверка доступна только для SQLite и DuckDB"}
    path = Path(database)
    if not path.is_file():
        return {"ok": False, "message": f"Файл {kind} не найден: {database}"}
    try:
        if kind == "sqlite":
            import sqlite3

            con = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True, timeout=5)
            try:
                con.execute("SELECT 1").fetchone()
            finally:
                con.close()
            return {"ok": True, "message": "SQLite доступна для чтения"}
        con = duckdb.connect(str(path), read_only=True)
        try:
            con.execute("SELECT 1").fetchone()
        finally:
            con.close()
        return {"ok": True, "message": "DuckDB доступна для чтения"}
    except Exception as exc:
        return {"ok": False, "message": f"Не удалось открыть {kind}: {exc}"}


def _jsonable(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if hasattr(value, "item"):
        try:
            return _jsonable(value.item())
        except Exception:
            pass
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def _extract_multipart_file(content_type: str, raw: bytes) -> tuple[bytes, str]:
    try:
        msg = BytesParser(policy=email_default_policy).parsebytes(
            b"Content-Type: " + content_type.encode("latin-1") + b"\r\nMIME-Version: 1.0\r\n\r\n" + raw
        )
    except Exception:
        raise HTTPException(400, "Не удалось разобрать multipart-запрос")
    if not msg.is_multipart():
        raise HTTPException(400, "Не удалось разобрать multipart-запрос")
    for part in msg.iter_parts():
        if part.get_param("name", header="content-disposition") == "file":
            payload = part.get_payload(decode=True) or b""
            filename = part.get_filename() or ""
            return payload, filename
    raise HTTPException(400, "Передайте CSV/JSONL файл в поле file")


_MODEL_CACHE_LIMIT = 8
_model_cache: OrderedDict[str, tuple[int, int, Any]] = OrderedDict()
_model_cache_lock = threading.Lock()


def _load_prediction_model(record: dict[str, Any]):
    path = Path(str(record.get("path") or ""))
    if not path.is_file():
        raise HTTPException(404, "Файл модели не найден")
    try:
        stat = path.stat()
        key = str(path.resolve())
        stamp = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        raise HTTPException(404, "Файл модели не найден")
    with _model_cache_lock:
        cached = _model_cache.get(key)
        if cached is not None and cached[0] == stamp[0] and cached[1] == stamp[1]:
            _model_cache.move_to_end(key)
            return cached[2]
    try:
        model = joblib.load(path)
    except Exception:
        with _model_cache_lock:
            _model_cache.pop(key, None)
        raise HTTPException(500, "Не удалось загрузить модель")
    with _model_cache_lock:
        _model_cache[key] = (stamp[0], stamp[1], model)
        _model_cache.move_to_end(key)
        while len(_model_cache) > _MODEL_CACHE_LIMIT:
            _model_cache.popitem(last=False)
    return model


def _prepare_features(record: dict[str, Any], df: pd.DataFrame) -> pd.DataFrame:
    features = list(record.get("features") or [])
    missing = [feature for feature in features if feature not in df.columns]
    if missing:
        raise HTTPException(
            400,
            {
                "message": "В запросе нет признаков: " + ", ".join(missing),
                "errors": [
                    {"feature": feature, "message": f"строка данных: нет признака {feature}"}
                    for feature in missing
                ],
            },
        )
    X = df[features].copy()
    errors: list[dict[str, Any]] = []
    total_bad = 0
    for feature in features:
        original = X[feature]
        if not pd.api.types.is_numeric_dtype(original):
            numeric = pd.to_numeric(original, errors="coerce")
            non_numeric = numeric.isna() & original.notna()
        else:
            numeric = original.astype(float)
            non_numeric = pd.Series(False, index=original.index)
        empty = numeric.isna() & original.isna()
        infinite = pd.Series(
            ~np.isfinite(numeric.to_numpy(dtype=float, na_value=np.nan)) & original.notna(),
            index=original.index,
        )
        bad_rows = np.flatnonzero((non_numeric | empty | infinite).to_numpy())
        total_bad += len(bad_rows)
        for pos in bad_rows:
            if len(errors) >= 20:
                break
            if bool(non_numeric.iloc[pos]):
                reason = "не число"
            elif bool(empty.iloc[pos]):
                reason = "пустое значение"
            else:
                reason = "NaN/Inf"
            row_number = int(pos) + 1
            errors.append(
                {
                    "row": row_number,
                    "feature": feature,
                    "message": f"строка {row_number}, {feature}: {reason}",
                }
            )
        X[feature] = numeric
    if errors:
        message = "Некорректные значения признаков"
        if total_bad > len(errors):
            message += f" (показаны первые {len(errors)} из {total_bad})"
        raise HTTPException(400, {"message": message, "errors": errors})
    return X


def _run_prediction(record: dict[str, Any], model: Any, df: pd.DataFrame) -> tuple[list[Any], list[Any] | None, list[Any] | None]:
    X = _prepare_features(record, df)
    try:
        raw_predictions = model.predict(X)
        predictions = (
            raw_predictions.tolist() if hasattr(raw_predictions, "tolist") else list(raw_predictions)
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"Ошибка предсказания: {str(exc).splitlines()[0][:300]}")
    classes = None
    probabilities = None
    if record["task"] == "classification":
        raw_classes = getattr(model, "classes_", None)
        if raw_classes is not None:
            classes = _jsonable(list(raw_classes))
        meta = record.get("meta") or {}
        has_proba = meta.get("has_proba", hasattr(model, "predict_proba"))
        if has_proba and callable(getattr(model, "predict_proba", None)):
            try:
                raw_proba = model.predict_proba(X)
                probabilities = raw_proba.tolist() if hasattr(raw_proba, "tolist") else list(raw_proba)
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(400, f"Ошибка вероятностей: {str(exc).splitlines()[0][:300]}")
    return predictions, probabilities, classes


def _auth_required() -> bool:
    raw = os.environ.get("MLSTUDIO_AUTH_REQUIRED", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _request_user(request: Request) -> dict[str, Any]:
    user = getattr(request.state, "user", None)
    if not user:
        raise HTTPException(401, "Требуется вход")
    return user


def _require_admin(request: Request) -> dict[str, Any]:
    user = _request_user(request)
    if user.get("role") != "admin":
        raise HTTPException(403, "Недостаточно прав")
    return user


def create_app(store: Store | None = None) -> FastAPI:
    store = store or Store()
    store.recover_interrupted_runs()
    auth_required = _auth_required()
    if auth_required and store.count_users() == 0:
        token_path = store.data_dir / "bootstrap_token"
        if not os.environ.get("MLSTUDIO_BOOTSTRAP_TOKEN", "").strip():
            ensure_bootstrap_token(store)
            print(
                f"[mlstudio] Первый запуск: создайте администратора через /api/auth/setup; "
                f"bootstrap-токен находится в {token_path}",
                file=sys.stderr,
            )
    login_limiter = LoginLimiter()
    TEAM_ROLES = ("owner", "editor", "viewer")


    def _is_admin(user: dict[str, Any]) -> bool:
        return user.get("role") == "admin"


    def _require_session(request: Request) -> dict[str, Any]:
        user = _request_user(request)
        if not getattr(request.state, "session", None):
            raise HTTPException(403, "Действие доступно только из сеанса входа, не из API-токена")
        return user


    def _audit_event(
        request: Request,
        action: str,
        target: str | None = None,
        detail: str | None = None,
        project_id: str | None = None,
    ) -> None:
        user = getattr(request.state, "user", None) or {}
        if project_id is None and action.startswith("project."):
            project_id = target
        store.add_audit(
            user.get("username"),
            action,
            target=target,
            detail=detail,
            ip=client_ip(request.scope),
            project_id=project_id,
        )


    def _team_role(request: Request, team_id: str, allowed: tuple[str, ...] | None = None) -> str:
        user = _request_user(request)
        if _is_admin(user):
            role = "owner"
        else:
            role = store.user_team_roles(user["id"]).get(team_id)
        if role is None:
            raise HTTPException(403, "Нет доступа к команде")
        if allowed and role not in allowed:
            raise HTTPException(403, "Недостаточно прав в команде")
        return role


    def _project_role(request: Request, project: dict[str, Any]) -> str:
        user = _request_user(request)
        if _is_admin(user):
            role = "owner"
        else:
            role = store.user_team_roles(user["id"]).get(project.get("team_id") or "default")
        if role is None:
            raise HTTPException(403, "Нет доступа к проекту")
        return role


    def _require_project_role(
        request: Request, project: dict[str, Any], allowed: tuple[str, ...] = ("owner", "editor")
    ) -> str:
        role = _project_role(request, project)
        if role not in allowed:
            raise HTTPException(403, "Недостаточно прав: роль наблюдателя только для чтения")
        return role


    def _require_contributor(request: Request) -> dict[str, Any]:
        user = _request_user(request)
        if _is_admin(user):
            return user
        roles = store.user_team_roles(user["id"]).values()
        if not any(r in ("owner", "editor") for r in roles):
            raise HTTPException(403, "Недостаточно прав: роль наблюдателя только для чтения")
        return user


    def _accessible_team_ids(request: Request) -> set[str] | None:
        user = _request_user(request)
        if _is_admin(user):
            return None
        return set(store.user_team_roles(user["id"]).keys())


    def _connection_for_user(
        request: Request, connection_id: str, allowed: tuple[str, ...] = ("owner", "editor", "viewer")
    ) -> dict[str, Any]:
        conn = store.get_connection(connection_id)
        if not conn:
            raise HTTPException(404, "Подключение не найдено")
        _team_role(request, conn.get("team_id") or "default", allowed)
        return conn


    def _model_for_user(
        request: Request, model_id: str, allowed: tuple[str, ...] = ("owner", "editor", "viewer")
    ) -> dict[str, Any]:
        record = store.get_model(model_id)
        if not record:
            raise HTTPException(404, "Модель не найдена")
        _team_role(request, record.get("team_id") or "default", allowed)
        return record


    def _project_view(project: dict[str, Any], request: Request) -> dict[str, Any]:
        data = dict(project)
        data["my_role"] = _project_role(request, project)
        data["lock"] = store.get_project_lock(project["id"])
        return data


    def _run_or_404(run_id: str) -> dict[str, Any]:
        run = store.get_run(run_id)
        if not run:
            raise HTTPException(404, "Запуск не найден")
        return run


    def _check_run_access(run: dict[str, Any], request: Request, allowed: tuple[str, ...] = ("owner", "editor", "viewer")) -> dict[str, Any]:
        project = store.get_project(run["project_id"])
        if not project:
            if _is_admin(_request_user(request)):
                return {"my_role": "owner"}
            raise HTTPException(404, "Проект не найден")
        role = _project_role(request, project)
        if role not in allowed:
            raise HTTPException(403, "Недостаточно прав")
        return project


    app = FastAPI(
        title="ML Studio",
        version=__version__,
        description="Локальный визуальный конструктор ML-пайплайнов: графы блоков, SQL-источники, обучение и дообучение моделей, метамодели, инференс.",
        openapi_tags=[
            {"name": "system", "description": "Служебные эндпоинты и справочники блоков/СУБД."},
            {"name": "projects", "description": "Проекты, графы, экспорт и импорт JSON."},
            {"name": "connections", "description": "Подключения к SQL-базам (пароль только через MLSTUDIO_* env)."},
            {"name": "models", "description": "Библиотека сохранённых моделей и REST-инференс."},
            {"name": "runs", "description": "Запуски пайплайна, история, отмена и preview узлов."},
            {"name": "auth", "description": "Вход, первый запуск, смена пароля и текущий пользователь."},
            {"name": "users", "description": "Управление пользователями и журнал аудита (только администратор)."},
        ],
    )
    app.state.store = store
    cors_origins = [
        item.strip()
        for item in os.environ.get(
            "MLSTUDIO_CORS_ORIGINS",
            "http://127.0.0.1:8000,http://localhost:8000",
        ).split(",")
        if item.strip()
    ]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(AuthMiddleware, store=store, required=auth_required)
    app.add_middleware(SecurityHeadersMiddleware)

    def project_or_404(project_id: str) -> dict[str, Any]:
        p = store.get_project(project_id)
        if not p:
            raise HTTPException(404, "Проект не найден")
        return p

    def validate_project(project: dict[str, Any]) -> dict[str, Any]:
        graph = Graph.model_validate(project["graph"])
        return validate_graph(graph, store, team_id=project.get("team_id") or "default")

    def model_eval_metrics(record: dict[str, Any]) -> dict[str, Any]:
        run_id = record.get("run_id")
        node_id = record.get("node_id")
        if not run_id or not node_id:
            return {}
        graph = store.get_run_graph(run_id) or {}
        nodes = {n.get("id"): n for n in graph.get("nodes") or []}
        eval_ids = [
            e.get("target")
            for e in graph.get("edges") or []
            if e.get("source") == node_id
            and e.get("sourceHandle") == "model"
            and (nodes.get(e.get("target")) or {}).get("type") == "evaluate"
        ]
        run = store.get_run(run_id)
        if not run:
            return {}
        metrics: dict[str, Any] = {}
        for eid in eval_ids:
            node_run = (run.get("nodes") or {}).get(eid) or {}
            if node_run.get("metrics"):
                metrics = node_run["metrics"]
                break
        return metrics

    @app.get("/api/health", tags=["system"], summary="Проверка состояния")
    def health() -> dict[str, Any]:
        return {"status": "ok", "version": __version__}

    # ---------- auth ----------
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

    # ---------- users & audit (admin) ----------
    @app.get("/api/users", tags=["users"], summary="Список пользователей")
    def list_users(request: Request) -> list[dict[str, Any]]:
        _require_admin(request)
        return store.list_users()

    @app.post("/api/users", tags=["users"], summary="Создать пользователя")
    def create_user(body: UserCreateBody, request: Request) -> dict[str, Any]:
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

    @app.get("/api/blocks", tags=["system"], summary="Справочник блоков")
    def blocks() -> list[dict[str, Any]]:
        return block_defs_for_api()

    @app.get("/api/db-kinds", tags=["system"], summary="Поддерживаемые СУБД")
    def db_kinds() -> list[dict[str, Any]]:
        return db_kinds_for_api()

    @app.get("/api/users/directory", tags=["users"], summary="Краткий справочник пользователей")
    def users_directory(request: Request) -> list[dict[str, Any]]:
        _require_contributor(request)
        return [
            {"id": u["id"], "username": u["username"], "role": u["role"], "disabled": u["disabled"]}
            for u in store.list_users()
        ]

    # ---------- teams ----------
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

    # ---------- remote hosts ----------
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
        try:
            transport = _transport(host)
            transport.upload_file(local, filename)
            result = transport.run_python_file(filename, timeout=body.timeout_seconds)
        except RemoteError as exc:
            raise HTTPException(400, str(exc)) from exc
        finally:
            local.unlink(missing_ok=True)
        store.add_audit(
            actor.get("username"), "host.remote_run", target=host_id,
            detail=f"project={body.project_id} script={filename} exit={result['exit_code']}",
            ip=client_ip(request.scope), project_id=body.project_id,
        )
        return {"host_id": host_id, "project_id": body.project_id, "script": filename, **result}

    # ---------- projects ----------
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
            raise HTTPException(
                409,
                f"Проект изменён другим участником (актуальная версия {current.get('version', 1)}). Обновите страницу.",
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

    # ---------- connections ----------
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
        created = store.add_connection(_validated_connection(body), team_id=team_id)
        store.add_audit(
            user.get("username"), "connection.created", target=created["id"],
            detail=f"{created['name']} team={team_id}", ip=client_ip(request.scope),
        )
        return created

    @app.post("/api/connections/{connection_id}/test", tags=["connections"], summary="Проверить подключение")
    def test_connection(connection_id: str, request: Request) -> dict[str, Any]:
        conn = _connection_for_user(request, connection_id, ("owner", "editor"))
        return _test_connection_profile(conn)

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
        updated = store.update_connection(connection_id, _validated_connection(body), team_id=team_id)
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

    # ---------- models ----------
    @app.get("/api/models", tags=["models"], summary="Список сохранённых моделей")
    def list_models(request: Request, project_id: str | None = None) -> list[dict[str, Any]]:
        scope = _accessible_team_ids(request)
        models = store.list_models(project_id, team_ids=scope)
        return [
            {
                "id": m["id"],
                "name": m["name"],
                "project_id": m["project_id"],
                "node_id": m["node_id"],
                "run_id": m["run_id"],
                "model_type": m["model_type"],
                "task": m["task"],
                "target": m["target"],
                "features": m["features"],
                "description": (m.get("meta") or {}).get("description", ""),
                "tags": (m.get("meta") or {}).get("tags", []),
                "parent_model_id": (m.get("meta") or {}).get("parent_model_id"),
                "team_id": m.get("team_id") or "default",
                "team_name": m.get("team_name"),
                "created_at": m["created_at"],
            }
            for m in models
        ]

    @app.get("/api/models/export/json", tags=["models"], summary="Экспорт метаданных библиотеки моделей")
    def export_models_json(request: Request) -> JSONResponse:
        scope = _accessible_team_ids(request)
        items = []
        for record in store.list_models(team_ids=scope):
            meta = record.get("meta") or {}
            items.append(
                {
                    "id": record["id"],
                    "name": record["name"],
                    "project_id": record["project_id"],
                    "node_id": record["node_id"],
                    "run_id": record["run_id"],
                    "model_type": record["model_type"],
                    "task": record["task"],
                    "target": record["target"],
                    "features": record["features"],
                    "team_id": record.get("team_id") or "default",
                    "created_at": record["created_at"],
                    "operation": meta.get("operation"),
                    "version": int(meta.get("version") or 1),
                    "parent_model_id": meta.get("parent_model_id"),
                    "description": meta.get("description", ""),
                    "tags": meta.get("tags", []),
                    "seed": meta.get("seed"),
                    "hyperparams": meta.get("hyperparams") or {},
                    "feature_importance": meta.get("feature_importance") or [],
                    "oof_metrics": meta.get("oof_metrics") or {},
                    "metrics": model_eval_metrics(record),
                    "artifact_exists": Path(str(record.get("path") or "")).is_file(),
                }
            )
        return JSONResponse({"version": 1, "models": items})

    @app.get("/api/models/{model_id}/download", tags=["models"], summary="Скачать артефакт модели")
    def download_model(model_id: str, request: Request) -> FileResponse:
        record = _model_for_user(request, model_id)
        path = Path(str(record.get("path") or ""))
        if not path.is_file():
            raise HTTPException(404, "Файл модели не найден")
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", str(record.get("name") or "model")).strip("_") or "model"
        return FileResponse(
            path,
            media_type="application/octet-stream",
            filename=f"{safe_name}-{model_id}.joblib",
        )

    @app.get("/api/models/{model_id}", tags=["models"], summary="Модель, метаданные и важность признаков")
    def get_model(model_id: str, request: Request) -> dict[str, Any]:
        record = _model_for_user(request, model_id)
        meta = record.get("meta") or {}
        result = {
            "id": record["id"],
            "name": record["name"],
            "project_id": record["project_id"],
            "team_id": record.get("team_id") or "default",
            "team_name": record.get("team_name"),
            "node_id": record["node_id"],
            "run_id": record["run_id"],
            "model_type": record["model_type"],
            "task": record["task"],
            "target": record["target"],
            "features": record["features"],
            "created_at": record["created_at"],
            "target_type": meta.get("target_type"),
            "has_proba": bool(meta.get("has_proba", record["task"] == "classification")),
            "operation": meta.get("operation"),
            "version": int(meta.get("version") or 1),
            "parent_model_id": meta.get("parent_model_id"),
            "description": meta.get("description", ""),
            "tags": meta.get("tags", []),
            "seed": meta.get("seed"),
            "hyperparams": meta.get("hyperparams") or {},
            "feature_importance": meta.get("feature_importance") or [],
            "oof_metrics": meta.get("oof_metrics") or {},
            "metrics": model_eval_metrics(record),
            "endpoint": f"/api/models/{model_id}/predict",
        }
        path = Path(str(record.get("path") or ""))
        if path.is_file():
            try:
                artifact = joblib.load(path)
                classes = getattr(artifact, "classes_", None)
                if classes is not None:
                    result["classes"] = _jsonable(list(classes))
            except Exception:
                pass
        return _jsonable(result)

    @app.post("/api/models/{model_id}/duplicate", tags=["models"], summary="Дублировать модель")
    def duplicate_model(model_id: str, request: Request) -> dict[str, Any]:
        _require_contributor(request)
        _model_for_user(request, model_id, ("owner", "editor"))
        try:
            created = store.duplicate_model(model_id)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        if not created:
            raise HTTPException(404, "Модель не найдена")
        _audit_event(request, "model.duplicated", created["id"], f"source={model_id} name={created['name']}")
        return {"model": {"id": created["id"], "name": created["name"]}}

    @app.patch("/api/models/{model_id}", tags=["models"], summary="Переименовать, описание и теги")
    def update_model(model_id: str, body: ModelUpdate, request: Request) -> dict[str, Any]:
        _require_contributor(request)
        _model_for_user(request, model_id, ("owner", "editor"))
        fields = body.model_fields_set
        meta_updates: dict[str, Any] = {}
        if "description" in fields:
            description = (body.description or "").strip()
            if len(description) > 1000:
                raise HTTPException(400, "Описание слишком длинное (максимум 1000 символов)")
            meta_updates["description"] = description
        if "tags" in fields:
            raw_tags = body.tags or []
            if len(raw_tags) > 20:
                raise HTTPException(400, "Слишком много тегов (максимум 20)")
            tags: list[str] = []
            for raw in raw_tags:
                if not isinstance(raw, str):
                    raise HTTPException(400, "Тег должен быть строкой")
                tag = raw.strip()
                if not tag:
                    continue
                if len(tag) > 40:
                    raise HTTPException(400, "Тег слишком длинный (максимум 40 символов)")
                if tag not in tags:
                    tags.append(tag)
            meta_updates["tags"] = tags
        if "name" in fields:
            name = (body.name or "").strip()
            if not name:
                raise HTTPException(400, "Имя модели не может быть пустым")
            if len(name) > 200:
                raise HTTPException(400, "Имя модели слишком длинное (максимум 200 символов)")
            store.rename_model(model_id, name)
        if meta_updates:
            store.update_model_meta(model_id, meta_updates)
        if "name" not in fields and not meta_updates:
            raise HTTPException(400, "Нет полей для обновления")
        updated = store.get_model(model_id)
        meta = (updated or {}).get("meta") or {}
        changed = ",".join(sorted(fields & {"name", "description", "tags"}))
        _audit_event(request, "model.updated", model_id, f"fields={changed} name={(updated or {}).get('name', '')}")
        return {
            "ok": True,
            "id": model_id,
            "name": (updated or {}).get("name"),
            "description": meta.get("description", ""),
            "tags": meta.get("tags", []),
        }

    @app.delete("/api/models/{model_id}", tags=["models"], summary="Удалить модель и артефакт")
    def delete_model(model_id: str, request: Request) -> dict[str, Any]:
        _require_contributor(request)
        _model_for_user(request, model_id, ("owner", "editor"))
        record = store.get_model(model_id) or {}
        if not store.delete_model(model_id):
            raise HTTPException(404, "Модель не найдена")
        _audit_event(request, "model.deleted", model_id, f"name={record.get('name', '')}")
        return {"ok": True}

    @app.post(
        "/api/models/{model_id}/predict",
        tags=["models"],
        summary="Инференс JSON-записями",
        description="Принимает один JSON-объект, список записей или поле records (до 10000 записей). Числовые признаки проверяются на NaN/Inf; ошибки содержат построчные детали.",
    )
    def predict_model(model_id: str, request: Request, body: Any = Body(...)) -> dict[str, Any]:
        record = _model_for_user(request, model_id)
        if isinstance(body, dict) and "records" in body:
            records = body["records"]
        elif isinstance(body, list):
            records = body
        elif isinstance(body, dict):
            records = [body]
        else:
            raise HTTPException(400, "Передайте JSON-объект или список записей")
        if not isinstance(records, list) or not records:
            raise HTTPException(400, "Передайте непустой список records")
        if len(records) > 10000:
            raise HTTPException(400, "Слишком много записей (максимум 10000)")
        if any(not isinstance(item, dict) for item in records):
            raise HTTPException(400, "Каждая запись должна быть JSON-объектом")
        model = _load_prediction_model(record)
        df = pd.DataFrame(records)
        predictions, probabilities, classes = _run_prediction(record, model, df)
        return _jsonable(
            {
                "model_id": model_id,
                "task": record["task"],
                "predictions": predictions,
                "probabilities": probabilities,
                "classes": classes,
            }
        )

    @app.post(
        "/api/models/{model_id}/predict/csv",
        tags=["models"],
        summary="Пакетный инференс CSV/JSONL",
        description="Принимает CSV/JSONL текстом (text/csv, application/x-ndjson) или файлом в multipart-поле file (до 5 МБ, до 10000 строк). Возвращает CSV с prediction и proba_<класс> для классификации.",
    )
    async def predict_model_csv(model_id: str, request: Request) -> Response:
        record = _model_for_user(request, model_id)
        content_type = request.headers.get("content-type", "").lower()
        filename = ""
        raw = await request.body()
        if "multipart/form-data" in content_type:
            raw, filename = _extract_multipart_file(content_type, raw)
        if raw is None:
            raise HTTPException(400, "Передайте CSV/JSONL файл в поле file")
        if not raw:
            raise HTTPException(400, "Пустое тело запроса")
        if len(raw) > 5_000_000:
            raise HTTPException(400, "Слишком большой файл (максимум 5 МБ)")
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise HTTPException(400, "Файл должен быть в кодировке UTF-8")
        if not text.strip():
            raise HTTPException(400, "Пустые данные")
        jsonl = filename.lower().endswith((".jsonl", ".ndjson")) or "ndjson" in content_type or "jsonl" in content_type
        if not jsonl and text.lstrip().startswith("{"):
            jsonl = True
        try:
            if jsonl:
                rows = [json.loads(line) for line in text.splitlines() if line.strip()]
                if not rows:
                    raise HTTPException(400, "Пустые данные")
                if any(not isinstance(row, dict) for row in rows):
                    raise HTTPException(400, "Каждая строка JSONL должна быть JSON-объектом")
                if len(rows) > 10000:
                    raise HTTPException(400, "Слишком много записей (максимум 10000)")
                df = pd.DataFrame(rows)
            else:
                df = pd.read_csv(io.StringIO(text))
                if df.empty:
                    raise HTTPException(400, "Пустые данные")
                if len(df) > 10000:
                    raise HTTPException(400, "Слишком много записей (максимум 10000)")
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(400, "Не удалось разобрать CSV/JSONL")
        model = _load_prediction_model(record)
        predictions, probabilities, classes = _run_prediction(record, model, df)
        out = df.copy()
        out["prediction"] = predictions
        if probabilities is not None and classes is not None:
            for idx, cls in enumerate(classes):
                out[f"proba_{cls}"] = [row[idx] for row in probabilities]
        csv_text = out.to_csv(index=False)
        safe_id = re.sub(r"[^A-Za-z0-9_.-]", "_", model_id)
        return Response(
            content=csv_text,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="predictions_{safe_id}.csv"'},
        )

    # ---------- runs ----------
    @app.post("/api/projects/{project_id}/run", tags=["runs"], summary="Запустить пайплайн")
    def start_run(project_id: str, body: RunBody, request: Request) -> dict[str, Any]:
        project = project_or_404(project_id)
        _require_project_role(request, project)
        graph = Graph.model_validate(project["graph"])
        validation = validate_graph(graph, store, team_id=project.get("team_id") or "default")
        if not validation["ok"]:
            raise HTTPException(400, {"message": "Граф невалиден", "errors": validation["errors"]})
        if body.target_node_id:
            target_node = next((n for n in graph.nodes if n.id == body.target_node_id), None)
            if target_node is None:
                raise HTTPException(400, "Целевой узел не найден")
            if target_node.draft:
                raise HTTPException(400, "Целевой узел помечен черновиком: включите его в запуск")
        run = store.create_run(
            project_id,
            project["graph"],
            target_node_id=body.target_node_id,
            refresh_sources=body.refresh_sources,
            refresh_checkpoints=body.refresh_checkpoints,
        )
        run_id = run["id"]
        _audit_event(
            request, "run.started", run_id,
            f"project={project_id} target={body.target_node_id or 'all'} refresh_sources={bool(body.refresh_sources)} refresh_checkpoints={bool(body.refresh_checkpoints)}",
            project_id=project_id,
        )
        run_dir = store.run_dir(run_id)
        log_path = run_dir / "worker.log"
        env = os.environ.copy()
        env["MLSTUDIO_DATA_DIR"] = str(store.data_dir)
        try:
            log_file = open(log_path, "wb")
            proc = subprocess.Popen(
                [sys.executable, "-m", "mlstudio.worker", run_id],
                stdout=log_file,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
                env=env,
            )
            log_file.close()
            store.update_run(run_id, pid=proc.pid)
        except Exception as exc:  # noqa: BLE001
            store.update_run(run_id, status="failed", error=f"Не удалось запустить worker: {exc}", finished_at=now_iso())
            raise HTTPException(500, f"Не удалось запустить worker: {exc}")
        return {"run_id": run_id, "status": "queued"}

    @app.get("/api/runs/{run_id}", tags=["runs"], summary="Статус запуска")
    def get_run(run_id: str, request: Request) -> dict[str, Any]:
        run = store.get_run(run_id)
        if not run:
            raise HTTPException(404, "Запуск не найден")
        _check_run_access(run, request)
        return run

    @app.post("/api/runs/{run_id}/cancel", tags=["runs"], summary="Отменить запуск")
    def cancel_run(run_id: str, request: Request) -> dict[str, Any]:
        run = store.get_run(run_id)
        if not run:
            raise HTTPException(404, "Запуск не найден")
        _check_run_access(run, request, ("owner", "editor"))
        if run["status"] not in ("queued", "running"):
            return {"ok": True, "status": run["status"]}
        pid = run.get("pid")
        if pid:
            try:
                os.killpg(os.getpgid(int(pid)), signal.SIGTERM)
            except ProcessLookupError:
                pass
            except Exception:
                try:
                    os.kill(int(pid), signal.SIGTERM)
                except Exception:
                    pass
        store.update_run(run_id, status="cancelled", finished_at=now_iso(), error="Остановлено пользователем")
        _audit_event(request, "run.cancelled", run_id, f"project={run['project_id']}", project_id=run["project_id"])
        for nid, node in run["nodes"].items():
            if node["status"] in ("pending", "running"):
                store.update_run_node(run_id, nid, status="cancelled")
        return {"ok": True, "status": "cancelled"}

    @app.get("/api/runs/{run_id}/script", tags=["runs"], summary="Скачать Python-скрипт запуска")
    def run_script(run_id: str, request: Request) -> FileResponse:
        run = store.get_run(run_id)
        if not run:
            raise HTTPException(404, "Запуск не найден")
        _check_run_access(run, request)
        path = store.run_dir(run_id) / "pipeline.py"
        if not path.is_file():
            raise HTTPException(404, "У запуска нет сохранённого скрипта")
        safe_run = re.sub(r"[^A-Za-z0-9_-]+", "_", run_id) or "run"
        return FileResponse(
            path,
            media_type="text/x-python; charset=utf-8",
            filename=f"{safe_run}_pipeline.py",
        )

    @app.get("/api/runs/{run_id}/log", tags=["runs"], summary="Лог worker-процесса запуска")
    def run_log(run_id: str, request: Request) -> Response:
        run = store.get_run(run_id)
        if not run:
            raise HTTPException(404, "Запуск не найден")
        _check_run_access(run, request)
        path = store.run_dir(run_id) / "worker.log"
        if not path.is_file():
            raise HTTPException(404, "Лог запуска не найден")
        return Response(
            content=path.read_text(encoding="utf-8", errors="replace"),
            media_type="text/plain; charset=utf-8",
        )

    @app.delete("/api/runs/{run_id}", tags=["runs"], summary="Удалить запуск из истории")
    def delete_run(run_id: str, request: Request) -> dict[str, Any]:
        run = _run_or_404(run_id)
        _check_run_access(run, request, ("owner", "editor"))
        try:
            deleted = store.delete_run(run_id)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if not deleted:
            raise HTTPException(404, "Запуск не найден")
        _audit_event(request, "run.deleted", run_id, f"project={run['project_id']}", project_id=run["project_id"])
        return {"ok": True}

    @app.get("/api/projects/{project_id}/runs", tags=["runs"], summary="История запусков")
    def list_runs(project_id: str, request: Request, limit: int = Query(50, ge=1, le=200)) -> list[dict[str, Any]]:
        project = project_or_404(project_id)
        _project_role(request, project)
        return store.list_runs(project_id, limit=limit)

    # ---------- preview ----------
    @app.get("/api/projects/{project_id}/nodes/{node_id}/preview", tags=["runs"], summary="Preview таблицы узла")
    def node_preview(
        project_id: str,
        node_id: str,
        request: Request,
        run_id: str | None = None,
        limit: int = Query(50, ge=1, le=500),
    ) -> dict[str, Any]:
        _project_role(request, project_or_404(project_id))
        run = None
        if run_id:
            run = store.get_run(run_id)
            if run is None or run.get("project_id") != project_id:
                raise HTTPException(404, "Запуск не найден")
        else:
            for item in store.list_runs(project_id, limit=100):
                candidate = store.get_run(item["id"])
                if candidate and candidate["nodes"].get(node_id, {}).get("outputs"):
                    run = candidate
                    break
        if not run:
            raise HTTPException(404, "Нет результатов для узла")
        node_run = run["nodes"].get(node_id)
        if not node_run or not node_run.get("outputs"):
            raise HTTPException(404, "У узла нет результата в этом запуске")
        outputs: dict[str, str] = node_run["outputs"]
        # model output
        if "model" in outputs and outputs["model"].endswith(".joblib"):
            path = outputs["model"]
            meta = {}
            if os.path.exists(path + ".meta.json"):
                with open(path + ".meta.json", encoding="utf-8") as f:
                    meta = json.load(f)
            return {
                "kind": "model",
                "run_id": run["id"],
                "meta": meta,
                "metrics": node_run.get("metrics"),
            }
        port, path = None, None
        for name in ("out", "train", "test", "pred"):
            if name in outputs and outputs[name].endswith(".parquet"):
                port, path = name, outputs[name]
                break
        if not path:
            for name, candidate in outputs.items():
                if candidate.endswith(".parquet"):
                    port, path = name, candidate
                    break
        if not path or not os.path.exists(path):
            return {"kind": "none", "run_id": run["id"], "metrics": node_run.get("metrics")}
        con = duckdb.connect()
        try:
            p = sql_literal(path)
            desc = con.sql(f"DESCRIBE SELECT * FROM read_parquet({p})").fetchall()
            columns = [{"name": str(r[0]), "type": str(r[1])} for r in desc]
            total = con.sql(f"SELECT COUNT(*) FROM read_parquet({p})").fetchall()[0][0]
            rows = con.sql(f"SELECT * FROM read_parquet({p}) LIMIT {int(limit)}").fetchall()
            rows = [[_jsonable(v) for v in row] for row in rows]
            summary_rel = con.sql(f"SUMMARIZE SELECT * FROM read_parquet({p})")
            summary_rows = summary_rel.fetchall()
            summary = [
                {key: _jsonable(value) for key, value in zip(summary_rel.columns, row)}
                for row in summary_rows
            ]
        finally:
            con.close()
        return {
            "kind": "table",
            "run_id": run["id"],
            "port": port,
            "columns": columns,
            "rows": rows,
            "total_rows": int(total),
            "limit": limit,
            "summary": summary,
            "metrics": node_run.get("metrics"),
            "stale": node_run.get("stale", False),
        }

    @app.get("/api/projects/{project_id}/nodes/{node_id}/preview.csv", tags=["runs"], summary="Скачать таблицу узла в CSV")
    def node_preview_csv(project_id: str, node_id: str, request: Request, run_id: str | None = None) -> Response:
        _project_role(request, project_or_404(project_id))
        run = None
        if run_id:
            run = store.get_run(run_id)
            if run is None or run.get("project_id") != project_id:
                raise HTTPException(404, "Запуск не найден")
        else:
            for item in store.list_runs(project_id, limit=100):
                candidate = store.get_run(item["id"])
                if candidate and candidate["nodes"].get(node_id, {}).get("outputs"):
                    run = candidate
                    break
        if not run:
            raise HTTPException(404, "Нет результатов для узла")
        node_run = run["nodes"].get(node_id)
        if not node_run or not node_run.get("outputs"):
            raise HTTPException(404, "У узла нет результата в этом запуске")
        outputs: dict[str, str] = node_run["outputs"]
        port, path = None, None
        for name in ("out", "train", "test", "pred"):
            if name in outputs and outputs[name].endswith(".parquet"):
                port, path = name, outputs[name]
                break
        if not path:
            for name, candidate in outputs.items():
                if candidate.endswith(".parquet"):
                    port, path = name, candidate
                    break
        if not path or not os.path.exists(path):
            raise HTTPException(404, "У узла нет табличного результата")
        csv_text = pd.read_parquet(path).to_csv(index=False)
        safe_project = re.sub(r"[^A-Za-z0-9_-]+", "_", project_id) or "project"
        safe_node = re.sub(r"[^A-Za-z0-9_-]+", "_", node_id) or "node"
        filename = f"{safe_project}_{safe_node}.csv"
        return Response(
            content=csv_text,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    # ---------- export ----------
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

    # ---------- static frontend ----------
    frontend_dist = Path(__file__).resolve().parents[3] / "frontend" / "dist"
    if frontend_dist.exists() and (frontend_dist / "index.html").exists():
        app.mount("/", StaticFiles(directory=str(frontend_dist), html=True), name="frontend")
    else:

        @app.get("/", include_in_schema=False)
        def frontend_missing() -> JSONResponse:
            return JSONResponse(
                {
                    "message": "Frontend не собран. Выполните: cd frontend && npm install && npm run build",
                    "api": "/api/health",
                }
            )

    return app


app = create_app()
