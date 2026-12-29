from __future__ import annotations

import copy
from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient

from mlstudio.main import create_app
from mlstudio.storage import Store
from mlstudio.worker import execute_run


def _export(client: TestClient, project_id: str) -> dict:
    response = client.get(f"/api/projects/{project_id}/export/json")
    assert response.status_code == 200, response.text
    return response.json()


def test_export_json_format_used_connections_and_no_secrets(tmp_path: Path):
    store = Store(tmp_path / "source")
    client = TestClient(create_app(store))

    unused = store.add_connection(
        {
            "name": "Unused DB",
            "kind": "postgres",
            "host": "unused.local",
            "port": 5432,
            "database": "unused",
            "username": "unused",
            "password_env": "MLSTUDIO_UNUSED_PASSWORD",
        }
    )
    password_env = "MLSTUDIO_TEST_DB_PASSWORD"
    conn = store.add_connection(
        {
            "name": "Used DB",
            "kind": "postgres",
            "host": "db.local",
            "port": 5432,
            "database": "app",
            "username": "app_user",
            "password_env": password_env,
        }
    )
    project = store.create_project(
        "Imported connection",
        {
            "nodes": [
                {
                    "id": "src",
                    "type": "sql_source",
                    "params": {"connection_id": conn["id"], "query": "SELECT 1"},
                    "position": {"x": 0, "y": 0},
                }
            ],
            "edges": [],
        },
    )

    response = client.get(f"/api/projects/{project['id']}/export/json")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert (
        response.headers["content-disposition"]
        == f'attachment; filename="mlstudio_project_{project["id"]}.json"'
    )
    body = response.json()
    assert body["format"] == "mlstudio.project"
    assert body["version"] == 1
    datetime.fromisoformat(body["exported_at"])
    assert body["project"]["name"] == "Imported connection"
    assert body["project"]["graph"] == project["graph"]
    assert body["connections"] == [
        {
            "id": conn["id"],
            "name": "Used DB",
            "kind": "postgres",
            "host": "db.local",
            "port": 5432,
            "database": "app",
            "username": "app_user",
            "password_env": password_env,
        }
    ]
    assert "password" not in body["connections"][0]
    assert all(c["id"] != unused["id"] for c in body["connections"])

    demo = _export(client, "demo")
    demo_conn_id = store.get_project("demo")["graph"]["nodes"][0]["params"]["connection_id"]
    assert [c["id"] for c in demo["connections"]] == [demo_conn_id]
    assert "password" not in demo["connections"][0]

    missing = client.get("/api/projects/nope/export/json")
    assert missing.status_code == 404


def test_import_restores_connection_into_other_store_and_runs(tmp_path: Path):
    source = Store(tmp_path / "source")
    source_client = TestClient(create_app(source))
    document = _export(source_client, "demo")
    source_conn_id = document["connections"][0]["id"]

    target = Store(tmp_path / "target")
    target_client = TestClient(create_app(target))

    response = target_client.post("/api/projects/import", json=document)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["connections_added"] == 1
    assert result["validation"]["ok"], result["validation"]["errors"]

    project = result["project"]
    assert project["id"] != "demo"
    assert project["name"] == document["project"]["name"]
    assert project["graph"] == document["project"]["graph"]
    assert target.get_project(project["id"]) is not None

    restored = target.get_connection(source_conn_id)
    assert restored is not None
    assert restored["name"] == document["connections"][0]["name"]
    assert restored["kind"] == document["connections"][0]["kind"]
    assert restored["database"] == document["connections"][0]["database"]

    run = target.create_run(project["id"], project["graph"])
    assert execute_run(run["id"], target) == 0
    finished = target.get_run(run["id"])
    assert finished["status"] == "success", finished["error"]
    assert finished["nodes"]["evaluate_model"]["metrics"]["accuracy"] > 0.5


def test_reimport_creates_another_project(tmp_path: Path):
    source = Store(tmp_path / "source")
    document = _export(TestClient(create_app(source)), "demo")

    target = Store(tmp_path / "target")
    target_client = TestClient(create_app(target))
    before_projects = len(target.list_projects())
    before_connections = len(target.list_connections())

    first = target_client.post("/api/projects/import", json=document)
    second = target_client.post("/api/projects/import", json=document)
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    first_body = first.json()
    second_body = second.json()
    assert first_body["connections_added"] == 1
    assert second_body["connections_added"] == 0
    assert first_body["project"]["id"] != second_body["project"]["id"]
    assert first_body["project"]["graph"] == second_body["project"]["graph"]
    assert len(target.list_projects()) == before_projects + 2
    assert len(target.list_connections()) == before_connections + 1


