from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from pydantic import BaseModel

from ..deps import AppContext, request_user
from ..graph import Graph
from ..scheduler import (
    next_run_iso,
    scheduler_health,
    start_schedule_run,
    validate_cron,
    validate_timezone,
)


class ScheduleCreateBody(BaseModel):
    cron: str
    timezone: str = "UTC"
    target_node_id: str | None = None
    refresh_sources: bool = False
    enabled: bool = True


class SchedulePatchBody(BaseModel):
    cron: str | None = None
    timezone: str | None = None
    target_node_id: str | None = None
    refresh_sources: bool | None = None
    enabled: bool | None = None


def _schedule_view(record: dict[str, Any], my_role: str | None = None) -> dict[str, Any]:
    view = {
        "id": record["id"],
        "project_id": record["project_id"],
        "cron": record["cron"],
        "timezone": record["timezone"],
        "target_node_id": record.get("target_node_id"),
        "refresh_sources": bool(record.get("refresh_sources")),
        "enabled": bool(record.get("enabled")),
        "created_by": record.get("created_by"),
        "created_at": record.get("created_at"),
        "updated_at": record.get("updated_at"),
        "next_run_at": record.get("next_run_at"),
        "last_run_id": record.get("last_run_id"),
    }
    if my_role is not None:
        view["my_role"] = my_role
    return view


def _validate_schedule_target(project: dict[str, Any], target_node_id: str | None) -> None:
    if not target_node_id:
        return
    try:
        graph = Graph.model_validate(project["graph"])
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, "Граф проекта некорректен") from exc
    node = next((n for n in graph.nodes if n.id == target_node_id), None)
    if node is None:
        raise HTTPException(400, "Целевой узел не найден")
    if node.draft:
        raise HTTPException(400, "Целевой узел помечен черновиком: включите его в запуск")


def _schedule_timing(cron: str, timezone: str) -> tuple[str, str, str]:
    try:
        normalized_cron = validate_cron(cron)
        normalized_tz = validate_timezone(timezone)
        next_run_at = next_run_iso(normalized_cron, normalized_tz)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return normalized_cron, normalized_tz, next_run_at


