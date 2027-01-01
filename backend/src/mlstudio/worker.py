from __future__ import annotations

import json
import os
import shutil
import signal
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd

from .blocks import BLOCKS
from .compiler import compile_graph
from .evaluation import build_report
from .graph import Graph, validate_graph
from .planner import build_plan
from .storage import Store, now_iso, safe_path_component

DEFAULT_RUN_TIMEOUT_SECONDS = 3600.0
DEFAULT_MAX_LOG_BYTES = 5_000_000
_CLI_MODE = False


def run_timeout_seconds() -> float:
    raw = (os.environ.get("MLSTUDIO_RUN_TIMEOUT_SECONDS") or "").strip()
    if not raw:
        return DEFAULT_RUN_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_RUN_TIMEOUT_SECONDS
    return value if value > 0 else DEFAULT_RUN_TIMEOUT_SECONDS


def max_log_bytes() -> int:
    raw = (os.environ.get("MLSTUDIO_MAX_LOG_BYTES") or "").strip()
    if not raw:
        return DEFAULT_MAX_LOG_BYTES
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_MAX_LOG_BYTES
    return value if value > 0 else DEFAULT_MAX_LOG_BYTES


def timeout_error_message(timeout: float) -> str:
    return f"Run timed out after {timeout:g} seconds"


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def kill_process_group(pid: int | None, *, grace: float = 0.5) -> None:
    if not pid:
        return
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return
    if pid <= 1 or pid == os.getpid():
        return

    pgid: int | None
    try:
        pgid = os.getpgid(pid)
    except ProcessLookupError:
        pgid = pid if _group_alive(pid) else None
    except PermissionError:
        pgid = None
    except OSError:
        pgid = None
    if pgid is not None:
        try:
            if pgid == os.getpgrp():
                pgid = None
        except OSError:
            pgid = None

    def send(sig: int) -> None:
        if pgid is not None:
            try:
                os.killpg(pgid, sig)
                return
            except (ProcessLookupError, PermissionError, OSError):
                pass
        try:
            os.kill(pid, sig)
        except (ProcessLookupError, PermissionError, OSError):
            pass

    def alive() -> bool:
        if pgid is not None:
            return _group_alive(pgid) or _pid_alive(pid)
        return _pid_alive(pid)

    send(signal.SIGTERM)
    deadline = time.monotonic() + max(0.0, grace)
    while time.monotonic() < deadline:
        if not alive():
            return
        time.sleep(0.05)
    if alive():
        send(signal.SIGKILL)


def mark_run_timed_out(store: Store, run_id: str, timeout: float) -> bool:
    error = timeout_error_message(timeout)
    ts = now_iso()
    with store.connect() as conn:
        cur = conn.execute(
            "UPDATE runs SET status = 'failed', error = ?, finished_at = ? "
            "WHERE id = ? AND status IN ('queued', 'running')",
            (error, ts, run_id),
        )
        if cur.rowcount <= 0:
            return False
        conn.execute(
            "UPDATE run_nodes SET status = 'failed', error = ? "
            "WHERE run_id = ? AND status IN ('pending', 'running')",
            (error, run_id),
        )
    return True


def _finish_run_failed(store: Store, run_id: str, error: str) -> bool:
    with store.connect() as conn:
        cur = conn.execute(
            "UPDATE runs SET status = 'failed', error = ?, finished_at = ? "
            "WHERE id = ? AND status IN ('queued', 'running')",
            (error, now_iso(), run_id),
        )
        return cur.rowcount > 0


def _finish_run_success(store: Store, run_id: str) -> bool:
    with store.connect() as conn:
        cur = conn.execute(
            "UPDATE runs SET status = 'success', error = NULL, finished_at = ? "
            "WHERE id = ? AND status = 'running'",
            (now_iso(), run_id),
        )
        return cur.rowcount > 0


def _run_active(store: Store, run_id: str) -> bool:
    current = store.get_run(run_id)
    return current is not None and current.get("status") == "running"


def _timeout_watchdog(store: Store, run_id: str, timeout: float, stop: threading.Event) -> None:
    if stop.wait(timeout):
        return
    if not mark_run_timed_out(store, run_id, timeout):
        return
    if _CLI_MODE:
        try:
            os.killpg(os.getpgrp(), signal.SIGKILL)
        except OSError:
            os._exit(124)


def _short_error(exc: BaseException) -> str:
    text = str(exc).strip() or exc.__class__.__name__
    lines = [line for line in text.splitlines() if line.strip()]
    return (lines[0] if lines else text)[:800]


def _output_ext(port: dict[str, str]) -> str:
    return ".joblib" if port["type"] == "model" else ".parquet"


def _output_paths(directory: Path, ports: list[dict[str, str]]) -> dict[str, str]:
    return {p["name"]: str(directory / (p["name"] + _output_ext(p))) for p in ports}


def _read_metrics(outputs: dict[str, str], block_type: str) -> dict[str, Any] | None:
    if block_type == "evaluate":
        base = outputs.get("out", "")
    elif block_type in ("cross_validate", "tune_model"):
        base = outputs.get("model", "")
    else:
        return None
    path = base + ".metrics.json"
    if not base or not os.path.exists(path):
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
    elif meta.get("operation") == "cross_validate":
        display = f"cv {model_type}"
    elif meta.get("operation") == "tune_model":
        display = f"tuned {model_type}"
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


def _find_evaluation_model(
    store: Store, project_id: str, run_id: str, source_node_id: str
) -> dict[str, Any] | None:
    models = store.list_models(project_id)
    for record in models:
        if record.get("run_id") == run_id and record.get("node_id") == source_node_id:
            return record
    for record in models:
        if record.get("node_id") == source_node_id:
            return record
    return None


