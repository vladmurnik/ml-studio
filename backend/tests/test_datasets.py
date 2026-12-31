from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from mlstudio.compiler import compile_graph
from mlstudio.graph import Graph, validate_graph
from mlstudio.main import create_app
from mlstudio.storage import Store
from mlstudio.worker import execute_run

BOOTSTRAP = "datasets-bootstrap-token-123"
PASS = "very-long-password-123"


def _upload(client: TestClient, filename: str, data: bytes, *, name: str | None = None, team_id: str | None = None, headers=None):
    fields = {}
    if name is not None:
        fields["name"] = name
    if team_id is not None:
        fields["team_id"] = team_id
    return client.post(
        "/api/datasets",
        files={"file": (filename, data, "application/octet-stream")},
        data=fields,
        headers=headers or {},
    )


def _secure_setup(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MLSTUDIO_AUTH_REQUIRED", "1")
    monkeypatch.setenv("MLSTUDIO_BOOTSTRAP_TOKEN", BOOTSTRAP)
    store = Store(tmp_path / "data")
    admin = TestClient(create_app(store))
    setup = admin.post("/api/auth/setup", json={"username": "root", "password": PASS, "bootstrap_token": BOOTSTRAP})
    assert setup.status_code == 200, setup.text
    ah = {"X-CSRF-Token": setup.json()["csrf_token"]}
    alpha = admin.post("/api/teams", json={"name": "Alpha"}, headers=ah).json()["id"]
    beta = admin.post("/api/teams", json={"name": "Beta"}, headers=ah).json()["id"]
    for username, team, role in (
        ("alpha_ed", alpha, "editor"),
        ("alpha_view", alpha, "viewer"),
        ("beta_ed", beta, "editor"),
    ):
        resp = admin.post(
            "/api/users",
            json={"username": username, "password": PASS, "role": "member", "team_id": team, "team_role": role},
            headers=ah,
        )
        assert resp.status_code == 200, resp.text

    def login(username: str):
        client = TestClient(create_app(store))
        resp = client.post("/api/auth/login", json={"username": username, "password": PASS})
        assert resp.status_code == 200, resp.text
        return client, {"X-CSRF-Token": resp.json()["csrf_token"]}

    clients = {
        "admin": (admin, ah),
        "alpha_ed": login("alpha_ed"),
        "alpha_view": login("alpha_view"),
        "beta_ed": login("beta_ed"),
    }
    return store, alpha, beta, clients


def test_upload_csv_and_parquet_metadata_and_data_dir_move(tmp_path: Path):
    store = Store(tmp_path / "data")
    client = TestClient(create_app(store))
    csv_data = b"id,amount,label\n1,10.5,a\n2,20.0,b\n3,30.25,c\n"
    resp = _upload(client, "sample.csv", csv_data, name="Sample CSV")
    assert resp.status_code == 200, resp.text
    csv_ds = resp.json()
    assert csv_ds["name"] == "Sample CSV"
    assert csv_ds["format"] == "csv"
    assert csv_ds["size_bytes"] == len(csv_data)
    assert csv_ds["rows"] == 3
    assert [c["name"] for c in csv_ds["columns"]] == ["id", "amount", "label"]
    assert csv_ds["columns"][0]["type"] == "BIGINT"
    assert csv_ds["columns"][1]["type"] == "DOUBLE"
    assert csv_ds["team_id"] == "default"
    csv_path = store.data_dir / "datasets" / f"{csv_ds['id']}.csv"
    assert csv_path.is_file()
    with store.connect() as conn:
        stored_path = conn.execute("SELECT path FROM datasets WHERE id = ?", (csv_ds["id"],)).fetchone()[0]
    assert stored_path == f"datasets/{csv_ds['id']}.csv"
    assert Path(store.get_dataset(csv_ds["id"])["path"]) == csv_path

    df = pd.DataFrame({"x": [1, 2, 3, 4], "y": ["a", "b", "c", "d"]})
    parquet_src = tmp_path / "upload.parquet"
    df.to_parquet(parquet_src, index=False)
    pq_bytes = parquet_src.read_bytes()
    resp = _upload(client, "upload.parquet", pq_bytes, name="Parquet DS")
    assert resp.status_code == 200, resp.text
    pq_ds = resp.json()
    assert pq_ds["format"] == "parquet"
    assert pq_ds["rows"] == 4
    assert [c["name"] for c in pq_ds["columns"]] == ["x", "y"]
    assert (store.data_dir / "datasets" / f"{pq_ds['id']}.parquet").is_file()

    # content sniffing finds parquet even with an unknown extension
    resp = _upload(client, "dataset.bin", pq_bytes)
    assert resp.status_code == 200, resp.text
    assert resp.json()["format"] == "parquet"

    moved_dir = tmp_path / "moved_data"
    shutil.move(str(store.data_dir), str(moved_dir))
    moved = Store(moved_dir)
    moved_ds = moved.get_dataset(csv_ds["id"])
    assert moved_ds is not None
    expected = moved_dir / "datasets" / f"{csv_ds['id']}.csv"
    assert Path(moved_ds["path"]) == expected
    assert expected.is_file()
    preview = TestClient(create_app(moved)).get(f"/api/datasets/{csv_ds['id']}/preview?limit=2")
    assert preview.status_code == 200, preview.text
    assert preview.json()["rows"][0][0] == 1


def test_upload_validation_empty_invalid_and_size_limit(tmp_path: Path, monkeypatch):
    store = Store(tmp_path / "data")
    client = TestClient(create_app(store))

    assert _upload(client, "empty.csv", b"").status_code == 400
    assert _upload(client, "bad.csv", b"not really csv").status_code == 400
    assert _upload(client, "bad.parquet", b"not a parquet file").status_code == 400
    assert _upload(client, "data.json", b'{"a": 1}').status_code == 400
    assert store.list_datasets() == []
    assert list(store.datasets_root.iterdir()) == []

    monkeypatch.setenv("MLSTUDIO_MAX_DATASET_BYTES", "10")
    resp = _upload(client, "big.csv", b"a,b\n" + b"1,2\n" * 10)
    assert resp.status_code == 413
    assert store.list_datasets() == []


def test_datasets_list_permissions_preview_and_delete_teams(tmp_path: Path, monkeypatch):
    store, alpha, beta, clients = _secure_setup(tmp_path, monkeypatch)
    admin, ah = clients["admin"]
    alpha_ed, aeh = clients["alpha_ed"]
    alpha_view, avh = clients["alpha_view"]
    beta_ed, beh = clients["beta_ed"]

    body = b"id,val\n1,10\n2,20\n3,30\n"
    assert _upload(alpha_view, "v.csv", body, team_id=alpha, headers=avh).status_code == 403
    assert _upload(beta_ed, "b.csv", body, team_id=alpha, headers=beh).status_code == 403
    assert _upload(alpha_ed, "x.csv", body, team_id="missing", headers=aeh).status_code == 404
    created = _upload(alpha_ed, "x.csv", body, name="Alpha data", team_id=alpha, headers=aeh)
    assert created.status_code == 200, created.text
    ds = created.json()
    ds_id = ds["id"]
    assert ds["team_id"] == alpha
    path = store.datasets_root / f"{ds_id}.csv"
    assert path.is_file()
    audit_actions = [a["action"] for a in store.list_audit(limit=50)]
    assert "dataset.created" in audit_actions

    # visibility and access
    assert [d["id"] for d in alpha_ed.get("/api/datasets").json()] == [ds_id]
    assert alpha_ed.get("/api/datasets").json()[0]["my_role"] == "editor"
    assert alpha_view.get("/api/datasets").json()[0]["my_role"] == "viewer"
    assert beta_ed.get("/api/datasets").json() == []
    assert [d["id"] for d in admin.get("/api/datasets").json()] == [ds_id]
    assert [d["id"] for d in alpha_view.get(f"/api/datasets?team_id={alpha}").json()] == [ds_id]
    assert beta_ed.get(f"/api/datasets?team_id={alpha}").status_code == 403
    assert alpha_ed.get("/api/datasets?team_id=missing").status_code == 404
    assert alpha_view.get(f"/api/datasets/{ds_id}/preview").status_code == 200
    assert beta_ed.get(f"/api/datasets/{ds_id}/preview").status_code == 403
    assert alpha_view.delete(f"/api/datasets/{ds_id}", headers=avh).status_code == 403
    assert beta_ed.delete(f"/api/datasets/{ds_id}", headers=beh).status_code == 403

    # delete removes DB row and file
    deleted = alpha_ed.delete(f"/api/datasets/{ds_id}", headers=aeh)
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["ok"] is True
    assert store.get_dataset(ds_id) is None
    assert not path.exists()
    assert "dataset.deleted" in [a["action"] for a in store.list_audit(limit=50)]
    assert alpha_ed.delete(f"/api/datasets/{ds_id}", headers=aeh).status_code == 404


def test_preview_limit_json_safe_and_recompute_on_file_change(tmp_path: Path):
    store = Store(tmp_path / "data")
    client = TestClient(create_app(store))
    csv_data = b"id,score,when,note\n1,1.5,2026-01-01,ok\n2,,2026-01-02,\n3,3.0,2026-01-03,hi\n"
    resp = _upload(client, "preview.csv", csv_data, name="Preview")
    assert resp.status_code == 200, resp.text
    ds = resp.json()
    ds_id = ds["id"]

    preview = client.get(f"/api/datasets/{ds_id}/preview?limit=2")
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["total_rows"] == 3
    assert body["limit"] == 2
    assert len(body["rows"]) == 2
    assert [c["name"] for c in body["columns"]] == ["id", "score", "when", "note"]
    assert body["rows"][0][0] == 1
    assert body["rows"][0][1] == 1.5
    assert body["rows"][0][2] == "2026-01-01"
    assert body["rows"][1][1] is None
    json.dumps(body)  # every value must be JSON-safe
    assert client.get(f"/api/datasets/{ds_id}/preview?limit=0").status_code == 422

    # same-size rewrite (different schema) must be detected by mtime and recomputed
    path = Path(store.get_dataset(ds_id)["path"])
    original_stat = path.stat()
    new_data = b"x,y\n1,2\n3,4\n"
    assert len(new_data) == len(b"a,b\n1,2\n3,4\n")
    path.write_bytes(b"a,b\n1,2\n3,4\n")
    path.write_bytes(new_data)
    os.utime(path, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns + 2_000_000_000))
    changed = client.get(f"/api/datasets/{ds_id}/preview?limit=10")
    assert changed.status_code == 200, changed.text
    changed_body = changed.json()
    assert [c["name"] for c in changed_body["columns"]] == ["x", "y"]
    assert changed_body["rows"] == [[1, 2], [3, 4]]
    assert changed_body["total_rows"] == 2
    assert changed_body["size_bytes"] == len(new_data)
    updated = store.get_dataset(ds_id)
    assert updated["rows"] == 2
    assert [c["name"] for c in updated["columns"]] == ["x", "y"]

    # growing file also recomputes
    path.write_bytes(b"x,y\n1,2\n3,4\n5,6\n")
    grown = client.get(f"/api/datasets/{ds_id}/preview").json()
    assert grown["total_rows"] == 3
    assert len(grown["rows"]) == 3
    assert store.get_dataset(ds_id)["rows"] == 3


