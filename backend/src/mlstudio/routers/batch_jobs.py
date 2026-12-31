from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from pydantic import BaseModel

from ..auth import client_ip
from ..batch import BatchJobError, execute_batch_job, validate_target_table
from ..deps import AppContext, request_user
from ..scheduler import next_run_iso, validate_cron, validate_timezone


class BatchJobCreateBody(BaseModel):
    model_id: str
    dataset_id: str
    target_connection_id: str | None = None
    target_table: str | None = None
    schedule_id: str | None = None
    cron: str | None = None
    timezone: str | None = None
    enabled: bool | None = None
    output_name: str | None = None
    name: str | None = None
    team_id: str | None = None


class BatchJobPatchBody(BaseModel):
    name: str | None = None
    output_name: str | None = None
    schedule_id: str | None = None
    cron: str | None = None
    timezone: str | None = None
    enabled: bool | None = None
    target_connection_id: str | None = None
    target_table: str | None = None


def _job_view(record: dict[str, Any], my_role: str | None = None) -> dict[str, Any]:
    view = {
        "id": record["id"],
        "name": record.get("name"),
        "output_name": record.get("name"),
        "team_id": record.get("team_id") or "default",
        "team_name": record.get("team_name"),
        "model_id": record["model_id"],
        "dataset_id": record["dataset_id"],
        "schedule_id": record.get("schedule_id"),
        "cron": record.get("cron"),
        "timezone": record.get("timezone") or "UTC",
        "enabled": bool(record.get("enabled")),
        "next_run_at": record.get("next_run_at"),
        "last_run_at": record.get("last_run_at"),
        "status": record.get("status") or "pending",
        "rows_processed": int(record.get("rows_processed") or 0),
        "error_count": int(record.get("error_count") or 0),
        "errors": record.get("errors") or [],
        "duration_ms": record.get("duration_ms"),
        "result_dataset_id": record.get("result_dataset_id"),
        "target_connection_id": record.get("target_connection_id"),
        "target_table": record.get("target_table"),
        "error": record.get("error"),
        "created_by": record.get("created_by"),
        "created_at": record.get("created_at"),
        "updated_at": record.get("updated_at"),
        "started_at": record.get("started_at"),
        "finished_at": record.get("finished_at"),
    }
    if my_role is not None:
        view["my_role"] = my_role
    return view