def _build_evaluation_report(
    store: Store,
    project_id: str,
    run_id: str,
    node: Any,
    outputs: dict[str, str],
    graph: Graph,
) -> None:
    out_path = outputs.get("out")
    if not out_path or not os.path.exists(out_path):
        return
    source_node_id = None
    for edge in graph.edges:
        if edge.target == node.id and (
            edge.targetHandle == "model" or edge.sourceHandle == "model"
        ):
            source_node_id = edge.source
            break
    if not source_node_id:
        return
    record = _find_evaluation_model(store, project_id, run_id, source_node_id)
    if record is None:
        source_node = next((item for item in graph.nodes if item.id == source_node_id), None)
        if source_node is not None and source_node.type == "model_input":
            model_id = str((source_node.params or {}).get("model_id") or "").strip()
            if model_id:
                record = store.get_model(model_id)
    if record is None:
        return
    meta = dict(record.get("meta") or {})
    task = str(meta.get("task") or record.get("task") or "").strip().lower()
    target = meta.get("target") or record.get("target")
    features = list(meta.get("features") or record.get("features") or [])
    prediction_column = (
        str((node.params or {}).get("prediction_column") or "prediction").strip()
        or "prediction"
    )
    if task not in ("classification", "regression") or not target or not features:
        return
    artifact_path = Path(str(record.get("path") or ""))
    if not artifact_path.is_file():
        return
    try:
        df = pd.read_parquet(out_path)
    except Exception:
        return
    if target not in df.columns or prediction_column not in df.columns:
        return
    df = df.dropna(subset=[target, prediction_column])
    if df.empty:
        return
    artifact = joblib.load(artifact_path)
    y_true = df[target].to_numpy()
    y_pred = df[prediction_column].to_numpy()
    classes_raw = getattr(artifact, "classes_", None)
    classes = None
    if classes_raw is not None:
        classes = [
            value.item() if hasattr(value, "item") else value
            for value in list(classes_raw)
        ]
    proba = None
    X = df[features] if all(feature in df.columns for feature in features) else None
    if task == "classification":
        predict_proba = getattr(artifact, "predict_proba", None)
        if callable(predict_proba) and X is not None:
            try:
                full_proba = np.asarray(predict_proba(X), dtype=float)
                expected = len(classes) if classes else None
                if full_proba.ndim == 2 and (
                    expected is None or full_proba.shape[1] == expected
                ):
                    proba = full_proba
            except Exception:
                proba = None
        proba_column = prediction_column + "_proba"
        if proba is None and proba_column in df.columns:
            if classes is None or len(classes) == 2:
                proba = df[proba_column].to_numpy()
    report = build_report(
        task,
        y_true,
        y_pred,
        proba=proba,
        classes=classes,
        feature_importance=meta.get("feature_importance"),
        estimator=artifact,
        X=X,
    )
    store.update_model_meta(record["id"], {"evaluation": report})


def _persist_evaluation_report(
    store: Store,
    project_id: str,
    run_id: str,
    node: Any,
    outputs: dict[str, str],
    graph: Graph,
) -> None:
    if node.type != "evaluate":
        return
    try:
        _build_evaluation_report(store, project_id, run_id, node, outputs, graph)
    except Exception as exc:  # noqa: BLE001
        print(
            f"Evaluation report skipped for node {node.id}: {_short_error(exc)}",
            file=sys.stderr,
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

    timeout = run_timeout_seconds()
    stop_watchdog = threading.Event()
    watchdog = threading.Thread(
        target=_timeout_watchdog,
        args=(store, run_id, timeout, stop_watchdog),
        daemon=True,
        name=f"mlstudio-timeout-{run_id}",
    )
    watchdog.start()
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
            if not _run_active(store, run_id):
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
                    if not _run_active(store, run_id):
                        return 1

                    target_dir.mkdir(parents=True, exist_ok=True)
                    for item in tmp_dir.iterdir():
                        shutil.copy2(item, target_dir / item.name)
                    (target_dir / ".complete").write_text(now_iso(), encoding="utf-8")
                    shutil.rmtree(tmp_dir, ignore_errors=True)

                    if node.type == "checkpoint":
                        store.save_pin(nid, p["computed_fingerprint"], p["fingerprint"], project_id)
                    if node.type in (
                        "train",
                        "finetune",
                        "metamodel",
                        "cross_validate",
                        "tune_model",
                    ) and store.get_project(project_id) is not None:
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
                if node.type == "evaluate":
                    _persist_evaluation_report(
                        store, project_id, run_id, node, outputs, graph
                    )
            except Exception as exc:  # noqa: BLE001
                duration_ms = (time.perf_counter() - started) * 1000.0
                err = _short_error(exc)
                if _run_active(store, run_id):
                    store.update_run_node(
                        run_id, nid, status="failed", error=err, fingerprint=p.get("fingerprint"), duration_ms=round(duration_ms, 1)
                    )
                    _finish_run_failed(store, run_id, f"{nid}: {err}")
                return 1

        stop_watchdog.set()
        if not _run_active(store, run_id):
            return 1
        return 0 if _finish_run_success(store, run_id) else 1
    except Exception as exc:  # noqa: BLE001
        stop_watchdog.set()
        traceback.print_exc()
        _finish_run_failed(store, run_id, _short_error(exc))
        return 1
    finally:
        stop_watchdog.set()


def main() -> None:
    global _CLI_MODE
    _CLI_MODE = True
    try:
        if os.getsid(0) != os.getpid():
            os.setsid()
    except OSError:
        pass
    if len(sys.argv) < 2:
        print("Usage: python -m mlstudio.worker <run_id>", file=sys.stderr)
        sys.exit(2)
    sys.exit(execute_run(sys.argv[1]))


if __name__ == "__main__":
    main()
