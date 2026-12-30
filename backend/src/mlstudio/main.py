from __future__ import annotations

import io
import json
import threading
from collections import OrderedDict
from email.parser import BytesParser
from email.policy import default as email_default_policy
import math
import hmac
import os
import re
import secrets
import signal
import subprocess
import sys
import traceback
from datetime import date, datetime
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
from .storage import Store, now_iso


class ProjectCreate(BaseModel):
    name: str = "Новый проект"


class RenameBody(BaseModel):
    name: str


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


class SetupBody(BaseModel):
    username: str
    password: str
    bootstrap_token: str


class LoginBody(BaseModel):
    username: str
    password: str


class ChangePasswordBody(BaseModel):
    current_password: str
    new_password: str


class UserCreateBody(BaseModel):
    username: str
    password: str
    role: str = "member"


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
        return validate_graph(graph, store)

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
        token, csrf, _ = create_session(store, user["id"])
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
        token, csrf, _ = create_session(store, user["id"])
        set_session_cookie(response, token, request)
        store.add_audit(user["username"], "auth.login", target=user["id"], ip=ip)
        return {"user": store.get_user(user["id"]), "csrf_token": csrf}

    @app.get("/api/auth/me", tags=["auth"], summary="Текущий пользователь")
    def auth_me(request: Request) -> dict[str, Any]:
        user = _request_user(request)
        session = getattr(request.state, "session", None) or {}
        return {"user": user, "csrf_token": session.get("csrf_token", "")}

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
        user = _request_user(request)
        full = store.get_user(user["id"], include_hash=True)
        if not full or not verify_password(body.current_password, full["password_hash"]):
            raise HTTPException(400, "Текущий пароль неверен")
        try:
            validate_password(body.new_password, full["username"])
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        store.update_user(user["id"], password_hash=hash_password(body.new_password))
        store.delete_user_sessions(user["id"])
        token, csrf, _ = create_session(store, user["id"])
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
        user = store.create_user(username, hash_password(body.password), role=body.role)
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
        store.add_audit(
            admin.get("username"),
            "user.updated",
            target=user_id,
            detail=",".join(sorted(fields)),
            ip=client_ip(request.scope),
        )
        return updated or target

    @app.get("/api/audit", tags=["users"], summary="Журнал аудита")
    def audit_log(request: Request, limit: int = Query(100, ge=1, le=500)) -> list[dict[str, Any]]:
        _require_admin(request)
        return store.list_audit(limit)

    @app.get("/api/blocks", tags=["system"], summary="Справочник блоков")
    def blocks() -> list[dict[str, Any]]:
        return block_defs_for_api()

    @app.get("/api/db-kinds", tags=["system"], summary="Поддерживаемые СУБД")
    def db_kinds() -> list[dict[str, Any]]:
        return db_kinds_for_api()

    # ---------- projects ----------
    @app.get("/api/projects", tags=["projects"], summary="Список проектов")
    def list_projects() -> list[dict[str, Any]]:
        return store.list_projects()

    @app.post("/api/projects", tags=["projects"], summary="Создать проект")
    def create_project(body: ProjectCreate) -> dict[str, Any]:
        name = body.name.strip() or "Новый проект"
        project = store.create_project(name)
        return {"project": project, "validation": validate_project(project)}

    @app.get("/api/projects/{project_id}", tags=["projects"], summary="Получить проект и валидацию")
    def get_project(project_id: str) -> dict[str, Any]:
        project = project_or_404(project_id)
        return {"project": project, "validation": validate_project(project)}

    @app.put("/api/projects/{project_id}/graph", tags=["projects"], summary="Сохранить граф проекта")
    def save_graph(project_id: str, graph: Graph) -> dict[str, Any]:
        project_or_404(project_id)
        project = store.update_project_graph(project_id, graph_to_payload(graph))
        validation = validate_project(project)  # type: ignore[arg-type]
        return {"project": project, "validation": validation}

    @app.patch("/api/projects/{project_id}", tags=["projects"], summary="Переименовать проект")
    def rename_project(project_id: str, body: RenameBody) -> dict[str, Any]:
        project_or_404(project_id)
        project = store.rename_project(project_id, body.name.strip() or "Проект")
        return {"project": project}

    @app.post("/api/projects/{project_id}/duplicate", tags=["projects"], summary="Дублировать проект")
    def duplicate_project(project_id: str, body: DuplicateBody | None = None) -> dict[str, Any]:
        project_or_404(project_id)
        project = store.duplicate_project(project_id, body.name if body else None)
        return {"project": project, "validation": validate_project(project)}  # type: ignore[arg-type]

    @app.delete("/api/projects/{project_id}", tags=["projects"], summary="Удалить проект")
    def delete_project(project_id: str) -> dict[str, Any]:
        project_or_404(project_id)
        store.delete_project(project_id)
        return {"ok": True}

    @app.post("/api/projects/import", tags=["projects"], summary="Импортировать JSON-экспорт проекта")
    def import_project(body: Any = Body(...)) -> dict[str, Any]:
        try:
            return import_project_document(store, body)
        except ProjectImportError as exc:
            raise HTTPException(400, str(exc)) from exc

    # ---------- connections ----------
    @app.get("/api/connections", tags=["connections"], summary="Список подключений")
    def list_connections() -> list[dict[str, Any]]:
        items = []
        for conn in store.list_connections():
            safe = dict(conn)
            safe["options"] = safe_connection_options_json(conn.get("options"))
            safe["password_env"] = safe_password_env(conn.get("password_env"))
            items.append(safe)
        return items

    @app.post("/api/connections", tags=["connections"], summary="Добавить подключение")
    def add_connection(body: ConnectionCreate) -> dict[str, Any]:
        return store.add_connection(_validated_connection(body))

    @app.post("/api/connections/{connection_id}/test", tags=["connections"], summary="Проверить подключение")
    def test_connection(connection_id: str) -> dict[str, Any]:
        conn = store.get_connection(connection_id)
        if not conn:
            raise HTTPException(404, "Подключение не найдено")
        return _test_connection_profile(conn)

    @app.put("/api/connections/{connection_id}", tags=["connections"], summary="Обновить подключение")
    def update_connection(connection_id: str, body: ConnectionCreate) -> dict[str, Any]:
        if not store.get_connection(connection_id):
            raise HTTPException(404, "Подключение не найдено")
        updated = store.update_connection(connection_id, _validated_connection(body))
        if not updated:
            raise HTTPException(404, "Подключение не найдено")
        return updated

    @app.delete("/api/connections/{connection_id}", tags=["connections"], summary="Удалить подключение")
    def delete_connection(connection_id: str) -> dict[str, Any]:
        store.delete_connection(connection_id)
        return {"ok": True}

    # ---------- models ----------
    @app.get("/api/models", tags=["models"], summary="Список сохранённых моделей")
    def list_models(project_id: str | None = None) -> list[dict[str, Any]]:
        models = store.list_models(project_id)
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
                "created_at": m["created_at"],
            }
            for m in models
        ]

    @app.get("/api/models/export/json", tags=["models"], summary="Экспорт метаданных библиотеки моделей")
    def export_models_json() -> JSONResponse:
        items = []
        for record in store.list_models():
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
    def download_model(model_id: str) -> FileResponse:
        record = store.get_model(model_id)
        if not record:
            raise HTTPException(404, "Модель не найдена")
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
    def get_model(model_id: str) -> dict[str, Any]:
        record = store.get_model(model_id)
        if not record:
            raise HTTPException(404, "Модель не найдена")
        meta = record.get("meta") or {}
        result = {
            "id": record["id"],
            "name": record["name"],
            "project_id": record["project_id"],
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
    def duplicate_model(model_id: str) -> dict[str, Any]:
        try:
            created = store.duplicate_model(model_id)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        if not created:
            raise HTTPException(404, "Модель не найдена")
        return {"model": {"id": created["id"], "name": created["name"]}}

    @app.patch("/api/models/{model_id}", tags=["models"], summary="Переименовать, описание и теги")
    def update_model(model_id: str, body: ModelUpdate) -> dict[str, Any]:
        if not store.get_model(model_id):
            raise HTTPException(404, "Модель не найдена")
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
        return {
            "ok": True,
            "id": model_id,
            "name": (updated or {}).get("name"),
            "description": meta.get("description", ""),
            "tags": meta.get("tags", []),
        }

    @app.delete("/api/models/{model_id}", tags=["models"], summary="Удалить модель и артефакт")
    def delete_model(model_id: str) -> dict[str, Any]:
        if not store.delete_model(model_id):
            raise HTTPException(404, "Модель не найдена")
        return {"ok": True}

    @app.post(
        "/api/models/{model_id}/predict",
        tags=["models"],
        summary="Инференс JSON-записями",
        description="Принимает один JSON-объект, список записей или поле records (до 10000 записей). Числовые признаки проверяются на NaN/Inf; ошибки содержат построчные детали.",
    )
    def predict_model(model_id: str, body: Any = Body(...)) -> dict[str, Any]:
        record = store.get_model(model_id)
        if not record:
            raise HTTPException(404, "Модель не найдена")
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
        record = store.get_model(model_id)
        if not record:
            raise HTTPException(404, "Модель не найдена")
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
    def start_run(project_id: str, body: RunBody) -> dict[str, Any]:
        project = project_or_404(project_id)
        graph = Graph.model_validate(project["graph"])
        validation = validate_graph(graph, store)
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
    def get_run(run_id: str) -> dict[str, Any]:
        run = store.get_run(run_id)
        if not run:
            raise HTTPException(404, "Запуск не найден")
        return run

    @app.post("/api/runs/{run_id}/cancel", tags=["runs"], summary="Отменить запуск")
    def cancel_run(run_id: str) -> dict[str, Any]:
        run = store.get_run(run_id)
        if not run:
            raise HTTPException(404, "Запуск не найден")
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
        for nid, node in run["nodes"].items():
            if node["status"] in ("pending", "running"):
                store.update_run_node(run_id, nid, status="cancelled")
        return {"ok": True, "status": "cancelled"}

    @app.get("/api/runs/{run_id}/script", tags=["runs"], summary="Скачать Python-скрипт запуска")
    def run_script(run_id: str) -> FileResponse:
        if not store.get_run(run_id):
            raise HTTPException(404, "Запуск не найден")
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
    def run_log(run_id: str) -> Response:
        if not store.get_run(run_id):
            raise HTTPException(404, "Запуск не найден")
        path = store.run_dir(run_id) / "worker.log"
        if not path.is_file():
            raise HTTPException(404, "Лог запуска не найден")
        return Response(
            content=path.read_text(encoding="utf-8", errors="replace"),
            media_type="text/plain; charset=utf-8",
        )

    @app.delete("/api/runs/{run_id}", tags=["runs"], summary="Удалить запуск из истории")
    def delete_run(run_id: str) -> dict[str, Any]:
        try:
            deleted = store.delete_run(run_id)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if not deleted:
            raise HTTPException(404, "Запуск не найден")
        return {"ok": True}

    @app.get("/api/projects/{project_id}/runs", tags=["runs"], summary="История запусков")
    def list_runs(project_id: str, limit: int = Query(50, ge=1, le=200)) -> list[dict[str, Any]]:
        project_or_404(project_id)
        return store.list_runs(project_id, limit=limit)

    # ---------- preview ----------
    @app.get("/api/projects/{project_id}/nodes/{node_id}/preview", tags=["runs"], summary="Preview таблицы узла")
    def node_preview(
        project_id: str,
        node_id: str,
        run_id: str | None = None,
        limit: int = Query(50, ge=1, le=500),
    ) -> dict[str, Any]:
        project_or_404(project_id)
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
    def node_preview_csv(project_id: str, node_id: str, run_id: str | None = None) -> Response:
        project_or_404(project_id)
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
    def export_project(project_id: str) -> Response:
        project = project_or_404(project_id)
        graph = Graph.model_validate(project["graph"])
        validation = validate_graph(graph, store)
        if not validation["ok"]:
            raise HTTPException(400, {"message": "Граф невалиден", "errors": validation["errors"]})
        code = compile_graph(graph, validation, store)["code"]
        filename = f"ml_pipeline_{project_id}.py"
        return Response(
            content=code,
            media_type="text/x-python; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.get("/api/projects/{project_id}/export/json", tags=["projects"], summary="Экспорт проекта в JSON")
    def export_project_json(project_id: str) -> Response:
        project = project_or_404(project_id)
        graph = Graph.model_validate(project["graph"])
        structural = _structural_errors(graph)
        if structural:
            raise HTTPException(400, {"message": "Граф структурно невалиден", "errors": structural})
        document = export_project_document(store, project)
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
