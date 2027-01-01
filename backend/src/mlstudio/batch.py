from __future__ import annotations

import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd
from fastapi import HTTPException

from .blocks import BlockError, dataset_relation_sql, db_engine_from_profile, inspect_dataset_file
from .scheduler import next_run_iso, parse_utc_timestamp
from .services import _load_prediction_model, _run_prediction
from .storage import Store, now_iso

MAX_REPORT_ERRORS = 100
TABLE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class BatchJobError(ValueError):
    pass


def validate_target_table(value: str | None) -> str:
    text = (value or "").strip()
    if not text:
        raise BatchJobError("Укажите имя целевой таблицы")
    if len(text) > 128 or not TABLE_NAME_RE.fullmatch(text):
        raise BatchJobError("Недопустимое имя таблицы: используйте [A-Za-z_][A-Za-z0-9_]*")
    return text


def load_dataset_dataframe(record: dict[str, Any]) -> pd.DataFrame:
    path = Path(str(record.get("path") or ""))
    if not path.is_file():
        raise BatchJobError("Файл датасета не найден")
    con = duckdb.connect()
    try:
        relation = dataset_relation_sql(str(path), record.get("format") or "csv")
        return con.execute(f"SELECT * FROM {relation}").df()
    except Exception as exc:  # noqa: BLE001
        message = str(exc).strip().splitlines()[0][:300]
        raise BatchJobError(f"Не удалось прочитать датасет: {message}") from exc
    finally:
        con.close()


def _http_error_parts(exc: HTTPException) -> tuple[str, list[dict[str, Any]]]:
    detail = exc.detail
    if isinstance(detail, dict):
        message = str(detail.get("message") or "Ошибка выполнения")
        errors = detail.get("errors")
        return message, errors if isinstance(errors, list) else []
    return str(detail), []


def _validate_rows(
    record: dict[str, Any], df: pd.DataFrame
) -> tuple[pd.DataFrame, int, list[dict[str, Any]], str | None]:
    features = list(record.get("features") or [])
    missing = [feature for feature in features if feature not in df.columns]
    if missing:
        errors = [
            {"row": None, "feature": feature, "message": f"нет признака {feature}"}
            for feature in missing[:MAX_REPORT_ERRORS]
        ]
        return pd.DataFrame(), 0, errors, "В датасете нет признаков: " + ", ".join(missing)
    invalid_mask = np.zeros(len(df), dtype=bool)
    errors: list[dict[str, Any]] = []
    for feature in features:
        original = df[feature]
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
        bad_mask = (non_numeric | empty | infinite).to_numpy()
        bad_positions = np.flatnonzero(bad_mask)
        if len(bad_positions):
            invalid_mask[bad_mask] = True
        for pos in bad_positions:
            if len(errors) >= MAX_REPORT_ERRORS:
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
    valid_df = df.loc[~invalid_mask].copy()
    error_count = int(invalid_mask.sum())
    return valid_df, error_count, errors, None


def _write_target_table(store: Store, job: dict[str, Any], out: pd.DataFrame) -> None:
    connection_id = job.get("target_connection_id")
    table = job.get("target_table")
    if not connection_id and not table:
        return
    if not connection_id or not table:
        raise BatchJobError("Для записи в БД укажите и подключение, и целевую таблицу")
    table_name = validate_target_table(table)
    connection = store.get_connection(connection_id)
    if not connection:
        raise BatchJobError("Целевое подключение не найдено")
    if (connection.get("team_id") or "default") != (job.get("team_id") or "default"):
        raise BatchJobError("Целевое подключение принадлежит другой команде")
    try:
        engine = db_engine_from_profile(connection, data_dir=getattr(store, "data_dir", None))
    except BlockError as exc:
        raise BatchJobError(str(exc)) from exc
    try:
        with engine.begin() as db_conn:
            out.to_sql(table_name, db_conn, if_exists="replace", index=False)
    except Exception as exc:  # noqa: BLE001
        message = str(exc).strip().splitlines()[0][:300]
        raise BatchJobError(f"Не удалось записать таблицу {table_name}: {message}") from exc
    finally:
        engine.dispose()


