from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .blocks import (
    BLOCKS,
    BlockError,
    connection_options_json,
    db_kinds_for_api,
    edge_rows_error,
    edge_rows_spec,
    ensure_local_db_path_allowed,
    normalize_db_kind,
    safe_connection_options_json,
    safe_password_env,
    validate_connection_port,
    validate_password_env,
)
from .graph import Graph, graph_to_payload, topological_sort, validate_graph
from .storage import Store, now_iso

EXPORT_FORMAT = "mlstudio.project"
EXPORT_VERSION = 1
CONNECTION_KINDS = tuple(item["kind"] for item in db_kinds_for_api())
CONNECTION_EXPORT_FIELDS = (
    "id",
    "name",
    "kind",
    "host",
    "port",
    "database",
    "username",
    "password_env",
)


class ProjectImportError(ValueError):
    """Validation error during project import (maps to HTTP 400)."""


class ImportConnection(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(min_length=1)
    name: str
    kind: str = "sqlite"
    host: str | None = None
    port: Any = None
    database: str | None = None
    username: str | None = None
    password_env: str | None = None
    options: Any = None


class ImportProject(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = "Новый проект"
    graph: dict[str, Any]


class ImportDataset(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = ""
    name: str = ""


class ImportDocument(BaseModel):
    model_config = ConfigDict(extra="ignore")

    format: str
    version: int
    exported_at: str | None = None
    project: ImportProject
    connections: list[ImportConnection] = Field(default_factory=list)
    datasets: list[ImportDataset] = Field(default_factory=list)


def _project_graph(project: dict[str, Any]) -> dict[str, Any]:
    graph = project.get("graph") or {}
    nodes = graph.get("nodes") if isinstance(graph, dict) else []
    edges = graph.get("edges") if isinstance(graph, dict) else []
    return {
        "nodes": nodes if isinstance(nodes, list) else [],
        "edges": edges if isinstance(edges, list) else [],
    }


def _referenced_dataset_ids(graph: dict[str, Any]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for node in graph.get("nodes") or []:
        if not isinstance(node, dict) or node.get("type") != "file_source":
            continue
        params = node.get("params")
        if not isinstance(params, dict):
            continue
        dataset_id = params.get("dataset_id")
        if not isinstance(dataset_id, str) or not dataset_id or dataset_id in seen:
            continue
        seen.add(dataset_id)
        result.append(dataset_id)
    return result


def export_project_document(store: Store, project: dict[str, Any]) -> dict[str, Any]:
    graph = _project_graph(project)
    team_id = project.get("team_id") or "default"
    connections: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    warnings: list[str] = []
    for node in graph["nodes"]:
        if not isinstance(node, dict) or node.get("type") != "sql_source":
            continue
        params = node.get("params")
        if not isinstance(params, dict):
            continue
        connection_id = params.get("connection_id")
        if not isinstance(connection_id, str) or not connection_id or connection_id in seen_ids:
            continue
        connection = store.get_connection(connection_id)
        if not connection:
            continue
        if (connection.get("team_id") or "default") != team_id:
            seen_ids.add(connection_id)
            warnings.append(f"Подключение {connection_id} принадлежит другой команде и не включено в экспорт")
            continue
        seen_ids.add(connection_id)
        item = {field: connection.get(field) for field in CONNECTION_EXPORT_FIELDS}
        item["password_env"] = safe_password_env(connection.get("password_env"))
        safe_options = safe_connection_options_json(connection.get("options"))
        if safe_options:
            item["options"] = safe_options
        connections.append(item)
    datasets: list[dict[str, Any]] = []
    referenced = _referenced_dataset_ids(graph)
    for dataset_id in referenced:
        record = store.get_dataset(dataset_id)
        if not record:
            warnings.append(f"Датасет {dataset_id} не найден в хранилище и не включён в экспорт")
            continue
        if (record.get("team_id") or "default") != team_id:
            warnings.append(f"Датасет {dataset_id} принадлежит другой команде и не включён в экспорт")
            continue
        datasets.append(
            {
                "id": record["id"],
                "name": record.get("name"),
                "team_id": record.get("team_id") or "default",
                "format": record.get("format"),
                "size_bytes": int(record.get("size_bytes") or 0),
                "rows": int(record.get("rows") or 0),
                "columns": record.get("columns") or [],
                "created_by": record.get("created_by"),
                "created_at": record.get("created_at"),
            }
        )
    if referenced:
        warnings.append(
            "Файлы датасетов не включаются в JSON-экспорт: перенесены только метаданные; "
            "загрузите или скопируйте датасеты в целевое хранилище отдельно"
        )
    return {
        "format": EXPORT_FORMAT,
        "version": EXPORT_VERSION,
        "exported_at": now_iso(),
        "project": {
            "name": project.get("name") or "",
            "graph": graph,
        },
        "connections": connections,
        "datasets": datasets,
        "warnings": warnings,
    }


def _parse_document(payload: Any) -> ImportDocument:
    try:
        return ImportDocument.model_validate(payload)
    except ValidationError as exc:
        first = exc.errors()[0]
        loc = ".".join(str(part) for part in first.get("loc", ()))
        message = first.get("msg") or "ошибка формата"
        prefix = f"{loc}: " if loc else ""
        raise ProjectImportError(f"Некорректный файл импорта: {prefix}{message}") from exc


def _structural_errors(graph: Graph) -> list[str]:
    errors: list[str] = []
    nodes_by_id: dict[str, Any] = {}
    for node in graph.nodes:
        if not node.id.strip():
            errors.append("Пустой id узла")
        if node.id in nodes_by_id:
            errors.append(f"Узел {node.id}: дублирующийся id")
        nodes_by_id[node.id] = node
        if node.type not in BLOCKS:
            errors.append(f"Узел {node.id}: неизвестный тип блока: {node.type}")

    seen_edges: set[str] = set()
    incoming: set[tuple[str, str]] = set()
    valid_edges = []
    for edge in graph.edges:
        if edge.id in seen_edges:
            errors.append(f"Ребро {edge.id}: дублирующийся id")
            continue
        seen_edges.add(edge.id)
        src = nodes_by_id.get(edge.source)
        dst = nodes_by_id.get(edge.target)
        if src is None:
            errors.append(f"Ребро {edge.id}: источник ребра не существует")
            continue
        if dst is None:
            errors.append(f"Ребро {edge.id}: приёмник ребра не существует")
            continue
        if edge.source == edge.target:
            errors.append(f"Ребро {edge.id}: узел соединён сам с собой")
            continue
        if src.type not in BLOCKS or dst.type not in BLOCKS:
            continue
        src_block = BLOCKS[src.type]
        dst_block = BLOCKS[dst.type]
        out_port = next((p for p in src_block.outputs if p["name"] == edge.sourceHandle), None)
        in_port = next((p for p in dst_block.inputs if p["name"] == edge.targetHandle), None)
        if out_port is None:
            errors.append(f"Ребро {edge.id}: у блока {src_block.label} нет выхода {edge.sourceHandle}")
            continue
        if in_port is None:
            errors.append(f"Ребро {edge.id}: у блока {dst_block.label} нет входа {edge.targetHandle}")
            continue
        if out_port["type"] != in_port["type"]:
            errors.append(f"Ребро {edge.id}: несовместимые типы портов: {out_port['type']} и {in_port['type']}")
            continue
        rows = edge_rows_spec(edge)
        row_err = edge_rows_error(rows)
        if row_err:
            errors.append(f"Ребро {edge.id}: {row_err}")
            continue
        if in_port["type"] != "table" and (
            edge.columns
            or rows["mode"] != "all"
            or rows["limit"] is not None
            or rows["offset"] != 0
            or rows["filter"]
        ):
            errors.append(f"Ребро {edge.id}: выбор колонок и строк недоступен для порта модели")
            continue
        key = (edge.target, edge.targetHandle)
        if key in incoming:
            errors.append(f"Узел {edge.target}: вход {in_port['label']} подключён несколько раз")
            continue
        incoming.add(key)
        valid_edges.append(edge)

    _, has_cycle = topological_sort(graph, valid_edges)
    if has_cycle:
        errors.append("Граф содержит цикл")
    return errors


def _parse_graph(document: ImportDocument) -> Graph:
    try:
        graph = Graph.model_validate(document.project.graph)
    except ValidationError as exc:
        first = exc.errors()[0]
        loc = ".".join(str(part) for part in first.get("loc", ()))
        message = first.get("msg") or "ошибка структуры графа"
        prefix = f"{loc}: " if loc else ""
        raise ProjectImportError(f"Некорректный граф: {prefix}{message}") from exc
    structural = _structural_errors(graph)
    if structural:
        raise ProjectImportError("Граф структурно невалиден: " + "; ".join(structural[:10]))
    return graph


def _graph_for_store(graph: Graph) -> dict[str, Any]:
    return graph_to_payload(graph)


def _connection_data(
    connection: ImportConnection, data_dir: str | Path | None = None
) -> tuple[str, dict[str, Any]]:
    conn_id = connection.id.strip()
    if not conn_id:
        raise ProjectImportError("Подключение: пустой id")
    try:
        kind = normalize_db_kind(connection.kind)
        options = connection_options_json(connection.options) if connection.options else None
        port = validate_connection_port(connection.port)
        password_env = validate_password_env(connection.password_env)
        ensure_local_db_path_allowed(kind, connection.database, data_dir)
    except BlockError as exc:
        raise ProjectImportError(f"Подключение {conn_id}: {exc}") from exc
    if not (connection.name or "").strip():
        raise ProjectImportError(f"Подключение {conn_id}: укажите название подключения")
    if not (connection.database or "").strip():
        raise ProjectImportError(f"Подключение {conn_id}: укажите базу или путь к файлу БД")
    if kind not in ("sqlite", "duckdb"):
        if not connection.host or not connection.username:
            raise ProjectImportError(f"Подключение {conn_id}: для сервера БД укажите host и username")
    data = {
        "name": connection.name,
        "kind": kind,
        "host": connection.host or None,
        "port": port,
        "database": connection.database.strip(),
        "username": connection.username or None,
        "password_env": password_env,
        "options": options,
    }
    return conn_id, data


def import_project_document(
    store: Store,
    payload: Any,
    *,
    team_id: str = "default",
    owner_id: str | None = None,
) -> dict[str, Any]:
    document = _parse_document(payload)
    if document.format != EXPORT_FORMAT:
        raise ProjectImportError(
            f"Неизвестный формат файла: ожидается {EXPORT_FORMAT!r}, получено {document.format!r}"
        )
    if document.version != EXPORT_VERSION:
        raise ProjectImportError(
            f"Неподдерживаемая версия формата: {document.version}. Поддерживается версия {EXPORT_VERSION}"
        )

    graph = _parse_graph(document)
    connection_specs: list[tuple[str, dict[str, Any]]] = []
    seen_ids: set[str] = set()
    for connection in document.connections:
        conn_id, data = _connection_data(connection, store.data_dir)
        if conn_id in seen_ids:
            continue
        seen_ids.add(conn_id)
        connection_specs.append((conn_id, data))

    connections_added = 0
    for conn_id, data in connection_specs:
        existing = store.get_connection(conn_id)
        if existing is not None:
            if (existing.get("team_id") or "default") != team_id:
                raise ProjectImportError(
                    "Подключение с таким же id уже существует: импорт отменён"
                )
            continue
        store.add_connection(data, connection_id=conn_id, team_id=team_id)
        connections_added += 1

    name = document.project.name.strip() or "Новый проект"
    project = store.create_project(name, _graph_for_store(graph), team_id=team_id, owner_id=owner_id)
    validation = validate_graph(Graph.model_validate(project["graph"]), store, team_id=team_id)
    warnings: list[str] = []
    for dataset_id in _referenced_dataset_ids(project["graph"]):
        record = store.get_dataset(dataset_id)
        if not record:
            warnings.append(f"Датасет {dataset_id} отсутствует в хранилище: загрузите его перед запуском")
        elif (record.get("team_id") or "default") != team_id:
            warnings.append(f"Датасет {dataset_id} принадлежит другой команде и недоступен проекту")
    return {
        "project": project,
        "validation": validation,
        "connections_added": connections_added,
        "warnings": warnings,
    }