def test_import_rejects_bad_format_version_and_broken_graph(tmp_path: Path):
    source = Store(tmp_path / "source")
    document = _export(TestClient(create_app(source)), "demo")
    target = Store(tmp_path / "target")
    client = TestClient(create_app(target))
    before = len(target.list_projects())

    bad_format = copy.deepcopy(document)
    bad_format["format"] = "other.format"
    response = client.post("/api/projects/import", json=bad_format)
    assert response.status_code == 400
    assert "формат" in str(response.json()["detail"]).lower()

    bad_version = copy.deepcopy(document)
    bad_version["version"] = 2
    response = client.post("/api/projects/import", json=bad_version)
    assert response.status_code == 400
    assert "версия" in str(response.json()["detail"]).lower()

    broken_graph = copy.deepcopy(document)
    broken_graph["project"]["graph"] = {
        "nodes": [{"id": "n1", "type": "no_such_block", "params": {}}],
        "edges": [],
    }
    response = client.post("/api/projects/import", json=broken_graph)
    assert response.status_code == 400
    assert "граф" in str(response.json()["detail"]).lower()

    bad_edge_graph = copy.deepcopy(document)
    bad_edge_graph["project"]["graph"]["edges"].append(
        {
            "id": "broken_edge",
            "source": "missing_source",
            "sourceHandle": "out",
            "target": "fill_age",
            "targetHandle": "in",
        }
    )
    response = client.post("/api/projects/import", json=bad_edge_graph)
    assert response.status_code == 400

    missing_id_graph = copy.deepcopy(document)
    missing_id_graph["project"]["graph"]["nodes"] = [{"type": "split", "params": {}}]
    missing_id_graph["project"]["graph"]["edges"] = []
    response = client.post("/api/projects/import", json=missing_id_graph)
    assert response.status_code == 400

    # Invalid edge row selection is rejected at import time.
    bad_rows_graph = {
        "format": "mlstudio.project",
        "version": 1,
        "project": {
            "name": "Bad rows",
            "graph": {
                "nodes": [
                    {"id": "src", "type": "sql_source", "params": {"connection_id": "c", "query": "SELECT 1 AS x"}, "position": {"x": 0, "y": 0}},
                    {"id": "cp", "type": "checkpoint", "params": {}, "position": {"x": 0, "y": 0}},
                ],
                "edges": [
                    {
                        "id": "e",
                        "source": "src",
                        "sourceHandle": "out",
                        "target": "cp",
                        "targetHandle": "in",
                        "rows_mode": "all",
                        "row_limit": 3,
                    }
                ],
            },
        },
        "connections": [],
    }
    response = client.post("/api/projects/import", json=bad_rows_graph)
    assert response.status_code == 400
    assert len(target.list_projects()) == before

    # JSON export refuses structurally invalid graphs.
    bad_project = target.create_project(
        "Broken",
        {
            "nodes": [{"id": "n", "type": "no_such_block", "params": {}, "position": {"x": 0, "y": 0}}],
            "edges": [],
        },
    )
    export_bad = client.get(f"/api/projects/{bad_project['id']}/export/json")
    assert export_bad.status_code == 400


def test_import_does_not_overwrite_existing_connection(tmp_path: Path):
    source = Store(tmp_path / "source")
    document = _export(TestClient(create_app(source)), "demo")
    conn_doc = document["connections"][0]

    target = Store(tmp_path / "target")
    existing = target.add_connection(
        {
            "name": "Existing connection",
            "kind": "sqlite",
            "database": conn_doc["database"],
        },
        connection_id=conn_doc["id"],
    )
    client = TestClient(create_app(target))

    response = client.post("/api/projects/import", json=document)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["connections_added"] == 0
    assert body["project"]["id"] != "demo"
    kept = target.get_connection(conn_doc["id"])
    assert kept is not None
    assert kept["name"] == "Existing connection"
    assert kept["database"] == existing["database"]
    assert kept["created_at"] == existing["created_at"]


def test_import_schema_errors_returned_in_validation(tmp_path: Path):
    source = Store(tmp_path / "source")
    document = _export(TestClient(create_app(source)), "demo")
    document["connections"] = []

    target = Store(tmp_path / "target")
    client = TestClient(create_app(target))
    response = client.post("/api/projects/import", json=document)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["connections_added"] == 0
    assert body["validation"]["ok"] is False
    assert any("Подключение" in e.get("message", "") for e in body["validation"]["errors"])
    assert target.get_project(body["project"]["id"]) is not None


