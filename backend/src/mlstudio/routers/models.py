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
    _read_request_body_limited,
    _run_prediction,
    _test_connection_profile,
    _validated_connection,
)
from ..storage import Store, now_iso


TEAM_ROLES = ("owner", "editor", "viewer")
MODEL_STAGES = ("development", "staging", "production")


class ModelPatchBody(BaseModel):
    name: str | None = None
    description: str | None = None
    tags: list[str] | None = None
    stage: str | None = None


class ServiceTokenCreateBody(BaseModel):
    team_id: str = "default"
    name: str
    model_id: str | None = None
    expires_in_days: int | None = None
    expires_at: str | None = None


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
                "version": int(m.get("version") or (m.get("meta") or {}).get("version") or 1),
                "parent_model_id": m.get("parent_model_id") or (m.get("meta") or {}).get("parent_model_id"),
                "stage": m.get("stage") or "development",
                "archived_at": m.get("archived_at"),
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
                    "version": int(record.get("version") or meta.get("version") or 1),
                    "parent_model_id": record.get("parent_model_id") or meta.get("parent_model_id"),
                    "stage": record.get("stage") or "development",
                    "archived_at": record.get("archived_at"),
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
            "version": int(record.get("version") or meta.get("version") or 1),
            "parent_model_id": record.get("parent_model_id") or meta.get("parent_model_id"),
            "stage": record.get("stage") or "development",
            "archived_at": record.get("archived_at"),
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

    @app.get("/api/models/{model_id}/evaluation", tags=["models"], summary="Отчёт об оценке модели")
    def get_model_evaluation(model_id: str, request: Request) -> dict[str, Any]:
        record = _model_for_user(request, model_id)
        report = (record.get("meta") or {}).get("evaluation")
        if not isinstance(report, dict):
            raise HTTPException(
                404,
                "Отчёт об оценке модели не найден. Запустите пайплайн с блоком «Оценка модели».",
            )
        return _jsonable(report)

    @app.get("/api/models/{model_id}/lineage", tags=["models"], summary="Линия версий модели")
    def get_model_lineage(model_id: str, request: Request) -> dict[str, Any]:
        _model_for_user(request, model_id)
        lineage = store.model_lineage(model_id)
        if not lineage:
            raise HTTPException(404, "Модель не найдена")
        return lineage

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
        return {
            "model": {
                "id": created["id"],
                "name": created["name"],
                "version": created.get("version"),
                "parent_model_id": created.get("parent_model_id"),
                "stage": created.get("stage"),
            }
        }

    @app.patch("/api/models/{model_id}", tags=["models"], summary="Переименовать, описание, теги и стадия")
    def update_model(model_id: str, body: ModelPatchBody, request: Request) -> dict[str, Any]:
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
        stage = None
        if "stage" in fields:
            if not body.stage or body.stage not in MODEL_STAGES:
                raise HTTPException(400, "Стадия модели: development, staging или production")
            stage = body.stage
        if meta_updates:
            store.update_model_meta(model_id, meta_updates)
        if "name" not in fields and not meta_updates and stage is None:
            raise HTTPException(400, "Нет полей для обновления")
        old = store.get_model(model_id) or {}
        old_stage = old.get("stage") or "development"
        if stage is not None and stage != old_stage:
            store.set_model_stage(model_id, stage)
            _audit_event(request, "model.stage_changed", model_id, f"old={old_stage} new={stage}")
        updated = store.get_model(model_id)
        meta = (updated or {}).get("meta") or {}
        changed = ",".join(sorted(fields & {"name", "description", "tags"}))
        if changed:
            _audit_event(request, "model.updated", model_id, f"fields={changed} name={(updated or {}).get('name', '')}")
        return {
            "ok": True,
            "id": model_id,
            "name": (updated or {}).get("name"),
            "description": meta.get("description", ""),
            "tags": meta.get("tags", []),
            "version": int((updated or {}).get("version") or 1),
            "parent_model_id": (updated or {}).get("parent_model_id"),
            "stage": (updated or {}).get("stage") or "development",
            "archived_at": (updated or {}).get("archived_at"),
        }

    @app.delete("/api/models/{model_id}", tags=["models"], summary="Удалить модель и артефакт")
    def delete_model(model_id: str, request: Request, confirm_production: bool = Query(False)) -> dict[str, Any]:
        _require_contributor(request)
        record = _model_for_user(request, model_id, ("owner", "editor"))
        stage = record.get("stage") or "development"
        if stage == "production" and not confirm_production:
            raise HTTPException(
                409,
                "Модель на стадии production. Переведите её в другую стадию или подтвердите удаление параметром confirm_production=true",
            )
        if not store.delete_model(model_id):
            raise HTTPException(404, "Модель не найдена")
        _audit_event(
            request, "model.deleted", model_id,
            f"name={record.get('name', '')} stage={stage} confirm_production={str(bool(confirm_production)).lower()}",
        )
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
        raw = await _read_request_body_limited(request, 5_000_000 + 64 * 1024)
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

    # ---------- service tokens for predictions ----------
    @app.get("/api/service-tokens", tags=["models"], summary="Сервисные токены предсказаний")
    def list_service_tokens(
        request: Request,
        team_id: str | None = None,
        model_id: str | None = None,
    ) -> list[dict[str, Any]]:
        if team_id:
            if not store.get_team(team_id):
                raise HTTPException(404, "Команда не найдена")
            _team_role(request, team_id, ("owner", "editor", "viewer"))
            scope = None
        else:
            scope = _accessible_team_ids(request)
        return store.list_service_tokens(team_ids=scope, team_id=team_id, model_id=model_id)

    @app.post("/api/service-tokens", tags=["models"], summary="Создать сервисный токен предсказаний")
    def create_service_token(body: ServiceTokenCreateBody, request: Request) -> dict[str, Any]:
        _require_session(request)
        actor = _request_user(request)
        team_id = (body.team_id or "").strip()
        if not team_id:
            raise HTTPException(400, "Укажите команду")
        if not store.get_team(team_id):
            raise HTTPException(404, "Команда не найдена")
        _team_role(request, team_id, ("owner", "editor"))
        name = (body.name or "").strip()
        if not name:
            raise HTTPException(400, "Укажите название токена")
        if len(name) > 80:
            raise HTTPException(400, "Название токена слишком длинное (максимум 80 символов)")
        model_id = (body.model_id or "").strip() or None
        if model_id:
            model = store.get_model(model_id)
            if not model:
                raise HTTPException(404, "Модель не найдена")
            if (model.get("team_id") or "default") != team_id:
                raise HTTPException(400, "Модель не принадлежит указанной команде")
        expires_at = None
        if body.expires_at is not None and str(body.expires_at).strip():
            raw = str(body.expires_at).strip()
            try:
                parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError as exc:
                raise HTTPException(400, "Неверный формат expires_at") from exc
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            else:
                parsed = parsed.astimezone(timezone.utc)
            expires_at = parsed.isoformat(timespec="seconds")
        elif body.expires_in_days is not None:
            if not 1 <= int(body.expires_in_days) <= 730:
                raise HTTPException(400, "Срок действия токена: от 1 до 730 дней или пусто")
            expires_at = (
                datetime.now(timezone.utc) + timedelta(days=int(body.expires_in_days))
            ).isoformat(timespec="seconds")
        token = "mlsvc_" + secrets.token_urlsafe(32)
        record = store.create_service_token(
            team_id, name, hash_token(token), actor.get("id"), model_id=model_id, expires_at=expires_at
        )
        store.add_audit(
            actor.get("username"), "service_token.created", target=record["id"],
            detail=f"team={team_id} name={name} model={model_id or 'any'}",
            ip=client_ip(request.scope),
        )
        return {"token": token, "service_token": record, "id": record["id"]}

    @app.delete("/api/service-tokens/{token_id}", tags=["models"], summary="Отозвать сервисный токен")
    def revoke_service_token(token_id: str, request: Request) -> dict[str, Any]:
        _require_session(request)
        actor = _request_user(request)
        token = store.get_service_token(token_id)
        if not token:
            raise HTTPException(404, "Сервисный токен не найден")
        _team_role(request, token["team_id"], ("owner", "editor"))
        if not store.revoke_service_token(token_id):
            raise HTTPException(404, "Сервисный токен не найден или уже отозван")
        store.add_audit(
            actor.get("username"), "service_token.revoked", target=token_id,
            detail=f"team={token['team_id']} name={token['name']}",
            ip=client_ip(request.scope),
        )
        return {"ok": True}