def test_block_validation_is_team_scoped(tmp_path: Path, monkeypatch):
    store, alpha, beta, clients = _secure_setup(tmp_path, monkeypatch)
    alpha_ed, aeh = clients["alpha_ed"]
    created = _upload(alpha_ed, "team.csv", b"id,val\n1,10\n2,20\n", team_id=alpha, headers=aeh)
    assert created.status_code == 200, created.text
    ds_id = created.json()["id"]

    blocks = alpha_ed.get("/api/blocks").json()
    block = next(b for b in blocks if b["type"] == "file_source")
    assert block["category"] == "Источники данных"
    assert block["outputs"] == [{"name": "out", "label": "Данные", "type": "table"}]
    assert any(f["key"] == "dataset_id" for f in block["fields"])

    graph = Graph.model_validate(
        {
            "nodes": [{"id": "src", "type": "file_source", "params": {"dataset_id": ds_id}}],
            "edges": [],
        }
    )
    alpha_validation = validate_graph(graph, store, team_id=alpha)
    assert alpha_validation["ok"], alpha_validation["errors"]
    assert [c["name"] for c in alpha_validation["schemas"]["src"]["out"]] == ["id", "val"]

    beta_validation = validate_graph(graph, store, team_id=beta)
    assert not beta_validation["ok"]
    assert any("другой команде" in err["message"] for err in beta_validation["errors"])

    missing_graph = Graph.model_validate(
        {
            "nodes": [{"id": "src", "type": "file_source", "params": {"dataset_id": "ds_missing"}}],
            "edges": [],
        }
    )
    missing_validation = validate_graph(missing_graph, store, team_id=alpha)
    assert not missing_validation["ok"]
    assert any("не найден" in err["message"] for err in missing_validation["errors"])

    empty_graph = Graph.model_validate(
        {"nodes": [{"id": "src", "type": "file_source", "params": {}}], "edges": []}
    )
    empty_validation = validate_graph(empty_graph, store, team_id=alpha)
    assert not empty_validation["ok"]
    assert any("Выберите датасет" in err["message"] for err in empty_validation["errors"])