def test_db_kinds_api_and_connection_options_roundtrip(tmp_path: Path):
    store = Store(tmp_path / "source")
    client = TestClient(create_app(store))
    kinds = {k["kind"] for k in client.get("/api/db-kinds").json()}
    assert {"sqlite", "duckdb", "postgres", "mysql", "mssql", "oracle", "clickhouse", "snowflake"} <= kinds

    response = client.post(
        "/api/connections",
        json={
            "name": "Snowflake",
            "kind": "snowflake",
            "host": "acct.snowflakecomputing.com",
            "database": "ANALYTICS",
            "username": "ANALYST",
            "password_env": "MLSTUDIO_SNOWFLAKE_PASSWORD",
            "options": '{"warehouse": "WH", "role": "READER"}',
        },
    )
    assert response.status_code == 200, response.text
    conn = response.json()
    assert conn["kind"] == "snowflake"
    assert '"warehouse"' in conn["options"]

    bad = client.post("/api/connections", json={"name": "x", "kind": "mongodb", "database": "db"})
    assert bad.status_code == 400
    bad_options = client.post(
        "/api/connections",
        json={"name": "x", "kind": "postgres", "host": "h", "username": "u", "database": "d", "options": "{bad"},
    )
    assert bad_options.status_code == 400

    project = store.create_project(
        "Options",
        {
            "nodes": [{"id": "src", "type": "sql_source", "params": {"connection_id": conn["id"], "query": "SELECT 1"}, "position": {"x": 0, "y": 0}}],
            "edges": [],
        },
    )
    document = _export(client, project["id"])
    exported_conn = document["connections"][0]
    assert exported_conn["kind"] == "snowflake"
    assert '"warehouse"' in exported_conn["options"]

    target = Store(tmp_path / "target")
    target_client = TestClient(create_app(target))
    imported = target_client.post("/api/projects/import", json=document)
    assert imported.status_code == 200, imported.text
    restored = target.get_connection(conn["id"])
    assert restored is not None and restored["kind"] == "snowflake"
    assert '"warehouse"' in restored["options"]


def test_import_validates_connection_fields(tmp_path: Path):
    source = Store(tmp_path / "source")
    document = _export(TestClient(create_app(source)), "demo")
    document["connections"][0]["kind"] = "mongodb"

    target = Store(tmp_path / "target")
    client = TestClient(create_app(target))
    before = len(target.list_projects())
    response = client.post("/api/projects/import", json=document)
    assert response.status_code == 400
    assert "тип подключения" in str(response.json()["detail"]).lower()
    assert len(target.list_projects()) == before

    missing_db = _export(TestClient(create_app(source)), "demo")
    missing_db["connections"][0]["database"] = "  "
    response = client.post("/api/projects/import", json=missing_db)
    assert response.status_code == 400
    assert "базу" in str(response.json()["detail"]).lower()


def test_connection_security_and_field_validation(tmp_path: Path):
    store = Store(tmp_path / "data")
    client = TestClient(create_app(store))

    bad_password = client.post(
        "/api/connections",
        json={"name": "x", "kind": "postgres", "host": "h", "username": "u", "database": "d", "password_env": "HOME"},
    )
    assert bad_password.status_code == 400
    assert "MLSTUDIO_" in bad_password.text

    for bad_options in (
        {"password": "secret"},
        {"api-key": "secret"},
        {"privateKey": "secret"},
        {"passphrase": "secret"},
        {"headers": {"Authorization": "Bearer secret"}},
        {"nested": [{"access_key": "secret"}]},
    ):
        bad_secret_option = client.post(
            "/api/connections",
            json={"name": "x", "kind": "postgres", "host": "h", "username": "u", "database": "d", "options": bad_options},
        )
        assert bad_secret_option.status_code == 400, (bad_options, bad_secret_option.text)
        assert "секрет" in bad_secret_option.text

    for bad_port in (0, 70000, 10**100, True, 5432.9):
        resp = client.post(
            "/api/connections",
            json={"name": "x", "kind": "postgres", "host": "h", "username": "u", "database": "d", "port": bad_port},
        )
        assert resp.status_code == 400, (bad_port, resp.text)

    ok = client.post(
        "/api/connections",
        json={
            "name": "Snowflake",
            "kind": "snowflake",
            "host": "acct.snowflakecomputing.com",
            "database": "ANALYTICS",
            "username": "ANALYST",
            "password_env": "MLSTUDIO_SNOWFLAKE_PASSWORD",
            "options": {"warehouse": "WH", "role": "READER"},
        },
    )
    assert ok.status_code == 200, ok.text
    assert '"warehouse"' in ok.json()["options"]

    source = Store(tmp_path / "source")
    base_doc = _export(TestClient(create_app(source)), "demo")

    doc_bad_pw = copy.deepcopy(base_doc)
    doc_bad_pw["connections"][0]["password_env"] = "HOME"
    r = client.post("/api/projects/import", json=doc_bad_pw)
    assert r.status_code == 400 and "MLSTUDIO_" in r.text

    doc_bad_opt = copy.deepcopy(base_doc)
    doc_bad_opt["connections"][0]["options"] = {"api_token": "abc"}
    r = client.post("/api/projects/import", json=doc_bad_opt)
    assert r.status_code == 400 and "секрет" in r.text

    doc_bad_port = copy.deepcopy(base_doc)
    doc_bad_port["connections"][0]["port"] = 100000
    r = client.post("/api/projects/import", json=doc_bad_port)
    assert r.status_code == 400


