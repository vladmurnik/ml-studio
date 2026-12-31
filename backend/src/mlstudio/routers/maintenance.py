from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Query, Request

from ..deps import AppContext, require_admin
from ..maintenance import run_cleanup


def build_router(app: FastAPI, ctx: AppContext) -> None:
    store = ctx.store

    @app.post(
        "/api/maintenance/cleanup",
        tags=["system"],
        summary="Очистка старых запусков, кэша и логов",
    )
    def cleanup(request: Request, dry_run: bool = Query(False)) -> dict[str, Any]:
        require_admin(request)
        return run_cleanup(store, dry_run=dry_run)
