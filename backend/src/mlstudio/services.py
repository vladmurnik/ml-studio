from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import threading
import time
from collections import OrderedDict
from datetime import date, datetime
from decimal import Decimal
from email.parser import BytesParser
from email.policy import default as email_default_policy
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
from fastapi import HTTPException
from fastapi import Request

from .blocks import (
    BlockError,
    connection_options_json,
    ensure_local_db_path_allowed,
    normalize_db_kind,
    validate_connection_port,
    validate_password_env,
)
from .schemas import ConnectionCreate


def _validated_connection(
    body: ConnectionCreate, data_dir: str | Path | None = None
) -> dict[str, Any]:
    try:
        kind = normalize_db_kind(body.kind)
        options = connection_options_json(body.options) if body.options else None
        port = validate_connection_port(body.port)
        password_env = validate_password_env(body.password_env)
    except BlockError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not body.name.strip():
        raise HTTPException(400, "Укажите название подключения")
    if not (body.database or "").strip():
        raise HTTPException(400, "Укажите базу или путь к файлу БД")
    try:
        ensure_local_db_path_allowed(kind, body.database, data_dir)
    except BlockError as exc:
        raise HTTPException(400, str(exc)) from exc
    if kind not in ("sqlite", "duckdb"):
        if not body.host or not body.username:
            raise HTTPException(400, "Для сервера БД укажите host и username")
    data = body.model_dump()
    data["kind"] = kind
    data["options"] = options
    data["port"] = port
    data["password_env"] = password_env
    data["database"] = body.database.strip() if body.database else None
    return data


def _test_connection_profile(
    conn: dict[str, Any], data_dir: str | Path | None = None
) -> dict[str, Any]:
    kind = normalize_db_kind(conn.get("kind") or "sqlite")
    database = str(conn.get("database") or "").strip()
    if not database:
        return {"ok": False, "message": "Не указана база или путь к файлу БД"}
    if kind not in ("sqlite", "duckdb"):
        return {"ok": False, "message": "Локальная проверка доступна только для SQLite и DuckDB"}
    try:
        ensure_local_db_path_allowed(kind, database, data_dir)
    except BlockError as exc:
        return {"ok": False, "message": str(exc)}
    path = Path(database)
    if not path.is_file():
        return {"ok": False, "message": f"Файл {kind} не найден: {database}"}
    try:
        if kind == "sqlite":
            import sqlite3

            con = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True, timeout=5)
            try:
                con.execute("SELECT 1").fetchone()
            finally:
                con.close()
            return {"ok": True, "message": "SQLite доступна для чтения"}
        con = duckdb.connect(str(path), read_only=True)
        try:
            con.execute("SELECT 1").fetchone()
        finally:
            con.close()
        return {"ok": True, "message": "DuckDB доступна для чтения"}
    except Exception as exc:
        return {"ok": False, "message": f"Не удалось открыть {kind}: {exc}"}


async def _read_request_body_limited(request: Request, limit: int) -> bytes:
    """Read request body stopping early when it exceeds ``limit`` bytes."""
    declared = request.headers.get("content-length")
    if declared:
        try:
            if int(declared) > limit:
                raise HTTPException(413, "Слишком большое тело запроса")
        except ValueError:
            pass
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise HTTPException(413, "Слишком большое тело запроса")
        chunks.append(chunk)
    return b"".join(chunks)


