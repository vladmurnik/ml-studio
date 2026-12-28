from __future__ import annotations

import importlib
import json
import keyword
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Callable

import duckdb
import pandas as pd
from pydantic import BaseModel, ConfigDict, ValidationError, Field
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL


class BlockError(Exception):
    pass


@dataclass
class BlockDef:
    type: str
    label: str
    category: str
    description: str
    inputs: list[dict[str, str]]
    outputs: list[dict[str, str]]
    fields: list[dict[str, Any]]
    params_model: type[BaseModel]
    version: int = 1


def _port(name: str, label: str, ptype: str) -> dict[str, str]:
    return {"name": name, "label": label, "type": ptype}


def _field(key: str, label: str, ftype: str = "text", default: Any = "", **extra: Any) -> dict[str, Any]:
    return {"key": key, "label": label, "type": ftype, "default": default, **extra}


class SqlSourceParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    connection_id: str = ""
    query: str = "SELECT 1 AS value"


class FilterParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    expression: str = "1=1"


class DeriveParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    column: str = "new_column"
    expression: str = "1"


class DropNullsParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    columns: str = ""


class FillMissingParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    columns: str = ""
    strategy: str = "mean"
    value: str = ""


class EncodeCategoriesParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    columns: str = ""


class JoinParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    how: str = "inner"
    left_on: str = ""
    right_on: str = ""


class UnionParams(BaseModel):
    model_config = ConfigDict(extra="ignore")


class GroupByParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    group_columns: str = ""
    aggregations: str = ""


class SampleParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    mode: str = "random"
    percent: float = 10.0
    seed: int = 42
    date_column: str = ""
    date_from: str = ""
    date_to: str = ""


class SplitParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    test_percent: float = 25.0
    seed: int = 42
    stratify: str = ""


class TrainParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    model_type: str = "random_forest_classifier"
    target: str = ""
    features: str = ""
    hyperparams: str = "{}"
    seed: int = 42


class EvaluateParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    prediction_column: str = "prediction"


class PredictParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    prediction_column: str = "prediction"


class ModelInputParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    model_id: str = ""


class EmptyParams(BaseModel):
    model_config = ConfigDict(extra="ignore")


MODEL_TYPES: dict[str, dict[str, Any]] = {
    "linear_regression": {"label": "Linear Regression", "task": "regression", "cls": "LinearRegression", "module": "linear_model", "random_state": False},
    "ridge": {"label": "Ridge", "task": "regression", "cls": "Ridge", "module": "linear_model", "random_state": False},
    "logistic_regression": {"label": "Logistic Regression", "task": "classification", "cls": "LogisticRegression", "module": "linear_model", "random_state": True, "defaults": {"max_iter": 1000}},
    "random_forest_classifier": {"label": "Random Forest Classifier", "task": "classification", "cls": "RandomForestClassifier", "module": "ensemble", "random_state": True, "defaults": {"n_estimators": 100}},
    "random_forest_regressor": {"label": "Random Forest Regressor", "task": "regression", "cls": "RandomForestRegressor", "module": "ensemble", "random_state": True, "defaults": {"n_estimators": 100}},
    "hist_gradient_boosting_classifier": {"label": "HistGradientBoosting Classifier", "task": "classification", "cls": "HistGradientBoostingClassifier", "module": "ensemble", "random_state": True},
    "hist_gradient_boosting_regressor": {"label": "HistGradientBoosting Regressor", "task": "regression", "cls": "HistGradientBoostingRegressor", "module": "ensemble", "random_state": True},
    "knn_classifier": {"label": "KNeighbors Classifier", "task": "classification", "cls": "KNeighborsClassifier", "module": "neighbors", "random_state": False},
    "knn_regressor": {"label": "KNeighbors Regressor", "task": "regression", "cls": "KNeighborsRegressor", "module": "neighbors", "random_state": False},
}

MODEL_OPTIONS = [{"value": k, "label": v["label"]} for k, v in MODEL_TYPES.items()]

TEXT_TYPE = _port("table", "Таблица", "table")
MODEL_PORT = _port("model", "Модель", "model")

