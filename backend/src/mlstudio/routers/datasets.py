from __future__ import annotations

import os
import shutil
import uuid
from email.parser import BytesParser
from email.policy import default as email_default_policy
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from pydantic import BaseModel

from ..blocks import inspect_dataset_file, query_dataset_rows
from ..deps import AppContext, request_user
from ..services import _jsonable, _read_request_body_limited
from ..storage import now_iso

MAX_DATASET_BYTES_DEFAULT = 200 * 1024 * 1024


class DatasetFromRunBody(BaseModel):
    project_id: str
    run_id: str
    node_id: str
    name: str | None = None
    team_id: str | None = None


def max_dataset_bytes() -> int:
    for key in ("MLSTUDIO_MAX_DATASET_BYTES", "MLSTUDIO_DATASET_MAX_BYTES"):
        raw = (os.environ.get(key) or "").strip()
        if raw:
            try:
                value = int(raw)
            except ValueError:
                continue
            if value > 0:
                return value
    return MAX_DATASET_BYTES_DEFAULT


def _detect_dataset_format(filename: str, data: bytes) -> str | None:
    suffix = Path(filename or "").suffix.lower()
    if data[:4] == b"PAR1" or data[-4:] == b"PAR1":
        return "parquet"
    if suffix in (".parquet", ".pq"):
        return "parquet"
    if suffix in (".csv", ".tsv", ".txt"):
        return "csv"
    if not data or b"\x00" in data[:65536]:
        return None
    try:
        sample = data[:65536].decode("utf-8")
    except UnicodeDecodeError:
        return None
    if any(mark in sample for mark in (",", ";", "\t", "\n", "\r")):
        return "csv"
    return None


def _parse_dataset_multipart(content_type: str, raw: bytes) -> tuple[bytes, str, dict[str, str]]:
    try:
        msg = BytesParser(policy=email_default_policy).parsebytes(
            b"Content-Type: " + content_type.encode("latin-1") + b"\r\nMIME-Version: 1.0\r\n\r\n" + raw
        )
    except Exception:
        raise HTTPException(400, "Не удалось разобрать multipart-запрос")
    if not msg.is_multipart():
        raise HTTPException(400, "Не удалось разобрать multipart-запрос")
    file_bytes: bytes | None = None
    filename = ""
    fields: dict[str, str] = {}
    for part in msg.iter_parts():
        field_name = part.get_param("name", header="content-disposition")
        if not field_name:
            continue
        payload = part.get_payload(decode=True) or b""
        if field_name == "file" and (part.get_content_disposition() == "form-data"):
            file_bytes = payload
            filename = part.get_filename() or ""
        else:
            fields[str(field_name)] = payload.decode("utf-8", errors="replace").strip()
    if file_bytes is None:
        raise HTTPException(400, "Передайте CSV/Parquet файл в поле file")
    return file_bytes, filename, fields


def _dataset_view(record: dict[str, Any], my_role: str | None = None) -> dict[str, Any]:
    view = {
        "id": record["id"],
        "name": record.get("name"),
        "team_id": record.get("team_id") or "default",
        "team_name": record.get("team_name"),
        "format": record.get("format"),
        "size_bytes": int(record.get("size_bytes") or 0),
        "rows": int(record.get("rows") or 0),
        "columns": record.get("columns") or [],
        "created_by": record.get("created_by"),
        "created_at": record.get("created_at"),
    }
    if my_role is not None:
        view["my_role"] = my_role
    return view


def _pick_parquet_output(outputs: dict[str, Any]) -> str | None:
    for name in ("out", "train", "test", "pred"):
        candidate = outputs.get(name)
        if isinstance(candidate, str) and candidate.endswith(".parquet") and os.path.isfile(candidate):
            return candidate
    for candidate in outputs.values():
        if isinstance(candidate, str) and candidate.endswith(".parquet") and os.path.isfile(candidate):
            return candidate
    return None


def _clean_dataset_name(raw: str | None, fallback: str = "Датасет") -> str:
    name = (raw or "").strip() or fallback
    return name[:200]