def test_edge_selection_fields_roundtrip_json(tmp_path: Path):
    source = Store(tmp_path / "source")
    client = TestClient(create_app(source))
    project = source.get_project("demo")
    graph = copy.deepcopy(project["graph"])
    for edge in graph["edges"]:
        if edge["id"] == "e1":
            edge.update(
                {
                    "columns": ["customer_id", "age", "churn"],
                    "rows_mode": "filter",
                    "row_filter": "age > 0",
                    "row_limit": None,
                    "row_offset": 0,
                }
            )
        elif edge["id"] == "e2":
            edge.update({"rows_mode": "range", "row_limit": 5, "row_offset": 2, "row_filter": ""})
        elif edge["id"] == "e9":
            edge.update({"rows_mode": "first", "row_limit": 10, "row_offset": 0, "row_filter": ""})
    source.update_project_graph("demo", graph)
    document = _export(client, "demo")
    exported_edges = {e["id"]: e for e in document["project"]["graph"]["edges"]}
    assert exported_edges["e1"]["columns"] == ["customer_id", "age", "churn"]
    assert exported_edges["e1"]["rows_mode"] == "filter"
    assert exported_edges["e1"]["row_filter"] == "age > 0"
    assert exported_edges["e2"]["rows_mode"] == "range"
    assert exported_edges["e2"]["row_limit"] == 5 and exported_edges["e2"]["row_offset"] == 2
    assert exported_edges["e9"]["rows_mode"] == "first" and exported_edges["e9"]["row_limit"] == 10

    target = Store(tmp_path / "target")
    target_client = TestClient(create_app(target))
    imported = target_client.post("/api/projects/import", json=document)
    assert imported.status_code == 200, imported.text
    result = imported.json()
    assert result["validation"]["ok"], result["validation"]["errors"]
    restored = {e["id"]: e for e in target.get_project(result["project"]["id"])["graph"]["edges"]}
    assert restored["e1"]["columns"] == ["customer_id", "age", "churn"]
    assert restored["e1"]["rows_mode"] == "filter"
    assert restored["e1"]["row_filter"] == "age > 0"
    assert restored["e2"]["row_limit"] == 5 and restored["e2"]["row_offset"] == 2
    assert restored["e9"]["rows_mode"] == "first"


def test_legacy_secret_options_are_sanitized_on_read_export_and_compile(tmp_path: Path):
    import sqlite3
    from mlstudio.compiler import compile_graph
    from mlstudio.graph import Graph, validate_graph

    store = Store(tmp_path / "source")
    client = TestClient(create_app(store))
    demo_conn = next(c for c in store.list_connections() if c["id"] == store.get_project("demo")["graph"]["nodes"][0]["params"]["connection_id"])
    con = sqlite3.connect(store.db_path)
    con.execute(
        "UPDATE connections SET options = ? WHERE id = ?",
        ('{"password": "leaked", "warehouse": "WH", "api_token": "tok", "role": "READER"}', demo_conn["id"]),
    )
    con.commit()
    con.close()

    listed = client.get("/api/connections").json()
    listed_conn = next(c for c in listed if c["id"] == demo_conn["id"])
    assert "leaked" not in (listed_conn.get("options") or "")
    assert "tok" not in (listed_conn.get("options") or "")
    assert '"warehouse"' in listed_conn["options"] and '"role"' in listed_conn["options"]

    document = _export(client, "demo")
    exported = next(c for c in document["connections"] if c["id"] == demo_conn["id"])
    assert "leaked" not in exported["options"] and "tok" not in exported["options"]
    assert '"warehouse"' in exported["options"]

    project = store.get_project("demo")
    graph = Graph.model_validate(project["graph"])
    validation = validate_graph(graph, store)
    code = compile_graph(graph, validation, store)["code"]
    assert "leaked" not in code and "tok" not in code
    assert '"warehouse"' in code


