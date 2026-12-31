from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, Query, Request

from ..blocks import MODEL_TYPES
from ..deps import AppContext

TRAINING_NODE_TYPES = {
    "train",
    "cross_validate",
    "tune_model",
    "metamodel",
    "finetune",
    "evaluate",
    "split",
}

JSON_PARAM_FIELDS = {"hyperparams", "param_grid", "meta_hyperparams"}

PARAMETER_DEFAULTS: dict[str, Any] = {
    "model_type": None,
    "task": None,
    "target": None,
    "features": [],
    "hyperparams": {},
    "seed": None,
    "cv": None,
    "method": None,
    "scoring": None,
    "param_grid": {},
    "ensemble": None,
    "base_models": [],
    "meta_model": None,
    "meta_hyperparams": {},
    "voting": None,
    "mode": None,
    "batch_size": None,
    "epochs": None,
    "prediction_column": None,
    "test_percent": None,
    "stratify": None,
}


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


def _parse_list(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    if isinstance(raw, str):
        return [part.strip() for part in raw.split(",") if part.strip()]
    return []


def _is_empty(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _extract_parameters(graph: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    if isinstance(graph, str):
        graph = _json_value(graph, {})
    if not isinstance(graph, dict):
        graph = {}

    parameters: dict[str, Any] = dict(PARAMETER_DEFAULTS)
    parameters["features"] = []
    parameters["hyperparams"] = {}
    parameters["param_grid"] = {}
    parameters["base_models"] = []
    parameters["meta_hyperparams"] = {}
    node_parameters: dict[str, Any] = {}
    has_metamodel = False

    for node in graph.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        node_type = str(node.get("type") or "")
        if node_type not in TRAINING_NODE_TYPES:
            continue
        node_id = str(node.get("id") or "")
        raw_params = node.get("params") if isinstance(node.get("params"), dict) else {}
        node_parameters[node_id] = {"type": node_type, "params": raw_params}
        if node_type == "metamodel":
            has_metamodel = True

        for key, raw_value in raw_params.items():
            if key in JSON_PARAM_FIELDS:
                value = _json_value(raw_value, {})
            elif key in ("features", "base_models"):
                value = _parse_list(raw_value)
            else:
                value = raw_value
            if key not in parameters:
                parameters[key] = value
            elif _is_empty(parameters[key]):
                parameters[key] = value

    if has_metamodel and _is_empty(parameters.get("model_type")):
        parameters["model_type"] = "metamodel"

    model_type = parameters.get("model_type")
    if not parameters.get("task") and isinstance(model_type, str):
        info = MODEL_TYPES.get(model_type)
        if isinstance(info, dict):
            parameters["task"] = info.get("task")
    return parameters, node_parameters


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _duration_seconds(created_at: Any, started_at: Any, finished_at: Any) -> float | None:
    start = _parse_dt(started_at) or _parse_dt(created_at)
    end = _parse_dt(finished_at)
    if start is None or end is None:
        return None
    return round(max(0.0, (end - start).total_seconds()), 3)


def _overall_metrics(
    metrics: dict[str, dict[str, float]], target_node_id: str | None, graph: dict[str, Any]
) -> dict[str, Any]:
    if target_node_id and metrics.get(target_node_id):
        return dict(metrics[target_node_id])
    if len(metrics) == 1:
        return dict(next(iter(metrics.values())))
    merged: dict[str, Any] = {}
    seen: set[str] = set()
    for node in graph.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        node_id = str(node.get("id") or "")
        if node_id in metrics:
            merged.update(metrics[node_id])
            seen.add(node_id)
    for node_id, values in metrics.items():
        if node_id not in seen:
            merged.update(values)
    return merged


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


def _model_item(row: dict[str, Any]) -> dict[str, Any]:
    meta = _json_value(row.get("meta_json"), {})
    features = _json_value(row.get("features_json"), [])
    version, stage = _model_version_stage(row, meta)
    hyperparams = meta.get("hyperparams")
    tags = meta.get("tags")
    return {
        "id": row["id"],
        "name": row["name"],
        "project_id": row.get("project_id"),
        "project_name": row.get("project_name"),
        "node_id": row.get("node_id"),
        "run_id": row.get("run_id"),
        "model_type": row["model_type"],
        "task": row["task"],
        "target": row["target"],
        "features": features,
        "created_at": row["created_at"],
        "version": version,
        "stage": stage,
        "team_id": row.get("team_id") or "default",
        "team_name": row.get("team_name"),
        "description": meta.get("description") or "",
        "tags": tags if isinstance(tags, list) else [],
        "operation": meta.get("operation"),
        "parent_model_id": meta.get("parent_model_id"),
        "hyperparams": hyperparams if isinstance(hyperparams, dict) else {},
    }


def build_router(app: FastAPI, ctx: AppContext) -> None:
    store = ctx.store

    @app.get(
        "/api/projects/{project_id}/experiments",
        tags=["experiments"],
        summary="Сравнение экспериментов проекта: запуски, метрики, модели и параметры",
    )
    def list_experiments(
        project_id: str,
        request: Request,
        limit: int | None = Query(None, ge=1, le=500),
    ) -> dict[str, Any]:
        project = ctx.project_or_404(project_id)
        ctx.project_role(request, project)
        team_id = project.get("team_id") or "default"

        sql = (
            "SELECT * FROM runs WHERE project_id = ? "
            "ORDER BY created_at DESC, rowid DESC"
        )
        params: list[Any] = [project_id]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)

        with store.connect() as conn:
            run_rows = [dict(row) for row in conn.execute(sql, params).fetchall()]

            selected_run_ids = [row["id"] for row in run_rows]
            metrics_by_run: dict[str, dict[str, dict[str, float]]] = {}
            if selected_run_ids:
                placeholders = ",".join("?" for _ in selected_run_ids)
                metric_rows = conn.execute(
                    "SELECT run_id, node_id, metric, value FROM run_metrics "
                    f"WHERE run_id IN ({placeholders})",
                    selected_run_ids,
                ).fetchall()
                for metric in metric_rows:
                    metrics_by_run.setdefault(metric["run_id"], {}).setdefault(
                        metric["node_id"], {}
                    )[metric["metric"]] = metric["value"]

            model_rows = conn.execute(
                "SELECT m.*, p.name AS project_name, t.name AS team_name "
                "FROM models m LEFT JOIN projects p ON p.id = m.project_id "
                "LEFT JOIN teams t ON t.id = COALESCE(m.team_id, 'default') "
                "WHERE m.project_id = ? AND COALESCE(m.team_id, 'default') = ? "
                "AND m.run_id IS NOT NULL "
                "ORDER BY m.created_at ASC, m.rowid ASC",
                (project_id, team_id),
            ).fetchall()

        models_by_run: dict[str, list[dict[str, Any]]] = {}
        for row in model_rows:
            models_by_run.setdefault(row["run_id"], []).append(_model_item(dict(row)))

        runs: list[dict[str, Any]] = []
        for row in run_rows:
            graph = _json_value(row.get("graph_json"), {})
            parameters, node_parameters = _extract_parameters(graph)
            run_metrics = metrics_by_run.get(row["id"], {})
            models = models_by_run.get(row["id"], [])

            if models:
                primary = models[0]
                if _is_empty(parameters.get("model_type")):
                    parameters["model_type"] = primary.get("model_type")
                if _is_empty(parameters.get("task")):
                    parameters["task"] = primary.get("task")
                if _is_empty(parameters.get("target")):
                    parameters["target"] = primary.get("target")
                if _is_empty(parameters.get("features")):
                    parameters["features"] = list(primary.get("features") or [])
            if _is_empty(parameters.get("task")) and isinstance(parameters.get("model_type"), str):
                info = MODEL_TYPES.get(parameters["model_type"])
                if isinstance(info, dict):
                    parameters["task"] = info.get("task")

            runs.append(
                {
                    "id": row["id"],
                    "status": row["status"],
                    "target_node_id": row.get("target_node_id"),
                    "created_at": row.get("created_at"),
                    "started_at": row.get("started_at"),
                    "finished_at": row.get("finished_at"),
                    "duration_seconds": _duration_seconds(
                        row.get("created_at"), row.get("started_at"), row.get("finished_at")
                    ),
                    "error": row.get("error"),
                    "metrics": run_metrics,
                    "overall_metrics": _overall_metrics(
                        run_metrics, row.get("target_node_id"), graph
                    ),
                    "models": models,
                    "parameters": parameters,
                    "node_parameters": node_parameters,
                }
            )

        return {
            "project_id": project["id"],
            "project_name": project["name"],
            "team_id": team_id,
            "team_name": project.get("team_name"),
            "experiments": runs,
            "runs": runs,
        }
