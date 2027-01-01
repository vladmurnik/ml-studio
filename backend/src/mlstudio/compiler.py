from __future__ import annotations

import base64
import json
import pprint
import re
from pathlib import Path
from typing import Any

from .blocks import (
    MODEL_TYPES,
    _strip_trailing_sql,
    build_sql,
    build_tune_candidates,
    edge_rows_spec,
    parse_hyperparams,
    parse_one_hot_categories,
    quote_ident,
    resolve_tune_scoring,
    safe_connection_options_json,
    safe_password_env,
    split_csv,
    validate_tune_grid,
)
from .graph import Graph


def _sanitize(name: str) -> str:
    s = re.sub(r"[^0-9a-zA-Z_]", "_", name)
    if not s or s[0].isdigit():
        s = "n_" + s
    return s


def _indent(text: str, n: int) -> str:
    pad = " " * n
    return "\n".join(pad + line if line.strip() else "" for line in text.splitlines())


def _py_sql_value(sql: str, indent: int) -> str:
    """Render SQL as a Python expression, preferably a triple-quoted string."""
    if '"""' not in sql and "\\" not in sql:
        lines = sql.strip().splitlines()
        pad = " " * (indent + 4)
        end_pad = " " * indent
        body = "\n".join(pad + line for line in lines)
        return f'"""{chr(10)}{body}{chr(10)}{end_pad}"""'
    return repr(sql)