BLOCKS: dict[str, BlockDef] = {
    "sql_source": BlockDef(
        type="sql_source",
        label="SQL-запрос",
        category="Источники данных",
        description="Запрос к PostgreSQL, MySQL или SQLite. Результат сохраняется в Parquet.",
        inputs=[],
        outputs=[_port("out", "Данные", "table")],
        fields=[
            _field("connection_id", "Подключение", "connection", ""),
            _field("query", "SQL-запрос", "textarea", "SELECT 1 AS value", placeholder="SELECT * FROM table"),
        ],
        params_model=SqlSourceParams,
    ),
    "model_input": BlockDef(
        type="model_input",
        label="Сохранённая модель",
        category="Источники данных",
        description="Загружает обученную модель из истории запусков.",
        inputs=[],
        outputs=[_port("model", "Модель", "model")],
        fields=[_field("model_id", "Модель", "model", "")],
        params_model=ModelInputParams,
    ),
    "filter": BlockDef(
        type="filter",
        label="Фильтр",
        category="Подготовка данных",
        description="Оставляет строки, где SQL-условие истинно.",
        inputs=[_port("in", "Данные", "table")],
        outputs=[_port("out", "Данные", "table")],
        fields=[_field("expression", "Условие WHERE", "text", "1=1", placeholder="amount > 100 AND region = 'North'")],
        params_model=FilterParams,
    ),
    "derive": BlockDef(
        type="derive",
        label="Вычисляемая колонка",
        category="Подготовка данных",
        description="Добавляет вычисляемую колонку через SQL-выражение DuckDB.",
        inputs=[_port("in", "Данные", "table")],
        outputs=[_port("out", "Данные", "table")],
        fields=[
            _field("column", "Имя колонки", "text", "new_column"),
            _field("expression", "Выражение", "text", "1", placeholder="amount * 1.2"),
        ],
        params_model=DeriveParams,
    ),
    "drop_nulls": BlockDef(
        type="drop_nulls",
        label="Удалить пропуски",
        category="Подготовка данных",
        description="Удаляет строки с NULL в выбранных колонках. Пусто — все колонки.",
        inputs=[_port("in", "Данные", "table")],
        outputs=[_port("out", "Данные", "table")],
        fields=[_field("columns", "Колонки (через запятую)", "text", "", placeholder="age, amount")],
        params_model=DropNullsParams,
    ),
    "fill_missing": BlockDef(
        type="fill_missing",
        label="Заполнить пропуски",
        category="Подготовка данных",
        description="Заполняет NULL средним, медианой, модой или константой.",
        inputs=[_port("in", "Данные", "table")],
        outputs=[_port("out", "Данные", "table")],
        fields=[
            _field("columns", "Колонки (через запятую)", "text", "", placeholder="age"),
            _field(
                "strategy",
                "Стратегия",
                "select",
                "mean",
                options=[
                    {"value": "mean", "label": "Среднее"},
                    {"value": "median", "label": "Медиана"},
                    {"value": "mode", "label": "Мода"},
                    {"value": "constant", "label": "Константа"},
                ],
            ),
            _field("value", "Константа", "text", "", placeholder="0"),
        ],
        params_model=FillMissingParams,
    ),
    "encode_categories": BlockDef(
        type="encode_categories",
        label="Кодирование категорий",
        category="Подготовка данных",
        description="Заменяет выбранные колонки целочисленными кодами категорий (DENSE_RANK), чтобы использовать их как числовые признаки модели.",
        inputs=[_port("in", "Данные", "table")],
        outputs=[_port("out", "Данные", "table")],
        fields=[_field("columns", "Колонки (через запятую)", "text", "", placeholder="region, segment")],
        params_model=EncodeCategoriesParams,
    ),
    "join": BlockDef(
        type="join",
        label="JOIN таблиц",
        category="Совмещение и выборка",
        description="Соединяет две таблицы по ключам. Нужны два входа.",
        inputs=[_port("left", "Левая", "table"), _port("right", "Правая", "table")],
        outputs=[_port("out", "Данные", "table")],
        fields=[
            _field(
                "how",
                "Тип соединения",
                "select",
                "inner",
                options=[
                    {"value": "inner", "label": "INNER"},
                    {"value": "left", "label": "LEFT"},
                    {"value": "right", "label": "RIGHT"},
                    {"value": "full", "label": "FULL"},
                ],
            ),
            _field("left_on", "Ключи слева", "text", "", placeholder="customer_id"),
            _field("right_on", "Ключи справа", "text", "", placeholder="customer_id"),
        ],
        params_model=JoinParams,
    ),
    "group_by": BlockDef(
        type="group_by",
        label="Группировка и агрегация",
        category="Совмещение и выборка",
        description="GROUP BY с агрегациями. Формат: total = sum(amount) на каждой строке.",
        inputs=[_port("in", "Данные", "table")],
        outputs=[_port("out", "Данные", "table")],
        fields=[
            _field("group_columns", "Колонки группировки", "text", "", placeholder="customer_id"),
            _field("aggregations", "Агрегации", "textarea", "", placeholder="total_amount = sum(amount)\norders = count(*)"),
        ],
        params_model=GroupByParams,
    ),
    "union": BlockDef(
        type="union",
        label="Объединение UNION ALL",
        category="Совмещение и выборка",
        description="Объединяет две таблицы с одинаковыми колонками.",
        inputs=[_port("left", "Левая", "table"), _port("right", "Правая", "table")],
        outputs=[_port("out", "Данные", "table")],
        fields=[],
        params_model=UnionParams,
    ),
    "sample": BlockDef(
        type="sample",
        label="Выборка строк",
        category="Совмещение и выборка",
        description="Случайно, по порядку или по диапазону дат.",
        inputs=[_port("in", "Данные", "table")],
        outputs=[_port("out", "Данные", "table")],
        fields=[
            _field(
                "mode",
                "Режим",
                "select",
                "random",
                options=[
                    {"value": "random", "label": "Случайно, %"},
                    {"value": "first", "label": "Первые строки, %"},
                    {"value": "date", "label": "Диапазон дат"},
                ],
            ),
            _field("percent", "Процент строк", "number", 10),
            _field("seed", "Seed", "number", 42),
            _field("date_column", "Колонка даты", "text", "", placeholder="order_date"),
            _field("date_from", "Дата с (YYYY-MM-DD)", "text", ""),
            _field("date_to", "Дата по (YYYY-MM-DD)", "text", ""),
        ],
        params_model=SampleParams,
    ),
    "split": BlockDef(
        type="split",
        label="Разделение Train / Test",
        category="Модели и оценка",
        description="Делит таблицу на train и test. Опционально со стратификацией.",
        inputs=[_port("in", "Данные", "table")],
        outputs=[_port("train", "Train", "table"), _port("test", "Test", "table")],
        fields=[
            _field("test_percent", "Test, %", "number", 25),
            _field("seed", "Seed", "number", 42),
            _field("stratify", "Стратификация по колонке", "text", "", placeholder="churn"),
        ],
        params_model=SplitParams,
    ),
    "train": BlockDef(
        type="train",
        label="Обучение модели",
        category="Модели и оценка",
        description="Обучает sklearn-модель и сохраняет артефакт.",
        inputs=[_port("train", "Train", "table")],
        outputs=[_port("model", "Модель", "model")],
        fields=[
            _field("model_type", "Модель", "select", "random_forest_classifier", options=MODEL_OPTIONS),
            _field("target", "Целевая колонка", "text", "", placeholder="churn"),
            _field("features", "Признаки (через запятую; пусто = все числовые)", "text", "", placeholder="age, total_amount"),
            _field("hyperparams", "Гиперпараметры (JSON)", "json", "{}", placeholder='{"n_estimators": 100}'),
            _field("seed", "Seed", "number", 42),
        ],
        params_model=TrainParams,
    ),
    "evaluate": BlockDef(
        type="evaluate",
        label="Оценка модели",
        category="Модели и оценка",
        description="Считает метрики на тестовой таблице и сохраняет предсказания.",
        inputs=[_port("model", "Модель", "model"), _port("data", "Тест", "table")],
        outputs=[_port("out", "Предсказания", "table")],
        fields=[_field("prediction_column", "Колонка предсказания", "text", "prediction")],
        params_model=EvaluateParams,
    ),
    "predict": BlockDef(
        type="predict",
        label="Применение модели",
        category="Модели и оценка",
        description="Применяет модель к таблице и добавляет предсказание.",
        inputs=[_port("model", "Модель", "model"), _port("data", "Данные", "table")],
        outputs=[_port("out", "Предсказания", "table")],
        fields=[_field("prediction_column", "Колонка предсказания", "text", "prediction")],
        params_model=PredictParams,
    ),
    "checkpoint": BlockDef(
        type="checkpoint",
        label="Контрольная точка",
        category="Служебные",
        description="Закрепляет результат всего выше. Не пересчитывает предков до ручного обновления.",
        inputs=[_port("in", "Данные", "table")],
        outputs=[_port("out", "Данные", "table")],
        fields=[],
        params_model=EmptyParams,
    ),
}