def test_pipeline_run_file_source_cache_and_standalone_export(tmp_path: Path):
    store = Store(tmp_path / "data")
    client = TestClient(create_app(store))
    csv_data = b"id,amount\n1,5\n2,15\n3,25\n"
    resp = _upload(client, "pipeline.csv", csv_data, name="Pipeline DS")
    assert resp.status_code == 200, resp.text
    ds_id = resp.json()["id"]

    graph_payload = {
        "nodes": [
            {"id": "src", "type": "file_source", "params": {"dataset_id": ds_id}, "position": {"x": 0, "y": 0}},
            {"id": "flt", "type": "filter", "params": {"expression": "amount > 10"}, "position": {"x": 200, "y": 0}},
        ],
        "edges": [{"id": "e1", "source": "src", "sourceHandle": "out", "target": "flt", "targetHandle": "in"}],
    }
    project = store.create_project("Dataset pipeline", graph_payload)
    graph = Graph.model_validate(graph_payload)
    validation = validate_graph(graph, store, team_id="default")
    assert validation["ok"], validation["errors"]

    run = store.create_run(project["id"], graph_payload)
    assert execute_run(run["id"], store) == 0
    finished = store.get_run(run["id"])
    assert finished["status"] == "success", finished["error"]
    assert finished["nodes"]["src"]["status"] == "success"
    assert finished["nodes"]["flt"]["status"] == "success"
    out_path = finished["nodes"]["flt"]["outputs"]["out"]
    out_df = pd.read_parquet(out_path)
    assert out_df["id"].tolist() == [2, 3]

    # unchanged dataset uses cache
    run_cached = store.create_run(project["id"], graph_payload)
    assert execute_run(run_cached["id"], store) == 0
    cached = store.get_run(run_cached["id"])
    assert cached["nodes"]["src"]["status"] == "cached"
    assert cached["nodes"]["flt"]["status"] == "cached"

    # changed dataset invalidates cache
    ds_path = Path(store.get_dataset(ds_id)["path"])
    ds_path.write_bytes(b"id,amount\n1,5\n2,15\n3,25\n4,35\n")
    run_changed = store.create_run(project["id"], graph_payload)
    assert execute_run(run_changed["id"], store) == 0
    changed = store.get_run(run_changed["id"])
    assert changed["nodes"]["src"]["status"] == "success"
    assert pd.read_parquet(changed["nodes"]["flt"]["outputs"]["out"])["id"].tolist() == [2, 3, 4]

    # standalone script works after the server data directory disappears
    validation = validate_graph(graph, store, team_id="default")
    code = compile_graph(graph, validation, store)["code"]
    assert str(store.data_dir) not in code
    assert str(ds_path) not in code
    compile(code, "pipeline.py", "exec")
    assert "DATASET_ARTIFACTS" in code
    script = tmp_path / "exported_dataset_pipeline.py"
    script.write_text(code, encoding="utf-8")
    workdir = tmp_path / "standalone_work"
    workdir.mkdir()
    server_copy = tmp_path / "server_data_gone"
    shutil.move(str(store.data_dir), str(server_copy))
    try:
        env = os.environ.copy()
        env["MLSTUDIO_DATA_DIR"] = str(tmp_path / "nonexistent_data")
        proc = subprocess.run(
            [sys.executable, str(script)],
            cwd=workdir,
            capture_output=True,
            text=True,
            timeout=120,
            env=env,
        )
        assert proc.returncode == 0, proc.stderr
        exported = list((workdir / "out").glob("*_flt_out.parquet"))
        assert exported, list((workdir / "out").iterdir())
        exported_df = pd.read_parquet(exported[0])
        assert exported_df["id"].tolist() == [2, 3, 4]
    finally:
        shutil.move(str(server_copy), str(store.data_dir))

    # compile fails clearly when the dataset disappears after validation
    validation = validate_graph(graph, store, team_id="default")
    store.delete_dataset(ds_id)
    with pytest.raises(ValueError, match="Датасет не найден"):
        compile_graph(graph, validation, store)


