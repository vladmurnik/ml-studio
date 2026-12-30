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
    _run_prediction,
    _test_connection_profile,
    _validated_connection,
)
from ..storage import Store, now_iso


TEAM_ROLES = ("owner", "editor", "viewer")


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
