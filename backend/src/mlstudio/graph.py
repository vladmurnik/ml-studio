from __future__ import annotations

from collections import deque
from typing import Any

import duckdb
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .blocks import (
    BLOCKS,
    BlockError,
    edge_rows_error,
    edge_rows_spec,
    infer_schemas,
    normalize_params,
)


class GraphNode(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    type: str
    params: dict[str, Any] = Field(default_factory=dict)
    position: dict[str, float] = Field(default_factory=lambda: {"x": 0.0, "y": 0.0})
    draft: bool = False


class GraphEdge(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    source: str
    sourceHandle: str = "out"
    target: str
    targetHandle: str = "in"
    columns: list[str] | None = None
    rows_mode: str = "all"
    row_limit: int | None = None
    row_offset: int = 0
    row_filter: str = ""

    @field_validator("row_filter", mode="before")
    @classmethod
    def _none_filter(cls, value: Any) -> Any:
        return "" if value is None else value


class Graph(BaseModel):
    model_config = ConfigDict(extra="ignore")
    nodes: list[GraphNode] = Field(default_factory=list)
    edges: list[GraphEdge] = Field(default_factory=list)


_EDGE_DEFAULT_ROWS = {
    "rows_mode": "all",
    "row_limit": None,
    "row_offset": 0,
    "row_filter": "",
}


def graph_to_payload(graph: Graph) -> dict[str, Any]:
    """Dump graph and omit default edge selection fields to keep stored JSON clean."""
    data = graph.model_dump()
    for node in data.get("nodes", []):
        if not node.get("draft"):
            node.pop("draft", None)
    for edge in data.get("edges", []):
        if edge.get("columns") is None:
            edge.pop("columns", None)
        for key, default in _EDGE_DEFAULT_ROWS.items():
            if edge.get(key) == default:
                edge.pop(key, None)
    return data


def _validate_filter_sql(schema: list[dict[str, str]], expression: str) -> None:
    con = duckdb.connect()
    try:
        cols = ", ".join(f'"{c["name"].replace(chr(34), chr(34) * 2)}" {c["type"]}' for c in schema)
        con.sql(f"CREATE TEMP TABLE __edge_src ({cols})")
        con.sql(f"SELECT * FROM __edge_src WHERE ({expression}) LIMIT 0").fetchall()
    except duckdb.Error as e:
        raise BlockError(f"SQL-фильтр строк невалиден: {str(e).strip().splitlines()[0]}") from e
    finally:
        con.close()


def topological_sort(graph: Graph, valid_edges: list[GraphEdge] | None = None) -> tuple[list[str], bool]:
    node_ids = [n.id for n in graph.nodes]
    id_set = set(node_ids)
    edges = valid_edges if valid_edges is not None else graph.edges
    indeg = {nid: 0 for nid in node_ids}
    adj: dict[str, list[str]] = {nid: [] for nid in node_ids}
    for e in edges:
        if e.source in id_set and e.target in id_set and e.source != e.target:
            adj[e.source].append(e.target)
            indeg[e.target] += 1
    queue = deque(nid for nid in node_ids if indeg[nid] == 0)
    order: list[str] = []
    while queue:
        nid = queue.popleft()
        order.append(nid)
        for nxt in adj[nid]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                queue.append(nxt)
    has_cycle = len(order) != len(node_ids)
    return order, has_cycle


def validate_graph(graph: Graph, store: Any, team_id: str | None = None) -> dict[str, Any]:
    errors: list[dict[str, Any]] = []
    nodes_by_id: dict[str, GraphNode] = {}
    for node in graph.nodes:
        if node.id in nodes_by_id:
            errors.append({"node_id": node.id, "message": "Дублирующийся id узла"})
        if not node.id.strip():
            errors.append({"node_id": node.id, "message": "Пустой id узла"})
        nodes_by_id[node.id] = node
        if node.type not in BLOCKS and not node.draft:
            errors.append({"node_id": node.id, "message": f"Неизвестный тип блока: {node.type}"})

    active_nodes = [node for node in graph.nodes if not node.draft]
    active_ids = {node.id for node in active_nodes}
    draft_nodes = [node.id for node in graph.nodes if node.draft]

    # Basic edge validation and incoming map. Draft nodes and their edges are ignored.
    incoming: dict[tuple[str, str], GraphEdge] = {}
    draft_incoming: dict[tuple[str, str], str] = {}
    valid_edges: list[GraphEdge] = []
    seen_edge_ids: set[str] = set()
    for edge in graph.edges:
        if edge.id in seen_edge_ids:
            errors.append({"edge_id": edge.id, "message": "Дублирующийся id ребра"})
            continue
        seen_edge_ids.add(edge.id)
        src = nodes_by_id.get(edge.source)
        dst = nodes_by_id.get(edge.target)
        if src is None:
            errors.append({"edge_id": edge.id, "message": "Источник ребра не существует"})
            continue
        if dst is None:
            errors.append({"edge_id": edge.id, "message": "Приёмник ребра не существует"})
            continue
        if src.draft or dst.draft:
            if dst.id in active_ids and src.draft:
                draft_incoming[(dst.id, edge.targetHandle)] = src.id
            continue
        if edge.source == edge.target:
            errors.append({"edge_id": edge.id, "message": "Ребро не может соединять узел с самим собой"})
            continue
        if src.type not in BLOCKS or dst.type not in BLOCKS:
            continue
        src_block = BLOCKS[src.type]
        dst_block = BLOCKS[dst.type]
        out_port = next((p for p in src_block.outputs if p["name"] == edge.sourceHandle), None)
        in_port = next((p for p in dst_block.inputs if p["name"] == edge.targetHandle), None)
        if out_port is None:
            errors.append({"edge_id": edge.id, "message": f"У блока {src_block.label} нет выхода {edge.sourceHandle}"})
            continue
        if in_port is None:
            errors.append({"edge_id": edge.id, "message": f"У блока {dst_block.label} нет входа {edge.targetHandle}"})
            continue
        if out_port["type"] != in_port["type"]:
            errors.append(
                {
                    "edge_id": edge.id,
                    "message": f"Несовместимые типы портов: {out_port['type']} и {in_port['type']}",
                }
            )
            continue
        key = (edge.target, edge.targetHandle)
        if key in incoming:
            errors.append({"node_id": edge.target, "message": f"Вход {in_port['label']} подключён несколько раз"})
            continue
        rows = edge_rows_spec(edge)
        row_err = edge_rows_error(rows)
        if row_err:
            errors.append({"edge_id": edge.id, "message": row_err})
        incoming[key] = edge
        valid_edges.append(edge)

    active_graph = Graph(nodes=active_nodes, edges=valid_edges)
    order, has_cycle = topological_sort(active_graph, valid_edges)
    if has_cycle:
        errors.append({"message": "Граф содержит цикл"})

    schemas: dict[str, dict[str, Any]] = {}
    normalized: dict[str, dict[str, Any]] = {}
    for nid in order:
        node = nodes_by_id[nid]
        if node.type not in BLOCKS:
            continue
        block = BLOCKS[node.type]
        try:
            params = normalize_params(node.type, node.params)
            normalized[nid] = params
        except BlockError as e:
            errors.append({"node_id": nid, "message": str(e)})
            continue

        inputs: dict[str, Any] = {}
        inputs_ok = True
        for inp in block.inputs:
            port = inp["name"]
            edge = incoming.get((nid, port))
            if edge is None:
                draft_src = draft_incoming.get((nid, port))
                if draft_src:
                    errors.append(
                        {
                            "node_id": nid,
                            "message": f"Вход «{inp['label']}» подключён к блоку-черновику {draft_src}: включите черновик в запуск",
                        }
                    )
                else:
                    errors.append({"node_id": nid, "message": f"Не подключён вход «{inp['label']}»"})
                inputs_ok = False
                continue
            src_schema = schemas.get(edge.source, {}).get(edge.sourceHandle)
            if src_schema is None:
                # Source itself has an error; don't spam extra errors.
                inputs_ok = False
                continue
            if inp["type"] == "table":
                if not isinstance(src_schema, list):
                    errors.append({"edge_id": edge.id, "message": "Ожидалась таблица"})
                    inputs_ok = False
                    continue
                rows = edge_rows_spec(edge)
                row_err = edge_rows_error(rows)
                if row_err:
                    inputs_ok = False
                    continue
                if rows["mode"] == "filter":
                    try:
                        _validate_filter_sql(src_schema, rows["filter"])
                    except BlockError as exc:
                        errors.append({"edge_id": edge.id, "message": str(exc)})
                        inputs_ok = False
                        continue
                edge_cols = edge.columns or []
                if edge_cols:
                    if len(set(edge_cols)) != len(edge_cols):
                        errors.append({"edge_id": edge.id, "message": "Колонки на ребре указаны повторно"})
                        inputs_ok = False
                        continue
                    by_name = {c["name"]: c for c in src_schema}
                    missing = [c for c in edge_cols if c not in by_name]
                    if missing:
                        errors.append({"edge_id": edge.id, "message": "Колонки не найдены: " + ", ".join(missing)})
                        inputs_ok = False
                        continue
                    inputs[port] = [dict(by_name[c]) for c in edge_cols]
                else:
                    inputs[port] = [dict(c) for c in src_schema]
            else:
                rows = edge_rows_spec(edge)
                if (
                    edge.columns
                    or rows["mode"] != "all"
                    or rows["limit"] is not None
                    or rows["offset"] != 0
                    or rows["filter"]
                ):
                    errors.append({"edge_id": edge.id, "message": "Выбор колонок и строк недоступен для порта модели"})
                    inputs_ok = False
                    continue
                inputs[port] = src_schema
        if not inputs_ok:
            continue

        try:
            out = infer_schemas(node.type, params, inputs, store, team_id=team_id)
        except BlockError as e:
            errors.append({"node_id": nid, "message": str(e)})
            continue
        except Exception as e:  # noqa: BLE001
            errors.append({"node_id": nid, "message": f"Ошибка проверки схемы: {str(e).splitlines()[0][:300]}"})
            continue
        schemas[nid] = out

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "schemas": schemas,
        "order": order,
        "params": normalized,
        "draft_nodes": draft_nodes,
    }
