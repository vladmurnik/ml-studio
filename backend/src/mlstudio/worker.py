from __future__ import annotations

import json
import os
import shutil
import sys
import time
import traceback
import uuid
from pathlib import Path
from typing import Any

from .blocks import BLOCKS
from .compiler import compile_graph
from .graph import Graph, validate_graph
from .planner import build_plan
from .storage import Store, now_iso, safe_path_component


def _short_error(exc: BaseException) -> str:
    text = str(exc).strip() or exc.__class__.__name__
    lines = [line for line in text.splitlines() if line.strip()]
    return (lines[0] if lines else text)[:800]


def _output_ext(port: dict[str, str]) -> str:
    return ".joblib" if port["type"] == "model" else ".parquet"


def _output_paths(directory: Path, ports: list[dict[str, str]]) -> dict[str, str]:
    return {p["name"]: str(directory / (p["name"] + _output_ext(p))) for p in ports}


def _read_metrics(outputs: dict[str, str], block_type: str) -> dict[str, Any] | None:
    if block_type != "evaluate":
        return None
    path = outputs.get("out", "") + ".metrics.json"
    if not path or not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _register_model(store: Store, project_id: str, node_id: str, run_id: str, model_path: str) -> None:
    meta_path = model_path + ".meta.json"
    if not os.path.exists(meta_path):
        return
    with open(meta_path, encoding="utf-8") as f:
        meta = json.load(f)
    model_id = "model_" + uuid.uuid4().hex[:8]
    dest = store.artifacts_root / "models" / f"{model_id}.joblib"
    shutil.copy2(model_path, dest)
    shutil.copy2(meta_path, str(dest) + ".meta.json")
    model_type = meta.get("model_type", "model")
    if meta.get("operation") == "metamodel":
        display = f"{meta.get('ensemble', 'metamodel')}"
    elif meta.get("operation") == "finetune":
        display = f"finetune {model_type}"
    else:
        display = str(model_type)
    store.add_model(
        {
            "id": model_id,
            "project_id": project_id,
            "node_id": node_id,
            "run_id": run_id,
            "name": f"{display} -> {meta.get('target', '')}",
            "model_type": meta["model_type"],
            "task": meta["task"],
            "target": meta["target"],
            "features": meta.get("features", []),
            "meta": meta,
            "path": str(dest),
        }
    )