PARAM_MODELS: dict[str, type[BaseModel]] = {k: v.params_model for k, v in BLOCKS.items()}


def normalize_params(block_type: str, raw: dict[str, Any] | None) -> dict[str, Any]:
    if block_type not in PARAM_MODELS:
        raise BlockError(f"Неизвестный тип блока: {block_type}")
    try:
        return PARAM_MODELS[block_type].model_validate(raw or {}).model_dump()
    except ValidationError as e:
        parts = []
        for err in e.errors():
            loc = ".".join(str(x) for x in err.get("loc", []))
            parts.append(f"{loc}: {err.get('msg')}" if loc else str(err.get("msg")))
        raise BlockError("; ".join(parts))


# ---------- helpers ----------
def quote_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def sql_literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return str(value)
    s = str(value)
    low = s.strip().lower()
    if low in ("true", "false"):
        return low.upper()
    try:
        float(s)
        if re.fullmatch(r"[-+]?(\d+(\.\d*)?|\.\d+)([eE][-+]?\d+)?", s.strip()):
            return s.strip()
    except Exception:
        pass
    return "'" + s.replace("'", "''") + "'"


def split_csv(value: str) -> list[str]:
    return [p.strip() for p in (value or "").split(",") if p.strip()]


def _strip_trailing_sql(query: str) -> str:
    """Trim trailing whitespace, semicolons and SQL comments outside quotes."""
    text = (query or "").strip()
    n = len(text)
    i = 0
    last_end = 0
    while i < n:
        ch = text[i]
        if ch in ("'", '"', "`"):
            quote = ch
            j = i + 1
            while j < n:
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == quote:
                    if j + 1 < n and text[j + 1] == quote:
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            last_end = min(j, n)
            i = last_end
            continue
        if text.startswith("--", i):
            nl = text.find("\n", i)
            i = n if nl == -1 else nl + 1
            continue
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        if ch == ";":
            i += 1
            continue
        if not ch.isspace():
            last_end = i + 1
        i += 1
    return text[:last_end].strip()