def compile_graph(graph: Graph, validation: dict[str, Any], store: Any) -> dict[str, Any]:
    order: list[str] = validation["order"]
    schemas: dict[str, dict[str, Any]] = validation["schemas"]
    params_map: dict[str, dict[str, Any]] = validation["params"]
    active_ids = set(order)
    nodes = {n.id: n for n in graph.nodes if n.id in active_ids}
    edges_in: dict[str, dict[str, Any]] = {}
    for e in graph.edges:
        if e.source in active_ids and e.target in active_ids:
            edges_in.setdefault(e.target, {})[e.targetHandle] = e

    fn_names: dict[str, str] = {}
    used_names: set[str] = set()
    for idx, nid in enumerate(order):
        base = "step_" + _sanitize(nid)
        name = base if base not in used_names else f"{base}_{idx}"
        while name in used_names:
            name += "_x"
        used_names.add(name)
        fn_names[nid] = name

    def input_projection(nid: str, port: str) -> list[str] | None:
        edge = edges_in.get(nid, {}).get(port)
        if edge and edge.columns:
            return list(edge.columns)
        return None

    def row_selection(nid: str, port: str) -> dict[str, Any]:
        edge = edges_in.get(nid, {}).get(port)
        if not edge:
            return {"mode": "all", "limit": None, "offset": 0, "filter": ""}
        return edge_rows_spec(edge)

    def projected_input_schema(nid: str, port: str) -> Any:
        edge = edges_in.get(nid, {}).get(port)
        if not edge:
            return None
        src = schemas.get(edge.source, {}).get(edge.sourceHandle)
        if isinstance(src, list) and edge.columns:
            by_name = {c["name"]: c for c in src}
            return [by_name[c] for c in edge.columns if c in by_name]
        return src

    def estimator_expr(model_type: str, seed: int, hyperparams_raw: str = "{}") -> str:
        info = MODEL_TYPES[model_type]
        hp = parse_hyperparams(hyperparams_raw or "{}")
        merged = dict(info.get("defaults", {}))
        merged.update(hp)
        if info.get("random_state"):
            merged["random_state"] = int(seed)
        kwargs = ", ".join(f"{k}={v!r}" for k, v in merged.items())
        return f"{info['cls']}({kwargs})"

    def rel_for(nid: str, port: str) -> str:
        from .blocks import edge_sql

        base = f"read_parquet('@@{port}@@')"
        return edge_sql(base, input_projection(nid, port), row_selection(nid, port))

    functions_code: list[str] = []

    for nid in order:
        node = nodes[nid]
        block_type = node.type
        params = params_map[nid]
        fn = fn_names[nid]

        if block_type == "file_source":
            dataset_id = params.get("dataset_id") or ""
            lines = [
                f"def {fn}(inputs, outputs, connections):",
                f'    _read_embedded_dataset({dataset_id!r}, outputs["out"])',
            ]
            functions_code.append("\n".join(lines))
            continue

        if block_type == "sql_source":
            conn_id = params.get("connection_id") or ""
            query = _strip_trailing_sql(params.get("query") or "")
            lines = [f"def {fn}(inputs, outputs, connections):"]
            lines.append(f'    engine = _make_engine(connections[{conn_id!r}])')
            lines.append("    try:")
            lines.append("        with engine.connect() as conn:")
            lines.append(f"            df = pd.read_sql(text({_py_sql_value(query, 8)}), conn)")
            lines.append('        df.to_parquet(outputs["out"], index=False)')
            lines.append("    finally:")
            lines.append("        engine.dispose()")
            functions_code.append("\n".join(lines))
            continue

        if block_type in (
            "filter",
            "derive",
            "drop_nulls",
            "fill_missing",
            "encode_categories",
            "group_by",
            "sample",
            "sort",
            "rename",
            "join",
            "union",
        ):
            rel = {}
            in_schemas = {}
            for inp in _block_inputs(block_type):
                rel[inp] = rel_for(nid, inp)
                in_schemas[inp] = projected_input_schema(nid, inp)
            sql = build_sql(block_type, params, rel, in_schemas)["out"]
            lines = [f"def {fn}(inputs, outputs, connections):"]
            lines.append(f"    sql = {_py_sql_value(sql, 4)}")
            lines.append("    sql = _fill_sql(sql, inputs)")
            lines.append('    _duck_copy(sql, outputs["out"])')
            functions_code.append("\n".join(lines))
            continue

        if block_type == "checkpoint":
            sql = rel_for(nid, "in")
            lines = [
                f"def {fn}(inputs, outputs, connections):",
                f"    sql = {_py_sql_value(sql, 4)}",
                "    sql = _fill_sql(sql, inputs)",
                '    _duck_copy(sql, outputs["out"])',
            ]
            functions_code.append("\n".join(lines))
            continue

        if block_type == "split":
            cols = input_projection(nid, "in")
            rows = row_selection(nid, "in")
            stratify = (params.get("stratify") or "").strip()
            lines = [
                f"def {fn}(inputs, outputs, connections):",
                f'    df = _read_projected(inputs["in"], {cols!r}, {rows!r})',
            ]
            if stratify:
                call = (
                    "train_test_split(\n"
                    f"        df, test_size={float(params['test_percent']) / 100.0!r}, random_state={int(params['seed'])!r},\n"
                    f"        stratify=df[{stratify!r}],\n"
                    "    )"
                )
            else:
                call = (
                    "train_test_split(\n"
                    f"        df, test_size={float(params['test_percent']) / 100.0!r}, random_state={int(params['seed'])!r}\n"
                    "    )"
                )
            lines.append(f"    train_df, test_df = {call}")
            lines.append('    train_df.to_parquet(outputs["train"], index=False)')
            lines.append('    test_df.to_parquet(outputs["test"], index=False)')
            functions_code.append("\n".join(lines))
            continue

        if block_type == "one_hot_encode":
            cols = input_projection(nid, "in")
            rows = row_selection(nid, "in")
            columns = split_csv(params.get("columns") or "")
            max_categories = int(params.get("max_categories") or 20)
            categories = parse_one_hot_categories(params.get("categories") or "", columns)
            lines = [
                f"def {fn}(inputs, outputs, connections):",
                f'    df = _read_projected(inputs["in"], {cols!r}, {rows!r})',
                (
                    f"    out_df, learned = _apply_one_hot(df, {columns!r}, "
                    f"{max_categories!r}, {categories!r})"
                ),
                '    out_df.to_parquet(outputs["out"], index=False)',
                '    with open(outputs["out"] + ".categories.json", "w", encoding="utf-8") as f:',
                "        json.dump(learned, f, ensure_ascii=False, indent=2)",
            ]
            functions_code.append("\n".join(lines))
            continue

        if block_type == "drop_duplicates":
            cols = input_projection(nid, "in")
            rows = row_selection(nid, "in")
            subset = split_csv(params.get("columns") or "") or None
            keep = str(params.get("keep") or "first").strip().lower()
            lines = [
                f"def {fn}(inputs, outputs, connections):",
                f'    df = _read_projected(inputs["in"], {cols!r}, {rows!r})',
                f"    df = df.drop_duplicates(subset={subset!r}, keep={keep!r}).reset_index(drop=True)",
                '    df.to_parquet(outputs["out"], index=False)',
            ]
            functions_code.append("\n".join(lines))
            continue

        if block_type == "cross_validate":
            cols = input_projection(nid, "train")
            rows = row_selection(nid, "train")
            model_type = params["model_type"]
            info = MODEL_TYPES[model_type]
            model_info = schemas[nid]["model"]
            features = model_info["features"]
            target = model_info["target"]
            task = info["task"]
            seed = int(params.get("seed") or 0)
            cv = int(params.get("cv") or 5)
            ctor = estimator_expr(model_type, seed, params.get("hyperparams") or "{}")
            meta = {
                "model_type": model_type,
                "operation": "cross_validate",
                "version": 1,
                "task": task,
                "target": target,
                "features": features,
                "target_type": model_info.get("target_type", "DOUBLE"),
                "has_proba": bool(model_info.get("has_proba", False)),
                "seed": seed,
                "hyperparams": parse_hyperparams(params.get("hyperparams") or "{}"),
                "cv": cv,
            }
            meta_src = pprint.pformat(meta, sort_dicts=False, width=110).replace("\n", "\n    ")
            lines = [
                f"def {fn}(inputs, outputs, connections):",
                f'    df = _read_projected(inputs["train"], {cols!r}, {rows!r})',
                f"    features = {features!r}",
                f"    target = {target!r}",
                "    X = df[features]",
                "    y = df[target]",
                f"    model = {ctor}",
                f"    cv = {cv}",
                f"    task = {task!r}",
                f"    seed = {seed}",
                '    if task == "classification":',
                "        if len(y) < cv:",
                '            raise RuntimeError("Число строк меньше числа фолдов cv")',
                "        class_counts = y.value_counts()",
                "        if int(class_counts.min()) < cv:",
                '            raise RuntimeError("Число объектов наименьшего класса меньше числа фолдов cv")',
                "        splitter = StratifiedKFold(n_splits=cv, shuffle=True, random_state=seed)",
                '        scoring = {"accuracy": "accuracy", "f1": "f1_weighted"}',
                f"        if {bool(model_info.get('has_proba', False))!r} and int(y.nunique()) == 2:",
                '            scoring["roc_auc"] = "roc_auc"',
                "    else:",
                "        if len(y) < cv:",
                '            raise RuntimeError("Число строк меньше числа фолдов cv")',
                "        splitter = KFold(n_splits=cv, shuffle=True, random_state=seed)",
                (
                    '        scoring = {"r2": "r2", "rmse": "neg_root_mean_squared_error", '
                    '"mae": "neg_mean_absolute_error"}'
                ),
                "    res = cross_validate(model, X, y, cv=splitter, scoring=scoring, error_score='raise')",
                "    cv_metrics = {}",
                "    for name in scoring:",
                '        vals = np.asarray(res["test_" + name], dtype=float)',
                '        if name in ("rmse", "mae"):',
                "            vals = -vals",
                (
                    '        cv_metrics[name] = {"mean": _clean_metric(float(np.mean(vals))), '
                    '"std": _clean_metric(float(np.std(vals)))}'
                ),
                "    model.fit(X, y)",
                '    joblib.dump(model, outputs["model"])',
                "    meta = " + meta_src,
                '    meta["cv_metrics"] = cv_metrics',
                '    meta["metrics"] = {name: stats["mean"] for name, stats in cv_metrics.items()}',
                '    meta["feature_importance"] = _feature_importance(model, features)',
                '    with open(outputs["model"] + ".meta.json", "w", encoding="utf-8") as f:',
                "        json.dump(meta, f, ensure_ascii=False, indent=2)",
                "    node_metrics = {}",
                "    for name, stats in cv_metrics.items():",
                '        node_metrics[name + "_mean"] = stats["mean"]',
                '        node_metrics[name + "_std"] = stats["std"]',
                '        node_metrics[name] = stats["mean"]',
                '    with open(outputs["model"] + ".metrics.json", "w", encoding="utf-8") as f:',
                "        json.dump(node_metrics, f, ensure_ascii=False, indent=2)",
            ]
            functions_code.append("\n".join(lines))
            continue

        if block_type == "tune_model":
            cols = input_projection(nid, "train")
            rows = row_selection(nid, "train")
            model_type = params["model_type"]
            info = MODEL_TYPES[model_type]
            model_info = schemas[nid]["model"]
            features = model_info["features"]
            target = model_info["target"]
            task = info["task"]
            seed = int(params.get("seed") or 0)
            cv = int(params.get("cv") or 5)
            method = str(params.get("method") or "grid").strip().lower()
            display_scoring, sklearn_scoring, invert_score = resolve_tune_scoring(
                params.get("scoring") or "auto", task
            )
            max_seconds = float(params.get("max_seconds") or 0)
            base_hp = parse_hyperparams(params.get("hyperparams") or "{}")
            base_kwargs = dict(info.get("defaults", {}))
            base_kwargs.update(base_hp)
            if info.get("random_state"):
                base_kwargs["random_state"] = seed
            grid = validate_tune_grid(model_type, params.get("param_grid") or "{}")
            planned_n_iter = 1
            for values in grid.values():
                planned_n_iter *= len(values)
            candidates = build_tune_candidates(params, model_type)
            meta = {
                "model_type": model_type,
                "operation": "tune_model",
                "version": 1,
                "task": task,
                "target": target,
                "features": features,
                "target_type": model_info.get("target_type", "DOUBLE"),
                "has_proba": bool(model_info.get("has_proba", False)),
                "seed": seed,
                "method": method,
                "scoring": display_scoring,
                "cv": cv,
                "max_seconds": max_seconds,
            }
            meta_src = pprint.pformat(meta, sort_dicts=False, width=110).replace("\n", "\n    ")
            kwargs_expr = pprint.pformat(base_kwargs, sort_dicts=False, width=110)
            candidates_src = pprint.pformat(candidates, sort_dicts=False, width=110)
            base_hp_src = pprint.pformat(base_hp, sort_dicts=False, width=110)
            lines = [
                f"def {fn}(inputs, outputs, connections):",
                f'    df = _read_projected(inputs["train"], {cols!r}, {rows!r})',
                f"    features = {features!r}",
                f"    target = {target!r}",
                "    X = df[features]",
                "    y = df[target]",
                f"    task = {task!r}",
                f"    cv = {cv}",
                f"    seed = {seed}",
                f"    base_kwargs = {kwargs_expr}",
                f"    base_hp = {base_hp_src}",
                f"    candidates = {candidates_src}",
                f"    planned_n_iter = {planned_n_iter}",
                f"    model_cls = {info['cls']}",
                f"    max_seconds = {max_seconds!r}",
                f"    scoring = {sklearn_scoring!r}",
                f"    invert_score = {invert_score!r}",
                '    if task == "classification":',
                "        if len(y) < cv:",
                '            raise RuntimeError("Число строк меньше числа фолдов cv")',
                "        class_counts = y.value_counts()",
                "        if int(class_counts.min()) < cv:",
                '            raise RuntimeError("Число объектов наименьшего класса меньше числа фолдов cv")',
                "        splitter = StratifiedKFold(n_splits=cv, shuffle=True, random_state=seed)",
                '        if scoring == "roc_auc" and int(y.nunique()) > 2:',
                '            scoring = "roc_auc_ovr_weighted"',
                "    else:",
                "        if len(y) < cv:",
                '            raise RuntimeError("Число строк меньше числа фолдов cv")',
                "        splitter = KFold(n_splits=cv, shuffle=True, random_state=seed)",
                "    start = time.monotonic()",
                "    deadline = start + max_seconds if max_seconds > 0 else None",
                "    results = []",
                "    best = None",
                "    best_rank = None",
                "    best_kwargs = None",
                "    stopped_early = False",
                "    for idx, cand in enumerate(candidates):",
                "        if deadline is not None and idx > 0 and time.monotonic() >= deadline:",
                "            stopped_early = True",
                "            break",
                "        kwargs = dict(base_kwargs)",
                "        kwargs.update(cand)",
                "        est = model_cls(**kwargs)",
                "        cv_res = cross_validate(est, X, y, cv=splitter, scoring=scoring, error_score='raise')",
                '        vals = np.asarray(cv_res["test_score"], dtype=float)',
                "        if invert_score:",
                "            vals = -vals",
                "        mean_val = _clean_metric(float(np.mean(vals)))",
                "        std_val = _clean_metric(float(np.std(vals)))",
                (
                    '        results.append({"params": dict(cand), "score": mean_val, '
                    '"std": std_val, "fold_scores": [_clean_metric(v) for v in vals.tolist()]})'
                ),
                "        rank = float(mean_val) if mean_val is not None else float('-inf')",
                "        if invert_score:",
                "            rank = -rank",
                "        if best is None or best_rank is None or rank > best_rank + 1e-12:",
                "            best = results[-1]",
                "            best_rank = rank",
                "            best_kwargs = kwargs",
                "        if deadline is not None and idx + 1 < len(candidates) and time.monotonic() >= deadline:",
                "            stopped_early = True",
                "            break",
                "    if best is None or best_kwargs is None:",
                '        raise RuntimeError("Не удалось подобрать гиперпараметры: не оценено ни одной комбинации")',
                "    model = model_cls(**best_kwargs)",
                "    model.fit(X, y)",
                '    joblib.dump(model, outputs["model"])',
                "    elapsed = float(time.monotonic() - start)",
                "    n_iter = len(results)",
                "    time_limit_reached = bool(max_seconds > 0 and (stopped_early or elapsed >= max_seconds))",
                "    best_user_params = dict(base_hp)",
                '    best_user_params.update(best["params"])',
                "    meta = " + meta_src,
                "    meta.update({",
                '        "hyperparams": best_user_params,',
                '        "best_params": best["params"],',
                '        "best_score": best["score"],',
                '        "n_iter": n_iter,',
                '        "planned_n_iter": planned_n_iter,',
                '        "elapsed": round(elapsed, 6),',
                '        "time_limit_reached": time_limit_reached,',
                '        "stopped_early": stopped_early,',
                '        "candidates": results,',
                '        "has_proba": bool(task == "classification" and hasattr(model, "predict_proba")),',
                '        "feature_importance": _feature_importance(model, features),',
                "    })",
                "    meta['tuning_report'] = {",
                f'        "method": {method!r}, "scoring": {display_scoring!r}, "cv": cv,',
                '        "n_iter": n_iter, "planned_n_iter": planned_n_iter,',
                '        "elapsed": round(elapsed, 6), "time_limit_reached": time_limit_reached,',
                '        "stopped_early": stopped_early, "best_params": best["params"],',
                '        "best_score": best["score"], "scores": results,',
                "    }",
                f"    meta['metrics'] = {{{display_scoring!r}: best['score'], 'best_score': best['score']}}",
                f"    meta['method'] = {method!r}",
                f"    meta['scoring'] = {display_scoring!r}",
                '    with open(outputs["model"] + ".meta.json", "w", encoding="utf-8") as f:',
                "        json.dump(meta, f, ensure_ascii=False, indent=2)",
                '    node_metrics = {"best_score": best["score"], "n_iter": n_iter, '
                '"elapsed": round(elapsed, 6), "cv": cv}',
                '    if best["std"] is not None:',
                '        node_metrics["best_score_std"] = best["std"]',
                f"    node_metrics[{display_scoring!r}] = best['score']",
                '    with open(outputs["model"] + ".metrics.json", "w", encoding="utf-8") as f:',
                "        json.dump(node_metrics, f, ensure_ascii=False, indent=2)",
            ]
            functions_code.append("\n".join(lines))
            continue

        if block_type == "train":
            cols = input_projection(nid, "train")
            rows = row_selection(nid, "train")
            model_type = params["model_type"]
            info = MODEL_TYPES[model_type]
            model_info = schemas[nid]["model"]
            features = model_info["features"]
            target = model_info["target"]
            hp = parse_hyperparams(params.get("hyperparams") or "{}")
            merged = dict(info.get("defaults", {}))
            merged.update(hp)
            if info.get("random_state"):
                merged["random_state"] = int(params.get("seed") or 0)
            kwargs = ", ".join(f"{k}={v!r}" for k, v in merged.items())
            cls = info["cls"]
            meta = {
                "model_type": model_type,
                "version": 1,
                "task": info["task"],
                "target": target,
                "features": features,
                "target_type": model_info.get("target_type", "DOUBLE"),
                "has_proba": bool(model_info.get("has_proba", False)),
                "seed": int(params.get("seed") or 0),
                "hyperparams": hp,
            }
            meta_src = pprint.pformat(meta, sort_dicts=False, width=110)
            lines = [
                f"def {fn}(inputs, outputs, connections):",
                f'    df = _read_projected(inputs["train"], {cols!r}, {rows!r})',
                f"    features = {features!r}",
                f"    target = {target!r}",
                f"    model = {cls}({kwargs})",
                "    model.fit(df[features], df[target])",
                '    joblib.dump(model, outputs["model"])',
                "    meta = " + meta_src.replace("\n", "\n    "),
                '    meta["feature_importance"] = _feature_importance(model, features)',
                '    with open(outputs["model"] + ".meta.json", "w", encoding="utf-8") as f:',
                "        json.dump(meta, f, ensure_ascii=False, indent=2)",
            ]
            functions_code.append("\n".join(lines))
            continue

        if block_type == "metamodel":
            cols = input_projection(nid, "train")
            rows = row_selection(nid, "train")
            model_info = schemas[nid]["model"]
            task = model_info["task"]
            features = model_info["features"]
            target = model_info["target"]
            ensemble = str(params.get("ensemble") or "stacking").lower()
            base_ids = split_csv(params.get("base_models") or "")
            seed = int(params.get("seed") or 0)
            meta = {
                "model_type": "metamodel",
                "operation": "metamodel",
                "version": 1,
                "ensemble": ensemble,
                "base_models": base_ids,
                "meta_model": params.get("meta_model") if ensemble == "stacking" else None,
                "voting": (
                    model_info.get("voting")
                    if ensemble == "voting" and task == "classification"
                    else None
                ),
                "cv": int(params.get("cv") or 3) if ensemble == "stacking" else None,
                "task": task,
                "target": target,
                "features": features,
                "target_type": model_info.get("target_type", "DOUBLE"),
                "has_proba": bool(model_info.get("has_proba", False)),
                "seed": seed,
                "hyperparams": parse_hyperparams(params.get("meta_hyperparams") or "{}") if ensemble == "stacking" else {},
            }
            lines = [
                f"def {fn}(inputs, outputs, connections):",
                f'    df = _read_projected(inputs["train"], {cols!r}, {rows!r})',
                f"    features = {features!r}",
                f"    target = {target!r}",
                "    base_estimators = [",
            ]
            for idx, base_id in enumerate(base_ids):
                ctor = estimator_expr(base_id, seed)
                lines.append(f'        ("base_{idx}_{_sanitize(base_id)}", {ctor}),')
            lines.append("    ]")
            if ensemble == "stacking":
                meta_ctor = estimator_expr(
                    params["meta_model"], seed, params.get("meta_hyperparams") or "{}"
                )
                cv = int(params.get("cv") or 3)
                cls_name = "StackingClassifier" if task == "classification" else "StackingRegressor"
                lines.append(
                    f"    model = {cls_name}(estimators=base_estimators, final_estimator={meta_ctor}, cv={cv})"
                )
            elif task == "classification":
                voting = model_info.get("voting") or ("soft" if meta["has_proba"] else "hard")
                lines.append(
                    f'    model = VotingClassifier(estimators=base_estimators, voting="{voting}")'
                )
            else:
                lines.append("    model = VotingRegressor(estimators=base_estimators)")
            lines += [
                "    model.fit(df[features], df[target])",
                '    joblib.dump(model, outputs["model"])',
                "    meta = " + pprint.pformat(meta, sort_dicts=False, width=110).replace("\n", "\n    "),
            ]
            if ensemble == "stacking":
                cv_value = int(params.get("cv") or 3)
                lines += [
                    f"    oof = cross_val_predict(clone(model), df[features], df[target], cv={cv_value})",
                    '    if meta["task"] == "classification":',
                    '        oof_metrics = {"accuracy": float(accuracy_score(df[target], oof)), "f1": float(f1_score(df[target], oof, average="weighted", zero_division=0))}',
                    "    else:",
                    '        oof_metrics = {"rmse": float(mean_squared_error(df[target], oof) ** 0.5), "mae": float(mean_absolute_error(df[target], oof)), "r2": float(r2_score(df[target], oof))}',
                    '    meta["oof_metrics"] = {k: (None if isinstance(v, float) and not math.isfinite(v) else v) for k, v in oof_metrics.items()}',
                ]
            lines += [
                '    with open(outputs["model"] + ".meta.json", "w", encoding="utf-8") as f:',
                "        json.dump(meta, f, ensure_ascii=False, indent=2)",
            ]
            functions_code.append("\n".join(lines))
            continue

        if block_type == "finetune":
            cols = input_projection(nid, "train")
            rows = row_selection(nid, "train")
            mode = str(params.get("mode") or "partial_fit")
            batch_size = int(params.get("batch_size") or 0)
            epochs = int(params.get("epochs") or 1)
            if mode != "partial_fit":
                batch_size = 0
                epochs = 1
            lines = [
                f"def {fn}(inputs, outputs, connections):",
                '    model = joblib.load(inputs["model"])',
                '    with open(inputs["model"] + ".meta.json", encoding="utf-8") as f:',
                "        meta = json.load(f)",
                f'    df = _read_projected(inputs["train"], {cols!r}, {rows!r})',
                '    X = df[meta["features"]]',
                '    y = df[meta["target"]]',
            ]
            if mode == "partial_fit":
                lines += [
                    '    if meta["task"] == "classification":',
                    '        classes_raw = getattr(model, "classes_", None)',
                    "        classes = list(classes_raw) if classes_raw is not None else list(pd.unique(y))",
                    "        known = set(classes)",
                    "        unknown = [v for v in list(pd.unique(y)) if v not in known]",
                    "        if unknown:",
                    '            raise RuntimeError("Дообучение: в данных новые классы: " + ", ".join(map(str, unknown)))',
                    f"    batch_size = {batch_size}",
                    f"    epochs = {epochs}",
                    "    starts = range(0, len(X), batch_size) if batch_size > 0 else [0]",
                    "    for _epoch in range(epochs):",
                    "        for _start in starts:",
                    "            X_part = X.iloc[_start:_start + batch_size] if batch_size > 0 else X",
                    "            y_part = y.iloc[_start:_start + batch_size] if batch_size > 0 else y",
                    '            if meta["task"] == "classification":',
                    "                model.partial_fit(X_part, y_part, classes=classes)",
                    "            else:",
                    "                model.partial_fit(X_part, y_part)",
                ]
            elif mode == "warm_start":
                lines += [
                    "    batch_size = 0",
                    "    epochs = 1",
                    '    model.set_params(warm_start=True)',
                    "    model.fit(X, y)",
                ]
            else:
                lines += [
                    "    batch_size = 0",
                    "    epochs = 1",
                    "    model = clone(model)",
                    "    model.fit(X, y)",
                ]
            lines += [
                '    joblib.dump(model, outputs["model"])',
                "    meta = dict(meta)",
                '    parent_id = meta.pop("registry_id", None)',
                "    if parent_id:",
                '        meta["parent_model_id"] = parent_id',
                '    meta["feature_importance"] = _feature_importance(model, meta["features"])',
                '    meta["version"] = int(meta.get("version") or 1) + 1',
                '    meta["operation"] = "finetune"',
                f'    meta["finetune_mode"] = {mode!r}',
                '    meta["finetune_rows"] = int(len(df))',
                '    meta["finetune_batch_size"] = batch_size',
                '    meta["finetune_epochs"] = epochs',
                '    with open(outputs["model"] + ".meta.json", "w", encoding="utf-8") as f:',
                "        json.dump(meta, f, ensure_ascii=False, indent=2)",
            ]
            functions_code.append("\n".join(lines))
            continue

        if block_type == "model_input":
            model_id = params.get("model_id") or ""
            lines = [
                f"def {fn}(inputs, outputs, connections):",
                f'    art = MODEL_ARTIFACTS[{model_id!r}]',
                '    with open(outputs["model"], "wb") as f:',
                '        f.write(base64.b64decode(art["artifact_b64"]))',
                '    meta = json.loads(art["meta_text"]) if art["meta_text"] else {}',
                f'    meta["registry_id"] = {model_id!r}',
                '    with open(outputs["model"] + ".meta.json", "w", encoding="utf-8") as f:',
                '        json.dump(meta, f, ensure_ascii=False, indent=2)',
            ]
            functions_code.append("\n".join(lines))
            continue

        if block_type in ("evaluate", "predict"):
            cols = input_projection(nid, "data")
            rows = row_selection(nid, "data")
            pred_col = (params.get("prediction_column") or "prediction").strip() or "prediction"
            lines = [
                f"def {fn}(inputs, outputs, connections):",
                '    bundle = joblib.load(inputs["model"])',
                '    with open(inputs["model"] + ".meta.json", encoding="utf-8") as f:',
                "        meta = json.load(f)",
                f'    df = _read_projected(inputs["data"], {cols!r}, {rows!r})',
                '    X = df[meta["features"]]',
                f"    pred_col = {pred_col!r}",
                "    df[pred_col] = bundle.predict(X)",
                "    proba_bin = None",
                '    if meta["task"] == "classification" and meta.get("has_proba", hasattr(bundle, "predict_proba")):',
                "        proba = bundle.predict_proba(X)",
                "        if proba.shape[1] == 2:",
                '            df[pred_col + "_proba"] = proba[:, 1]',
                "            proba_bin = proba[:, 1]",
                "        else:",
                '            df[pred_col + "_proba"] = proba.max(axis=1)',
                '    df.to_parquet(outputs["out"], index=False)',
            ]
            if block_type == "predict":
                sqlite_path = str(params.get("sqlite_path") or "").strip()
                sqlite_table = str(params.get("sqlite_table") or "predictions").strip() or "predictions"
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", sqlite_table):
                    raise ValueError(f"Недопустимое имя таблицы SQLite: {sqlite_table}")
                if sqlite_path:
                    lines += [
                        f"    _sqlite_path = {sqlite_path!r}",
                        "    if _sqlite_path:",
                        "        import os as _os",
                        "        import sqlite3 as _sqlite3",
                        "        _parent = _os.path.dirname(_os.path.abspath(_sqlite_path))",
                        "        _os.makedirs(_parent, exist_ok=True)",
                        "        with _sqlite3.connect(_sqlite_path) as _con:",
                        f"            df.to_sql({sqlite_table!r}, _con, if_exists=\"replace\", index=False)",
                    ]
            if block_type == "evaluate":
                lines += [
                    '    y_true = df[meta["target"]]',
                    "    metrics = {}",
                    '    if meta["task"] == "classification":',
                    '        metrics["accuracy"] = float(accuracy_score(y_true, df[pred_col]))',
                    '        metrics["precision"] = float(precision_score(y_true, df[pred_col], average="weighted", zero_division=0))',
                    '        metrics["recall"] = float(recall_score(y_true, df[pred_col], average="weighted", zero_division=0))',
                    '        metrics["f1"] = float(f1_score(y_true, df[pred_col], average="weighted", zero_division=0))',
                    "        if proba_bin is not None:",
                    "            try:",
                    '                metrics["roc_auc"] = float(roc_auc_score(y_true == bundle.classes_[1], proba_bin))',
                    "            except ValueError:",
                    "                pass",
                    "    else:",
                    '        metrics["rmse"] = float(mean_squared_error(y_true, df[pred_col]) ** 0.5)',
                    '        metrics["mae"] = float(mean_absolute_error(y_true, df[pred_col]))',
                    '        metrics["r2"] = float(r2_score(y_true, df[pred_col]))',
                    '    metrics = {k: (None if isinstance(v, float) and not math.isfinite(v) else v) for k, v in metrics.items()}',
                    '    with open(outputs["out"] + ".metrics.json", "w", encoding="utf-8") as f:',
                    "        json.dump(metrics, f, ensure_ascii=False, indent=2)",
                ]
            functions_code.append("\n".join(lines))
            continue

        raise ValueError(f"Не умею генерировать код для блока: {block_type}")

    # Connections (only those used by the graph) and embedded model artifacts
    used_connections: set[str] = set()
    for node in nodes.values():
        if node.type == "sql_source":
            cid = params_map.get(node.id, {}).get("connection_id")
            if cid:
                used_connections.add(cid)
    connections = {}
    embedded_files: dict[str, str] = {}
    for c in store.list_connections():
        if c["id"] not in used_connections:
            continue
        entry = {
            "name": c["name"],
            "kind": c["kind"],
            "host": c.get("host"),
            "port": c.get("port"),
            "database": c.get("database"),
            "username": c.get("username"),
            "password_env": safe_password_env(c.get("password_env")),
            "options": safe_connection_options_json(c.get("options")),
        }
        if str(c.get("kind") or "").lower() in ("sqlite", "duckdb", "sqlite3"):
            db_path = Path(str(c.get("database") or ""))
            if db_path.is_file():
                embedded_files[c["id"]] = base64.b64encode(db_path.read_bytes()).decode("ascii")
                entry["embedded_key"] = c["id"]
        connections[c["id"]] = entry
    dataset_artifacts: dict[str, dict[str, str]] = {}
    for node in nodes.values():
        if node.type == "file_source":
            p = params_map.get(node.id, {})
            did = p.get("dataset_id") or ""
            rec = store.get_dataset(did) if did else None
            if not rec:
                raise ValueError(f"Датасет не найден: {did or '—'}")
            dataset_path = Path(str(rec.get("path") or ""))
            if not dataset_path.is_file():
                raise ValueError(f"Файл датасета не найден: {did}")
            dataset_artifacts[did] = {
                "content_b64": base64.b64encode(dataset_path.read_bytes()).decode("ascii"),
                "format": str(rec.get("format") or "csv").lower(),
            }
    model_artifacts: dict[str, dict[str, str]] = {}
    for node in nodes.values():
        if node.type == "model_input":
            p = params_map.get(node.id, {})
            mid = p.get("model_id") or ""
            rec = store.get_model(mid) if mid else None
            if not rec:
                raise ValueError(f"Сохранённая модель не найдена: {mid}")
            artifact_path = Path(str(rec.get("path") or ""))
            if not artifact_path.is_file():
                raise ValueError(f"Файл сохранённой модели не найден: {mid}")
            meta_text = ""
            meta_path = Path(str(artifact_path) + ".meta.json")
            if meta_path.is_file():
                meta_text = meta_path.read_text(encoding="utf-8")
            model_artifacts[mid] = {
                "artifact_b64": base64.b64encode(artifact_path.read_bytes()).decode("ascii"),
                "meta_text": meta_text,
            }

    model_imports: dict[str, list[str]] = {}
    for info in MODEL_TYPES.values():
        bucket = model_imports.setdefault("sklearn." + info["module"], [])
        if info["cls"] not in bucket:
            bucket.append(info["cls"])
    extra_imports = {
        "sklearn.base": ["clone"],
        "sklearn.ensemble": ["StackingClassifier", "StackingRegressor", "VotingClassifier", "VotingRegressor"],
    }
    for module, names in extra_imports.items():
        bucket = set(model_imports.get(module, [])) | set(names)
        model_imports[module] = sorted(bucket)
    model_import_lines = "\n".join(
        f"from {module} import {', '.join(sorted(classes))}"
        for module, classes in sorted(model_imports.items())
    )

    helpers = '''# -*- coding: utf-8 -*-
# Сгенерировано ML Studio. Скрипт самостоятельный: запускается без backend.
import atexit
import base64
import json
import math
import os
import re
import shutil
import tempfile
import time

import duckdb
import joblib
import numpy as np
import pandas as pd
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import URL

__MODEL_IMPORTS__
from sklearn.metrics import (
    accuracy_score,
    f1_score,
    mean_absolute_error,
    mean_squared_error,
    precision_score,
    r2_score,
    recall_score,
    roc_auc_score,
)
from sklearn.model_selection import (
    KFold,
    StratifiedKFold,
    cross_val_predict,
    cross_validate,
    train_test_split,
)


def _clean_metric(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _cat_label(value):
    if isinstance(value, (bool, np.bool_)):
        return "True" if bool(value) else "False"
    if isinstance(value, (int, np.integer)):
        return str(int(value))
    if isinstance(value, (float, np.floating)):
        v = float(value)
        if math.isnan(v) or math.isinf(v):
            return str(v)
        if v.is_integer():
            return str(int(v))
        return str(v)
    return str(value)


def _apply_one_hot(df, columns, max_categories, categories):
    labels_by_col = {}
    for col in columns:
        if col not in df.columns:
            raise RuntimeError("Колонка не найдена для one-hot: " + str(col))
        label_series = df[col].map(lambda v: None if pd.isna(v) else _cat_label(v))
        explicit = categories.get(col) if categories else None
        if explicit is not None:
            labels = [str(v) for v in list(explicit)[:max_categories]]
        else:
            counts = label_series.dropna().value_counts()
            items = sorted(
                ((str(k), int(v)) for k, v in counts.items()),
                key=lambda kv: (-kv[1], kv[0]),
            )
            labels = sorted(k for k, _ in items[:max_categories])
        labels_by_col[col] = labels
    parts = []
    used = set(c for c in df.columns if c not in labels_by_col)
    for col in df.columns:
        if col not in labels_by_col:
            parts.append(df[col])
            continue
        label_series = df[col].map(lambda v: None if pd.isna(v) else _cat_label(v))
        for label in labels_by_col[col]:
            name = f"{col}__{label}"
            if name in used:
                raise RuntimeError("Колонка one-hot уже существует: " + name)
            used.add(name)
            parts.append((label_series == label).astype("int64").rename(name))
    if not parts:
        return pd.DataFrame(index=df.index), labels_by_col
    return pd.concat(parts, axis=1), labels_by_col


def _fill_sql(sql, inputs):
    for port, path in inputs.items():
        sql = sql.replace("@@" + port + "@@", str(path).replace("'", "''"))
    return sql


def _duck_copy(sql, out_path):
    con = duckdb.connect()
    try:
        out = str(out_path).replace("'", "''")
        con.sql("COPY (" + sql + ") TO '" + out + "' (FORMAT PARQUET)")
    finally:
        con.close()


def _read_embedded_dataset(dataset_id, out_path):
    art = DATASET_ARTIFACTS.get(dataset_id)
    if not art:
        raise RuntimeError("Датасет не найден в экспортированном скрипте: " + str(dataset_id))
    fmt = str(art.get("format") or "csv").strip().lower()
    suffix = ".parquet" if fmt == "parquet" else ".csv"
    tmp_dir = tempfile.mkdtemp(prefix="mlstudio_dataset_")
    try:
        path = os.path.join(tmp_dir, "data" + suffix)
        with open(path, "wb") as f:
            f.write(base64.b64decode(art["content_b64"]))
        con = duckdb.connect()
        try:
            escaped = path.replace("'", "''")
            src = (
                "read_parquet('" + escaped + "')"
                if fmt == "parquet"
                else "read_csv_auto('" + escaped + "')"
            )
            out = str(out_path).replace("'", "''")
            con.sql("COPY (SELECT * FROM " + src + ") TO '" + out + "' (FORMAT PARQUET)")
        finally:
            con.close()
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _read_projected(path, columns=None, rows=None):
    rows = rows or {}
    mode = rows.get("mode") or "all"
    flt = (rows.get("filter") or "").strip()
    limit = rows.get("limit")
    offset = int(rows.get("offset") or 0)
    use_sql = (mode == "filter" and flt) or (mode in ("first", "range") and limit) or offset > 0
    if use_sql:
        con = duckdb.connect()
        try:
            cols = ", ".join('"' + str(c).replace('"', '""') + '"' for c in columns) if columns else "*"
            src = "read_parquet('" + str(path).replace("'", "''") + "')"
            sql = "SELECT " + cols + " FROM " + src
            if mode == "filter" and flt:
                sql += " WHERE (" + flt + ")"
            if mode in ("first", "range") and limit:
                sql += " LIMIT " + str(int(limit))
            elif offset > 0:
                sql += " LIMIT 9223372036854775807"
            if offset > 0 and mode != "first":
                sql += " OFFSET " + str(offset)
            return con.sql(sql).df()
        finally:
            con.close()
    df = pd.read_parquet(path)
    if columns:
        df = df[list(columns)]
    return df


def _feature_importance(model, features):
    vals = getattr(model, "feature_importances_", None)
    if vals is None:
        coef = getattr(model, "coef_", None)
        if coef is not None:
            arr = np.asarray(coef, dtype=float)
            vals = np.abs(arr).mean(axis=0) if arr.ndim > 1 else np.abs(arr)
    if vals is None:
        return None
    arr = np.abs(np.asarray(vals, dtype=float)).ravel()
    if len(arr) != len(features):
        return None
    total = float(arr.sum())
    if not math.isfinite(total) or total <= 0:
        return None
    items = sorted(
        ({"feature": str(f), "importance": round(float(v) / total, 6)} for f, v in zip(features, arr)),
        key=lambda item: item["importance"],
        reverse=True,
    )
    return items


def _parse_options(raw):
    if isinstance(raw, dict):
        return raw
    text_value = str(raw or "").strip()
    return json.loads(text_value) if text_value else {}


def _materialize_embedded(profile):
    key = profile.get("embedded_key")
    if not key or key not in EMBEDDED_FILES:
        return profile, None
    suffix = ".duckdb" if str(profile.get("kind") or "").lower() == "duckdb" else ".sqlite"
    tmp_dir = tempfile.mkdtemp(prefix="mlstudio_db_")
    atexit.register(shutil.rmtree, tmp_dir, True)
    path = os.path.join(tmp_dir, "data" + suffix)
    with open(path, "wb") as f:
        f.write(base64.b64decode(EMBEDDED_FILES[key]))
    profile = dict(profile)
    profile["database"] = path
    return profile, tmp_dir


def _attach_temp_cleanup(engine, tmp_dir):
    if tmp_dir:
        @event.listens_for(engine, "engine_disposed")
        def _cleanup_disposed(_engine):
            shutil.rmtree(tmp_dir, ignore_errors=True)
    return engine


def _make_engine(profile):
    profile, tmp_dir = _materialize_embedded(profile)
    kind = str(profile.get("kind") or "").strip().lower()
    aliases = {
        "sqlite3": "sqlite",
        "postgresql": "postgres",
        "redshift": "postgres",
        "mariadb": "mysql",
        "sqlserver": "mssql",
        "oracle": "oracle",
    }
    kind = aliases.get(kind, kind)
    database = profile.get("database")
    if not database:
        raise ValueError("Не указана база данных или путь к файлу")
    if kind in ("sqlite", "duckdb"):
        _data_root = os.environ.get("MLSTUDIO_DATA_DIR")
        if _data_root:
            _db_path = os.path.realpath(os.path.expanduser(str(database)))
            _root_path = os.path.realpath(os.path.expanduser(_data_root))
            if (
                os.path.dirname(_db_path) == _root_path
                and os.path.basename(_db_path)
                in ("app.db", "app.db-wal", "app.db-shm", "app.db-journal")
            ):
                raise ValueError("Файл локальной БД не может указывать на внутреннюю базу ML Studio")
    if kind == "sqlite":
        return _attach_temp_cleanup(create_engine("sqlite:///" + str(database)), tmp_dir)
    if kind == "duckdb":
        return _attach_temp_cleanup(
            create_engine(
                "duckdb:///" + str(database),
                connect_args={"config": {"enable_external_access": False}},
            ),
            tmp_dir,
        )
    drivers = {
        "postgres": "postgresql+psycopg",
        "mysql": "mysql+pymysql",
        "mssql": "mssql+pymssql",
        "oracle": "oracle+oracledb",
        "clickhouse": "clickhouse+http",
        "snowflake": "snowflake",
    }
    driver = drivers.get(kind)
    if not driver:
        raise ValueError("Неизвестный тип подключения: " + str(kind))
    options = _parse_options(profile.get("options"))
    password_env = str(profile.get("password_env") or "").strip()
    if password_env and not re.fullmatch(r"MLSTUDIO_[A-Z0-9_]+", password_env):
        raise ValueError("password_env должен начинаться с MLSTUDIO_")
    password = os.environ.get(password_env, "") if password_env else ""
    port = None
    if profile.get("port"):
        port = int(profile["port"])
        if not (1 <= port <= 65535):
            raise ValueError("port должен быть от 1 до 65535")
    if kind == "oracle":
        query = {str(k): str(v) for k, v in options.items()}
        oracle_db = None
        if "sid" in query and "service_name" not in query:
            oracle_db = query.pop("sid")
        elif "service_name" not in query:
            query["service_name"] = str(database)
        return _attach_temp_cleanup(create_engine(
            URL.create(
                driver,
                username=profile.get("username") or None,
                password=password or None,
                host=profile.get("host") or None,
                port=port,
                database=oracle_db,
                query=query,
            )
        ), tmp_dir)
    if kind == "snowflake":
        return _attach_temp_cleanup(create_engine(
            URL.create(
                driver,
                username=profile.get("username") or None,
                password=password or None,
                host=profile.get("host") or None,
                port=port,
                database=str(database),
                query={str(k): str(v) for k, v in options.items()},
            )
        ), tmp_dir)
    return _attach_temp_cleanup(create_engine(
        URL.create(
            driver,
            username=profile.get("username") or None,
            password=password or None,
            host=profile.get("host") or None,
            port=port,
            database=str(database),
            query={str(k): str(v) for k, v in options.items()} or None,
        )
    ), tmp_dir)
'''.replace("__MODEL_IMPORTS__", model_import_lines)

    connections_src = pprint.pformat(connections, sort_dicts=False, width=110, compact=False)
    models_src = pprint.pformat(model_artifacts, sort_dicts=False, width=110)
    datasets_src = pprint.pformat(dataset_artifacts, sort_dicts=False, width=110)

    main_lines = ['def main(output_dir="out"):', "    os.makedirs(output_dir, exist_ok=True)"]
    var_names: dict[tuple[str, str], str] = {}
    for idx, nid in enumerate(order):
        node = nodes[nid]
        for port in [p["name"] for p in _block_outputs(node.type)]:
            ext = ".joblib" if _output_type(node.type, port) == "model" else ".parquet"
            var = f"p{idx}_{_sanitize(port)}"
            var_names[(nid, port)] = var
            filename = f"{idx:02d}_{_sanitize(nid)}_{_sanitize(port)}{ext}"
            main_lines.append(f'    {var} = os.path.join(output_dir, "{filename}")')
        in_args = []
        for inp in _block_inputs_def(node.type):
            edge = edges_in.get(nid, {}).get(inp["name"])
            if edge is not None:
                src_var = var_names.get((edge.source, edge.sourceHandle), "None")
                in_args.append(f"{inp['name']!r}: {src_var}")
        out_args = []
        for outp in _block_outputs(node.type):
            out_args.append(f"{outp['name']!r}: {var_names[(nid, outp['name'])]}")
        main_lines.append(
            f"    {fn_names[nid]}({{{', '.join(in_args)}}}, {{{', '.join(out_args)}}}, CONNECTIONS)"
        )
    main_lines.append('    print("Готово. Результаты: " + os.path.abspath(output_dir))')
    main_lines.append("")
    main_lines.append('if __name__ == "__main__":')
    main_lines.append("    import sys")
    main_lines.append('    main(sys.argv[1] if len(sys.argv) > 1 else "out")')

    code = "\n\n".join(
        [
            helpers.rstrip(),
            f"CONNECTIONS = {connections_src}",
            f"EMBEDDED_FILES = {embedded_files!r}",
            f"MODEL_ARTIFACTS = {models_src}",
            f"DATASET_ARTIFACTS = {datasets_src}",
            *functions_code,
            "\n".join(main_lines),
        ]
    ) + "\n"
    return {"code": code, "functions": fn_names, "order": order}


# port metadata localized here to avoid cirular imports
def _block_inputs(block_type: str) -> list[str]:
    return [p["name"] for p in _block_inputs_def(block_type)]


def _block_inputs_def(block_type: str) -> list[dict[str, str]]:
    from .blocks import BLOCKS

    return BLOCKS[block_type].inputs


def _block_outputs(block_type: str) -> list[dict[str, str]]:
    from .blocks import BLOCKS

    return BLOCKS[block_type].outputs


def _output_type(block_type: str, port: str) -> str:
    for p in _block_outputs(block_type):
        if p["name"] == port:
            return p["type"]
    return "table"
