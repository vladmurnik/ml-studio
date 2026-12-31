from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pandas as pd

from mlstudio.compiler import compile_graph
from mlstudio.graph import Graph, validate_graph
from mlstudio.storage import Store
from mlstudio.worker import execute_run


def _setup_store(tmp_path: Path) -> tuple[Store, str]:
    store = Store(tmp_path / "store")
    db = tmp_path / "prep.sqlite"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE data ("
        "id INTEGER, region TEXT, segment TEXT, amount REAL, city TEXT, "
        "age TEXT, flag INTEGER, dt TEXT, target INTEGER)"
    )
    rows = []
    for i in range(40):
        region = ["North", "North", "South", "South", "South", "East", "West", None][i % 8]
        segment = ["A", "B", "C"][i % 3]
        amount = None if i % 7 == 0 else float(i % 11)
        city = None if i % 5 == 0 else ["Moscow", "Moscow", "Kazan"][i % 3]
        age = str(20 + (i % 5))
        flag = i % 2
        dt = f"2025-01-{(i % 28) + 1:02d}"
        rows.append((i, region, segment, amount, city, age, flag, dt, i % 2))
    # Duplicate rows for dedup testing.
    rows.extend([rows[0], rows[1], rows[1]])
    con.executemany("INSERT INTO data VALUES (?,?,?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()
    cid = store.add_connection(
        {"name": "Prep", "kind": "sqlite", "database": str(db)}
    )["id"]
    return store, cid


def _simple_graph(cid: str, block_type: str, params: dict, query: str = "SELECT * FROM data") -> dict:
    return {
        "nodes": [
            {
                "id": "src",
                "type": "sql_source",
                "params": {"connection_id": cid, "query": query},
                "position": {"x": 0, "y": 0},
            },
            {
                "id": "node",
                "type": block_type,
                "params": params,
                "position": {"x": 300, "y": 0},
            },
        ],
        "edges": [
            {
                "id": "e1",
                "source": "src",
                "sourceHandle": "out",
                "target": "node",
                "targetHandle": "in",
            }
        ],
    }


def _run(store: Store, graph_dict: dict) -> tuple[dict, dict]:
    graph = Graph.model_validate(graph_dict)
    validation = validate_graph(graph, store)
    assert validation["ok"], validation["errors"]
    run = store.create_run("demo", graph_dict)
    assert execute_run(run["id"], store) == 0
    result = store.get_run(run["id"])
    assert result["status"] == "success", result["error"]
    return result, validation


def test_fill_missing_rules_global_and_validation(tmp_path: Path):
    store, cid = _setup_store(tmp_path)
    graph_dict = _simple_graph(
        cid,
        "fill_missing",
        {
            "columns": "amount",
            "strategy": "mean",
            "rules": "age = mode\ncity = constant: Unknown\nflag = mode",
        },
    )
    result, validation = _run(store, graph_dict)
    schema_types = {c["name"]: c["type"] for c in validation["schemas"]["node"]["out"]}
    assert schema_types["city"] == "VARCHAR"
    assert schema_types["amount"] == "DOUBLE"
    out = pd.read_parquet(result["nodes"]["node"]["outputs"]["out"])
    assert not out["city"].isna().any()
    assert set(out.loc[out["id"] % 5 == 0, "city"]) == {"Unknown"}
    assert not out["age"].isna().any()
    assert not out["flag"].isna().any()
    assert not out["amount"].isna().any()
    expected_mean = float(out["amount"].mean())
    assert abs(float(out.loc[out["id"] % 7 == 0, "amount"].iloc[0]) - expected_mean) < 1e-6

    # Per-column rule overrides the global strategy for that column.
    override = _simple_graph(
        cid,
        "fill_missing",
        {
            "columns": "amount",
            "strategy": "mean",
            "rules": "amount = median",
        },
    )
    result2, _ = _run(store, override)
    out2 = pd.read_parquet(result2["nodes"]["node"]["outputs"]["out"])
    non_null = out2.loc[out2["id"] % 7 != 0, "amount"]
    assert abs(float(out2.loc[out2["id"] % 7 == 0, "amount"].iloc[0]) - float(non_null.median())) < 1e-6

    invalid_cases = [
        ({"columns": "amount", "rules": "missing = mean"}, "не найдена"),
        ({"columns": "amount", "rules": "city = mean"}, "числовую"),
        ({"columns": "amount", "rules": "amount = bogus"}, "Неизвестная стратегия"),
        ({"columns": "amount", "rules": "amount = constant:"}, "значение"),
        ({"columns": "amount", "rules": "amount = median\namount = mean"}, "повторно"),
    ]
    for params, expected in invalid_cases:
        bad = Graph.model_validate(_simple_graph(cid, "fill_missing", params))
        res = validate_graph(bad, store)
        assert not res["ok"], params
        msgs = " ".join(e["message"] for e in res["errors"])
        assert expected in msgs, (params, msgs)

    # Old global-only API still works.
    legacy, _ = _run(
        store,
        _simple_graph(cid, "fill_missing", {"columns": "amount", "strategy": "median"}),
    )
    assert legacy["status"] == "success"


def test_split_stratify_distribution_and_invalid_column(tmp_path: Path):
    store, cid = _setup_store(tmp_path)
    graph_dict = {
        "nodes": [
            {
                "id": "src",
                "type": "sql_source",
                "params": {"connection_id": cid, "query": "SELECT id, target FROM data"},
                "position": {"x": 0, "y": 0},
            },
            {
                "id": "split",
                "type": "split",
                "params": {"test_percent": 25, "seed": 42, "stratify": "target"},
                "position": {"x": 300, "y": 0},
            },
        ],
        "edges": [
            {
                "id": "e1",
                "source": "src",
                "sourceHandle": "out",
                "target": "split",
                "targetHandle": "in",
            }
        ],
    }
    result, _ = _run(store, graph_dict)
    train = pd.read_parquet(result["nodes"]["split"]["outputs"]["train"])
    test = pd.read_parquet(result["nodes"]["split"]["outputs"]["test"])
    assert len(train) + len(test) == 43
    assert len(test) == 11
    train_ratio = float((train["target"] == 1).mean())
    test_ratio = float((test["target"] == 1).mean())
    assert abs(train_ratio - test_ratio) < 0.06, (train_ratio, test_ratio)

    bad = Graph.model_validate(
        {
            "nodes": [
                graph_dict["nodes"][0],
                {
                    "id": "split",
                    "type": "split",
                    "params": {"test_percent": 25, "stratify": "missing_col"},
                    "position": {"x": 300, "y": 0},
                },
            ],
            "edges": graph_dict["edges"],
        }
    )
    res = validate_graph(bad, store)
    assert not res["ok"]
    assert "Колонка стратификации не найдена: missing_col" in " ".join(
        e["message"] for e in res["errors"]
    )


def test_drop_duplicates_subset_full_and_validation(tmp_path: Path):
    store, cid = _setup_store(tmp_path)
    graph_dict = _simple_graph(
        cid, "drop_duplicates", {"columns": "region, segment", "keep": "first"}
    )
    result, _ = _run(store, graph_dict)
    out = pd.read_parquet(result["nodes"]["node"]["outputs"]["out"])
    assert len(out) == len(out.drop_duplicates(subset=["region", "segment"]))
    # First row for the duplicate (North, A) is id=0.
    assert int(out.loc[(out["region"] == "North") & (out["segment"] == "A"), "id"].iloc[0]) == 0

    full = _simple_graph(cid, "drop_duplicates", {"columns": "", "keep": "last"})
    result2, _ = _run(store, full)
    out2 = pd.read_parquet(result2["nodes"]["node"]["outputs"]["out"])
    assert len(out2) == 40  # 3 appended exact duplicates removed

    for params, expected in [
        ({"columns": "missing"}, "не найдена"),
        ({"columns": "id, id"}, "повторно"),
        ({"keep": "bogus"}, "keep"),
    ]:
        bad = Graph.model_validate(_simple_graph(cid, "drop_duplicates", params))
        res = validate_graph(bad, store)
        assert not res["ok"], params
        assert expected in " ".join(e["message"] for e in res["errors"])


def test_rename_and_cast_columns(tmp_path: Path):
    store, cid = _setup_store(tmp_path)
    graph_dict = _simple_graph(
        cid,
        "rename",
        {
            "mappings": "amount = total_amount",
            "casts": "age = int\nflag = bool\ndt = datetime\ncity = str",
        },
    )
    result, validation = _run(store, graph_dict)
    types = {c["name"]: c["type"] for c in validation["schemas"]["node"]["out"]}
    assert types["total_amount"] == "DOUBLE"
    assert types["age"] == "BIGINT"
    assert types["flag"] == "BOOLEAN"
    assert types["dt"] == "TIMESTAMP"
    assert types["city"] == "VARCHAR"
    assert "amount" not in types
    out = pd.read_parquet(result["nodes"]["node"]["outputs"]["out"])
    assert "total_amount" in out.columns and "amount" not in out.columns
    assert int(out.loc[0, "age"]) == 20
    assert bool(out.loc[1, "flag"]) is True
    assert pd.Timestamp(out.loc[0, "dt"]).year == 2025

    # Casts can reference renamed name too; casts-only works.
    cast_only = _simple_graph(cid, "rename", {"casts": "amount = float"})
    res2, val2 = _run(store, cast_only)
    assert res2["status"] == "success"
    assert {c["name"]: c["type"] for c in val2["schemas"]["node"]["out"]}["amount"] == "DOUBLE"

    renamed_cast = _simple_graph(
        cid, "rename", {"mappings": "amount = total_amount", "casts": "total_amount = int"}
    )
    res3, val3 = _run(store, renamed_cast)
    assert res3["status"] == "success"
    assert {c["name"]: c["type"] for c in val3["schemas"]["node"]["out"]}["total_amount"] == "BIGINT"

    invalid_cases = [
        ({"casts": "missing = int"}, "не найдена"),
        ({"casts": "amount = complex"}, "Неизвестный тип"),
        ({"casts": "amount = int\namount = float"}, "повторно"),
        ({"mappings": "amount = city"}, "совпадают"),
        ({"mappings": "missing = x"}, "не найдена"),
        ({"mappings": "", "casts": ""}, "переименование"),
        ({"casts": "amount = int"}, None),  # valid; skip below
    ]
    for params, expected in invalid_cases:
        if expected is None:
            continue
        bad = Graph.model_validate(_simple_graph(cid, "rename", params))
        res = validate_graph(bad, store)
        assert not res["ok"], params
        assert expected in " ".join(e["message"] for e in res["errors"])


def test_one_hot_auto_limit_unknowns_and_apply_categories(tmp_path: Path):
    store, cid = _setup_store(tmp_path)
    graph_dict = _simple_graph(
        cid,
        "one_hot_encode",
        {"columns": "region, segment", "max_categories": 2},
    )
    result, _ = _run(store, graph_dict)
    out = pd.read_parquet(result["nodes"]["node"]["outputs"]["out"])
    expected_cols = [
        "id",
        "region__North",
        "region__South",
        "segment__A",
        "segment__B",
        "amount",
        "city",
        "age",
        "flag",
        "dt",
        "target",
    ]
    assert list(out.columns) == expected_cols
    assert "region" not in out.columns and "segment" not in out.columns
    assert set(out["region__North"].unique()) <= {0, 1}
    # East/West/None are ignored => all zeros; A/B are top 2 segments, C ignored.
    ignored_region = out[out["id"] % 8 == 5]
    assert ignored_region["region__North"].eq(0).all()
    assert ignored_region["region__South"].eq(0).all()
    ignored_segment = out[out["id"] % 3 == 2]
    assert ignored_segment["segment__A"].eq(0).all()
    assert ignored_segment["segment__B"].eq(0).all()
    sidecar = Path(result["nodes"]["node"]["outputs"]["out"] + ".categories.json")
    learned = json.loads(sidecar.read_text(encoding="utf-8"))
    assert learned == {"region": ["North", "South"], "segment": ["A", "B"]}

    # Explicit categories give deterministic schema and work in apply context:
    # unseen values map to zero columns and columns stay identical.
    categories = '{"region": ["North", "South"], "segment": ["A", "B"]}'
    train_graph = _simple_graph(
        cid,
        "one_hot_encode",
        {"columns": "region, segment", "max_categories": 5, "categories": categories},
    )
    bad_graph = Graph.model_validate(train_graph)
    val = validate_graph(bad_graph, store)
    assert val["ok"], val["errors"]
    out_schema = val["schemas"]["node"]["out"]
    oh_names = [c["name"] for c in out_schema if "__" in c["name"]]
    assert oh_names == ["region__North", "region__South", "segment__A", "segment__B"]
    assert all(c["type"] == "BIGINT" for c in out_schema if c["name"] in oh_names)

    apply_graph = _simple_graph(
        cid,
        "one_hot_encode",
        {"columns": "region, segment", "max_categories": 5, "categories": categories},
        query="SELECT id, region, segment FROM data WHERE id IN (5, 6, 7)",
    )
    apply_result, _ = _run(store, apply_graph)
    applied = pd.read_parquet(apply_result["nodes"]["node"]["outputs"]["out"])
    assert [c for c in applied.columns if "__" in c] == [
        "region__North",
        "region__South",
        "segment__A",
        "segment__B",
    ]
    assert len(applied) == 3
    # ids 5 (East), 6 (West), 7 (None) have no one-hot hits.
    assert (applied[["region__North", "region__South"]].to_numpy() == 0).all()

    invalid_cases = [
        ({"columns": ""}, "хотя бы одну"),
        ({"columns": "region, region"}, "повторно"),
        ({"columns": "missing"}, "не найдена"),
        ({"columns": "region", "categories": '{"region": "North"}'}, "список"),
        ({"columns": "region", "categories": '{"missing": ["A"]}'}, "не входит"),
        ({"columns": "region, segment", "categories": '{"region": ["North"]}'}, "всех колонок"),
        ({"columns": "region", "categories": "{bad"}, "JSON"),
        ({"columns": "region", "max_categories": 0}, "greater than or equal"),
    ]
    for params, expected in invalid_cases:
        bad = Graph.model_validate(_simple_graph(cid, "one_hot_encode", params))
        res = validate_graph(bad, store)
        assert not res["ok"], params
        assert expected in " ".join(e["message"] for e in res["errors"]), (params, res["errors"])


def test_prep_blocks_export_standalone(tmp_path: Path):
    store, cid = _setup_store(tmp_path)
    graph_dict = {
        "nodes": [
            {
                "id": "src",
                "type": "sql_source",
                "params": {"connection_id": cid, "query": "SELECT id, region, segment, amount, city FROM data"},
                "position": {"x": 0, "y": 0},
            },
            {
                "id": "dedup",
                "type": "drop_duplicates",
                "params": {"columns": "id"},
                "position": {"x": 200, "y": 0},
            },
            {
                "id": "oh",
                "type": "one_hot_encode",
                "params": {"columns": "region, segment", "max_categories": 2},
                "position": {"x": 400, "y": 0},
            },
            {
                "id": "fill",
                "type": "fill_missing",
                "params": {"rules": "amount = median"},
                "position": {"x": 600, "y": 0},
            },
        ],
        "edges": [
            {"id": "e1", "source": "src", "sourceHandle": "out", "target": "dedup", "targetHandle": "in"},
            {"id": "e2", "source": "dedup", "sourceHandle": "out", "target": "oh", "targetHandle": "in"},
            {"id": "e3", "source": "oh", "sourceHandle": "out", "target": "fill", "targetHandle": "in"},
        ],
    }
    graph = Graph.model_validate(graph_dict)
    validation = validate_graph(graph, store)
    assert validation["ok"], validation["errors"]
    code = compile_graph(graph, validation, store)["code"]
    compile(code, "pipeline.py", "exec")
    script = tmp_path / "prep_pipeline.py"
    script.write_text(code, encoding="utf-8")
    workdir = tmp_path / "prep_run"
    workdir.mkdir()
    proc = subprocess.run(
        [sys.executable, str(script)],
        cwd=workdir,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    out_files = list((workdir / "out").glob("*fill*out.parquet"))
    assert out_files, list((workdir / "out").iterdir())
    df = pd.read_parquet(out_files[0])
    assert len(df) == 40
    assert "region__North" in df.columns and "region" not in df.columns
    assert not df["amount"].isna().any()