def test_from_run_save_and_project_json_export_import(tmp_path: Path):
    source = Store(tmp_path / "source_data")
    client = TestClient(create_app(source))
    resp = _upload(client, "source.csv", b"id,value\n1,10\n2,20\n", name="Source DS")
    assert resp.status_code == 200, resp.text
    ds_id = resp.json()["id"]

    graph_payload = {
        "nodes": [{"id": "src", "type": "file_source", "params": {"dataset_id": ds_id}, "position": {"x": 0, "y": 0}}],
        "edges": [],
    }
    project = source.create_project("Dataset project", graph_payload)
    run = source.create_run(project["id"], graph_payload)
    assert execute_run(run["id"], source) == 0
    finished = source.get_run(run["id"])
    assert finished["status"] == "success", finished["error"]

    bad_run = client.post(
        "/api/datasets/from-run",
        json={"project_id": project["id"], "run_id": "missing", "node_id": "src"},
    )
    assert bad_run.status_code == 404
    bad_node = client.post(
        "/api/datasets/from-run",
        json={"project_id": project["id"], "run_id": run["id"], "node_id": "missing"},
    )
    assert bad_node.status_code == 404

    from_run = client.post(
        "/api/datasets/from-run",
        json={"project_id": project["id"], "run_id": run["id"], "node_id": "src", "name": "Copied Result"},
    )
    assert from_run.status_code == 200, from_run.text
    copied = from_run.json()
    assert copied["name"] == "Copied Result"
    assert copied["format"] == "parquet"
    assert copied["rows"] == 2
    assert [c["name"] for c in copied["columns"]] == ["id", "value"]
    assert copied["id"] != ds_id
    copied_path = source.datasets_root / f"{copied['id']}.parquet"
    assert copied_path.is_file()
    preview = client.get(f"/api/datasets/{copied['id']}/preview").json()
    assert preview["rows"] == [[1, 10], [2, 20]]

    # JSON export contains referenced metadata and a warning, never dataset bytes
    response = client.get(f"/api/projects/{project['id']}/export/json")
    assert response.status_code == 200, response.text
    document = response.json()
    assert len(document["datasets"]) == 1
    meta = document["datasets"][0]
    assert meta["id"] == ds_id
    assert meta["name"] == "Source DS"
    assert meta["format"] == "csv"
    assert meta["rows"] == 2
    assert [c["name"] for c in meta["columns"]] == ["id", "value"]
    assert "content_b64" not in meta
    assert "path" not in meta
    assert document["warnings"]
    assert any("датасет" in w.lower() for w in document["warnings"])
    serialized = json.dumps(document)
    assert base64.b64encode(b"id,value\n1,10\n2,20\n").decode("ascii") not in serialized
    assert base64.b64encode(b"id,value\n1,10\n2,20\n").decode("ascii").replace("=", "") not in serialized
    assert "1,10\\n2,20" not in serialized

    # import preserves dataset_id and warns when the dataset is absent
    target = Store(tmp_path / "target_data")
    target_client = TestClient(create_app(target))
    imported = target_client.post("/api/projects/import", json=document)
    assert imported.status_code == 200, imported.text
    result = imported.json()
    assert result["warnings"]
    assert any(ds_id in w for w in result["warnings"])
    imported_project = result["project"]
    assert imported_project["graph"]["nodes"][0]["params"]["dataset_id"] == ds_id
    assert not result["validation"]["ok"]
    assert result["validation"]["errors"]

    # with the dataset present, import validates and produces no missing warning
    target2 = Store(tmp_path / "target2_data")
    target2_client = TestClient(create_app(target2))
    dest_file = target2.datasets_root / f"{ds_id}.csv"
    shutil.copyfile(source.datasets_root / f"{ds_id}.csv", dest_file)
    target2.add_dataset(
        {
            "id": ds_id,
            "name": "Source DS",
            "team_id": "default",
            "path": str(dest_file),
            "format": "csv",
            "size_bytes": dest_file.stat().st_size,
            "rows": 2,
            "columns": [{"name": "id", "type": "BIGINT"}, {"name": "value", "type": "BIGINT"}],
            "file_mtime_ns": dest_file.stat().st_mtime_ns,
        }
    )
    imported2 = target2_client.post("/api/projects/import", json=document)
    assert imported2.status_code == 200, imported2.text
    assert imported2.json()["warnings"] == []
    assert imported2.json()["validation"]["ok"], imported2.json()["validation"]["errors"]
    assert imported2.json()["project"]["graph"]["nodes"][0]["params"]["dataset_id"] == ds_id
