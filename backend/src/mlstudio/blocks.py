from __future__ import annotations

import importlib
import itertools
import json
import keyword
import math
import os
import random
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

import duckdb
import pandas as pd
from pydantic import BaseModel, ConfigDict, ValidationError, Field, model_validator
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


class FileSourceParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    dataset_id: str = ""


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
    rules: str = ""


class EncodeCategoriesParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    columns: str = ""


class OneHotEncodeParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    columns: str = ""
    max_categories: int = Field(20, ge=1, le=1000)
    categories: str = ""


class DropDuplicatesParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    columns: str = ""
    keep: str = "first"


class CrossValidateParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    model_type: str = "random_forest_classifier"
    target: str = ""
    features: str = ""
    hyperparams: str = "{}"
    cv: int = Field(5, ge=2, le=10)
    seed: int = 42


class TuneModelParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    method: str = "grid"
    model_type: str = "random_forest_classifier"
    target: str = ""
    features: str = ""
    hyperparams: str = "{}"
    param_grid: str = "{}"
    cv: int = Field(5, ge=2, le=10)
    n_iter: int = Field(10, ge=1, le=1000)
    scoring: str = "auto"
    max_seconds: float = Field(0, ge=0)
    seed: int = 42

    @model_validator(mode="before")
    @classmethod
    def _aliases(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        data = dict(value)
        if not data.get("param_grid") and data.get("grid"):
            data["param_grid"] = data["grid"]
        if "max_seconds" not in data or data.get("max_seconds") in (None, 0, 0.0):
            if data.get("time_limit") not in (None, "", 0, 0.0):
                data["max_seconds"] = data["time_limit"]
        if not data.get("method"):
            data["method"] = data.get("search") or data.get("search_type") or "grid"
        return data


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


class MetaModelParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    ensemble: str = "stacking"
    base_models: str = ""
    meta_model: str = "logistic_regression"
    voting: str = "auto"
    target: str = ""
    features: str = ""
    meta_hyperparams: str = "{}"
    cv: int = 3
    seed: int = 42


class FinetuneParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    mode: str = "partial_fit"
    batch_size: int = Field(0, ge=0, le=1_000_000)
    epochs: int = Field(1, ge=1, le=100)


class EvaluateParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    prediction_column: str = "prediction"


class PredictParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    prediction_column: str = "prediction"
    sqlite_path: str = Field("", max_length=1000)
    sqlite_table: str = Field("predictions", pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")


class ModelInputParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    model_id: str = ""


class EmptyParams(BaseModel):
    model_config = ConfigDict(extra="ignore")


class SortParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    columns: str = ""
    limit: int = 0


class RenameParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    mappings: str = ""
    casts: str = ""


DB_KINDS: dict[str, dict[str, Any]] = {
    "sqlite": {"label": "SQLite", "file": True, "default_port": None, "driver": "sqlite"},
    "duckdb": {"label": "DuckDB", "file": True, "default_port": None, "driver": "duckdb"},
    "postgres": {"label": "PostgreSQL / Redshift", "default_port": 5432, "driver": "postgresql+psycopg"},
    "mysql": {"label": "MySQL / MariaDB", "default_port": 3306, "driver": "mysql+pymysql"},
    "mssql": {"label": "Microsoft SQL Server", "default_port": 1433, "driver": "mssql+pymssql"},
    "oracle": {"label": "Oracle", "default_port": 1521, "driver": "oracle+oracledb"},
    "clickhouse": {"label": "ClickHouse", "default_port": 8123, "driver": "clickhouse+http"},
    "snowflake": {"label": "Snowflake", "default_port": None, "driver": "snowflake"},
}

DB_KIND_ALIASES: dict[str, str] = {
    "sqlite": "sqlite",
    "sqlite3": "sqlite",
    "duckdb": "duckdb",
    "postgres": "postgres",
    "postgresql": "postgres",
    "redshift": "postgres",
    "mysql": "mysql",
    "mariadb": "mysql",
    "mssql": "mssql",
    "sqlserver": "mssql",
    "oracle": "oracle",
    "clickhouse": "clickhouse",
    "snowflake": "snowflake",
}


def normalize_db_kind(kind: str | None) -> str:
    key = (kind or "").strip().lower()
    canonical = DB_KIND_ALIASES.get(key)
    if not canonical:
        raise BlockError(f"Неизвестный тип подключения: {kind}")
    return canonical


def db_kinds_for_api() -> list[dict[str, Any]]:
    return [
        {
            "kind": kind,
            "label": info["label"],
            "file": bool(info.get("file")),
            "default_port": info.get("default_port"),
            "aliases": sorted(alias for alias, canonical in DB_KIND_ALIASES.items() if canonical == kind),
        }
        for kind, info in DB_KINDS.items()
    ]


MODEL_TYPES: dict[str, dict[str, Any]] = {
    # --- regression ---
    "linear_regression": {"label": "Linear Regression", "task": "regression", "cls": "LinearRegression", "module": "linear_model", "random_state": False},
    "ridge": {"label": "Ridge", "task": "regression", "cls": "Ridge", "module": "linear_model", "random_state": True},
    "lasso": {"label": "Lasso", "task": "regression", "cls": "Lasso", "module": "linear_model", "random_state": True},
    "elastic_net": {"label": "Elastic Net", "task": "regression", "cls": "ElasticNet", "module": "linear_model", "random_state": True},
    "sgd_regressor": {"label": "SGD Regressor", "task": "regression", "cls": "SGDRegressor", "module": "linear_model", "random_state": True},
    "huber_regressor": {"label": "Huber Regressor", "task": "regression", "cls": "HuberRegressor", "module": "linear_model", "random_state": False, "defaults": {"max_iter": 500}},
    "bayesian_ridge": {"label": "Bayesian Ridge", "task": "regression", "cls": "BayesianRidge", "module": "linear_model", "random_state": False},
    "decision_tree_regressor": {"label": "Decision Tree Regressor", "task": "regression", "cls": "DecisionTreeRegressor", "module": "tree", "random_state": True},
    "random_forest_regressor": {"label": "Random Forest Regressor", "task": "regression", "cls": "RandomForestRegressor", "module": "ensemble", "random_state": True, "defaults": {"n_estimators": 100}},
    "extra_trees_regressor": {"label": "Extra Trees Regressor", "task": "regression", "cls": "ExtraTreesRegressor", "module": "ensemble", "random_state": True, "defaults": {"n_estimators": 100}},
    "gradient_boosting_regressor": {"label": "Gradient Boosting Regressor", "task": "regression", "cls": "GradientBoostingRegressor", "module": "ensemble", "random_state": True},
    "hist_gradient_boosting_regressor": {"label": "HistGradientBoosting Regressor", "task": "regression", "cls": "HistGradientBoostingRegressor", "module": "ensemble", "random_state": True},
    "ada_boost_regressor": {"label": "AdaBoost Regressor", "task": "regression", "cls": "AdaBoostRegressor", "module": "ensemble", "random_state": True},
    "knn_regressor": {"label": "KNeighbors Regressor", "task": "regression", "cls": "KNeighborsRegressor", "module": "neighbors", "random_state": False},
    "svr": {"label": "Support Vector Regressor (SVR)", "task": "regression", "cls": "SVR", "module": "svm", "random_state": False},
    "linear_svr": {"label": "Linear SVR", "task": "regression", "cls": "LinearSVR", "module": "svm", "random_state": True, "defaults": {"max_iter": 5000}},
    "mlp_regressor": {"label": "MLP Regressor", "task": "regression", "cls": "MLPRegressor", "module": "neural_network", "random_state": True, "defaults": {"max_iter": 500}},
    # --- classification ---
    "logistic_regression": {"label": "Logistic Regression", "task": "classification", "cls": "LogisticRegression", "module": "linear_model", "random_state": True, "defaults": {"max_iter": 1000}},
    "sgd_classifier": {"label": "SGD Classifier", "task": "classification", "cls": "SGDClassifier", "module": "linear_model", "random_state": True, "defaults": {"loss": "log_loss"}},
    "decision_tree_classifier": {"label": "Decision Tree Classifier", "task": "classification", "cls": "DecisionTreeClassifier", "module": "tree", "random_state": True},
    "random_forest_classifier": {"label": "Random Forest Classifier", "task": "classification", "cls": "RandomForestClassifier", "module": "ensemble", "random_state": True, "defaults": {"n_estimators": 100}},
    "extra_trees_classifier": {"label": "Extra Trees Classifier", "task": "classification", "cls": "ExtraTreesClassifier", "module": "ensemble", "random_state": True, "defaults": {"n_estimators": 100}},
    "gradient_boosting_classifier": {"label": "Gradient Boosting Classifier", "task": "classification", "cls": "GradientBoostingClassifier", "module": "ensemble", "random_state": True},
    "hist_gradient_boosting_classifier": {"label": "HistGradientBoosting Classifier", "task": "classification", "cls": "HistGradientBoostingClassifier", "module": "ensemble", "random_state": True},
    "ada_boost_classifier": {"label": "AdaBoost Classifier", "task": "classification", "cls": "AdaBoostClassifier", "module": "ensemble", "random_state": True},
    "knn_classifier": {"label": "KNeighbors Classifier", "task": "classification", "cls": "KNeighborsClassifier", "module": "neighbors", "random_state": False},
    "svc": {"label": "Support Vector Classifier (SVC)", "task": "classification", "cls": "SVC", "module": "svm", "random_state": True, "defaults": {"probability": True}},
    "linear_svc": {"label": "Linear SVC", "task": "classification", "cls": "LinearSVC", "module": "svm", "random_state": True, "defaults": {"max_iter": 5000}},
    "gaussian_nb": {"label": "Gaussian Naive Bayes", "task": "classification", "cls": "GaussianNB", "module": "naive_bayes", "random_state": False},
    "mlp_classifier": {"label": "MLP Classifier", "task": "classification", "cls": "MLPClassifier", "module": "neural_network", "random_state": True, "defaults": {"max_iter": 500}},
    "lda": {"label": "Linear Discriminant Analysis", "task": "classification", "cls": "LinearDiscriminantAnalysis", "module": "discriminant_analysis", "random_state": False},
    "qda": {"label": "Quadratic Discriminant Analysis", "task": "classification", "cls": "QuadraticDiscriminantAnalysis", "module": "discriminant_analysis", "random_state": False},
}

MODEL_OPTIONS = [{"value": k, "label": v["label"]} for k, v in MODEL_TYPES.items()]

TEXT_TYPE = _port("table", "Таблица", "table")
MODEL_PORT = _port("model", "Модель", "model")

BLOCKS: dict[str, BlockDef] = {
    "file_source": BlockDef(
        type="file_source",
        label="Файл-датасет",
        category="Источники данных",
        description="Чтение загруженного датасета CSV или Parquet из хранилища данных.",
        inputs=[],
        outputs=[_port("out", "Данные", "table")],
        fields=[_field("dataset_id", "Датасет", "dataset", "")],
        params_model=FileSourceParams,
    ),
    "sql_source": BlockDef(
        type="sql_source",
        label="SQL-запрос",
        category="Источники данных",
        description="Запрос к SQLite, DuckDB, PostgreSQL, MySQL, SQL Server, Oracle, ClickHouse или Snowflake. Результат сохраняется в Parquet.",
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
        description="Заполняет NULL средним, медианой, модой или константой. Для отдельных колонок можно задать правила.",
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
            _field(
                "rules",
                "Правила по колонкам",
                "textarea",
                "",
                placeholder="age = median\ncity = constant: Unknown\ncategory = mode",
            ),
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
    "one_hot_encode": BlockDef(
        type="one_hot_encode",
        label="One-hot кодирование",
        category="Подготовка данных",
        description="Кодирует категориальные колонки в бинарные признаки col__value. Значения сверх лимита и неизвестные категории игнорируются (нули). Укажите categories для фиксированной схемы и применения к новым данным.",
        inputs=[_port("in", "Данные", "table")],
        outputs=[_port("out", "Данные", "table")],
        fields=[
            _field("columns", "Колонки (через запятую)", "text", "", placeholder="region, segment"),
            _field("max_categories", "Макс. категорий на колонку", "number", 20),
            _field(
                "categories",
                "Категории (JSON, необязательно)",
                "json",
                "",
                placeholder='{"region": ["North", "South"], "segment": ["A", "B"]}',
            ),
        ],
        params_model=OneHotEncodeParams,
    ),
    "drop_duplicates": BlockDef(
        type="drop_duplicates",
        label="Удалить дубликаты",
        category="Подготовка данных",
        description="Удаляет повторяющиеся строки. Можно проверять только выбранные колонки.",
        inputs=[_port("in", "Данные", "table")],
        outputs=[_port("out", "Данные", "table")],
        fields=[
            _field("columns", "Колонки (через запятую; пусто = все)", "text", "", placeholder="id, email"),
            _field(
                "keep",
                "Какую строку оставить",
                "select",
                "first",
                options=[
                    {"value": "first", "label": "Первую"},
                    {"value": "last", "label": "Последнюю"},
                ],
            ),
        ],
        params_model=DropDuplicatesParams,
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
    "sort": BlockDef(
        type="sort",
        label="Сортировка",
        category="Совмещение и выборка",
        description="Сортирует строки по колонкам. Можно ограничить число строк.",
        inputs=[_port("in", "Данные", "table")],
        outputs=[_port("out", "Данные", "table")],
        fields=[
            _field("columns", "Колонки сортировки", "text", "", placeholder="order_date DESC, amount DESC"),
            _field("limit", "Лимит строк (0 = все)", "number", 0),
        ],
        params_model=SortParams,
    ),
    "rename": BlockDef(
        type="rename",
        label="Переименование и типы колонок",
        category="Подготовка данных",
        description="Переименовывает колонки и при необходимости приводит их типы. Формат: old_name = new_name и column = type.",
        inputs=[_port("in", "Данные", "table")],
        outputs=[_port("out", "Данные", "table")],
        fields=[
            _field("mappings", "Переименования", "textarea", "", placeholder="amount = total_amount\nregion = customer_region"),
            _field(
                "casts",
                "Приведение типов",
                "textarea",
                "",
                placeholder="age = int\namount = float\ndate = datetime",
            ),
        ],
        params_model=RenameParams,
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
    "cross_validate": BlockDef(
        type="cross_validate",
        label="Cross-validation",
        category="Модели и оценка",
        description="Считает метрики cross-validation (mean/std), обучает модель на всех данных и сохраняет метрики в метаданные модели.",
        inputs=[_port("train", "Данные", "table")],
        outputs=[_port("model", "Модель", "model")],
        fields=[
            _field("model_type", "Модель", "select", "random_forest_classifier", options=MODEL_OPTIONS),
            _field("target", "Целевая колонка", "text", "", placeholder="churn"),
            _field("features", "Признаки (через запятую; пусто = все числовые)", "text", "", placeholder="age, total_amount"),
            _field("hyperparams", "Гиперпараметры (JSON)", "json", "{}", placeholder='{"n_estimators": 100}'),
            _field("cv", "Число фолдов CV (2–10)", "number", 5),
            _field("seed", "Seed", "number", 42),
        ],
        params_model=CrossValidateParams,
    ),
    "tune_model": BlockDef(
        type="tune_model",
        label="Подбор гиперпараметров",
        category="Модели и оценка",
        description="Grid или random search по сетке гиперпараметров с CV, выбор лучшей модели и отчётом (best params, scores, n_iter, elapsed).",
        inputs=[_port("train", "Данные", "table")],
        outputs=[_port("model", "Модель", "model")],
        fields=[
            _field(
                "method",
                "Метод поиска",
                "select",
                "grid",
                options=[
                    {"value": "grid", "label": "Grid search"},
                    {"value": "random", "label": "Random search"},
                ],
            ),
            _field("model_type", "Модель", "select", "random_forest_classifier", options=MODEL_OPTIONS),
            _field("target", "Целевая колонка", "text", "", placeholder="churn"),
            _field("features", "Признаки (через запятую; пусто = все числовые)", "text", "", placeholder="age, total_amount"),
            _field("hyperparams", "Базовые гиперпараметры (JSON)", "json", "{}", placeholder='{"max_iter": 500}'),
            _field("param_grid", "Сетка параметров (JSON)", "json", "{}", placeholder='{"C": [0.1, 1.0], "max_iter": [200, 500]}'),
            _field("cv", "Число фолдов CV (2–10)", "number", 5),
            _field("n_iter", "Итераций random search", "number", 10),
            _field(
                "scoring",
                "Метрика",
                "select",
                "auto",
                options=[
                    {"value": "auto", "label": "Авто"},
                    {"value": "accuracy", "label": "Accuracy"},
                    {"value": "f1", "label": "F1"},
                    {"value": "roc_auc", "label": "ROC-AUC"},
                    {"value": "r2", "label": "R²"},
                    {"value": "rmse", "label": "RMSE"},
                    {"value": "mae", "label": "MAE"},
                ],
            ),
            _field("max_seconds", "Лимит времени, сек (0 = без лимита)", "number", 0),
            _field("seed", "Seed", "number", 42),
        ],
        params_model=TuneModelParams,
    ),
    "metamodel": BlockDef(
        type="metamodel",
        label="Метамодель (ансамбль)",
        category="Модели и оценка",
        description="Обучает ансамбль из нескольких моделей: stacking (метамодель поверх предсказаний базовых моделей) или voting (голосование/усреднение). Базовые модели используют параметры по умолчанию.",
        inputs=[_port("train", "Train", "table")],
        outputs=[_port("model", "Модель", "model")],
        fields=[
            _field(
                "ensemble",
                "Тип ансамбля",
                "select",
                "stacking",
                options=[
                    {"value": "stacking", "label": "Stacking (метамодель)"},
                    {"value": "voting", "label": "Voting (голосование/усреднение)"},
                ],
            ),
            _field("base_models", "Базовые модели (минимум 2)", "model_types", "", options=MODEL_OPTIONS),
            _field("meta_model", "Метамодель (для stacking)", "select", "logistic_regression", options=MODEL_OPTIONS),
            _field(
                "voting",
                "Стратегия voting (классификация)",
                "select",
                "auto",
                options=[
                    {"value": "auto", "label": "Авто (soft, если все дают вероятности, иначе hard)"},
                    {"value": "soft", "label": "Soft (усреднение вероятностей)"},
                    {"value": "hard", "label": "Hard (голосование классов)"},
                ],
            ),
            _field("target", "Целевая колонка", "text", "", placeholder="churn"),
            _field("features", "Признаки (через запятую; пусто = все числовые)", "text", "", placeholder="age, total_amount"),
            _field("meta_hyperparams", "Гиперпараметры метамодели (JSON)", "json", "{}", placeholder='{"C": 1.0}'),
            _field("cv", "CV-фолды для stacking (2–20)", "number", 3),
            _field("seed", "Seed", "number", 42),
        ],
        params_model=MetaModelParams,
    ),
    "finetune": BlockDef(
        type="finetune",
        label="Дообучение модели",
        category="Модели и оценка",
        description="Дообучает модель на новых данных: partial_fit (SGD, MLP, Naive Bayes), warm_start (модели с warm_start) или переобучение с теми же параметрами. Признаки и target берутся из модели.",
        inputs=[_port("model", "Модель", "model"), _port("train", "Новые данные", "table")],
        outputs=[_port("model", "Модель", "model")],
        fields=[
            _field(
                "mode",
                "Режим",
                "select",
                "partial_fit",
                options=[
                    {"value": "partial_fit", "label": "Продолжить обучение (partial_fit)"},
                    {"value": "warm_start", "label": "Продолжить обучение (warm_start)"},
                    {"value": "refit", "label": "Переобучить с теми же параметрами"},
                ],
            ),
            _field("batch_size", "Размер порции для partial_fit (0 = весь набор)", "number", 0),
            _field("epochs", "Эпох partial_fit (1–100)", "number", 1),
        ],
        params_model=FinetuneParams,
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
        description="Применяет модель к таблице и добавляет предсказание. Результат сохраняется в Parquet узла, при необходимости дублируется в SQLite.",
        inputs=[_port("model", "Модель", "model"), _port("data", "Данные", "table")],
        outputs=[_port("out", "Предсказания", "table")],
        fields=[
            _field("prediction_column", "Колонка предсказания", "text", "prediction"),
            _field("sqlite_path", "Дополнительно сохранить в SQLite (путь, необязательно)", "text", ""),
            _field("sqlite_table", "Таблица SQLite", "text", "predictions"),
        ],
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


def dataset_relation_sql(path: str, fmt: str) -> str:
    normalized = str(fmt or "").strip().lower()
    if normalized in ("parquet", "pq"):
        return f"read_parquet({sql_literal(str(path))})"
    if normalized in ("csv", "tsv", "txt"):
        return f"read_csv_auto({sql_literal(str(path))})"
    raise ValueError(f"Неподдерживаемый формат датасета: {fmt}")


def inspect_dataset_file(path: str, fmt: str) -> tuple[list[dict[str, str]], int]:
    con = duckdb.connect()
    try:
        rel = dataset_relation_sql(path, fmt)
        desc = con.sql(f"DESCRIBE SELECT * FROM {rel}").fetchall()
        columns = [{"name": str(row[0]), "type": str(row[1])} for row in desc]
        if not columns:
            raise ValueError("Датасет не содержит колонок")
        total = int(con.sql(f"SELECT COUNT(*) FROM {rel}").fetchall()[0][0])
        return columns, total
    except duckdb.Error as exc:
        message = str(exc).strip().splitlines()[0][:300]
        raise ValueError(f"Не удалось прочитать датасет: {message}") from exc
    finally:
        con.close()


def query_dataset_rows(path: str, fmt: str, limit: int) -> list[list[Any]]:
    con = duckdb.connect()
    try:
        rel = dataset_relation_sql(path, fmt)
        rows = con.sql(f"SELECT * FROM {rel} LIMIT {int(limit)}").fetchall()
        return [list(row) for row in rows]
    except duckdb.Error as exc:
        message = str(exc).strip().splitlines()[0][:300]
        raise ValueError(f"Не удалось прочитать датасет: {message}") from exc
    finally:
        con.close()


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
    def _reject_constant(token: str) -> Any:
        raise BlockError(f"hyperparams: недопустимое числовое значение {token}")

    try:
        value = json.loads(raw, parse_constant=_reject_constant)
    except json.JSONDecodeError as e:
        raise BlockError(f"hyperparams: некорректный JSON ({e.msg})")
    except ValueError as e:
        raise BlockError(str(e))
    if not isinstance(value, dict):
        raise BlockError("hyperparams: ожидается JSON-объект")
    for key, item in value.items():
        if not isinstance(key, str) or not key.isidentifier() or keyword.iskeyword(key):
            raise BlockError(f"hyperparams: некорректное имя параметра: {key}")
        if isinstance(item, float) and not (item == item and abs(item) != float("inf")):
            raise BlockError(f"hyperparams: недопустимое значение параметра {key}")
    return value


def is_numeric_type(t: str) -> bool:
    u = (t or "").strip().upper()
    if "[" in u or "]" in u:
        return False
    base = u.split("(", 1)[0].strip()
    if base.startswith("INTERVAL"):
        return False
    return any(
        base.startswith(p)
        for p in (
            "TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "UTINYINT", "USMALLINT",
            "UINTEGER", "UBIGINT", "UHUGEINT", "FLOAT", "DOUBLE", "REAL", "DECIMAL", "NUMERIC",
            "INT", "BOOL",
        )
    )


_SENSITIVE_OPTION_MARKERS = (
    "password",
    "passwd",
    "pwd",
    "passphrase",
    "pass",
    "secret",
    "token",
    "credential",
    "apikey",
    "privatekey",
    "accesskey",
    "auth",
    "bearer",
    "cookie",
    "sessionkey",
)


def _normalize_option_key(key: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(key).lower())


def _is_sensitive_option_key(key: Any) -> bool:
    normalized = _normalize_option_key(key)
    return any(marker in normalized for marker in _SENSITIVE_OPTION_MARKERS)


def _find_sensitive_option_key(value: Any, path: str = "") -> str | None:
    if isinstance(value, dict):
        for key, item in value.items():
            name = str(key)
            full_path = f"{path}.{name}" if path else name
            if _is_sensitive_option_key(name):
                return full_path
            found = _find_sensitive_option_key(item, full_path)
            if found:
                return found
    elif isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            found = _find_sensitive_option_key(item, f"{path}[{idx}]")
            if found:
                return found
    return None


def _decode_options_object(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        value = raw
    else:
        text = str(raw or "").strip()
        if not text:
            return {}
        try:
            value = json.loads(text)
        except json.JSONDecodeError as e:
            raise BlockError(f"options: некорректный JSON ({e.msg})")
    if not isinstance(value, dict):
        raise BlockError("options: ожидается JSON-объект")
    return value


def parse_connection_options(raw: Any) -> dict[str, Any]:
    value = _decode_options_object(raw)
    result = {str(k): v for k, v in value.items()}
    sensitive = _find_sensitive_option_key(result)
    if sensitive:
        raise BlockError(
            f"options: ключ «{sensitive}» похож на секрет; пароли и токены задавайте через password_env"
        )
    return result


def _sanitize_option_value(value: Any) -> Any:
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            if _is_sensitive_option_key(k):
                continue
            item = _sanitize_option_value(v)
            if isinstance(item, (dict, list)) and not item:
                continue
            cleaned[str(k)] = item
        return cleaned
    if isinstance(value, (list, tuple)):
        items = [_sanitize_option_value(item) for item in value]
        return [item for item in items if not (isinstance(item, (dict, list)) and not item)]
    return value


def safe_connection_options_dict(raw: Any) -> dict[str, Any]:
    """Return legacy-safe options without secret-like keys (any nesting depth)."""
    if not raw:
        return {}
    if isinstance(raw, dict):
        value: Any = raw
    else:
        try:
            value = json.loads(str(raw))
        except (json.JSONDecodeError, TypeError, ValueError):
            return {}
    if not isinstance(value, dict):
        return {}
    return _sanitize_option_value(value)


def validate_password_env(value: str | None) -> str | None:
    if value is not None and not isinstance(value, str):
        raise BlockError("password_env должен быть строкой или null")
    name = (value or "").strip()
    if not name:
        return None
    if not re.fullmatch(r"MLSTUDIO_[A-Z0-9_]+", name):
        raise BlockError(
            "password_env должен начинаться с MLSTUDIO_ и содержать только A-Z, 0-9 и _"
        )
    return name


def safe_password_env(value: Any) -> str | None:
    try:
        return validate_password_env(value)
    except BlockError:
        return None


def validate_connection_port(value: Any) -> int | None:
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        raise BlockError("port должен быть целым числом от 1 до 65535")
    if isinstance(value, int):
        port = value
    elif isinstance(value, float):
        if not value.is_integer():
            raise BlockError("port должен быть целым числом от 1 до 65535")
        port = int(value)
    elif isinstance(value, str):
        text = value.strip()
        if not re.fullmatch(r"[0-9]+", text):
            raise BlockError("port должен быть целым числом от 1 до 65535")
        port = int(text)
    else:
        raise BlockError("port должен быть целым числом от 1 до 65535")
    if not (1 <= port <= 65535):
        raise BlockError("port должен быть от 1 до 65535")
    return port


def connection_options_json(raw: Any) -> str | None:
    options = parse_connection_options(raw)
    return json.dumps(options, ensure_ascii=False) if options else None


def safe_connection_options_json(raw: Any) -> str | None:
    """Return options JSON for export/compiler, dropping legacy secret-like keys."""
    cleaned = safe_connection_options_dict(raw)
    return json.dumps(cleaned, ensure_ascii=False) if cleaned else None


def ensure_local_db_path_allowed(
    kind: Any, database: Any, data_dir: str | Path | None = None
) -> None:
    """Reject local SQLite/DuckDB files pointing at the ML Studio application database."""
    if str(kind or "").strip().lower() not in ("sqlite", "duckdb"):
        return
    raw = str(database or "").strip()
    if not raw:
        return
    if data_dir is None:
        base = os.environ.get("MLSTUDIO_DATA_DIR")
        root = Path(base) if base else Path(__file__).resolve().parents[3] / "data"
    else:
        root = Path(data_dir)
    try:
        resolved = Path(raw).expanduser().resolve()
        resolved_root = root.expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        raise BlockError("Некорректный путь к файлу локальной БД")
    if resolved.parent == resolved_root and resolved.name in (
        "app.db",
        "app.db-wal",
        "app.db-shm",
        "app.db-journal",
    ):
        raise BlockError("Файл локальной БД не может указывать на внутреннюю базу ML Studio")


def db_engine_from_profile(profile: dict[str, Any], data_dir: str | Path | None = None):
    kind = normalize_db_kind(profile.get("kind"))
    database = profile.get("database")
    if not database:
        raise BlockError("Не указана база данных или путь к файлу")
    if kind in ("sqlite", "duckdb"):
        ensure_local_db_path_allowed(kind, database, data_dir)
        if not os.path.isfile(str(database)):
            raise BlockError(f"Файл базы данных не найден: {database}")
        if kind == "duckdb":
            return create_engine(
                "duckdb:///" + str(database),
                connect_args={"config": {"enable_external_access": False}},
            )
        return create_engine("sqlite:///" + str(database))
    options = safe_connection_options_dict(profile.get("options"))
    password_env = safe_password_env(profile.get("password_env"))
    password = os.environ.get(password_env or "", "")
    port = validate_connection_port(profile.get("port"))
    driver = DB_KINDS[kind]["driver"]
    if kind == "oracle":
        query = {str(k): str(v) for k, v in options.items()}
        oracle_db = None
        if "sid" in query and "service_name" not in query:
            oracle_db = query.pop("sid")
        elif "service_name" not in query:
            query["service_name"] = str(database)
        url = URL.create(
            driver,
            username=profile.get("username") or None,
            password=password or None,
            host=profile.get("host") or None,
            port=port,
            database=oracle_db,
            query=query,
        )
        return create_engine(url)
    if kind == "snowflake":
        query = {k: str(v) for k, v in options.items()}
        url = URL.create(
            driver,
            username=profile.get("username") or None,
            password=password or None,
            host=profile.get("host") or None,
            port=port,
            database=str(database),
            query=query,
        )
        return create_engine(url)
    url = URL.create(
        driver,
        username=profile.get("username") or None,
        password=password or None,
        host=profile.get("host") or None,
        port=port,
        database=str(database),
        query={k: str(v) for k, v in options.items()} or None,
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


def _normalize_db_type(raw: str) -> str:
    t = (raw or "").strip().upper()
    if "[" in t or "]" in t:
        return t
    if t.startswith("BOOL") or t == "BIT":
        return "BOOLEAN"
    if any(
        t.startswith(p)
        for p in (
            "TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "UTINYINT", "USMALLINT",
            "UINTEGER", "UBIGINT", "UHUGEINT", "INT", "DECIMAL", "NUMERIC", "NUMBER",
        )
    ) and "INTERVAL" not in t:
        return "BIGINT" if not any(t.startswith(p) for p in ("DECIMAL", "NUMERIC", "NUMBER")) else "DOUBLE"
    if any(t.startswith(p) for p in ("FLOAT", "DOUBLE", "REAL", "MONEY", "SMALLMONEY")):
        return "DOUBLE"
    if any(t.startswith(p) for p in ("DATE", "TIME", "DATETIME", "TIMESTAMP", "SMALLDATETIME")):
        return "TIMESTAMP"
    return "VARCHAR"


def _sqlite_map_type(raw: str) -> str | None:
    t = (raw or "").upper().split("(")[0].strip()
    if not t:
        return None
    mapping = {
        "INTEGER": "BIGINT",
        "INT": "BIGINT",
        "BIGINT": "BIGINT",
        "REAL": "DOUBLE",
        "FLOAT": "DOUBLE",
        "DOUBLE": "DOUBLE",
        "NUMERIC": "DOUBLE",
        "DECIMAL": "DOUBLE",
        "TEXT": "VARCHAR",
        "VARCHAR": "VARCHAR",
        "CHAR": "VARCHAR",
        "CLOB": "VARCHAR",
        "BLOB": "VARCHAR",
        "BOOLEAN": "BOOLEAN",
        "DATE": "TIMESTAMP",
        "DATETIME": "TIMESTAMP",
        "TIMESTAMP": "TIMESTAMP",
    }
    return mapping.get(t, _normalize_db_type(t))


def _sqlite_top_level_parts(text: str, separator: str) -> list[str]:
    parts: list[str] = []
    start = 0
    depth = 0
    quote: str | None = None
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == quote:
                if i + 1 < len(text) and text[i + 1] == quote:
                    i += 1
                else:
                    quote = None
        elif ch in ("'", '"', "`"):
            quote = ch
        elif ch == "[":
            quote = "]"
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch == separator and depth == 0:
            parts.append(text[start:i])
            start = i + 1
        i += 1
    parts.append(text[start:])
    return parts


_SQLITE_ALIAS_STOP_WORDS = {
    "and", "or", "not", "is", "in", "like", "glob", "regexp", "match", "between",
    "then", "else", "when", "case", "end", "cast", "as", "collate", "escape",
    "null", "true", "false", "asc", "desc", "over", "filter", "distinct", "all",
}


def _sqlite_strip_quotes(value: str) -> str:
    text = value.strip()
    if len(text) >= 2 and text[0] in ('"', "`", "[") and text[-1] in ('"', "`", "]"):
        return text[1:-1]
    return text


def _sqlite_find_matching_paren(text: str, start: int) -> int | None:
    depth = 0
    quote: str | None = None
    i = start
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == quote:
                if quote != "]" and i + 1 < len(text) and text[i + 1] == quote:
                    i += 1
                else:
                    quote = None
        elif ch in ("'", '"', "`"):
            quote = ch
        elif ch == "[":
            quote = "]"
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return None


def _sqlite_split_alias(item: str) -> tuple[str, str | None]:
    """Split SELECT item into expression and explicit/implicit alias."""
    text = item.strip()
    depth = 0
    quote: str | None = None
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == quote:
                if quote != "]" and i + 1 < len(text) and text[i + 1] == quote:
                    i += 1
                else:
                    quote = None
        elif ch in ("'", '"', "`"):
            quote = ch
        elif ch == "[":
            quote = "]"
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif depth == 0:
            if text[i : i + 2].upper() == "AS" and (i == 0 or text[i - 1].isspace() or text[i - 1] in ")"):
                after = i + 2
                if after >= len(text) or text[after].isspace() or text[after] == "(":
                    alias = text[after:].strip()
                    if alias:
                        return text[:i].strip(), _sqlite_strip_quotes(alias)
        i += 1
    implicit = re.match(r"^(.*\S)\s+([A-Za-z_][A-Za-z0-9_]*)$", text, re.S)
    if implicit:
        expr, alias = implicit.group(1).strip(), implicit.group(2)
        if alias.lower() not in _SQLITE_ALIAS_STOP_WORDS:
            if expr and expr[-1] not in "+-*/%<>=!,(":
                last_word = next((w for w in reversed(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", expr)) ), "")
                if last_word.lower() not in _SQLITE_ALIAS_STOP_WORDS:
                    return expr, alias
    return text, None


def _sqlite_select_items(query: str) -> list[tuple[str, str | None]]:
    depth = 0
    quote: str | None = None
    select_end: int | None = None
    from_start: int | None = None
    upper = query.upper()
    i = 0
    while i < len(query):
        ch = query[i]
        if quote:
            if ch == quote:
                if quote != "]" and i + 1 < len(query) and query[i + 1] == quote:
                    i += 1
                else:
                    quote = None
        elif ch in ("'", '"', "`"):
            quote = ch
        elif ch == "[":
            quote = "]"
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif depth == 0:
            if select_end is None and upper.startswith("SELECT", i) and (i == 0 or not (query[i - 1].isalnum() or query[i - 1] == "_")):
                after = i + 6
                if after >= len(query) or not (query[after].isalnum() or query[after] == "_"):
                    select_end = after
                    i = after
                    continue
            if select_end is not None and from_start is None and upper.startswith("FROM", i) and (i == 0 or not (query[i - 1].isalnum() or query[i - 1] == "_")):
                after = i + 4
                if after >= len(query) or not (query[after].isalnum() or query[after] == "_"):
                    from_start = i
                    break
        i += 1
    if select_end is None:
        return []
    body = query[select_end : from_start if from_start is not None else len(query)].strip()
    if re.match(r"^(DISTINCT|ALL)\b", body, re.I):
        body = re.sub(r"^(DISTINCT|ALL)\b", "", body, count=1, flags=re.I).strip()
    items: list[tuple[str, str | None]] = []
    for part in _sqlite_top_level_parts(body, ","):
        if not part.strip():
            continue
        items.append(_sqlite_split_alias(part.strip()))
    return items


def _sqlite_select_expressions(query: str) -> list[str]:
    return [expr for expr, _ in _sqlite_select_items(query)]


def _sqlite_expr_output_name(expr: str) -> str | None:
    text = expr.strip()
    if re.fullmatch(r"(?:[A-Za-z_][A-Za-z0-9_]*|\"[^\"]+\"|`[^`]+`|\[[^\]]+\])(?:\.(?:[A-Za-z_][A-Za-z0-9_]*|\"[^\"]+\"|`[^`]+`|\[[^\]]+\]))*", text):
        return _sqlite_strip_quotes(text.split(".")[-1])
    return None


def _sqlite_add_cte_types(query: str, column_types: dict[str, str]) -> None:
    text = query.lstrip()
    if not re.match(r"^WITH\b", text, re.I):
        return
    pos = 4
    m = re.match(r"\s+RECURSIVE\b", text[pos:], re.I)
    if m:
        pos += m.end()
    while pos < len(text):
        while pos < len(text) and text[pos].isspace():
            pos += 1
        name_match = re.match(r"(?:[A-Za-z_][A-Za-z0-9_]*|\"[^\"]+\"|`[^`]+`|\[[^\]]+\])", text[pos:])
        if not name_match:
            break
        pos += name_match.end()
        while pos < len(text) and text[pos].isspace():
            pos += 1
        explicit_cols: list[str] | None = None
        if pos < len(text) and text[pos] == "(":
            close_cols = _sqlite_find_matching_paren(text, pos)
            if close_cols is None:
                break
            explicit_cols = [
                _sqlite_strip_quotes(item.strip())
                for item in _sqlite_top_level_parts(text[pos + 1 : close_cols], ",")
                if item.strip()
            ]
            pos = close_cols + 1
        while pos < len(text) and text[pos].isspace():
            pos += 1
        if not re.match(r"^AS\b", text[pos:], re.I):
            break
        pos += 2
        while pos < len(text) and text[pos].isspace():
            pos += 1
        mat = re.match(r"^(?:NOT\s+)?MATERIALIZED\b", text[pos:], re.I)
        if mat:
            pos += mat.end()
            while pos < len(text) and text[pos].isspace():
                pos += 1
        if pos >= len(text) or text[pos] != "(":
            break
        close_sub = _sqlite_find_matching_paren(text, pos)
        if close_sub is None:
            break
        subquery = text[pos + 1 : close_sub]
        _sqlite_add_cte_types(subquery, column_types)
        sub_items = _sqlite_select_items(subquery)
        for idx, (expr, alias) in enumerate(sub_items):
            out_name = explicit_cols[idx] if explicit_cols and idx < len(explicit_cols) else (alias or _sqlite_expr_output_name(expr))
            if out_name:
                column_types[out_name.lower()] = _infer_sqlite_expr_type(expr, column_types)
        pos = close_sub + 1
        while pos < len(text) and text[pos].isspace():
            pos += 1
        if pos < len(text) and text[pos] == ",":
            pos += 1
            continue
        break


def _infer_sqlite_expr_type(expr: str, column_types: dict[str, str]) -> str:
    expr = (expr or "").strip()
    if not expr:
        return "VARCHAR"
    while expr.startswith("(") and expr.endswith(")"):
        depth = 0
        quote: str | None = None
        wraps_all = True
        for i, ch in enumerate(expr):
            if quote:
                if ch == quote:
                    quote = None
                continue
            if ch in ("'", '"', "`"):
                quote = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and i != len(expr) - 1:
                    wraps_all = False
                    break
        if not wraps_all:
            break
        expr = expr[1:-1].strip()

    cast = re.match(r"^CAST\s*\((.*)\s+AS\s+([^()]+)\)$", expr, re.I | re.S)
    if cast:
        return _sqlite_map_type(cast.group(2).strip()) or "VARCHAR"

    if re.match(r"^CASE\b", expr, re.I):
        then = re.search(r"\bTHEN\s+(.*?)(?=\bWHEN\b|\bELSE\b|\bEND\b)", expr, re.I | re.S)
        if then:
            return _infer_sqlite_expr_type(then.group(1), column_types)
        return "VARCHAR"

    # Top-level concatenation/arithmetic speaks for the result type.
    ops: list[str] = []
    pieces: list[str] = []
    start = 0
    depth = 0
    quote = None
    i = 0
    while i < len(expr):
        ch = expr[i]
        if quote:
            if ch == quote:
                if quote != "]" and i + 1 < len(expr) and expr[i + 1] == quote:
                    i += 1
                else:
                    quote = None
        elif ch in ("'", '"', "`"):
            quote = ch
        elif ch == "[":
            quote = "]"
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif depth == 0:
            if expr.startswith("||", i):
                pieces.append(expr[start:i].strip())
                ops.append("||")
                i += 2
                start = i
                continue
            if ch in "+-*/%":
                prev_non_space = next((c for c in reversed(expr[:i]) if not c.isspace()), "")
                if ch == "*" and i > 0 and expr[i - 1] == ".":
                    pass
                elif prev_non_space and prev_non_space not in "(,+-*/%<>=!":
                    pieces.append(expr[start:i].strip())
                    ops.append(ch)
                    start = i + 1
        i += 1
    if ops:
        pieces.append(expr[start:].strip())
        if "||" in ops:
            return "VARCHAR"
        if "/" in ops:
            return "DOUBLE"
        types = [_infer_sqlite_expr_type(p, column_types) for p in pieces]
        if any(t in ("DOUBLE", "TIMESTAMP") for t in types):
            return "DOUBLE"
        if all(t in ("BIGINT", "BOOLEAN") for t in types):
            return "BIGINT"
        return "DOUBLE"

    func = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*\((.*)\)$", expr, re.S)
    if func:
        name = func.group(1).lower()
        args = _sqlite_top_level_parts(func.group(2), ",")
        if name in ("count", "length", "instr", "unicode", "row_number", "rank", "dense_rank", "random"):
            return "BIGINT"
        if name in ("avg", "total", "julianday", "sin", "cos", "tan", "sqrt", "pow", "power", "log", "exp"):
            return "DOUBLE"
        if name == "sum":
            inner = _infer_sqlite_expr_type(args[0], column_types) if args else "DOUBLE"
            return "BIGINT" if inner in ("BIGINT", "BOOLEAN") else "DOUBLE"
        if name in ("min", "max", "coalesce", "ifnull", "nullif", "round", "abs"):
            inner = _infer_sqlite_expr_type(args[0], column_types) if args else "VARCHAR"
            return inner
        if name in ("typeof", "lower", "upper", "substr", "substring", "trim", "ltrim", "rtrim", "replace", "printf", "format", "hex", "quote", "group_concat", "strftime", "date", "time", "datetime"):
            return "VARCHAR"
        return "VARCHAR"

    if expr.startswith("'") and expr.endswith("'"):
        return "VARCHAR"
    if re.fullmatch(r"[+-]?\d+", expr):
        return "BIGINT"
    if re.fullmatch(r"[+-]?(?:\d+\.\d*|\.\d+|\d+[eE][+-]?\d+|\d+\.\d*[eE][+-]?\d+)", expr):
        return "DOUBLE"
    if re.search(r"\b(TRUE|FALSE)\b", expr, re.I):
        return "BOOLEAN"
    ident = _sqlite_strip_quotes(expr).split(".")[-1].strip().lower()
    return column_types.get(ident, "VARCHAR")


def _sqlite_query_schema(conn: Any, query: str) -> list[dict[str, str]] | None:
    try:
        conn.exec_driver_sql(f"CREATE TEMP VIEW __mlstudio_probe AS {query}")
        info = conn.exec_driver_sql("PRAGMA table_info(__mlstudio_probe)").fetchall()
        if not info:
            return None
        column_types: dict[str, str] = {}
        try:
            tables = conn.exec_driver_sql(
                "SELECT name FROM main.sqlite_master WHERE type IN ('table','view') "
                "UNION ALL SELECT name FROM temp.sqlite_master "
                "WHERE type IN ('table','view') AND name != '__mlstudio_probe'"
            ).fetchall()
            for (tname,) in tables:
                quoted_table = '"' + str(tname).replace('"', '""') + '"'
                tinfo = conn.exec_driver_sql(f"PRAGMA table_info({quoted_table})").fetchall()
                for col in tinfo:
                    mapped = _sqlite_map_type(str(col[2] or ""))
                    if not mapped:
                        continue
                    key = str(col[1]).lower()
                    prev = column_types.get(key)
                    if prev is None or (prev == "BIGINT" and mapped == "DOUBLE"):
                        column_types[key] = mapped
        except Exception:
            pass
        try:
            _sqlite_add_cte_types(query, column_types)
        except Exception:
            pass
        items = _sqlite_select_items(query)
        resolved: list[dict[str, str]] = []
        for idx, r in enumerate(info):
            mapped = _sqlite_map_type(str(r[2] or ""))
            if not mapped:
                expr = items[idx][0] if idx < len(items) else str(r[1])
                mapped = _infer_sqlite_expr_type(expr, column_types)
            resolved.append({"name": str(r[1]), "type": mapped or "VARCHAR"})
        return resolved
    except Exception:
        return None
    finally:
        try:
            conn.exec_driver_sql("DROP VIEW IF EXISTS temp.__mlstudio_probe")
        except Exception:
            pass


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


ROWS_MODES = ("all", "first", "range", "filter")


def edge_rows_spec(edge: Any) -> dict[str, Any]:
    if isinstance(edge, dict):
        get = edge.get
    else:
        def get(key: str, default: Any = None) -> Any:
            return getattr(edge, key, default)
    mode = str(get("rows_mode", None) or "all").strip().lower()
    raw_limit = get("row_limit", None)
    try:
        limit = None if raw_limit in (None, "") else int(raw_limit)
    except (TypeError, ValueError):
        limit = -1
    try:
        offset = int(get("row_offset", 0) or 0)
    except (TypeError, ValueError):
        offset = -1
    return {
        "mode": mode,
        "limit": limit,
        "offset": offset,
        "filter": str(get("row_filter", "") or "").strip(),
    }


def edge_rows_error(rows: dict[str, Any]) -> str | None:
    mode = rows.get("mode")
    if mode not in ROWS_MODES:
        return f"Неизвестный режим строк: {mode}"
    limit = rows.get("limit")
    offset = rows.get("offset", 0)
    flt = (rows.get("filter") or "").strip()
    if offset < 0:
        return "Смещение строк не может быть отрицательным"
    if limit is not None and limit <= 0:
        return "Укажите положительное число строк"
    if mode == "all" and (limit is not None or offset != 0 or flt):
        return "Для режима «Все строки» не задавайте лимит, смещение или фильтр"
    if mode in ("first", "range") and limit is None:
        return "Укажите положительное число строк"
    if mode == "first" and offset:
        return "Смещение доступно только для режима range"
    if mode == "filter" and not flt:
        return "Укажите SQL-условие для фильтра строк"
    if mode == "filter" and (limit is not None or offset != 0):
        return "В режиме фильтра нельзя задавать лимит и смещение"
    return None


def model_supports_proba(model_type: str, hyperparams: dict[str, Any] | None = None) -> bool:
    info = MODEL_TYPES.get(model_type)
    if not info or info.get("task") != "classification":
        return False
    merged = dict(info.get("defaults", {}))
    merged.update(hyperparams or {})
    if model_type == "svc":
        return bool(merged.get("probability"))
    if model_type == "sgd_classifier":
        return str(merged.get("loss", "log_loss")) in ("log_loss", "modified_huber")
    module = importlib.import_module("sklearn." + info["module"])
    estimator_cls = getattr(module, info["cls"])
    return callable(getattr(estimator_cls, "predict_proba", None))


def model_supports_partial_fit(model_type: str) -> bool:
    info = MODEL_TYPES.get(model_type or "")
    if not info:
        return False
    module = importlib.import_module("sklearn." + info["module"])
    cls = getattr(module, info["cls"])
    return callable(getattr(cls, "partial_fit", None))


def model_supports_warm_start(model_type: str) -> bool:
    info = MODEL_TYPES.get(model_type or "")
    if not info:
        return False
    module = importlib.import_module("sklearn." + info["module"])
    cls = getattr(module, info["cls"])
    try:
        return "warm_start" in cls().get_params(deep=False)
    except Exception:
        return False


def _validated_model_hyperparams(model_type: str, raw: str) -> tuple[dict[str, Any], dict[str, Any]]:
    info = MODEL_TYPES.get(model_type)
    if not info:
        raise BlockError(f"Неизвестная модель: {model_type}")
    hyperparams = parse_hyperparams(raw or "{}")
    merged = dict(info.get("defaults", {}))
    merged.update(hyperparams)
    if hyperparams:
        module = importlib.import_module("sklearn." + info["module"])
        estimator_cls = getattr(module, info["cls"])
        allowed = set(estimator_cls().get_params(deep=False))
        unknown = [key for key in hyperparams if key not in allowed]
        if unknown:
            raise BlockError(f"Неизвестные гиперпараметры для {info['label']}: " + ", ".join(unknown))
    return hyperparams, merged


def _training_column_spec(
    schema: list[dict[str, str]],
    target_raw: str | None,
    features_raw: str | None,
    task: str,
) -> tuple[str, str, list[str]]:
    target = (target_raw or "").strip()
    if not target:
        raise BlockError("Укажите целевую колонку")
    target_type = _col_type(schema, target)
    if target_type is None:
        raise BlockError(f"Целевая колонка не найдена: {target}")
    if task == "regression" and not is_numeric_type(target_type):
        raise BlockError(f"Для регрессии target должен быть числовым, а не {target_type}")
    features = split_csv(features_raw or "")
    if features:
        if target in features:
            raise BlockError(f"Признак не может совпадать с целевой колонкой: {target}")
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
    return target, target_type, features


def edge_sql(base_sql: str, columns: list[str] | None, rows: dict[str, Any]) -> str:
    """Apply edge row selection and column projection. Filters run before projection."""
    inner = base_sql
    mode = rows.get("mode") or "all"
    flt = (rows.get("filter") or "").strip()
    if mode == "filter" and flt:
        inner = f"(SELECT * FROM {inner} WHERE ({flt}))"
    if mode == "first" and rows.get("limit") is not None:
        inner = f"(SELECT * FROM {inner} LIMIT {int(rows['limit'])})"
    elif mode == "range" and rows.get("limit") is not None:
        inner = f"(SELECT * FROM {inner} LIMIT {int(rows['limit'])} OFFSET {int(rows.get('offset') or 0)})"
    elif int(rows.get("offset") or 0) > 0:
        inner = f"(SELECT * FROM {inner} LIMIT 9223372036854775807 OFFSET {int(rows['offset'])})"
    projection = ", ".join(quote_ident(c) for c in columns) if columns else "*"
    return f"(SELECT {projection} FROM {inner})"


def parse_renames(value: str) -> dict[str, str]:
    mappings: dict[str, str] = {}
    for raw_line in (value or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if "=" not in line:
            raise BlockError(f"Переименование должно быть в формате old = new: {line}")
        old, new = line.split("=", 1)
        old = old.strip()
        new = new.strip()
        if not old or not new:
            raise BlockError(f"Пустое переименование: {line}")
        if old in mappings:
            raise BlockError(f"Колонка указана повторно: {old}")
        mappings[old] = new
    if not mappings:
        raise BlockError("Укажите хотя бы одно переименование")
    return mappings


def _load_json_object(raw: str, prefix: str) -> dict[str, Any]:
    text = (raw or "").strip()
    if not text:
        return {}

    def _reject_constant(token: str) -> Any:
        raise BlockError(f"{prefix}: недопустимое числовое значение {token}")

    try:
        value = json.loads(text, parse_constant=_reject_constant)
    except json.JSONDecodeError as e:
        raise BlockError(f"{prefix}: некорректный JSON ({e.msg})")
    except ValueError as e:
        raise BlockError(str(e))
    if not isinstance(value, dict):
        raise BlockError(f"{prefix}: ожидается JSON-объект")
    return value


def _one_hot_label(value: Any) -> str:
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, float):
        if not math.isfinite(value):
            raise BlockError("categories: недопустимое числовое значение")
        if value.is_integer():
            return str(int(value))
        return str(value)
    return str(value)


def parse_one_hot_categories(raw: str, columns: list[str] | None = None) -> dict[str, list[str]]:
    text = (raw or "").strip()
    if not text:
        return {}
    data = _load_json_object(text, "categories")
    result: dict[str, list[str]] = {}
    for key, values in data.items():
        if not isinstance(key, str) or not key.strip():
            raise BlockError("categories: некорректное имя колонки")
        col = key.strip()
        if columns is not None and col not in columns:
            raise BlockError(f"categories: колонка не входит в columns: {col}")
        if not isinstance(values, list):
            raise BlockError(f"categories: для колонки {col} ожидается список значений")
        labels: list[str] = []
        for item in values:
            if item is None or isinstance(item, (dict, list)):
                raise BlockError(f"categories: недопустимое значение для колонки {col}")
            label = _one_hot_label(item)
            if label in labels:
                raise BlockError(f"categories: повторяется значение {label} для колонки {col}")
            labels.append(label)
        result[col] = labels
    if result and columns is not None:
        missing = [col for col in columns if col not in result]
        if missing:
            raise BlockError("categories: укажите категории для всех колонок: " + ", ".join(missing))
    return result


def _split_fill_spec(spec: str, col: str) -> tuple[str, str]:
    raw = spec.strip()
    low = raw.lower()
    if low in ("mean", "median", "mode"):
        return low, ""
    if low == "constant":
        raise BlockError(f"Для колонки {col} укажите значение: {col} = constant: <значение>")
    if low.startswith("constant"):
        rest = raw[len("constant"):].strip()
        if rest[:1] in (":", "="):
            rest = rest[1:].strip()
        if rest.startswith("(") and rest.endswith(")"):
            rest = rest[1:-1].strip()
        if not rest:
            raise BlockError(f"Для колонки {col} укажите значение: {col} = constant: <значение>")
        return "constant", rest
    raise BlockError(f"Неизвестная стратегия заполнения для {col}: {spec}")


def _validate_fill_rule(
    col: str,
    strategy: str,
    value: str,
    schema: list[dict[str, str]] | None,
) -> tuple[str, str]:
    if strategy not in ("mean", "median", "mode", "constant"):
        raise BlockError(f"Неизвестная стратегия заполнения для {col}: {strategy}")
    if schema is not None:
        col_type = _col_type(schema, col)
        if col_type is None:
            raise BlockError(f"Колонка не найдена: {col}")
        if strategy in ("mean", "median") and not is_numeric_type(col_type):
            raise BlockError(f"Стратегия {strategy} требует числовую колонку: {col} ({col_type})")
    if strategy == "constant" and value == "":
        raise BlockError(f"Для колонки {col} укажите значение константы")
    return strategy, value


def parse_fill_rules(raw: str, schema: list[dict[str, str]] | None = None) -> dict[str, tuple[str, str]]:
    text = (raw or "").strip()
    if not text:
        return {}
    result: dict[str, tuple[str, str]] = {}
    if text.startswith("{"):
        data = _load_json_object(text, "rules")
        for key, spec in data.items():
            if not isinstance(key, str) or not key.strip():
                raise BlockError("rules: некорректное имя колонки")
            col = key.strip()
            if isinstance(spec, dict):
                strategy = str(spec.get("strategy") or "").strip().lower()
                value = "" if spec.get("value") is None else str(spec.get("value"))
            else:
                strategy, value = _split_fill_spec(str(spec), col)
            result[col] = _validate_fill_rule(col, strategy, value, schema)
        return result
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if "=" not in line:
            raise BlockError(f"Правило заполнения должно быть в формате column = strategy: {line}")
        col, spec = line.split("=", 1)
        col = col.strip()
        if not col:
            raise BlockError(f"Пустое имя колонки в правиле: {line}")
        if col in result:
            raise BlockError(f"Колонка указана в правилах повторно: {col}")
        strategy, value = _split_fill_spec(spec, col)
        result[col] = _validate_fill_rule(col, strategy, value, schema)
    return result


_CAST_TYPES = {
    "int": "BIGINT",
    "integer": "BIGINT",
    "bigint": "BIGINT",
    "int64": "BIGINT",
    "smallint": "SMALLINT",
    "float": "DOUBLE",
    "double": "DOUBLE",
    "float64": "DOUBLE",
    "real": "REAL",
    "numeric": "DOUBLE",
    "decimal": "DOUBLE",
    "str": "VARCHAR",
    "string": "VARCHAR",
    "varchar": "VARCHAR",
    "text": "VARCHAR",
    "bool": "BOOLEAN",
    "boolean": "BOOLEAN",
    "datetime": "TIMESTAMP",
    "timestamp": "TIMESTAMP",
    "date": "DATE",
}


def parse_casts(raw: str, schema: list[dict[str, str]] | None = None) -> dict[str, str]:
    text = (raw or "").strip()
    if not text:
        return {}
    raw_map: dict[str, str] = {}
    if text.startswith("{"):
        data = _load_json_object(text, "casts")
        for key, value in data.items():
            if not isinstance(key, str) or not key.strip():
                raise BlockError("casts: некорректное имя колонки")
            if not isinstance(value, str):
                raise BlockError(f"casts: для колонки {key} ожидается тип строкой")
            raw_map[key.strip()] = value.strip()
    else:
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if "=" not in line:
                raise BlockError(f"Приведение типа должно быть в формате column = type: {line}")
            col, typ = line.split("=", 1)
            col = col.strip()
            typ = typ.strip()
            if not col or not typ:
                raise BlockError(f"Пустое приведение типа: {line}")
            if col in raw_map:
                raise BlockError(f"Колонка указана для приведения типа повторно: {col}")
            raw_map[col] = typ
    result: dict[str, str] = {}
    for col, typ in raw_map.items():
        if schema is not None and _col_type(schema, col) is None:
            raise BlockError(f"Колонка не найдена для приведения типа: {col}")
        sql_type = _CAST_TYPES.get(typ.strip().lower())
        if not sql_type:
            raise BlockError(
                f"Неизвестный тип приведения для {col}: {typ}. "
                "Допустимо: int, float, str, bool, datetime, date"
            )
        result[col] = sql_type
    return result


_CLASSIFICATION_SCORING = {
    "auto": ("accuracy", "accuracy", False),
    "accuracy": ("accuracy", "accuracy", False),
    "f1": ("f1", "f1_weighted", False),
    "f1_weighted": ("f1_weighted", "f1_weighted", False),
    "f1_macro": ("f1_macro", "f1_macro", False),
    "precision": ("precision", "precision_weighted", False),
    "recall": ("recall", "recall_weighted", False),
    "roc_auc": ("roc_auc", "roc_auc", False),
}

_REGRESSION_SCORING = {
    "auto": ("r2", "r2", False),
    "r2": ("r2", "r2", False),
    "rmse": ("rmse", "neg_root_mean_squared_error", True),
    "mae": ("mae", "neg_mean_absolute_error", True),
}


def resolve_tune_scoring(scoring: str, task: str) -> tuple[str, str, bool]:
    raw = (scoring or "auto").strip().lower()
    table = _CLASSIFICATION_SCORING if task == "classification" else _REGRESSION_SCORING
    if raw not in table:
        allowed = ", ".join(["auto"] + sorted(k for k in table if k != "auto"))
        raise BlockError(f"Неизвестная метрика scoring для задачи {task}: {scoring}. Допустимо: {allowed}")
    return table[raw]


def parse_param_grid(raw: str) -> dict[str, list[Any]]:
    data = _load_json_object(raw, "param_grid")
    if not data:
        raise BlockError("param_grid: укажите хотя бы один параметр")
    result: dict[str, list[Any]] = {}
    for key, values in data.items():
        if not isinstance(key, str) or not key.isidentifier() or keyword.iskeyword(key):
            raise BlockError(f"param_grid: некорректное имя параметра: {key}")
        seq = values if isinstance(values, list) else [values]
        if not seq:
            raise BlockError(f"param_grid: пустой список значений для {key}")
        cleaned: list[Any] = []
        for item in seq:
            if isinstance(item, (dict, list)):
                raise BlockError(f"param_grid: значение {key} должно быть скаляром")
            if isinstance(item, float) and not math.isfinite(item):
                raise BlockError(f"param_grid: недопустимое значение параметра {key}")
            cleaned.append(item)
        result[key] = cleaned
    return result


def validate_tune_grid(model_type: str, raw: str) -> dict[str, list[Any]]:
    grid = parse_param_grid(raw)
    info = MODEL_TYPES.get(model_type)
    if not info:
        raise BlockError(f"Неизвестная модель: {model_type}")
    module = importlib.import_module("sklearn." + info["module"])
    estimator_cls = getattr(module, info["cls"])
    allowed = set(estimator_cls().get_params(deep=False))
    unknown = [key for key in grid if key not in allowed]
    if unknown:
        raise BlockError(f"Неизвестные гиперпараметры для {info['label']}: " + ", ".join(unknown))
    return grid


def build_tune_candidates(params: dict[str, Any], model_type: str) -> list[dict[str, Any]]:
    grid = validate_tune_grid(model_type, params.get("param_grid") or "{}")
    method = str(params.get("method") or "grid").strip().lower()
    if method not in ("grid", "random"):
        raise BlockError(f"Неизвестный метод подбора: {method}")
    keys = list(grid)
    total = 1
    for key in keys:
        total *= len(grid[key])
        if total > 1000:
            raise BlockError("Слишком много комбинаций параметров (максимум 1000)")
    combos = [dict(zip(keys, values)) for values in itertools.product(*(grid[k] for k in keys))]
    if method == "random":
        n_iter = int(params.get("n_iter") or 10)
        if n_iter < 1:
            raise BlockError("n_iter должен быть не меньше 1")
        rng = random.Random(int(params.get("seed") or 0))
        rng.shuffle(combos)
        combos = combos[:n_iter]
    return combos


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
        schema = (input_schemas or {}).get("in") or []
        schema_arg = schema if input_schemas and "in" in input_schemas else None
        rules = parse_fill_rules(params.get("rules") or "", schema_arg)
        global_cols = split_csv(params.get("columns") or "")
        strategy = str(params.get("strategy") or "mean").strip().lower()
        value = str(params.get("value") or "")
        if not rules and not global_cols:
            raise BlockError("Укажите колонки или правила для заполнения")
        targets: list[tuple[str, str, str]] = []
        for col, (rule_strategy, rule_value) in rules.items():
            targets.append((col, rule_strategy, rule_value))
        for col in global_cols:
            if col in rules:
                continue
            if schema_arg is not None and _col_type(schema_arg, col) is None:
                raise BlockError(f"Колонка не найдена: {col}")
            if strategy not in ("mean", "median", "mode", "constant"):
                raise BlockError(f"Неизвестная стратегия: {strategy}")
            if strategy in ("mean", "median") and schema_arg is not None:
                col_type = _col_type(schema_arg, col)
                if col_type is not None and not is_numeric_type(col_type):
                    raise BlockError(f"Стратегия {strategy} требует числовую колонку: {col} ({col_type})")
            targets.append((col, strategy, value))
        if not targets:
            raise BlockError("Укажите колонки или правила для заполнения")
        replacements = []
        seen: set[str] = set()
        for col, col_strategy, col_value in targets:
            if col in seen:
                raise BlockError(f"Колонка указана повторно: {col}")
            seen.add(col)
            qc = q(col)
            if col_strategy == "constant":
                col_type = _col_type(schema, col) if schema else None
                if col_type is not None and not is_numeric_type(col_type):
                    literal = "'" + str(col_value).replace("'", "''") + "'"
                else:
                    literal = sql_literal(col_value)
                expr = f"COALESCE({qc}, {literal})"
            elif col_strategy in ("mean", "median", "mode"):
                func = {"mean": "avg", "median": "median", "mode": "mode"}[col_strategy]
                expr = f"COALESCE({qc}, (SELECT {func}({qc}) FROM {rel['in']}))"
            else:
                raise BlockError(f"Неизвестная стратегия: {col_strategy}")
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
        if input_schemas and "left" in input_schemas and "right" in input_schemas:
            left_names = [c["name"] for c in input_schemas["left"]]
            right_names = [c["name"] for c in input_schemas["right"]]
            same_name_keys = set(left_on) & set(right_on) & set(left_names) & set(right_names)
            left_parts = []
            for name in left_names:
                if name in same_name_keys:
                    left_parts.append(f"COALESCE(l.{q(name)}, r.{q(name)}) AS {q(name)}")
                else:
                    left_parts.append(f"l.{q(name)}")
            right_parts = [f"r.{q(name)}" for name in right_names if name not in same_name_keys]
            return {
                "out": f"SELECT {', '.join(left_parts + right_parts)} FROM {rel['left']} AS l {join_kw} {rel['right']} AS r ON {cond}"
            }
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
    if block_type == "sort":
        columns = (params.get("columns") or "").strip()
        if not columns:
            raise BlockError("Укажите колонки сортировки")
        limit = int(params.get("limit") or 0)
        if limit < 0:
            raise BlockError("Лимит строк не может быть отрицательным")
        sql = f"SELECT * FROM {rel['in']} ORDER BY {columns}"
        if limit:
            sql += f" LIMIT {limit}"
        return {"out": sql}
    if block_type in ("rename",):
        mappings = parse_renames(params.get("mappings") or "") if (params.get("mappings") or "").strip() else {}
        raw_casts = (params.get("casts") or "").strip()
        schema = (input_schemas or {}).get("in") or []
        if not mappings and not raw_casts:
            raise BlockError("Укажите хотя бы одно переименование или приведение типа")
        if not schema:
            raise BlockError("Нет схемы входных данных")
        names = [c["name"] for c in schema]
        for old in mappings:
            if old not in names:
                raise BlockError(f"Колонка не найдена: {old}")
        new_names = [mappings.get(name, name) for name in names]
        duplicates = sorted({n for n in new_names if new_names.count(n) > 1})
        if duplicates:
            raise BlockError("Итоговые имена колонок совпадают: " + ", ".join(duplicates))
        parsed_casts = parse_casts(raw_casts, None)
        cast_by_orig: dict[str, str] = {}
        renamed_to_orig = {mappings.get(name, name): name for name in names}
        for key, sql_type in parsed_casts.items():
            if key in names:
                orig = key
            elif key in renamed_to_orig:
                orig = renamed_to_orig[key]
            else:
                raise BlockError(f"Колонка не найдена для приведения типа: {key}")
            if orig in cast_by_orig:
                raise BlockError(f"Колонка указана для приведения типа повторно: {orig}")
            cast_by_orig[orig] = sql_type
        select_parts = []
        for name in names:
            out_name = mappings.get(name, name)
            expr = q(name)
            if name in cast_by_orig:
                expr = f"CAST({expr} AS {cast_by_orig[name]})"
            if out_name != name or name in cast_by_orig:
                expr = f"{expr} AS {q(out_name)}"
            select_parts.append(expr)
        return {"out": f"SELECT {', '.join(select_parts)} FROM {rel['in']}"}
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
    if "has_proba" in meta:
        has_proba = bool(meta["has_proba"])
    else:
        has_proba = model_supports_proba(record["model_type"], meta.get("hyperparams") or {})
    return {
        "kind": "model",
        "task": record["task"],
        "target": record["target"],
        "features": list(record.get("features") or []),
        "model_type": record["model_type"],
        "target_type": meta.get("target_type") or ("DOUBLE" if record["task"] == "regression" else "VARCHAR"),
        "has_proba": has_proba,
    }


def infer_schemas(
    block_type: str,
    params: dict[str, Any],
    inputs: dict[str, Any],
    store: Any,
    team_id: str | None = None,
) -> dict[str, Any]:
    """Infer output schemas for a block. ``inputs`` maps port -> schema (list) or ModelInfo."""
    if block_type == "file_source":
        dataset_id = (params.get("dataset_id") or "").strip()
        if not dataset_id:
            raise BlockError("Выберите датасет")
        record = store.get_dataset(dataset_id)
        if not record:
            raise BlockError("Датасет не найден")
        if team_id is not None and (record.get("team_id") or "default") != team_id:
            raise BlockError("Датасет принадлежит другой команде")
        path = str(record.get("path") or "")
        if not os.path.isfile(path):
            raise BlockError(f"Файл датасета не найден: {dataset_id}")
        try:
            columns, _rows = inspect_dataset_file(path, record.get("format") or "csv")
        except ValueError as exc:
            raise BlockError(str(exc)) from exc
        return {"out": columns}

    if block_type == "sql_source":
        connection_id = params.get("connection_id") or ""
        if not connection_id:
            raise BlockError("Выберите подключение")
        profile = store.get_connection(connection_id)
        if not profile:
            raise BlockError("Подключение не найдено")
        if team_id is not None and (profile.get("team_id") or "default") != team_id:
            raise BlockError("Подключение принадлежит другой команде")
        query = _strip_trailing_sql(params.get("query") or "")
        if not query:
            raise BlockError("SQL-запрос пустой")
        engine = db_engine_from_profile(profile, data_dir=getattr(store, "data_dir", None))
        dialect = engine.dialect.name
        try:
            with engine.connect() as conn:
                if dialect == "mssql":
                    escaped = query.replace("'", "''")
                    meta_sql = (
                        "SELECT name, system_type_name FROM sys.dm_exec_describe_first_result_set("
                        f"N'{escaped}', NULL, 0) WHERE is_hidden = 0 ORDER BY column_ordinal"
                    )
                    rows = conn.execute(text(meta_sql)).fetchall()
                    if not rows:
                        raise BlockError("Запрос не вернул колонок")
                    schema = [
                        {"name": str(r[0]), "type": _normalize_db_type(str(r[1] or ""))}
                        for r in rows
                    ]
                else:
                    if dialect == "oracle":
                        wrapped = f"SELECT * FROM (\n{query}\n) __mlstudio_q FETCH FIRST 500 ROWS ONLY"
                    else:
                        wrapped = f"SELECT * FROM (\n{query}\n) AS __mlstudio_q LIMIT 500"
                    df = pd.read_sql(text(wrapped), conn)
                    schema = schema_from_df(df)
                    if len(df) == 0 and dialect == "duckdb":
                        desc = conn.execute(text(f"DESCRIBE SELECT * FROM (\n{query}\n) AS __mlstudio_q")).fetchall()
                        if desc:
                            schema = [
                                {"name": str(r[0]), "type": _normalize_db_type(str(r[1]))}
                                for r in desc
                            ]
                    if dialect == "sqlite" and (
                        len(df) == 0
                        or any(bool(df.iloc[:, idx].isna().all()) for idx in range(len(df.columns)))
                    ):
                        sqlite_schema = _sqlite_query_schema(conn, query)
                        if sqlite_schema:
                            if len(df) == 0:
                                schema = sqlite_schema
                            else:
                                for idx in range(min(len(schema), len(sqlite_schema))):
                                    if bool(df.iloc[:, idx].isna().all()):
                                        schema[idx]["type"] = sqlite_schema[idx]["type"]
                    col_names = [str(c) for c in df.columns]
                    for idx, col_name in enumerate(col_names):
                        if col_names.count(col_name) != 1 or not df.iloc[:, idx].isna().all():
                            continue
                        quoted_col = engine.dialect.identifier_preparer.quote(col_name)
                        if dialect == "oracle":
                            probe_sql = (
                                f"SELECT {quoted_col} FROM (\n{query}\n) __mlstudio_q "
                                f"WHERE {quoted_col} IS NOT NULL FETCH FIRST 1 ROWS ONLY"
                            )
                        else:
                            probe_sql = (
                                f"SELECT {quoted_col} FROM (\n{query}\n) AS __mlstudio_q "
                                f"WHERE {quoted_col} IS NOT NULL LIMIT 1"
                            )
                        probe = text(probe_sql)
                        value = conn.execute(probe).scalar()
                        if value is not None:
                            schema[idx]["type"] = _type_from_scalar(value)
        except BlockError:
            raise
        except Exception as e:
            raise BlockError(f"Ошибка SQL: {str(e).splitlines()[0][:400]}")
        finally:
            engine.dispose()
        if not schema:
            raise BlockError("Запрос не вернул колонок")
        return {"out": schema}

    if block_type in ("filter", "derive", "drop_nulls", "fill_missing", "encode_categories", "group_by", "sample", "sort", "rename"):
        schema = inputs.get("in")
        if not isinstance(schema, list):
            raise BlockError("Нет схемы входных данных")
        return {"out": _describe_with_duckdb(block_type, params, {"in": schema})}

    if block_type == "one_hot_encode":
        schema = inputs.get("in")
        if not isinstance(schema, list):
            raise BlockError("Нет схемы входных данных")
        cols = split_csv(params.get("columns") or "")
        if not cols:
            raise BlockError("Укажите хотя бы одну колонку для one-hot кодирования")
        duplicates = sorted({c for c in cols if cols.count(c) > 1})
        if duplicates:
            raise BlockError("Колонки указаны повторно: " + ", ".join(duplicates))
        names = {c["name"] for c in schema}
        for col in cols:
            if col not in names:
                raise BlockError(f"Колонка не найдена: {col}")
        max_categories = int(params.get("max_categories") or 20)
        if not (1 <= max_categories <= 1000):
            raise BlockError("max_categories должен быть от 1 до 1000")
        categories = parse_one_hot_categories(params.get("categories") or "", cols)
        output: list[dict[str, str]] = []
        used = {c["name"] for c in schema if c["name"] not in cols}
        for col in cols:
            if col in categories:
                labels = categories[col][:max_categories]
                for label in labels:
                    name = f"{col}__{label}"
                    if name in used:
                        raise BlockError(f"Колонка уже существует: {name}")
                    used.add(name)
        for c in schema:
            name = c["name"]
            if name not in cols:
                output.append(dict(c))
                continue
            labels = categories.get(name)
            if labels is None:
                continue
            for label in labels[:max_categories]:
                output.append({"name": f"{name}__{label}", "type": "BIGINT"})
        return {"out": output}

    if block_type == "drop_duplicates":
        schema = inputs.get("in")
        if not isinstance(schema, list):
            raise BlockError("Нет схемы входных данных")
        cols = split_csv(params.get("columns") or "")
        if cols:
            duplicates = sorted({c for c in cols if cols.count(c) > 1})
            if duplicates:
                raise BlockError("Колонки указаны повторно: " + ", ".join(duplicates))
            for col in cols:
                if _col_type(schema, col) is None:
                    raise BlockError(f"Колонка не найдена: {col}")
        keep = str(params.get("keep") or "first").strip().lower()
        if keep not in ("first", "last"):
            raise BlockError(f"Неизвестное значение keep: {keep}. Допустимо: first, last")
        return {"out": [dict(c) for c in schema]}

    if block_type in ("join", "union"):
        left = inputs.get("left")
        right = inputs.get("right")
        if not isinstance(left, list) or not isinstance(right, list):
            raise BlockError("Нужны обе входные таблицы")
        if block_type == "join":
            left_on_list = split_csv(params.get("left_on") or "")
            right_on_list = split_csv(params.get("right_on") or "")
            left_on = set(left_on_list)
            right_on = set(right_on_list)
            same_name_keys = left_on & right_on
            left_names = {c["name"] for c in left}
            right_names = {c["name"] for c in right}
            for c in right:
                if c["name"] in left_names and c["name"] not in same_name_keys:
                    raise BlockError(f"Конфликт имён колонок в JOIN: {c['name']}. Переименуйте колонку до JOIN")
            for key in left_on_list:
                if key not in left_names:
                    raise BlockError(f"Ключ слева не найден: {key}")
            for key in right_on_list:
                if key not in right_names:
                    raise BlockError(f"Ключ справа не найден: {key}")
            return {"out": _describe_with_duckdb(block_type, params, {"left": left, "right": right})}
        if [c["name"] for c in left] != [c["name"] for c in right]:
            raise BlockError("UNION: колонки и их порядок должны совпадать")
        for lcol, rcol in zip(left, right):
            if lcol["type"] != rcol["type"]:
                raise BlockError(
                    f"UNION: тип колонки {lcol['name']} не совпадает ({lcol['type']} и {rcol['type']})"
                )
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
        target, target_type, features = _training_column_spec(
            schema, params.get("target"), params.get("features"), info["task"]
        )
        _hyperparams, merged_params = _validated_model_hyperparams(
            model_type, params.get("hyperparams") or "{}"
        )
        return {
            "model": {
                "kind": "model",
                "task": info["task"],
                "target": target,
                "features": features,
                "model_type": model_type,
                "target_type": target_type,
                "has_proba": model_supports_proba(model_type, merged_params),
            }
        }

    if block_type in ("cross_validate", "tune_model"):
        schema = inputs.get("train")
        if not isinstance(schema, list):
            raise BlockError("Нет схемы train")
        model_type = str(params.get("model_type") or "")
        if model_type not in MODEL_TYPES:
            raise BlockError(f"Неизвестная модель: {model_type}")
        info = MODEL_TYPES[model_type]
        task = info["task"]
        target, target_type, features = _training_column_spec(
            schema, params.get("target"), params.get("features"), task
        )
        _hyperparams, merged_params = _validated_model_hyperparams(
            model_type, params.get("hyperparams") or "{}"
        )
        cv = int(params.get("cv") or 5)
        if not (2 <= cv <= 10):
            raise BlockError("cv должен быть от 2 до 10")
        if block_type == "tune_model":
            method = str(params.get("method") or "grid").strip().lower()
            if method not in ("grid", "random"):
                raise BlockError(f"Неизвестный метод подбора: {method}")
            validate_tune_grid(model_type, params.get("param_grid") or "{}")
            n_iter = int(params.get("n_iter") or 10)
            if n_iter < 1:
                raise BlockError("n_iter должен быть не меньше 1")
            resolve_tune_scoring(params.get("scoring") or "auto", task)
            max_seconds = float(params.get("max_seconds") or 0)
            if not math.isfinite(max_seconds) or max_seconds < 0:
                raise BlockError("max_seconds должен быть неотрицательным числом")
            combos = build_tune_candidates(params, model_type)
            if not combos:
                raise BlockError("Сетка параметров не дала ни одной комбинации")
        return {
            "model": {
                "kind": "model",
                "task": task,
                "target": target,
                "features": features,
                "model_type": model_type,
                "target_type": target_type,
                "has_proba": model_supports_proba(model_type, merged_params),
            }
        }

    if block_type == "metamodel":
        schema = inputs.get("train")
        if not isinstance(schema, list):
            raise BlockError("Нет схемы train")
        ensemble = str(params.get("ensemble") or "stacking").strip().lower()
        if ensemble not in ("stacking", "voting"):
            raise BlockError(f"Неизвестный тип ансамбля: {ensemble}")
        base_ids = split_csv(params.get("base_models") or "")
        if len(base_ids) < 2:
            raise BlockError("Выберите минимум две базовые модели")
        if len(set(base_ids)) != len(base_ids):
            raise BlockError("Базовые модели указаны повторно")
        for base_id in base_ids:
            if base_id not in MODEL_TYPES:
                raise BlockError(f"Неизвестная базовая модель: {base_id}")
        tasks = {MODEL_TYPES[base_id]["task"] for base_id in base_ids}
        if len(tasks) != 1:
            raise BlockError("Базовые модели должны решать одну задачу: классификация или регрессия")
        task = next(iter(tasks))
        meta_type = str(params.get("meta_model") or "").strip()
        voting = str(params.get("voting") or "auto").strip().lower()
        if voting not in ("auto", "soft", "hard"):
            raise BlockError(f"Неизвестная стратегия voting: {voting}")
        if ensemble == "voting" and task == "regression" and voting != "auto":
            raise BlockError("Стратегия soft/hard применима только к классификации; для регрессии используйте auto")
        meta_hp: dict[str, Any] = {}
        meta_merged: dict[str, Any] = {}
        if ensemble == "stacking":
            if meta_type not in MODEL_TYPES:
                raise BlockError(f"Неизвестная метамодель: {meta_type}")
            if MODEL_TYPES[meta_type]["task"] != task:
                raise BlockError("Метамодель должна решать ту же задачу, что и базовые модели")
            meta_hp, meta_merged = _validated_model_hyperparams(
                meta_type, params.get("meta_hyperparams") or "{}"
            )
        cv = int(params.get("cv") or 3)
        if ensemble == "stacking" and not (2 <= cv <= 20):
            raise BlockError("cv должен быть от 2 до 20")
        target, target_type, features = _training_column_spec(
            schema, params.get("target"), params.get("features"), task
        )
        voting_mode: str | None = None
        if task == "classification":
            if ensemble == "stacking":
                has_proba = model_supports_proba(meta_type, meta_merged)
            else:
                base_proba = all(
                    model_supports_proba(base_id, dict(MODEL_TYPES[base_id].get("defaults", {})))
                    for base_id in base_ids
                )
                if voting == "soft" and not base_proba:
                    bad = [
                        base_id
                        for base_id in base_ids
                        if not model_supports_proba(base_id, dict(MODEL_TYPES[base_id].get("defaults", {})))
                    ]
                    raise BlockError(
                        "Стратегия soft требует вероятностей от всех базовых моделей; не поддерживают: "
                        + ", ".join(bad)
                    )
                has_proba = voting == "soft" or (voting == "auto" and base_proba)
                voting_mode = "soft" if has_proba else "hard"
        else:
            has_proba = False
        if ensemble == "voting" and task == "regression":
            voting_mode = None
        return {
            "model": {
                "kind": "model",
                "task": task,
                "target": target,
                "features": features,
                "model_type": "metamodel",
                "target_type": target_type,
                "has_proba": has_proba,
                "ensemble": ensemble,
                "base_models": base_ids,
                "meta_model": meta_type if ensemble == "stacking" else None,
                "voting": voting_mode,
                "cv": cv if ensemble == "stacking" else None,
                "meta_hyperparams": meta_hp,
            }
        }

    if block_type == "finetune":
        model = inputs.get("model")
        schema = inputs.get("train")
        if not isinstance(model, dict) or model.get("kind") != "model":
            raise BlockError("Нет входной модели")
        if not isinstance(schema, list):
            raise BlockError("Нет схемы train")
        mode = str(params.get("mode") or "partial_fit").strip().lower()
        if mode not in ("partial_fit", "warm_start", "refit"):
            raise BlockError(f"Неизвестный режим дообучения: {mode}")
        if mode == "partial_fit" and not model_supports_partial_fit(str(model.get("model_type") or "")):
            raise BlockError(
                "Модель не поддерживает partial_fit. Выберите режим «Переобучить» "
                "или используйте SGD/MLP/Naive Bayes"
            )
        if mode == "warm_start" and not model_supports_warm_start(str(model.get("model_type") or "")):
            raise BlockError(
                "Модель не поддерживает warm_start. Выберите partial_fit или «Переобучить»"
            )
        model_features = list(model.get("features") or [])
        if not model_features:
            raise BlockError("У модели не указаны признаки")
        for feature in model_features:
            feature_type = _col_type(schema, feature)
            if feature_type is None:
                raise BlockError(f"Признак не найден: {feature}")
            if not is_numeric_type(feature_type):
                raise BlockError(f"Признак {feature} имеет нечисловой тип {feature_type}")
        target = str(model.get("target") or "")
        target_type = _col_type(schema, target)
        if target_type is None:
            raise BlockError(f"Целевая колонка не найдена: {target}")
        if model.get("task") == "regression" and not is_numeric_type(target_type):
            raise BlockError(f"Для регрессии target должен быть числовым, а не {target_type}")
        return {"model": dict(model)}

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
        has_proba = bool(model.get("has_proba", False))
        if has_proba and pred_col + "_proba" in data_names:
            raise BlockError(f"Колонка вероятности уже существует: {pred_col}_proba")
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
        if model.get("task") == "classification" and has_proba:
            out.append({"name": pred_col + "_proba", "type": "DOUBLE"})
        return {"out": out}

    if block_type == "model_input":
        model_id = (params.get("model_id") or "").strip()
        if not model_id:
            raise BlockError("Выберите сохранённую модель")
        record = store.get_model(model_id)
        if not record:
            raise BlockError("Сохранённая модель не найдена")
        if team_id is not None and (record.get("team_id") or "default") != team_id:
            raise BlockError("Сохранённая модель принадлежит другой команде")
        if not os.path.isfile(str(record.get("path") or "")):
            raise BlockError(f"Файл сохранённой модели не найден: {model_id}")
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