def test_port_and_password_env_validation_strictness(tmp_path: Path):
    from mlstudio.blocks import BlockError, validate_connection_port

    for bad in (True, False, 5432.9, "5432.9", 0, 65536, -1, [], {}):
        try:
            validate_connection_port(bad)
            raise AssertionError(f"port {bad!r} must be rejected")
        except BlockError:
            pass
    assert validate_connection_port(5432) == 5432
    assert validate_connection_port("5432") == 5432
    assert validate_connection_port(5432.0) == 5432

    store = Store(tmp_path / "data")
    client = TestClient(create_app(store))
    source = Store(tmp_path / "source")
    base_doc = _export(TestClient(create_app(source)), "demo")
    for bad in (True, 5432.9):
        resp = client.post(
            "/api/connections",
            json={"name": "x", "kind": "postgres", "host": "h", "username": "u", "database": "d", "port": bad},
        )
        assert resp.status_code == 400, (bad, resp.text)
        doc = copy.deepcopy(base_doc)
        doc["connections"][0]["port"] = bad
        imp = client.post("/api/projects/import", json=doc)
        assert imp.status_code == 400, (bad, imp.text)


def test_legacy_invalid_password_env_and_nested_secret_options(tmp_path: Path):
    import sqlite3
    from mlstudio.compiler import compile_graph
    from mlstudio.graph import Graph, validate_graph
    from mlstudio.blocks import db_engine_from_profile

    store = Store(tmp_path / "source")
    client = TestClient(create_app(store))
    demo_conn = next(c for c in store.list_connections() if c["id"] == store.get_project("demo")["graph"]["nodes"][0]["params"]["connection_id"])
    con = sqlite3.connect(store.db_path)
    con.execute(
        "UPDATE connections SET password_env = ?, options = ? WHERE id = ?",
        (
            "HOME",
            '{"password": "leaked", "privateKey": "key", "passphrase": "pp", "headers": {"Authorization": "Bearer tok"}, "warehouse": "WH", "role": "READER"}',
            demo_conn["id"],
        ),
    )
    con.commit()
    con.close()

    listed = client.get("/api/connections").json()
    listed_conn = next(c for c in listed if c["id"] == demo_conn["id"])
    assert listed_conn["password_env"] is None
    for secret in ("leaked", "privateKey", "passphrase", "Bearer tok", "Authorization"):
        assert secret not in (listed_conn.get("options") or ""), (secret, listed_conn.get("options"))
    assert '"warehouse"' in listed_conn["options"] and '"role"' in listed_conn["options"]

    document = _export(client, "demo")
    exported = next(c for c in document["connections"] if c["id"] == demo_conn["id"])
    assert exported["password_env"] is None
    for secret in ("leaked", "privateKey", "passphrase", "Bearer tok", "Authorization"):
        assert secret not in exported["options"], (secret, exported["options"])

    # Export with legacy invalid password_env must be importable after sanitization.
    target = Store(tmp_path / "target")
    target_client = TestClient(create_app(target))
    imported = target_client.post("/api/projects/import", json=document)
    assert imported.status_code == 200, imported.text
    assert imported.json()["validation"]["ok"], imported.json()["validation"]["errors"]

    project = store.get_project("demo")
    graph = Graph.model_validate(project["graph"])
    validation = validate_graph(graph, store)
    code = compile_graph(graph, validation, store)["code"]
    for secret in ("leaked", "privateKey", "passphrase", "Bearer tok", "Authorization"):
        assert secret not in code, secret
    assert '"warehouse"' in code

    # Runtime engine construction for legacy non-file connections must use sanitized options.
    engine = db_engine_from_profile(
        {
            "kind": "postgres",
            "host": "db.local",
            "port": 5432,
            "database": "app",
            "username": "u",
            "password_env": "HOME",
            "options": '{"password": "leaked", "headers": {"Authorization": "Bearer tok"}, "warehouse": "WH"}',
        }
    )
    try:
        assert "warehouse" in engine.url.query
        assert "headers" not in engine.url.query and "password" not in engine.url.query
        assert "HOME" not in (engine.url.password or "")
    finally:
        engine.dispose()