def parse_aggregations(value: str) -> list[tuple[str, str]]:
    result: list[tuple[str, str]] = []
    for raw_line in (value or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if "=" not in line:
            raise BlockError(f"Агрегация должна быть в формате alias = expression: {line}")
        alias, expr = line.split("=", 1)
        alias = alias.strip()
        expr = expr.strip()
        if not alias or not expr:
            raise BlockError(f"Пустая агрегация: {line}")
        result.append((alias, expr))
    if not result:
        raise BlockError("Укажите хотя бы одну агрегацию")
    return result


def parse_hyperparams(raw: str) -> dict[str, Any]:
    if not (raw or "").strip():
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as e:
        raise BlockError(f"hyperparams: некорректный JSON ({e.msg})")
    if not isinstance(value, dict):
        raise BlockError("hyperparams: ожидается JSON-объект")
    for key in value:
        if not isinstance(key, str) or not key.isidentifier() or keyword.iskeyword(key):
            raise BlockError(f"hyperparams: некорректное имя параметра: {key}")
    return value


def is_numeric_type(t: str) -> bool:
    u = (t or "").upper()
    return any(
        u.startswith(p)
        for p in (
            "TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "UTINYINT", "USMALLINT",
            "UINTEGER", "UBIGINT", "UHUGEINT", "FLOAT", "DOUBLE", "REAL", "DECIMAL", "NUMERIC",
            "INT", "BOOL",
        )
    )


def db_engine_from_profile(profile: dict[str, Any]):
    kind = profile.get("kind")
    if kind == "sqlite":
        database = profile.get("database")
        if not database:
            raise BlockError("SQLite: не указан путь к файлу базы")
        return create_engine("sqlite:///" + str(database))
    if kind in ("postgres", "postgresql"):
        driver = "postgresql+psycopg"
    elif kind in ("mysql", "mariadb"):
        driver = "mysql+pymysql"
    else:
        raise BlockError(f"Неизвестный тип подключения: {kind}")
    password = os.environ.get(profile.get("password_env") or "", "") if profile.get("password_env") else ""
    url = URL.create(
        driver,
        username=profile.get("username") or None,
        password=password or None,
        host=profile.get("host") or None,
        port=profile.get("port") or None,
        database=profile.get("database") or None,
    )
    return create_engine(url)



def _type_from_scalar(value: Any) -> str:
    if hasattr(value, "item"):
        try:
            value = value.item()
        except Exception:
            pass
    if isinstance(value, bool):
        return "BOOLEAN"
    if isinstance(value, int):
        return "BIGINT"
    if isinstance(value, (float, Decimal)):
        return "DOUBLE"
    if isinstance(value, (datetime, date)):
        return "TIMESTAMP"
    return "VARCHAR"


def schema_from_df(df: pd.DataFrame) -> list[dict[str, str]]:
    schema: list[dict[str, str]] = []
    for col in df.columns:
        series = df[col]
        dtype = str(series.dtype)
        if dtype.startswith("int") or dtype.startswith("uint"):
            t = "BIGINT"
        elif dtype.startswith("float"):
            t = "DOUBLE"
        elif dtype == "bool":
            t = "BOOLEAN"
        elif "datetime" in dtype:
            t = "TIMESTAMP"
        else:
            kind = pd.api.types.infer_dtype(series, skipna=True)
            if kind in ("integer", "mixed-integer"):
                t = "BIGINT"
            elif kind in ("floating", "mixed-integer-float", "decimal"):
                t = "DOUBLE"
            elif kind == "boolean":
                t = "BOOLEAN"
            elif kind in ("datetime", "datetime64", "date"):
                t = "TIMESTAMP"
            else:
                t = "VARCHAR"
        schema.append({"name": str(col), "type": t})
    return schema


def _col_type(schema: list[dict[str, str]], name: str) -> str | None:
    for c in schema:
        if c["name"] == name:
            return c["type"]
    return None


# ---------- SQL generation ----------
def build_sql(
    block_type: str,
    params: dict[str, Any],
    rel: dict[str, str],
    input_schemas: dict[str, list[dict[str, str]]] | None = None,
) -> dict[str, str]:
    """Return SQL per output port. Relations in ``rel`` already include edge projections."""
    q = quote_ident
    if block_type == "filter":
        expr = (params.get("expression") or "").strip()
        if not expr:
            raise BlockError("Условие фильтра пустое")
        return {"out": f"SELECT * FROM {rel['in']} WHERE ({expr})"}
    if block_type == "derive":
        col = (params.get("column") or "").strip()
        expr = (params.get("expression") or "").strip()
        if not col or not expr:
            raise BlockError("Укажите имя колонки и выражение")
        if input_schemas and "in" in input_schemas:
            existing = {c["name"] for c in (input_schemas.get("in") or [])}
            if col in existing:
                raise BlockError(f"Колонка уже существует: {col}")
        return {"out": f"SELECT *, ({expr}) AS {q(col)} FROM {rel['in']}"}
    if block_type == "drop_nulls":
        cols = split_csv(params.get("columns") or "")
        if not cols and input_schemas and "in" in input_schemas:
            cols = [c["name"] for c in input_schemas["in"]]
        if not cols:
            raise BlockError("Нет колонок для проверки")
        cond = " AND ".join(f"{q(c)} IS NOT NULL" for c in cols)
        return {"out": f"SELECT * FROM {rel['in']} WHERE {cond}"}
    if block_type == "fill_missing":
        cols = split_csv(params.get("columns") or "")
        if not cols:
            raise BlockError("Укажите колонки для заполнения")
        strategy = params.get("strategy") or "mean"
        replacements = []
        for col in cols:
            qc = q(col)
            if strategy == "constant":
                raw_value = params.get("value") or ""
                col_type = _col_type(input_schemas.get("in", []) if input_schemas else [], col)
                if col_type is not None and not is_numeric_type(col_type):
                    literal = "'" + str(raw_value).replace("'", "''") + "'"
                else:
                    literal = sql_literal(raw_value)
                expr = f"COALESCE({qc}, {literal})"
            elif strategy in ("mean", "median", "mode"):
                func = {"mean": "avg", "median": "median", "mode": "mode"}[strategy]
                expr = f"COALESCE({qc}, (SELECT {func}({qc}) FROM {rel['in']}))"
            else:
                raise BlockError(f"Неизвестная стратегия: {strategy}")
            replacements.append(f"{expr} AS {qc}")
        return {"out": f"SELECT * REPLACE ({', '.join(replacements)}) FROM {rel['in']}"}
    if block_type == "encode_categories":
        cols = split_csv(params.get("columns") or "")
        if not cols:
            raise BlockError("Укажите хотя бы одну колонку для кодирования")
        duplicates = sorted({c for c in cols if cols.count(c) > 1})
        if duplicates:
            raise BlockError("Колонки указаны повторно: " + ", ".join(duplicates))
        if input_schemas and "in" in input_schemas:
            schema = input_schemas.get("in") or []
            by_name = {c["name"]: c["type"] for c in schema}
            for col in cols:
                col_type = by_name.get(col)
                if col_type is None:
                    raise BlockError(f"Колонка не найдена: {col}")
                if is_numeric_type(col_type):
                    raise BlockError(f"Колонка {col} уже числовая ({col_type}), кодирование не требуется")
        replacements = []
        for col in cols:
            qc = q(col)
            expr = f"CASE WHEN {qc} IS NULL THEN NULL ELSE DENSE_RANK() OVER (ORDER BY {qc}) END"
            replacements.append(f"{expr} AS {qc}")
        return {"out": f"SELECT * REPLACE ({', '.join(replacements)}) FROM {rel['in']}"}
    if block_type == "join":
        how = (params.get("how") or "inner").lower()
        join_kw = {"inner": "JOIN", "left": "LEFT JOIN", "right": "RIGHT JOIN", "full": "FULL OUTER JOIN"}.get(how)
        if not join_kw:
            raise BlockError(f"Неизвестный тип JOIN: {how}")
        left_on = split_csv(params.get("left_on") or "")
        right_on = split_csv(params.get("right_on") or "")
        if not left_on or len(left_on) != len(right_on):
            raise BlockError("Ключи JOIN: укажите одинаковое число колонок слева и справа")
        cond = " AND ".join(f"l.{q(a)} = r.{q(b)}" for a, b in zip(left_on, right_on))
        exclude = ", ".join(q(c) for c in right_on)
        return {"out": f"SELECT l.*, r.* EXCLUDE ({exclude}) FROM {rel['left']} AS l {join_kw} {rel['right']} AS r ON {cond}"}
    if block_type == "union":
        return {"out": f"SELECT * FROM {rel['left']} UNION ALL SELECT * FROM {rel['right']}"}
    if block_type == "group_by":
        groups = split_csv(params.get("group_columns") or "")
        if not groups:
            raise BlockError("Укажите колонки группировки")
        aggs = parse_aggregations(params.get("aggregations") or "")
        select_parts = [q(g) for g in groups] + [f"({expr}) AS {q(alias)}" for alias, expr in aggs]
        group_by = ", ".join(q(g) for g in groups)
        return {"out": f"SELECT {', '.join(select_parts)} FROM {rel['in']} GROUP BY {group_by}"}
    if block_type == "sample":
        mode = params.get("mode") or "random"
        pct = float(params.get("percent") or 0)
        seed = int(params.get("seed") or 0)
        if mode in ("random", "first"):
            if not (0 < pct <= 100):
                raise BlockError("Процент выборки должен быть от 0 до 100")
        if mode == "random":
            return {"out": f"SELECT * FROM {rel['in']} USING SAMPLE {pct:g} PERCENT (reservoir, {seed})"}
        if mode == "first":
            return {
                "out": (
                    f"WITH _s AS (SELECT *, row_number() OVER () AS __ml_rn FROM {rel['in']}) "
                    f"SELECT * EXCLUDE (__ml_rn) FROM _s WHERE __ml_rn <= "
                    f"GREATEST(1, CAST(CEIL((SELECT COUNT(*) FROM _s) * {pct:g} / 100.0) AS BIGINT))"
                )
            }
        if mode == "date":
            col = (params.get("date_column") or "").strip()
            if not col:
                raise BlockError("Для выборки по дате укажите колонку даты")
            date_from = (params.get("date_from") or "").strip()
            date_to = (params.get("date_to") or "").strip()
            if not date_from and not date_to:
                raise BlockError("Укажите date_from и/или date_to")
            conds = []
            if date_from:
                conds.append(f"CAST({q(col)} AS DATE) >= DATE {sql_literal(date_from)}")
            if date_to:
                conds.append(f"CAST({q(col)} AS DATE) <= DATE {sql_literal(date_to)}")
            return {"out": f"SELECT * FROM {rel['in']} WHERE {' AND '.join(conds)}"}
        raise BlockError(f"Неизвестный режим выборки: {mode}")
    raise BlockError(f"Для блока {block_type} SQL не генерируется")


def _describe_with_duckdb(
    block_type: str,
    params: dict[str, Any],
    input_schemas: dict[str, list[dict[str, str]]],
) -> list[dict[str, str]]:
    con = duckdb.connect()
    try:
        rel: dict[str, str] = {}
        for port, schema in input_schemas.items():
            table = "__" + port
            if not schema:
                raise BlockError(f"Вход {port}: пустая схема")
            cols = ", ".join(f"{quote_ident(c['name'])} {c['type']}" for c in schema)
            con.sql(f"CREATE TEMP TABLE {quote_ident(table)} ({cols})")
            rel[port] = quote_ident(table)
        sql_map = build_sql(block_type, params, rel, input_schemas)
        rows = con.sql(f"DESCRIBE {sql_map['out']}").fetchall()
        out = [{"name": str(r[0]), "type": str(r[1]).upper()} for r in rows]
        if not out:
            raise BlockError("Запрос не вернул колонок")
        return out
    except duckdb.Error as e:
        raise BlockError(f"DuckDB: {str(e).strip()}")
    finally:
        con.close()


def _model_info_from_record(record: dict[str, Any]) -> dict[str, Any]:
    meta = record.get("meta") or {}
    return {
        "kind": "model",
        "task": record["task"],
        "target": record["target"],
        "features": list(record.get("features") or []),
        "model_type": record["model_type"],
        "target_type": meta.get("target_type") or ("DOUBLE" if record["task"] == "regression" else "VARCHAR"),
    }


def infer_schemas(
    block_type: str,
    params: dict[str, Any],
    inputs: dict[str, Any],
    store: Any,
) -> dict[str, Any]:
    """Infer output schemas for a block. ``inputs`` maps port -> schema (list) or ModelInfo."""
    if block_type == "sql_source":
        connection_id = params.get("connection_id") or ""
        if not connection_id:
            raise BlockError("Выберите подключение")
        profile = store.get_connection(connection_id)
        if not profile:
            raise BlockError("Подключение не найдено")
        query = _strip_trailing_sql(params.get("query") or "")
        if not query:
            raise BlockError("SQL-запрос пустой")
        engine = db_engine_from_profile(profile)
        try:
            wrapped = f"SELECT * FROM (\n{query}\n) AS __mlstudio_q LIMIT 500"
            with engine.connect() as conn:
                df = pd.read_sql(text(wrapped), conn)
                schema = schema_from_df(df)
                col_names = [str(c) for c in df.columns]
                for idx, col_name in enumerate(col_names):
                    if col_names.count(col_name) != 1 or not df.iloc[:, idx].isna().all():
                        continue
                    quoted_col = engine.dialect.identifier_preparer.quote(col_name)
                    probe = text(
                        f"SELECT {quoted_col} FROM (\n{query}\n) AS __mlstudio_q "
                        f"WHERE {quoted_col} IS NOT NULL LIMIT 1"
                    )
                    value = conn.execute(probe).scalar()
                    if value is not None:
                        schema[idx]["type"] = _type_from_scalar(value)
        except Exception as e:
            raise BlockError(f"Ошибка SQL: {str(e).splitlines()[0][:400]}")
        finally:
            engine.dispose()
        if not schema:
            raise BlockError("Запрос не вернул колонок")
        return {"out": schema}

    if block_type in ("filter", "derive", "drop_nulls", "fill_missing", "encode_categories", "group_by", "sample"):
        schema = inputs.get("in")
        if not isinstance(schema, list):
            raise BlockError("Нет схемы входных данных")
        return {"out": _describe_with_duckdb(block_type, params, {"in": schema})}

    if block_type in ("join", "union"):
        left = inputs.get("left")
        right = inputs.get("right")
        if not isinstance(left, list) or not isinstance(right, list):
            raise BlockError("Нужны обе входные таблицы")
        if block_type == "join":
            right_on = set(split_csv(params.get("right_on") or ""))
            left_names = {c["name"] for c in left}
            right_names = {c["name"] for c in right}
            for c in right:
                if c["name"] not in right_on and c["name"] in left_names:
                    raise BlockError(f"Конфликт имён колонок в JOIN: {c['name']}. Переименуйте колонку до JOIN")
            for key in split_csv(params.get("left_on") or ""):
                if key not in left_names:
                    raise BlockError(f"Ключ слева не найден: {key}")
            for key in right_on:
                if key not in right_names:
                    raise BlockError(f"Ключ справа не найден: {key}")
            return {"out": _describe_with_duckdb(block_type, params, {"left": left, "right": right})}
        if [c["name"] for c in left] != [c["name"] for c in right]:
            raise BlockError("UNION: колонки и их порядок должны совпадать")
        return {"out": [dict(c) for c in left]}

    if block_type == "split":
        schema = inputs.get("in")
        if not isinstance(schema, list):
            raise BlockError("Нет схемы входных данных")
        pct = float(params.get("test_percent") or 0)
        if not (0 < pct < 100):
            raise BlockError("test_percent должен быть от 0 до 100 (не включая границы)")
        stratify = (params.get("stratify") or "").strip()
        if stratify and _col_type(schema, stratify) is None:
            raise BlockError(f"Колонка стратификации не найдена: {stratify}")
        return {"train": schema, "test": schema}

    if block_type == "train":
        schema = inputs.get("train")
        if not isinstance(schema, list):
            raise BlockError("Нет схемы train")
        model_type = params.get("model_type") or ""
        if model_type not in MODEL_TYPES:
            raise BlockError(f"Неизвестная модель: {model_type}")
        info = MODEL_TYPES[model_type]
        target = (params.get("target") or "").strip()
        if not target:
            raise BlockError("Укажите целевую колонку")
        target_type = _col_type(schema, target)
        if target_type is None:
            raise BlockError(f"Целевая колонка не найдена: {target}")
        if info["task"] == "regression" and not is_numeric_type(target_type):
            raise BlockError(f"Для регрессии target должен быть числовым, а не {target_type}")
        features = split_csv(params.get("features") or "")
        if features:
            for f in features:
                ft = _col_type(schema, f)
                if ft is None:
                    raise BlockError(f"Признак не найден: {f}")
                if not is_numeric_type(ft):
                    raise BlockError(f"Признак {f} имеет нечисловой тип {ft}. Нужна числовая обработка")
        else:
            features = [c["name"] for c in schema if c["name"] != target and is_numeric_type(c["type"])]
            if not features:
                raise BlockError("Нет числовых колонок для признаков")
        hyperparams = parse_hyperparams(params.get("hyperparams") or "{}")
        if hyperparams:
            module = importlib.import_module("sklearn." + info["module"])
            estimator_cls = getattr(module, info["cls"])
            allowed = set(estimator_cls().get_params(deep=False))
            unknown = [key for key in hyperparams if key not in allowed]
            if unknown:
                raise BlockError(
                    f"Неизвестные гиперпараметры для {info['label']}: " + ", ".join(unknown)
                )
        return {
            "model": {
                "kind": "model",
                "task": info["task"],
                "target": target,
                "features": features,
                "model_type": model_type,
                "target_type": target_type,
            }
        }

    if block_type in ("evaluate", "predict"):
        model = inputs.get("model")
        data = inputs.get("data")
        if not isinstance(model, dict) or model.get("kind") != "model":
            raise BlockError("Нет входной модели")
        if not isinstance(data, list):
            raise BlockError("Нет входной таблицы")
        data_names = {c["name"]: c["type"] for c in data}
        for f in model.get("features", []):
            if f not in data_names:
                raise BlockError(f"В данных нет признака модели: {f}")
            if not is_numeric_type(data_names[f]):
                raise BlockError(f"Признак {f} имеет нечисловой тип {data_names[f]}")
        pred_col = (params.get("prediction_column") or "prediction").strip() or "prediction"
        if pred_col in data_names:
            raise BlockError(f"Колонка предсказания уже существует: {pred_col}")
        if block_type == "evaluate":
            target = model.get("target")
            if target not in data_names:
                raise BlockError(f"В тестовых данных нет target: {target}")
            if model.get("task") == "regression" and not is_numeric_type(data_names[target]):
                raise BlockError(f"Для регрессии target должен быть числовым, а не {data_names[target]}")
        pred_type = model.get("target_type") if model.get("task") == "classification" else "DOUBLE"
        if not pred_type or pred_type.upper() in ("UNKNOWN",):
            pred_type = "VARCHAR" if model.get("task") == "classification" else "DOUBLE"
        out = [dict(c) for c in data] + [{"name": pred_col, "type": pred_type}]
        if model.get("task") == "classification":
            out.append({"name": pred_col + "_proba", "type": "DOUBLE"})
        return {"out": out}

    if block_type == "model_input":
        model_id = (params.get("model_id") or "").strip()
        if not model_id:
            raise BlockError("Выберите сохранённую модель")
        record = store.get_model(model_id)
        if not record:
            raise BlockError("Сохранённая модель не найдена")
        return {"model": _model_info_from_record(record)}

    if block_type == "checkpoint":
        schema = inputs.get("in")
        if not isinstance(schema, list):
            raise BlockError("Нет схемы входных данных")
        return {"out": schema}

    raise BlockError(f"Неизвестный блок: {block_type}")


def block_defs_for_api() -> list[dict[str, Any]]:
    result = []
    for b in BLOCKS.values():
        result.append(
            {
                "type": b.type,
                "label": b.label,
                "category": b.category,
                "description": b.description,
                "inputs": b.inputs,
                "outputs": b.outputs,
                "fields": b.fields,
                "version": b.version,
            }
        )
    return result
