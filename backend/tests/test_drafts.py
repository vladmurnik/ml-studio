from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from mlstudio.compiler import compile_graph
from mlstudio.graph import Graph, validate_graph
from mlstudio.main import create_app
from mlstudio.storage import Store
from mlstudio.worker import execute_run


def test_draft_nodes_are_ignored_by_validation_plan_worker_and_export(tmp_path: Path):
    store = Store(tmp_path / "data")
    project = store.get_project("demo")
    graph_dict = project["graph"]
    graph_dict["nodes"] = list(graph_dict["nodes"]) + [
        {
            "id": "draft_broken",
            "type": "train",
            "params": {"target": "missing_column"},
            "position": {"x": 900, "y": 900},
            "draft": True,
        }
    ]
    store.update_project_graph("demo", graph_dict)
    graph = Graph.model_validate(graph_dict)
    validation = validate_graph(graph, store)
    assert validation["ok"], validation["errors"]
    assert "draft_broken" not in validation["order"]
    assert validation["draft_nodes"] == ["draft_broken"]

    run = store.create_run("demo", graph_dict)
    assert execute_run(run["id"], store) == 0
    result = store.get_run(run["id"])
    assert result["status"] == "success", result["error"]
    assert "draft_broken" not in result["nodes"]

    code = compile_graph(graph, validation, store)["code"]
    assert "draft_broken" not in code
    assert "def step_draft_broken" not in code


def test_active_node_connected_to_draft_reports_clear_error(tmp_path: Path):
    store = Store(tmp_path / "data")
    project = store.get_project("demo")
    graph_dict = project["graph"]
    for node in graph_dict["nodes"]:
        if node["id"] == "train_model":
            node["draft"] = True
    graph = Graph.model_validate(graph_dict)
    validation = validate_graph(graph, store)
    assert not validation["ok"]
    messages = [e["message"] for e in validation["errors"]]
    assert any("черновик" in m for m in messages), messages


def test_run_to_draft_and_api_rejects_draft_keeps_in_project(tmp_path: Path):
    store = Store(tmp_path / "data")
    client = TestClient(create_app(store))
    project = store.get_project("demo")
    graph_dict = project["graph"]
    draft = {
        "id": "draft_only",
        "type": "sql_source",
        "params": {},
        "position": {"x": 0, "y": 0},
        "draft": True,
    }
    graph_dict["nodes"].append(draft)
    saved = client.put("/api/projects/demo/graph", json=graph_dict)
    assert saved.status_code == 200
    assert saved.json()["validation"]["ok"] is True
    fetched = client.get("/api/projects/demo").json()["project"]["graph"]
    stored = next(n for n in fetched["nodes"] if n["id"] == "draft_only")
    assert stored["draft"] is True

    bad_target = client.post("/api/projects/demo/run", json={"target_node_id": "draft_only"})
    assert bad_target.status_code == 400
    assert "черновик" in bad_target.json()["detail"]

    exported = client.get("/api/projects/demo/export/json").json()
    assert any(n["id"] == "draft_only" and n.get("draft") for n in exported["project"]["graph"]["nodes"])
