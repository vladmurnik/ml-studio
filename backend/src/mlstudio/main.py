from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__
from .api_errors import error_code_for
from .auth import AuthMiddleware, LoginLimiter, SecurityHeadersMiddleware, ensure_bootstrap_token
from .deps import AppContext, auth_required as _auth_required
from .routers import (
    auth as auth_routes,
    batch_jobs as batch_job_routes,
    connections as connection_routes,
    dashboard as dashboard_routes,
    datasets as dataset_routes,
    experiments as experiment_routes,
    hosts as host_routes,
    maintenance as maintenance_routes,
    models as model_routes,
    projects as project_routes,
    runs as run_routes,
    schedules as schedule_routes,
    system as system_routes,
    teams as team_routes,
    users as user_routes,
)
from .storage import Store


DEFAULT_MAX_REQUEST_BYTES = 256 * 1024 * 1024


class _RequestTooLarge(Exception):
    pass


def max_request_bytes() -> int:
    raw = os.environ.get("MLSTUDIO_MAX_REQUEST_BYTES", "").strip()
    if raw:
        try:
            value = int(raw)
        except ValueError:
            value = 0
        if value > 0:
            return value
    return DEFAULT_MAX_REQUEST_BYTES


class BodySizeLimitMiddleware:
    """Reject requests whose body exceeds MLSTUDIO_MAX_REQUEST_BYTES (default 256 MiB)."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        limit = max_request_bytes()
        for name, value in scope.get("headers") or []:
            if name.lower() == b"content-length":
                try:
                    if int(value) > limit:
                        await self._reject(send)
                        return
                except ValueError:
                    pass
                break
        received = 0
        started = False

        async def send_wrapper(message: dict[str, Any]) -> None:
            nonlocal started
            if message.get("type") == "http.response.start":
                started = True
            await send(message)

        async def limited_receive() -> dict[str, Any]:
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                received += len(message.get("body") or b"")
                if received > limit:
                    raise _RequestTooLarge()
            return message

        try:
            await self.app(scope, limited_receive, send_wrapper)
        except _RequestTooLarge:
            if started:
                raise
            await self._reject(send)

    @staticmethod
    async def _reject(send: Any) -> None:
        body = json.dumps(
            {"detail": "Слишком большое тело запроса", "code": "PAYLOAD_TOO_LARGE"},
            ensure_ascii=False,
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


def create_app(store: Store | None = None) -> FastAPI:
    store = store or Store()
    store.recover_interrupted_runs()
    require_auth = _auth_required()
    if require_auth and store.count_users() == 0:
        token_path = store.data_dir / "bootstrap_token"
        if not os.environ.get("MLSTUDIO_BOOTSTRAP_TOKEN", "").strip():
            ensure_bootstrap_token(store)
            print(
                f"[mlstudio] Первый запуск: создайте администратора через /api/auth/setup; "
                f"bootstrap-токен находится в {token_path}",
                file=sys.stderr,
            )
    login_limiter = LoginLimiter()
    ctx = AppContext(store, login_limiter, require_auth)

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
            {"name": "teams", "description": "Команды, роли, приглашения, комментарии и активность проекта."},
            {"name": "hosts", "description": "Внешние машины: SSH-файлы и удалённые запуски."},
            {"name": "datasets", "description": "Загруженные датасеты CSV/Parquet."},
            {"name": "schedules", "description": "Расписания запусков и пакетный скоринг."},
        ],
    )
    @app.exception_handler(StarletteHTTPException)
    @app.exception_handler(HTTPException)
    async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = getattr(exc, "code", None) or error_code_for(exc.status_code, exc.detail)
        return JSONResponse(
            status_code=exc.status_code,
            content=jsonable_encoder({"detail": exc.detail, "code": code}),
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content=jsonable_encoder({"detail": exc.errors(), "code": "VALIDATION_ERROR"}),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(
            status_code=500,
            content={"detail": "Внутренняя ошибка сервера", "code": "INTERNAL_ERROR"},
        )

    app.state.store = store
    app.state.ctx = ctx
    cors_origins = [
        item.strip()
        for item in os.environ.get(
            "MLSTUDIO_CORS_ORIGINS",
            "http://127.0.0.1:8000,http://localhost:8000",
        ).split(",")
        if item.strip()
    ]
    if "*" in cors_origins:
        raise ValueError("MLSTUDIO_CORS_ORIGINS не может содержать '*' при включённых cookies")
    app.add_middleware(BodySizeLimitMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(AuthMiddleware, store=store, required=require_auth)
    app.add_middleware(SecurityHeadersMiddleware)

    for module in (
        system_routes,
        auth_routes,
        user_routes,
        team_routes,
        host_routes,
        maintenance_routes,
        project_routes,
        connection_routes,
        model_routes,
        dataset_routes,
        run_routes,
        dashboard_routes,
        experiment_routes,
        schedule_routes,
        batch_job_routes,
    ):
        module.build_router(app, ctx)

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