def execute_batch_job(
    store: Store,
    job_or_id: dict[str, Any] | str,
    *,
    actor: str | None = None,
    ip: str | None = None,
    triggered_by: str = "manual",
) -> dict[str, Any]:
    job = job_or_id if isinstance(job_or_id, dict) else store.get_batch_job(job_or_id)
    if not job:
        raise BatchJobError("Пакетное задание не найдено")
    job_id = job["id"]
    started_at = now_iso()
    store.mark_batch_job_running(job_id, started_at)
    started = time.perf_counter()
    rows_processed = 0
    error_count = 0
    errors: list[dict[str, Any]] = []
    result_dataset_id: str | None = None
    error_message: str | None = None
    status = "failed"
    try:
        model = store.get_model(job["model_id"])
        if not model:
            raise BatchJobError("Модель не найдена")
        dataset = store.get_dataset(job["dataset_id"])
        if not dataset:
            raise BatchJobError("Датасет не найден")
        team_id = job.get("team_id") or "default"
        if (model.get("team_id") or "default") != team_id:
            raise BatchJobError("Модель принадлежит другой команде")
        if (dataset.get("team_id") or "default") != team_id:
            raise BatchJobError("Датасет принадлежит другой команде")
        df = load_dataset_dataframe(dataset)
        if df.empty:
            raise BatchJobError("Датасет не содержит строк")
        valid_df, error_count, errors, fatal = _validate_rows(model, df)
        if fatal:
            error_count = len(df) or 1
            raise BatchJobError(fatal)
        if valid_df.empty:
            error_message = "Все строки содержат ошибки"
            raise BatchJobError(error_message)
        try:
            model_obj = _load_prediction_model(model)
            predictions, probabilities, classes = _run_prediction(model, model_obj, valid_df)
        except HTTPException as exc:
            message, detail_errors = _http_error_parts(exc)
            if detail_errors and len(errors) < MAX_REPORT_ERRORS:
                errors.extend(detail_errors[: MAX_REPORT_ERRORS - len(errors)])
            error_count = max(error_count, len(valid_df))
            rows_processed = 0
            raise BatchJobError(message) from exc
        out = valid_df.copy()
        out["prediction"] = predictions
        if probabilities is not None and classes is not None:
            for idx, cls in enumerate(classes):
                out[f"proba_{cls}"] = [row[idx] for row in probabilities]
        rows_processed = len(out)

        dataset_id = "ds_" + uuid.uuid4().hex[:10]
        dest = store.datasets_root / f"{dataset_id}.parquet"
        try:
            out.to_parquet(dest, index=False)
            columns, row_count = inspect_dataset_file(str(dest), "parquet")
            stat = dest.stat()
            base_name = job.get("name") or model.get("name") or "Модель"
            stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            name = f"{base_name} — batch {stamp}"[:200]
            created = store.add_dataset(
                {
                    "id": dataset_id,
                    "name": name,
                    "team_id": team_id,
                    "path": str(dest),
                    "format": "parquet",
                    "size_bytes": stat.st_size,
                    "rows": row_count,
                    "columns": columns,
                    "created_by": actor or job.get("created_by") or "system",
                    "created_at": now_iso(),
                    "file_mtime_ns": stat.st_mtime_ns,
                }
            )
        except Exception:
            dest.unlink(missing_ok=True)
            raise
        result_dataset_id = created["id"]
        _write_target_table(store, job, out)
        status = "success"
        error_message = None
    except BatchJobError as exc:
        status = "failed"
        error_message = str(exc)
    except Exception as exc:  # noqa: BLE001
        status = "failed"
        error_message = str(exc).strip().splitlines()[0][:300] or exc.__class__.__name__
    duration_ms = round((time.perf_counter() - started) * 1000.0, 3)
    finished_at = now_iso()
    report_payload = {
        "job_id": job_id,
        "status": status,
        "rows_processed": rows_processed,
        "error_count": error_count,
        "errors": errors[:MAX_REPORT_ERRORS],
        "duration_ms": duration_ms,
        "result_dataset_id": result_dataset_id,
        "target_connection_id": job.get("target_connection_id"),
        "target_table": job.get("target_table"),
        "error": error_message,
        "triggered_by": triggered_by,
        "started_at": started_at,
        "finished_at": finished_at,
    }
    saved = store.add_batch_job_run(job_id, report_payload)
    audit_actor = actor or ("scheduler" if triggered_by == "scheduler" else job.get("created_by") or "system")
    store.add_audit(
        audit_actor,
        "batch_job.run",
        target=job_id,
        detail=(
            f"team={job.get('team_id') or 'default'} status={status} rows={rows_processed} "
            f"errors={error_count} duration_ms={duration_ms} triggered_by={triggered_by} "
            f"result_dataset={result_dataset_id or '-'} target_table={job.get('target_table') or '-'}"
        ),
        ip=ip,
    )
    saved["run_id"] = saved["id"]
    return saved


def claim_due_batch_jobs(store: Store, now: datetime | str | None = None) -> list[dict[str, Any]]:
    now_dt = parse_utc_timestamp(now)
    now_ts = now_dt.isoformat(timespec="seconds")
    conn = store.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT * FROM batch_jobs WHERE enabled = 1 AND cron IS NOT NULL AND next_run_at IS NOT NULL "
            "ORDER BY next_run_at, id"
        ).fetchall()
        claimed: list[dict[str, Any]] = []
        for row in rows:
            job = dict(row)
            try:
                due_at = parse_utc_timestamp(job["next_run_at"])
            except ValueError:
                conn.execute(
                    "UPDATE batch_jobs SET enabled = 0, next_run_at = NULL, updated_at = ? WHERE id = ?",
                    (now_ts, job["id"]),
                )
                continue
            if due_at > now_dt:
                continue
            try:
                following = next_run_iso(job["cron"], job.get("timezone") or "UTC", now_dt)
            except ValueError:
                conn.execute(
                    "UPDATE batch_jobs SET enabled = 0, next_run_at = NULL, updated_at = ? WHERE id = ?",
                    (now_ts, job["id"]),
                )
                continue
            cur = conn.execute(
                "UPDATE batch_jobs SET next_run_at = ?, updated_at = ? WHERE id = ? AND next_run_at = ?",
                (following, now_ts, job["id"], job["next_run_at"]),
            )
            if cur.rowcount == 1:
                job["next_run_at"] = following
                claimed.append(job)
        conn.commit()
        return claimed
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def run_due_batch_jobs(store: Store, now: datetime | str | None = None) -> list[str]:
    now_dt = parse_utc_timestamp(now)
    claimed = claim_due_batch_jobs(store, now_dt)
    processed: list[str] = []
    for claimed_job in claimed:
        job = store.get_batch_job(claimed_job["id"])
        if not job:
            continue
        try:
            execute_batch_job(store, job, actor="scheduler", triggered_by="scheduler")
        except Exception:  # noqa: BLE001
            continue
        processed.append(job["id"])
    return processed