def _timing(cron: str | None, timezone: str | None) -> tuple[str | None, str, str | None]:
    try:
        tz = validate_timezone(timezone or "UTC")
        if cron is None or not str(cron).strip():
            return None, tz, None
        normalized = validate_cron(cron)
        return normalized, tz, next_run_iso(normalized, tz)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def build_router(app: FastAPI, ctx: AppContext) -> None:
    store = ctx.store
    _is_admin = ctx.is_admin
    _audit_event = ctx.audit_event
    _team_role = ctx.team_role
    _accessible_team_ids = ctx.accessible_team_ids
    _request_user = request_user

    def _job_or_404(job_id: str) -> dict[str, Any]:
        job = store.get_batch_job(job_id)
        if not job:
            raise HTTPException(404, "Пакетное задание не найдено")
        return job

    def _validate_schedule_ref(
        request: Request, schedule_id: str | None, team_id: str
    ) -> dict[str, Any] | None:
        if not schedule_id:
            return None
        schedule = store.get_schedule(schedule_id)
        if not schedule:
            raise HTTPException(404, "Расписание не найдено")
        project = store.get_project(schedule["project_id"])
        if not project:
            raise HTTPException(404, "Проект расписания не найден")
        project_team = project.get("team_id") or "default"
        if project_team != team_id:
            _team_role(request, project_team, ("owner", "editor", "viewer"))
            raise HTTPException(400, "Расписание принадлежит другой команде")
        return schedule

    def _validate_target(
        request: Request,
        team_id: str,
        connection_id: str | None,
        table: str | None,
    ) -> tuple[str | None, str | None]:
        conn_id = (connection_id or "").strip() or None
        table_name = (table or "").strip() or None
        if conn_id and not table_name:
            raise HTTPException(400, "Укажите целевую таблицу для подключения")
        if table_name and not conn_id:
            raise HTTPException(400, "Укажите подключение для целевой таблицы")
        if table_name:
            try:
                table_name = validate_target_table(table_name)
            except BatchJobError as exc:
                raise HTTPException(400, str(exc)) from exc
        if conn_id:
            connection = store.get_connection(conn_id)
            if not connection:
                raise HTTPException(404, "Подключение не найдено")
            conn_team = connection.get("team_id") or "default"
            if conn_team != team_id:
                _team_role(request, conn_team, ("owner", "editor", "viewer"))
                raise HTTPException(400, "Подключение принадлежит другой команде")
        return conn_id, table_name

    def _validate_resources(
        request: Request,
        model_id: str,
        dataset_id: str,
        *,
        required_role: tuple[str, ...] = ("owner", "editor"),
    ) -> tuple[dict[str, Any], str, dict[str, Any]]:
        model = store.get_model(model_id)
        if not model:
            raise HTTPException(404, "Модель не найдена")
        team_id = model.get("team_id") or "default"
        _team_role(request, team_id, required_role)
        dataset = store.get_dataset(dataset_id)
        if not dataset:
            raise HTTPException(404, "Датасет не найден")
        dataset_team = dataset.get("team_id") or "default"
        if dataset_team != team_id:
            _team_role(request, dataset_team, ("owner", "editor", "viewer"))
            raise HTTPException(400, "Датасет принадлежит другой команде")
        return model, team_id, dataset

    @app.get("/api/batch-jobs", tags=["schedules"], summary="Пакетные задания скоринга")
    def list_batch_jobs(
        request: Request,
        team_id: str | None = None,
        model_id: str | None = None,
        schedule_id: str | None = None,
    ) -> list[dict[str, Any]]:
        user = _request_user(request)
        if team_id is not None:
            if not store.get_team(team_id):
                raise HTTPException(404, "Команда не найдена")
            role = _team_role(request, team_id, ("owner", "editor", "viewer"))
            jobs = store.list_batch_jobs(
                team_id=team_id, model_id=model_id, schedule_id=schedule_id
            )
            return [_job_view(job, role) for job in jobs]
        scope = _accessible_team_ids(request)
        jobs = store.list_batch_jobs(team_ids=scope, model_id=model_id, schedule_id=schedule_id)
        roles = {} if _is_admin(user) else store.user_team_roles(user["id"])
        result = []
        for job in jobs:
            job_team = job.get("team_id") or "default"
            role = "owner" if _is_admin(user) else roles.get(job_team, "viewer")
            result.append(_job_view(job, role))
        return result

    @app.post("/api/batch-jobs", tags=["schedules"], summary="Создать пакетное задание")
    def create_batch_job(body: BatchJobCreateBody, request: Request) -> dict[str, Any]:
        model, team_id, dataset = _validate_resources(request, body.model_id, body.dataset_id)
        if body.team_id and body.team_id != team_id:
            raise HTTPException(400, "Модель принадлежит другой команде")
        schedule = _validate_schedule_ref(request, body.schedule_id, team_id)
        if schedule is not None:
            cron_source = body.cron if body.cron is not None else schedule["cron"]
            tz_source = body.timezone if body.timezone is not None else schedule["timezone"]
            enabled = body.enabled if body.enabled is not None else bool(schedule.get("enabled"))
        else:
            cron_source = body.cron
            tz_source = body.timezone
            enabled = body.enabled if body.enabled is not None else True
        cron, tz, next_run_at = _timing(cron_source, tz_source)
        target_connection_id, target_table = _validate_target(
            request, team_id, body.target_connection_id, body.target_table
        )
        raw_name = (body.output_name if body.output_name is not None else body.name) or ""
        name = raw_name.strip()[:200] or None
        created = store.create_batch_job(
            {
                "name": name,
                "team_id": team_id,
                "model_id": model["id"],
                "dataset_id": dataset["id"],
                "schedule_id": schedule["id"] if schedule else None,
                "cron": cron,
                "timezone": tz,
                "enabled": enabled,
                "next_run_at": next_run_at,
                "target_connection_id": target_connection_id,
                "target_table": target_table,
                "created_by": _request_user(request).get("username"),
            }
        )
        _audit_event(
            request,
            "batch_job.created",
            created["id"],
            f"team={team_id} model={model['id']} dataset={dataset['id']} schedule={created.get('schedule_id') or '-'} "
            f"cron={cron or '-'} tz={tz} enabled={str(bool(enabled)).lower()} "
            f"target_table={target_table or '-'}",
        )
        return _job_view(created, _team_role(request, team_id, ("owner", "editor")))

    @app.get("/api/batch-jobs/{job_id}", tags=["schedules"], summary="Пакетное задание")
    def get_batch_job(job_id: str, request: Request) -> dict[str, Any]:
        job = _job_or_404(job_id)
        role = _team_role(request, job.get("team_id") or "default", ("owner", "editor", "viewer"))
        return _job_view(job, role)

    @app.patch("/api/batch-jobs/{job_id}", tags=["schedules"], summary="Изменить пакетное задание")
    def update_batch_job(job_id: str, body: BatchJobPatchBody, request: Request) -> dict[str, Any]:
        job = _job_or_404(job_id)
        team_id = job.get("team_id") or "default"
        role = _team_role(request, team_id, ("owner", "editor"))
        fields = body.model_dump(exclude_unset=True)
        if not fields:
            return _job_view(job, role)
        updates: dict[str, Any] = {}
        if "name" in fields or "output_name" in fields:
            raw = fields["output_name"] if "output_name" in fields else fields.get("name")
            updates["name"] = ((raw or "").strip()[:200] or None)
        schedule_changed = "schedule_id" in fields
        if schedule_changed:
            new_schedule_id = (fields["schedule_id"] or "").strip() or None
            new_schedule = _validate_schedule_ref(request, new_schedule_id, team_id)
            updates["schedule_id"] = new_schedule_id
            if new_schedule is not None:
                if "cron" not in fields:
                    updates["cron"] = new_schedule["cron"]
                if "timezone" not in fields:
                    updates["timezone"] = new_schedule["timezone"]
        if "cron" in fields:
            raw_cron = fields["cron"]
            updates["cron"] = None if raw_cron is None or not str(raw_cron).strip() else raw_cron
        if "timezone" in fields:
            if fields["timezone"] is None:
                raise HTTPException(400, "Укажите часовой пояс")
            updates["timezone"] = fields["timezone"]
        if "enabled" in fields:
            if fields["enabled"] is None:
                raise HTTPException(400, "Некорректное значение enabled")
            updates["enabled"] = bool(fields["enabled"])
        if "target_connection_id" in fields or "target_table" in fields:
            conn = fields["target_connection_id"] if "target_connection_id" in fields else job.get("target_connection_id")
            table = fields["target_table"] if "target_table" in fields else job.get("target_table")
            conn_id, table_name = _validate_target(request, team_id, conn, table)
            updates["target_connection_id"] = conn_id
            updates["target_table"] = table_name
        eff_cron = updates["cron"] if "cron" in updates else job.get("cron")
        eff_tz = updates["timezone"] if "timezone" in updates else job.get("timezone")
        cron, tz, next_run_at = _timing(eff_cron, eff_tz)
        updates["cron"] = cron
        updates["timezone"] = tz
        updates["next_run_at"] = next_run_at
        updated = store.update_batch_job(job_id, updates)
        if not updated:
            raise HTTPException(404, "Пакетное задание не найдено")
        _audit_event(
            request,
            "batch_job.updated",
            job_id,
            f"team={team_id} fields={','.join(sorted(fields.keys()))} cron={updated.get('cron') or '-'} "
            f"tz={updated.get('timezone')} enabled={str(bool(updated.get('enabled'))).lower()} "
            f"target_table={updated.get('target_table') or '-'}",
        )
        return _job_view(updated, role)

    @app.delete("/api/batch-jobs/{job_id}", tags=["schedules"], summary="Удалить пакетное задание")
    def delete_batch_job(job_id: str, request: Request) -> dict[str, Any]:
        job = _job_or_404(job_id)
        team_id = job.get("team_id") or "default"
        _team_role(request, team_id, ("owner", "editor"))
        if not store.delete_batch_job(job_id):
            raise HTTPException(404, "Пакетное задание не найдено")
        _audit_event(
            request,
            "batch_job.deleted",
            job_id,
            f"team={team_id} model={job.get('model_id')} dataset={job.get('dataset_id')}",
        )
        return {"ok": True}

    @app.post("/api/batch-jobs/{job_id}/run", tags=["schedules"], summary="Запустить пакетное задание сейчас")
    def run_batch_job(job_id: str, request: Request) -> dict[str, Any]:
        job = _job_or_404(job_id)
        team_id = job.get("team_id") or "default"
        _team_role(request, team_id, ("owner", "editor"))
        actor = _request_user(request).get("username")
        report = execute_batch_job(
            store,
            job,
            actor=actor,
            ip=client_ip(request.scope),
            triggered_by="manual",
        )
        return report

    @app.get("/api/batch-jobs/{job_id}/runs", tags=["schedules"], summary="История запусков пакетного задания")
    def batch_job_runs(
        job_id: str,
        request: Request,
        limit: int = Query(50, ge=1, le=200),
    ) -> list[dict[str, Any]]:
        job = _job_or_404(job_id)
        _team_role(request, job.get("team_id") or "default", ("owner", "editor", "viewer"))
        return store.list_batch_job_runs(job_id, limit=limit)