def build_router(app: FastAPI, ctx: AppContext) -> None:
    store = ctx.store
    _is_admin = ctx.is_admin
    _audit_event = ctx.audit_event
    _team_role = ctx.team_role
    _require_project_role = ctx.require_project_role
    _require_contributor = ctx.require_contributor
    _accessible_team_ids = ctx.accessible_team_ids
    project_or_404 = ctx.project_or_404
    _request_user = request_user

    @app.get("/api/datasets", tags=["datasets"], summary="Список датасетов")
    def list_datasets(request: Request, team_id: str | None = None) -> list[dict[str, Any]]:
        user = _request_user(request)
        if team_id is not None:
            if not store.get_team(team_id):
                raise HTTPException(404, "Команда не найдена")
            role = _team_role(request, team_id, ("owner", "editor", "viewer"))
            records = store.list_datasets(team_id=team_id)
        else:
            scope = _accessible_team_ids(request)
            role = "owner" if _is_admin(user) else None
            records = store.list_datasets(team_ids=scope)
        roles = {} if _is_admin(user) else store.user_team_roles(user["id"])
        result = []
        for record in records:
            item_role = role if team_id is not None else (
                "owner" if _is_admin(user) else roles.get(record.get("team_id") or "default", "viewer")
            )
            result.append(_dataset_view(record, item_role))
        return result

    @app.post("/api/datasets", tags=["datasets"], summary="Загрузить датасет CSV или Parquet")
    async def upload_dataset(request: Request) -> dict[str, Any]:
        _require_contributor(request)
        content_type = request.headers.get("content-type", "")
        if "multipart/form-data" not in content_type.lower():
            raise HTTPException(400, "Передайте CSV/Parquet файл в multipart-поле file")
        limit = max_dataset_bytes()
        raw = await _read_request_body_limited(request, limit + 64 * 1024)
        file_bytes, filename, fields = _parse_dataset_multipart(content_type, raw)
        if not file_bytes:
            raise HTTPException(400, "Файл датасета пустой")
        if len(file_bytes) > limit:
            raise HTTPException(413, f"Файл больше лимита {limit} байт")
        team_id = (fields.get("team_id") or "default").strip() or "default"
        if not store.get_team(team_id):
            raise HTTPException(404, "Команда не найдена")
        _team_role(request, team_id, ("owner", "editor"))
        fmt = _detect_dataset_format(filename, file_bytes)
        if fmt is None:
            raise HTTPException(400, "Поддерживаются только датасеты CSV и Parquet")
        if fmt == "csv" and b"\x00" in file_bytes[:65536]:
            raise HTTPException(400, "Файл не является корректным CSV")
        if fmt == "csv" and not any(sep in file_bytes for sep in (b",", b";", b"\t", b"\n", b"\r")):
            raise HTTPException(400, "Файл не похож на CSV")
        dataset_id = "ds_" + uuid.uuid4().hex[:10]
        dest = store.datasets_root / f"{dataset_id}.{fmt}"
        dest.write_bytes(file_bytes)
        try:
            columns, rows = inspect_dataset_file(str(dest), fmt)
            if not columns:
                raise ValueError("Датасет не содержит колонок")
            stat = dest.stat()
            name = _clean_dataset_name(
                fields.get("name"),
                Path(filename).stem.strip() if filename else "Датасет",
            )
            created = store.add_dataset(
                {
                    "id": dataset_id,
                    "name": name,
                    "team_id": team_id,
                    "path": str(dest),
                    "format": fmt,
                    "size_bytes": stat.st_size,
                    "rows": rows,
                    "columns": columns,
                    "created_by": _request_user(request).get("username"),
                    "created_at": now_iso(),
                    "file_mtime_ns": stat.st_mtime_ns,
                }
            )
        except ValueError as exc:
            dest.unlink(missing_ok=True)
            raise HTTPException(400, str(exc)) from exc
        except Exception:
            dest.unlink(missing_ok=True)
            raise
        _audit_event(
            request,
            "dataset.created",
            dataset_id,
            f"name={created.get('name')} team={team_id} format={fmt} size={created.get('size_bytes')} rows={created.get('rows')}",
        )
        return _dataset_view(created)

    @app.post("/api/datasets/from-run", tags=["datasets"], summary="Сохранить результат узла запуска как датасет")
    def dataset_from_run(body: DatasetFromRunBody, request: Request) -> dict[str, Any]:
        project = project_or_404(body.project_id)
        _require_project_role(request, project, ("owner", "editor"))
        run = store.get_run(body.run_id)
        if run is None or run.get("project_id") != project["id"]:
            raise HTTPException(404, "Запуск не найден")
        node_run = (run.get("nodes") or {}).get(body.node_id)
        if node_run is None:
            raise HTTPException(404, "Узел не найден в запуске")
        outputs = node_run.get("outputs") or {}
        if not outputs:
            raise HTTPException(400, "У узла нет результатов")
        source_path = _pick_parquet_output(outputs)
        if not source_path:
            raise HTTPException(400, "У узла нет табличного результата Parquet")
        team_id = (body.team_id or project.get("team_id") or "default").strip() or "default"
        if not store.get_team(team_id):
            raise HTTPException(404, "Команда не найдена")
        _team_role(request, team_id, ("owner", "editor"))
        source = Path(source_path)
        size = source.stat().st_size
        limit = max_dataset_bytes()
        if size > limit:
            raise HTTPException(413, f"Файл больше лимита {limit} байт")
        dataset_id = "ds_" + uuid.uuid4().hex[:10]
        dest = store.datasets_root / f"{dataset_id}.parquet"
        try:
            shutil.copyfile(source, dest)
            columns, rows = inspect_dataset_file(str(dest), "parquet")
            if not columns:
                raise ValueError("Датасет не содержит колонок")
            stat = dest.stat()
            created = store.add_dataset(
                {
                    "id": dataset_id,
                    "name": _clean_dataset_name(
                        body.name,
                        f"{body.node_id}_{body.run_id}",
                    ),
                    "team_id": team_id,
                    "path": str(dest),
                    "format": "parquet",
                    "size_bytes": stat.st_size,
                    "rows": rows,
                    "columns": columns,
                    "created_by": _request_user(request).get("username"),
                    "created_at": now_iso(),
                    "file_mtime_ns": stat.st_mtime_ns,
                }
            )
        except ValueError as exc:
            dest.unlink(missing_ok=True)
            raise HTTPException(400, str(exc)) from exc
        except Exception:
            dest.unlink(missing_ok=True)
            raise
        _audit_event(
            request,
            "dataset.created",
            dataset_id,
            f"source=run:{body.run_id}:{body.node_id} name={created.get('name')} team={team_id} rows={created.get('rows')}",
            project_id=project["id"],
        )
        return _dataset_view(created)

    @app.get("/api/datasets/{dataset_id}/preview", tags=["datasets"], summary="Preview датасета")
    def preview_dataset(
        dataset_id: str,
        request: Request,
        limit: int = Query(50, ge=1, le=1000),
    ) -> dict[str, Any]:
        record = store.get_dataset(dataset_id)
        if not record:
            raise HTTPException(404, "Датасет не найден")
        role = _team_role(request, record.get("team_id") or "default", ("owner", "editor", "viewer"))
        path = Path(str(record.get("path") or ""))
        if not path.is_file():
            raise HTTPException(404, "Файл датасета не найден")
        stat = path.stat()
        stored_mtime = record.get("file_mtime_ns")
        changed = (
            stat.st_size != int(record.get("size_bytes") or 0)
            or stored_mtime is None
            or int(stored_mtime) != stat.st_mtime_ns
        )
        if changed:
            try:
                columns, total = inspect_dataset_file(str(path), record.get("format") or "csv")
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            updated = store.update_dataset_metadata(
                dataset_id,
                size_bytes=stat.st_size,
                rows=total,
                columns=columns,
                file_mtime_ns=stat.st_mtime_ns,
            )
            record = updated or record
        try:
            rows = query_dataset_rows(str(path), record.get("format") or "csv", limit)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        columns = record.get("columns") or []
        result = _dataset_view(record, role)
        result.update(
            {
                "kind": "table",
                "columns": columns,
                "rows": [[_jsonable(value) for value in row] for row in rows],
                "total_rows": int(record.get("rows") or 0),
                "limit": limit,
            }
        )
        return result

    @app.delete("/api/datasets/{dataset_id}", tags=["datasets"], summary="Удалить датасет")
    def delete_dataset(dataset_id: str, request: Request) -> dict[str, Any]:
        record = store.get_dataset(dataset_id)
        if not record:
            raise HTTPException(404, "Датасет не найден")
        _team_role(request, record.get("team_id") or "default", ("owner", "editor"))
        if not store.delete_dataset(dataset_id):
            raise HTTPException(404, "Датасет не найден")
        _audit_event(
            request,
            "dataset.deleted",
            dataset_id,
            f"name={record.get('name')} team={record.get('team_id') or 'default'}",
        )
        return {"ok": True}