def _jsonable(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if hasattr(value, "item"):
        try:
            return _jsonable(value.item())
        except Exception:
            pass
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def _extract_multipart_file(content_type: str, raw: bytes) -> tuple[bytes, str]:
    try:
        msg = BytesParser(policy=email_default_policy).parsebytes(
            b"Content-Type: " + content_type.encode("latin-1") + b"\r\nMIME-Version: 1.0\r\n\r\n" + raw
        )
    except Exception:
        raise HTTPException(400, "Не удалось разобрать multipart-запрос")
    if not msg.is_multipart():
        raise HTTPException(400, "Не удалось разобрать multipart-запрос")
    for part in msg.iter_parts():
        if part.get_param("name", header="content-disposition") == "file":
            payload = part.get_payload(decode=True) or b""
            filename = part.get_filename() or ""
            return payload, filename
    raise HTTPException(400, "Передайте CSV/JSONL файл в поле file")


_MODEL_CACHE_LIMIT = 8
_model_cache: OrderedDict[str, tuple[int, int, Any]] = OrderedDict()
_model_cache_lock = threading.Lock()


def _load_prediction_model(record: dict[str, Any]):
    path = Path(str(record.get("path") or ""))
    if not path.is_file():
        raise HTTPException(404, "Файл модели не найден")
    try:
        stat = path.stat()
        key = str(path.resolve())
        stamp = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        raise HTTPException(404, "Файл модели не найден")
    with _model_cache_lock:
        cached = _model_cache.get(key)
        if cached is not None and cached[0] == stamp[0] and cached[1] == stamp[1]:
            _model_cache.move_to_end(key)
            return cached[2]
    try:
        model = joblib.load(path)
    except Exception:
        with _model_cache_lock:
            _model_cache.pop(key, None)
        raise HTTPException(500, "Не удалось загрузить модель")
    with _model_cache_lock:
        _model_cache[key] = (stamp[0], stamp[1], model)
        _model_cache.move_to_end(key)
        while len(_model_cache) > _MODEL_CACHE_LIMIT:
            _model_cache.popitem(last=False)
    return model


def _prepare_features(record: dict[str, Any], df: pd.DataFrame) -> pd.DataFrame:
    features = list(record.get("features") or [])
    missing = [feature for feature in features if feature not in df.columns]
    if missing:
        raise HTTPException(
            400,
            {
                "message": "В запросе нет признаков: " + ", ".join(missing),
                "errors": [
                    {"feature": feature, "message": f"строка данных: нет признака {feature}"}
                    for feature in missing
                ],
            },
        )
    X = df[features].copy()
    errors: list[dict[str, Any]] = []
    total_bad = 0
    for feature in features:
        original = X[feature]
        if not pd.api.types.is_numeric_dtype(original):
            numeric = pd.to_numeric(original, errors="coerce")
            non_numeric = numeric.isna() & original.notna()
        else:
            numeric = original.astype(float)
            non_numeric = pd.Series(False, index=original.index)
        empty = numeric.isna() & original.isna()
        infinite = pd.Series(
            ~np.isfinite(numeric.to_numpy(dtype=float, na_value=np.nan)) & original.notna(),
            index=original.index,
        )
        bad_rows = np.flatnonzero((non_numeric | empty | infinite).to_numpy())
        total_bad += len(bad_rows)
        for pos in bad_rows:
            if len(errors) >= 20:
                break
            if bool(non_numeric.iloc[pos]):
                reason = "не число"
            elif bool(empty.iloc[pos]):
                reason = "пустое значение"
            else:
                reason = "NaN/Inf"
            row_number = int(pos) + 1
            errors.append(
                {
                    "row": row_number,
                    "feature": feature,
                    "message": f"строка {row_number}, {feature}: {reason}",
                }
            )
        X[feature] = numeric
    if errors:
        message = "Некорректные значения признаков"
        if total_bad > len(errors):
            message += f" (показаны первые {len(errors)} из {total_bad})"
        raise HTTPException(400, {"message": message, "errors": errors})
    return X


def _run_prediction(record: dict[str, Any], model: Any, df: pd.DataFrame) -> tuple[list[Any], list[Any] | None, list[Any] | None]:
    X = _prepare_features(record, df)
    try:
        raw_predictions = model.predict(X)
        predictions = (
            raw_predictions.tolist() if hasattr(raw_predictions, "tolist") else list(raw_predictions)
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"Ошибка предсказания: {str(exc).splitlines()[0][:300]}")
    classes = None
    probabilities = None
    if record["task"] == "classification":
        raw_classes = getattr(model, "classes_", None)
        if raw_classes is not None:
            classes = _jsonable(list(raw_classes))
        meta = record.get("meta") or {}
        has_proba = meta.get("has_proba", hasattr(model, "predict_proba"))
        if has_proba and callable(getattr(model, "predict_proba", None)):
            try:
                raw_proba = model.predict_proba(X)
                probabilities = raw_proba.tolist() if hasattr(raw_proba, "tolist") else list(raw_proba)
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(400, f"Ошибка вероятностей: {str(exc).splitlines()[0][:300]}")
    return predictions, probabilities, classes
