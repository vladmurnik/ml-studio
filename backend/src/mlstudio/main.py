from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .auth import AuthMiddleware, LoginLimiter, SecurityHeadersMiddleware, ensure_bootstrap_token
from .deps import AppContext, auth_required as _auth_required
from .routers import (
    auth as auth_routes,
    connections as connection_routes,
    dashboard as dashboard_routes,
    experiments as experiment_routes,
    hosts as host_routes,
    maintenance as maintenance_routes,
    models as model_routes,
    projects as project_routes,
    runs as run_routes,
    system as system_routes,
    teams as team_routes,
    users as user_routes,
)
from .storage import Store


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
        run_routes,
        dashboard_routes,
        experiment_routes,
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
