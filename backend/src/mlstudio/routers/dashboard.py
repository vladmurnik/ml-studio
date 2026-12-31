from __future__ import annotations

import json
from typing import Any

from fastapi import FastAPI, Request

from ..deps import AppContext, request_user


def _json_value(raw: Any, default: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    if not isinstance(raw, str) or not raw:
        return default
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return default
    return parsed if isinstance(parsed, type(default)) else default


def _scope_clause(column: str, team_ids: set[str] | None) -> tuple[str, list[str]]:
    if team_ids is None:
        return "", []
    ids = sorted(team_ids)
    if not ids:
        return " AND 0", []
    placeholders = ",".join("?" for _ in ids)
    return f" AND COALESCE({column}, 'default') IN ({placeholders})", ids


def _model_version_stage(row: dict[str, Any], meta: dict[str, Any]) -> tuple[int, Any]:
    version_value = row.get("version")
    if version_value is None:
        version_value = meta.get("version")
    try:
        version = int(version_value) if version_value is not None else 1
    except (TypeError, ValueError):
        version = 1
    stage = row.get("stage")
    if stage is None:
        stage = meta.get("stage")
    return version, stage


def build_router(app: FastAPI, ctx: AppContext) -> None:
    store = ctx.store

    @app.get(
        "/api/dashboard",
        tags=["dashboard"],
        summary="Обзорный экран: последние доступные проекты, запуски и модели",
    )
    def dashboard(request: Request) -> dict[str, Any]:
        user = request_user(request)
        team_ids = ctx.accessible_team_ids(request)
        is_admin = ctx.is_admin(user)
        roles = store.user_team_roles(user["id"])

        empty = {"recent_projects": [], "recent_runs": [], "recent_models": []}
        if team_ids is not None and not team_ids:
            return empty

        project_scope, project_params = _scope_clause("p.team_id", team_ids)
        run_scope, run_params = _scope_clause("p.team_id", team_ids)
        model_scope, model_params = _scope_clause("m.team_id", team_ids)

        with store.connect() as conn:
            project_rows = conn.execute(
                "SELECT p.id, p.name, p.team_id, p.owner_id, p.version, p.created_at, p.updated_at, "
                "u.username AS owner_username, t.name AS team_name "
                "FROM projects p LEFT JOIN users u ON u.id = p.owner_id "
                "LEFT JOIN teams t ON t.id = COALESCE(p.team_id, 'default') "
                f"WHERE 1=1{project_scope} ORDER BY p.updated_at DESC, p.rowid DESC LIMIT 10",
                project_params,
            ).fetchall()

            project_ids = [row["id"] for row in project_rows]
            latest_runs: dict[str, dict[str, Any]] = {}
            if project_ids:
                placeholders = ",".join("?" for _ in project_ids)
                run_rows = conn.execute(
                    "SELECT r.id, r.project_id, r.status, r.created_at, r.started_at, r.finished_at, r.error "
                    "FROM runs r WHERE r.project_id IN (" + placeholders + ") "
                    "AND r.rowid = ("
                    "SELECT r2.rowid FROM runs r2 WHERE r2.project_id = r.project_id "
                    "ORDER BY r2.created_at DESC, r2.rowid DESC LIMIT 1"
                    ")",
                    project_ids,
                ).fetchall()
                latest_runs = {row["project_id"]: dict(row) for row in run_rows}

            recent_projects: list[dict[str, Any]] = []
            for row in project_rows:
                project = dict(row)
                team_id = project.get("team_id") or "default"
                if is_admin:
                    role = "owner"
                else:
                    role = roles.get(team_id)
                    if role is None:
                        continue
                last_run = latest_runs.get(project["id"])
                recent_projects.append(
                    {
                        "id": project["id"],
                        "name": project["name"],
                        "team_id": team_id,
                        "team_name": project.get("team_name"),
                        "owner_id": project.get("owner_id"),
                        "owner_username": project.get("owner_username"),
                        "version": int(project.get("version") or 1),
                        "created_at": project["created_at"],
                        "updated_at": project["updated_at"],
                        "my_role": role,
                        "last_run": last_run,
                        "latest_run_id": last_run["id"] if last_run else None,
                        "last_run_status": last_run["status"] if last_run else None,
                        "last_run_finished_at": last_run["finished_at"] if last_run else None,
                    }
                )

            run_rows = conn.execute(
                "SELECT r.id, r.project_id, r.status, r.target_node_id, r.created_at, r.started_at, "
                "r.finished_at, r.error, p.name AS project_name, p.team_id AS team_id, "
                "t.name AS team_name "
                "FROM runs r JOIN projects p ON p.id = r.project_id "
                "LEFT JOIN teams t ON t.id = COALESCE(p.team_id, 'default') "
                f"WHERE 1=1{run_scope} ORDER BY r.created_at DESC, r.rowid DESC LIMIT 10",
                run_params,
            ).fetchall()
            recent_runs = [
                {
                    "id": row["id"],
                    "project_id": row["project_id"],
                    "project_name": row["project_name"],
                    "team_id": row["team_id"] or "default",
                    "team_name": row["team_name"],
                    "status": row["status"],
                    "target_node_id": row["target_node_id"],
                    "created_at": row["created_at"],
                    "started_at": row["started_at"],
                    "finished_at": row["finished_at"],
                    "error": row["error"],
                }
                for row in run_rows
            ]

            model_rows = conn.execute(
                "SELECT m.*, p.name AS project_name, t.name AS team_name "
                "FROM models m LEFT JOIN projects p ON p.id = m.project_id "
                "LEFT JOIN teams t ON t.id = COALESCE(m.team_id, 'default') "
                f"WHERE 1=1{model_scope} ORDER BY m.created_at DESC, m.rowid DESC LIMIT 10",
                model_params,
            ).fetchall()
            recent_models: list[dict[str, Any]] = []
            for row in model_rows:
                model = dict(row)
                meta = _json_value(model.get("meta_json"), {})
                features = _json_value(model.get("features_json"), [])
                version, stage = _model_version_stage(model, meta)
                recent_models.append(
                    {
                        "id": model["id"],
                        "name": model["name"],
                        "project_id": model.get("project_id"),
                        "project_name": model.get("project_name"),
                        "team_id": model.get("team_id") or "default",
                        "team_name": model.get("team_name"),
                        "node_id": model.get("node_id"),
                        "run_id": model.get("run_id"),
                        "model_type": model["model_type"],
                        "task": model["task"],
                        "target": model["target"],
                        "features": features,
                        "created_at": model["created_at"],
                        "version": version,
                        "stage": stage,
                    }
                )

        return {
            "recent_projects": recent_projects,
            "recent_runs": recent_runs,
            "recent_models": recent_models,
        }
