from __future__ import annotations

import hashlib
import json
import os
from typing import Any

from .blocks import BLOCKS, edge_rows_spec
from .graph import Graph, GraphEdge


def _hash(payload: Any) -> str:
    data = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()[:24]


def _cache_complete(directory, outputs: list[dict[str, str]], block_type: str | None = None) -> bool:
    if not (directory / ".complete").exists():
        return False
    for port in outputs:
        ext = ".joblib" if port["type"] == "model" else ".parquet"
        path = directory / (port["name"] + ext)
        if not path.exists():
            return False
        if port["type"] == "model" and not (directory / (port["name"] + ext + ".meta.json")).exists():
            return False
    if block_type == "evaluate":
        out_name = next((p["name"] for p in outputs if p["name"] == "out"), "out")
        if not (directory / (out_name + ".parquet.metrics.json")).exists():
            return False
    return True


def build_plan(
    graph: Graph,
    validation: dict[str, Any],
    store: Any,
    target_node_id: str | None = None,
    refresh_sources: bool = False,
    refresh_checkpoints: list[str] | None = None,
    refresh_nonce: str = "",
    project_id: str | None = None,
) -> dict[str, Any]:
    order: list[str] = validation["order"]
    params_map: dict[str, dict[str, Any]] = validation["params"]
    active_ids = set(order)
    nodes = {n.id: n for n in graph.nodes if n.id in active_ids}
    refresh_checkpoints = set(refresh_checkpoints or [])

    incoming: dict[str, list[GraphEdge]] = {nid: [] for nid in nodes}
    for edge in graph.edges:
        if edge.source in nodes and edge.target in nodes:
            incoming.setdefault(edge.target, []).append(edge)

    plans: dict[str, dict[str, Any]] = {}
    for nid in order:
        node = nodes[nid]
        block = BLOCKS[node.type]
        in_payload = []
        for edge in sorted(incoming.get(nid, []), key=lambda e: e.targetHandle):
            src_fp = plans.get(edge.source, {}).get("fingerprint")
            if src_fp is None:
                continue
            in_payload.append(
                {
                    "port": edge.targetHandle,
                    "from_port": edge.sourceHandle,
                    "columns": edge.columns or [],
                    "rows": edge_rows_spec(edge),
                    "fp": src_fp,
                }
            )
        config_payload: dict[str, Any] = {
            "type": node.type,
            "version": block.version,
            "params": params_map.get(nid, {}),
            "inputs": in_payload,
        }
        if node.type == "sql_source":
            connection_id = params_map.get(nid, {}).get("connection_id") or ""
            conn = store.get_connection(connection_id) if connection_id else None
            if conn:
                config_payload["connection"] = {
                    "kind": conn.get("kind"),
                    "host": conn.get("host"),
                    "port": conn.get("port"),
                    "database": conn.get("database"),
                    "username": conn.get("username"),
                    "password_env": conn.get("password_env"),
                    "options": conn.get("options"),
                }
        if node.type == "model_input":
            model_id = params_map.get(nid, {}).get("model_id") or ""
            record = store.get_model(model_id) if model_id else None
            if not record or not record.get("path") or not os.path.isfile(str(record["path"])):
                raise ValueError(f"Сохранённая модель не найдена или файл отсутствует: {model_id or '—'}")
            stat = os.stat(str(record["path"]))
            config_payload["model_artifact"] = {
                "id": record["id"],
                "mtime_ns": stat.st_mtime_ns,
                "size": stat.st_size,
            }
        if node.type == "file_source":
            dataset_id = params_map.get(nid, {}).get("dataset_id") or ""
            record = store.get_dataset(dataset_id) if dataset_id else None
            if not record or not record.get("path") or not os.path.isfile(str(record["path"])):
                raise ValueError(f"Датасет не найден или файл отсутствует: {dataset_id or '—'}")
            stat = os.stat(str(record["path"]))
            config_payload["dataset_artifact"] = {
                "id": record["id"],
                "format": record.get("format"),
                "mtime_ns": stat.st_mtime_ns,
                "size": stat.st_size,
            }
        if refresh_sources and node.type == "sql_source":
            config_payload["refresh"] = refresh_nonce
        normal_fp = _hash(config_payload)
        effective_fp = normal_fp
        action = "execute"
        directory = store.cache_dir(effective_fp)
        stale = False
        checkpoint_pin = False

        if node.type == "checkpoint":
            pin = store.get_pin(nid, project_id)
            if pin and nid not in refresh_checkpoints:
                pin_fp = pin["output_fingerprint"]
                pin_dir = store.checkpoint_dir(nid, pin_fp, project_id)
                if _cache_complete(pin_dir, block.outputs, node.type):
                    effective_fp = pin_fp
                    directory = pin_dir
                    action = "pin"
                    stale = normal_fp != pin["source_fingerprint"]
                    checkpoint_pin = True
                else:
                    action = "execute"
                    directory = store.checkpoint_dir(nid, normal_fp, project_id)
            else:
                action = "execute"
                directory = store.checkpoint_dir(nid, normal_fp, project_id)
        else:
            if _cache_complete(store.cache_dir(effective_fp), block.outputs, node.type):
                action = "cache"
            else:
                action = "execute"

        plans[nid] = {
            "fingerprint": effective_fp,
            "computed_fingerprint": normal_fp,
            "action": action,
            "dir": str(directory),
            "stale": stale,
            "checkpoint_pin": checkpoint_pin,
            "checkpoint_execute": node.type == "checkpoint" and action == "execute",
        }

    # Determine required closure, stopping at pinned checkpoints.
    if target_node_id:
        if target_node_id not in nodes:
            raise ValueError(f"Целевой узел не найден или помечен черновиком: {target_node_id}")
        roots = [target_node_id]
    else:
        out_degree = {nid: 0 for nid in nodes}
        for edge in graph.edges:
            if edge.source in out_degree and edge.target in out_degree and edge.source != edge.target:
                out_degree[edge.source] += 1
        roots = [nid for nid in order if out_degree[nid] == 0] or list(order)

    needed: set[str] = set()
    visited: set[str] = set()
    stack = list(roots)
    while stack:
        nid = stack.pop()
        if nid in visited:
            continue
        visited.add(nid)
        if nid not in plans:
            continue
        needed.add(nid)
        if plans[nid]["action"] == "pin":
            continue
        for edge in incoming.get(nid, []):
            stack.append(edge.source)

    for nid, p in plans.items():
        if nid not in needed:
            p["action"] = "skip"
            p["dir"] = None

    return {
        "target_node_id": target_node_id,
        "order": order,
        "nodes": plans,
        "incoming": {nid: [e.model_dump() for e in incoming.get(nid, [])] for nid in nodes},
        "needed": sorted(needed),
    }