def execute_run(run_id: str, store: Store | None = None) -> int:
    store = store or Store()
    run = store.get_run(run_id)
    if run is None:
        print(f"Run not found: {run_id}", file=sys.stderr)
        return 1
    if run.get("status") == "cancelled":
        return 0
    project_id = run["project_id"]
    graph_dict = store.get_run_graph(run_id) or {"nodes": [], "edges": []}
    graph = Graph.model_validate(graph_dict)
    nodes = {n.id: n for n in graph.nodes}
    if not store.mark_run_running(run_id, now_iso(), os.getpid()):
        return 0 if store.get_run(run_id) is not None else 1

    try:
        project = store.get_project(project_id)
        team_id = (project.get("team_id") if project else None) or "default"
        validation = validate_graph(graph, store, team_id=team_id)
        if not validation["ok"]:
            msgs = "; ".join(e.get("message", "") for e in validation["errors"][:5])
            raise RuntimeError("Граф невалиден: " + msgs)
        plan = build_plan(
            graph,
            validation,
            store,
            target_node_id=run.get("target_node_id"),
            refresh_sources=bool(run.get("refresh_sources")),
            refresh_checkpoints=run.get("refresh_checkpoints") or [],
            refresh_nonce=run_id + ":" + now_iso(),
            project_id=project_id,
        )
        compiled = compile_graph(graph, validation, store)
        run_dir = store.run_dir(run_id)
        code_path = run_dir / "pipeline.py"
        code_path.write_text(compiled["code"], encoding="utf-8")
        store.update_run(run_id, code_path=str(code_path))

        for nid, p in plan["nodes"].items():
            if p["action"] == "skip":
                store.update_run_node(run_id, nid, status="skipped")

        namespace: dict[str, Any] = {"__name__": f"mlstudio_run_{run_id}"}
        exec(compile(compiled["code"], str(code_path), "exec"), namespace)

        result_paths: dict[str, dict[str, str]] = {}

        for nid in plan["order"]:
            current = store.get_run(run_id)
            if current is None or current.get("status") == "cancelled":
                return 1
            p = plan["nodes"].get(nid)
            if not p or p["action"] == "skip":
                continue
            node = nodes[nid]
            block = BLOCKS[node.type]
            action = p["action"]
            target_dir = Path(p["dir"])
            started = time.perf_counter()
            try:
                store.update_run_node(run_id, nid, status="running", fingerprint=p["fingerprint"])
                if action in ("cache", "pin"):
                    outputs = _output_paths(target_dir, block.outputs)
                    for path in outputs.values():
                        if not os.path.exists(path):
                            raise RuntimeError("Повреждён кэш: нет файла " + path)
                    metrics = _read_metrics(outputs, node.type)
                    status = "cached"
                    stale = bool(p.get("stale")) if action == "pin" else False
                else:
                    inputs: dict[str, str] = {}
                    for edge in plan["incoming"][nid]:
                        src_paths = result_paths.get(edge["source"])
                        if not src_paths or edge["sourceHandle"] not in src_paths:
                            raise RuntimeError(f"Нет результата узла {edge['source']} для входа {edge['targetHandle']}")
                        inputs[edge["targetHandle"]] = src_paths[edge["sourceHandle"]]

                    tmp_dir = run_dir / "tmp" / safe_path_component(nid)
                    if tmp_dir.exists():
                        shutil.rmtree(tmp_dir)
                    tmp_dir.mkdir(parents=True, exist_ok=True)
                    tmp_outputs = _output_paths(tmp_dir, block.outputs)
                    fn = namespace[compiled["functions"][nid]]
                    fn(inputs, tmp_outputs, namespace["CONNECTIONS"])
                    current = store.get_run(run_id)
                    if current is None or current.get("status") == "cancelled":
                        return 1

                    target_dir.mkdir(parents=True, exist_ok=True)
                    for item in tmp_dir.iterdir():
                        shutil.copy2(item, target_dir / item.name)
                    (target_dir / ".complete").write_text(now_iso(), encoding="utf-8")
                    shutil.rmtree(tmp_dir, ignore_errors=True)

                    if node.type == "checkpoint":
                        store.save_pin(nid, p["computed_fingerprint"], p["fingerprint"], project_id)
                    if node.type in ("train", "finetune", "metamodel") and store.get_project(project_id) is not None:
                        _register_model(store, project_id, nid, run_id, str(target_dir / "model.joblib"))
                    outputs = _output_paths(target_dir, block.outputs)
                    metrics = _read_metrics(outputs, node.type)
                    status = "success"
                    stale = False

                result_paths[nid] = outputs
                duration_ms = (time.perf_counter() - started) * 1000.0
                store.update_run_node(
                    run_id,
                    nid,
                    status=status,
                    fingerprint=p["fingerprint"],
                    outputs=outputs,
                    metrics=metrics,
                    duration_ms=round(duration_ms, 1),
                    stale=stale,
                    error=None,
                )
                if metrics:
                    store.add_run_metrics(run_id, project_id, nid, metrics)
            except Exception as exc:  # noqa: BLE001
                duration_ms = (time.perf_counter() - started) * 1000.0
                err = _short_error(exc)
                store.update_run_node(
                    run_id, nid, status="failed", error=err, fingerprint=p.get("fingerprint"), duration_ms=round(duration_ms, 1)
                )
                store.update_run(run_id, status="failed", error=f"{nid}: {err}", finished_at=now_iso())
                return 1

        current = store.get_run(run_id)
        if current is None or current.get("status") == "cancelled":
            return 1
        store.update_run(run_id, status="success", finished_at=now_iso(), error=None)
        return 0
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        store.update_run(run_id, status="failed", error=_short_error(exc), finished_at=now_iso())
        return 1


def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: python -m mlstudio.worker <run_id>", file=sys.stderr)
        sys.exit(2)
    sys.exit(execute_run(sys.argv[1]))


if __name__ == "__main__":
    main()