def build_router(app: FastAPI, ctx: AppContext) -> None:
    store = ctx.store
    _audit_event = ctx.audit_event
    _require_project_role = ctx.require_project_role
    _project_role = ctx.project_role
    project_or_404 = ctx.project_or_404
    _request_user = request_user

    def _schedule_or_404(schedule_id: str) -> dict[str, Any]:
        schedule = store.get_schedule(schedule_id)
        if not schedule:
            raise HTTPException(404, "Расписание не найдено")
        return schedule

    def _project_for_schedule(schedule: dict[str, Any]) -> dict[str, Any]:
        project = store.get_project(schedule["project_id"])
        if not project:
            raise HTTPException(404, "Проект не найден")
        return project

    @app.get("/api/scheduler/status", tags=["schedules"], summary="Статус планировщика")
    def scheduler_status(request: Request) -> dict[str, Any]:
        _request_user(request)
        health = scheduler_health(store)
        health["scheduler_alive"] = health["alive"]
        return health

    @app.get(
        "/api/projects/{project_id}/schedules",
        tags=["schedules"],
        summary="Расписания запусков проекта",
    )
    def list_schedules(project_id: str, request: Request) -> dict[str, Any]:
        project = project_or_404(project_id)
        role = _project_role(request, project)
        health = scheduler_health(store)
        schedules = [_schedule_view(item, role) for item in store.list_schedules(project_id)]
        return {
            "project_id": project_id,
            "schedules": schedules,
            "scheduler_alive": health["alive"],
            "last_seen_at": health["last_seen_at"],
            "pid": health["pid"],
            "stopped_at": health["stopped_at"],
            "stale_after_seconds": health["stale_after_seconds"],
            "warning": health["warning"],
        }

    @app.post(
        "/api/projects/{project_id}/schedules",
        tags=["schedules"],
        summary="Создать расписание запусков",
    )
    def create_schedule(project_id: str, body: ScheduleCreateBody, request: Request) -> dict[str, Any]:
        project = project_or_404(project_id)
        role = _require_project_role(request, project)
        _validate_schedule_target(project, body.target_node_id)
        cron, timezone_name, next_run_at = _schedule_timing(body.cron, body.timezone)
        created = store.create_schedule(
            {
                "project_id": project_id,
                "cron": cron,
                "timezone": timezone_name,
                "target_node_id": body.target_node_id,
                "refresh_sources": body.refresh_sources,
                "enabled": body.enabled,
                "created_by": _request_user(request).get("username"),
                "next_run_at": next_run_at,
            }
        )
        _audit_event(
            request,
            "schedule.created",
            created["id"],
            f"project={project_id} cron={cron} tz={timezone_name} enabled={str(body.enabled).lower()} "
            f"target={body.target_node_id or 'all'} refresh_sources={str(bool(body.refresh_sources)).lower()}",
            project_id=project_id,
        )
        return _schedule_view(created, role)

    @app.get("/api/schedules/{schedule_id}", tags=["schedules"], summary="Расписание")
    def get_schedule(schedule_id: str, request: Request) -> dict[str, Any]:
        schedule = _schedule_or_404(schedule_id)
        project = _project_for_schedule(schedule)
        role = _project_role(request, project)
        return _schedule_view(schedule, role)

    @app.patch("/api/schedules/{schedule_id}", tags=["schedules"], summary="Изменить расписание")
    def update_schedule(schedule_id: str, body: SchedulePatchBody, request: Request) -> dict[str, Any]:
        schedule = _schedule_or_404(schedule_id)
        project = _project_for_schedule(schedule)
        role = _require_project_role(request, project)
        fields = body.model_dump(exclude_unset=True)
        if not fields:
            return _schedule_view(schedule, role)
        updates: dict[str, Any] = {}
        if "cron" in fields:
            if fields["cron"] is None:
                raise HTTPException(400, "Укажите cron-выражение")
            updates["cron"] = fields["cron"]
        if "timezone" in fields:
            if fields["timezone"] is None:
                raise HTTPException(400, "Укажите часовой пояс")
            updates["timezone"] = fields["timezone"]
        if "target_node_id" in fields:
            _validate_schedule_target(project, fields["target_node_id"])
            updates["target_node_id"] = fields["target_node_id"] or None
        for key in ("refresh_sources", "enabled"):
            if key in fields:
                if fields[key] is None:
                    raise HTTPException(400, f"Некорректное значение {key}")
                updates[key] = bool(fields[key])
        cron, timezone_name, next_run_at = _schedule_timing(
            updates.get("cron", schedule["cron"]),
            updates.get("timezone", schedule["timezone"]),
        )
        updates["cron"] = cron
        updates["timezone"] = timezone_name
        updates["next_run_at"] = next_run_at
        updated = store.update_schedule(schedule_id, updates)
        if not updated:
            raise HTTPException(404, "Расписание не найдено")
        _audit_event(
            request,
            "schedule.updated",
            schedule_id,
            f"project={project['id']} fields={','.join(sorted(fields.keys()))} cron={updated['cron']} "
            f"tz={updated['timezone']} enabled={str(updated['enabled']).lower()}",
            project_id=project["id"],
        )
        return _schedule_view(updated, role)

    @app.delete("/api/schedules/{schedule_id}", tags=["schedules"], summary="Удалить расписание")
    def delete_schedule(schedule_id: str, request: Request) -> dict[str, Any]:
        schedule = _schedule_or_404(schedule_id)
        project = _project_for_schedule(schedule)
        _require_project_role(request, project)
        if not store.delete_schedule(schedule_id):
            raise HTTPException(404, "Расписание не найдено")
        _audit_event(
            request,
            "schedule.deleted",
            schedule_id,
            f"project={project['id']} cron={schedule['cron']} tz={schedule['timezone']}",
            project_id=project["id"],
        )
        return {"ok": True}

    @app.post("/api/schedules/{schedule_id}/run", tags=["schedules"], summary="Запустить расписание сейчас")
    def run_schedule(schedule_id: str, request: Request) -> dict[str, Any]:
        schedule = _schedule_or_404(schedule_id)
        project = _project_for_schedule(schedule)
        _require_project_role(request, project)
        _validate_schedule_target(project, schedule.get("target_node_id"))
        validation = ctx.validate_project(project)
        if not validation["ok"]:
            raise HTTPException(400, {"message": "Граф невалиден", "errors": validation["errors"]})
        run = start_schedule_run(store, schedule, project)
        _audit_event(
            request,
            "schedule.run_started",
            schedule_id,
            f"project={project['id']} run={run['id']} status={run['status']} cron={schedule['cron']}",
            project_id=project["id"],
        )
        return run

    @app.get(
        "/api/schedules/{schedule_id}/runs",
        tags=["schedules"],
        summary="История запусков расписания",
    )
    def schedule_runs(
        schedule_id: str,
        request: Request,
        limit: int = Query(50, ge=1, le=200),
    ) -> list[dict[str, Any]]:
        schedule = _schedule_or_404(schedule_id)
        project = _project_for_schedule(schedule)
        _project_role(request, project)
        return store.list_schedule_runs(schedule_id, limit=limit)
