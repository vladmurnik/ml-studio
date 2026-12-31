from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from mlstudio.auth import hash_password
from mlstudio.main import create_app
from mlstudio.storage import Store

BOOTSTRAP = "dashboard-bootstrap-token-123456"
PASS = "very-long-password-123"


def _app(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MLSTUDIO_AUTH_REQUIRED", "1")
    monkeypatch.setenv("MLSTUDIO_BOOTSTRAP_TOKEN", BOOTSTRAP)
    store = Store(tmp_path / "data")
    return store, TestClient(create_app(store))


def _login(client: TestClient, username: str, password: str = PASS) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return {"X-CSRF-Token": resp.json()["csrf_token"]}


def _ts(base: datetime, minutes: float) -> str:
    return (base + timedelta(minutes=minutes)).isoformat(timespec="seconds")


def test_dashboard_scopes_access_limits_ordering_and_last_run(tmp_path: Path, monkeypatch):
    store, admin = _app(tmp_path, monkeypatch)
    setup = admin.post(
        "/api/auth/setup",
        json={"username": "root", "password": PASS, "bootstrap_token": BOOTSTRAP},
    )
    assert setup.status_code == 200, setup.text
    ah = {"X-CSRF-Token": setup.json()["csrf_token"]}

    alpha_id = admin.post("/api/teams", json={"name": "Alpha"}, headers=ah).json()["id"]
    beta_id = admin.post("/api/teams", json={"name": "Beta"}, headers=ah).json()["id"]

    def make_user(username: str, team_id: str, role: str) -> None:
        resp = admin.post(
            "/api/users",
            json={
                "username": username,
                "password": PASS,
                "role": "member",
                "team_id": team_id,
                "team_role": role,
            },
            headers=ah,
        )
        assert resp.status_code == 200, resp.text

    make_user("alpha1", alpha_id, "editor")
    make_user("beta1", beta_id, "viewer")

    lonely_id = store.create_user("lonely1", hash_password(PASS), role="member")["id"]
    store.remove_team_member("default", lonely_id)

    # Move the seeded demo project out of the way so ordering is deterministic.
    with store.connect() as conn:
        conn.execute("UPDATE projects SET updated_at = '2000-01-01T00:00:00+00:00'")

    project_base = datetime(2030, 1, 1, tzinfo=timezone.utc)
    projects: dict[int, str] = {}
    for i in range(12):
        team_id = alpha_id if i < 11 else beta_id
        project = store.create_project(
            f"Project {i}",
            project_id=f"p_{i:02d}",
            team_id=team_id,
        )
        projects[i] = project["id"]
        with store.connect() as conn:
            conn.execute(
                "UPDATE projects SET updated_at = ? WHERE id = ?",
                (_ts(project_base, i), project["id"]),
            )

    run_base = datetime(2030, 6, 1, tzinfo=timezone.utc)
    run_specs = [
        ("p0", 0, 1, "success", None),
        ("p1", 1, 2, "failed", "old failure"),
        ("p3", 3, 3, "success", None),
        ("p4", 4, 4, "failed", "p4 error"),
        ("p5", 5, 5, "cancelled", "Остановлено пользователем"),
        ("p6", 6, 6, "success", None),
        ("p7", 7, 7, "success", None),
        ("p8", 8, 8, "success", None),
        ("p9", 9, 9, "failed", "p9 error"),
        ("p10_old", 10, 9.5, "failed", "p10 old"),
        ("p10_new", 10, 10, "success", None),
        ("p11", 11, 11, "success", None),
    ]
    runs: dict[str, str] = {}
    for label, project_idx, minute, status, error in run_specs:
        run = store.create_run(projects[project_idx], {"nodes": [], "edges": []})
        runs[label] = run["id"]
        created = _ts(run_base, minute)
        started = _ts(run_base, minute + 1)
        finished = _ts(run_base, minute + 2)
        store.update_run(
            run["id"],
            status=status,
            error=error,
            created_at=created,
            started_at=started,
            finished_at=finished,
        )

    latest_run_for_project = {
        0: runs["p0"],
        1: runs["p1"],
        3: runs["p3"],
        4: runs["p4"],
        5: runs["p5"],
        6: runs["p6"],
        7: runs["p7"],
        8: runs["p8"],
        9: runs["p9"],
        10: runs["p10_new"],
        11: runs["p11"],
    }
    model_base = datetime(2030, 7, 1, tzinfo=timezone.utc)
    model_ids: list[str] = []
    for i in range(12):
        model = store.add_model(
            {
                "id": f"model_{i:02d}",
                "project_id": projects[i],
                "node_id": "train_model",
                "run_id": latest_run_for_project.get(i),
                "name": f"Model {i}",
                "model_type": "random_forest_classifier",
                "task": "classification",
                "target": "churn",
                "features": ["age", "total_amount"],
                "meta": {},
                "version": 20 + i,
                "stage": "production" if i == 11 else "development",
                "path": str(tmp_path / f"model_{i}.joblib"),
            }
        )
        model_ids.append(model["id"])
        with store.connect() as conn:
            conn.execute(
                "UPDATE models SET created_at = ? WHERE id = ?",
                (_ts(model_base, i), model["id"]),
            )

    alpha_client = TestClient(create_app(store))
    _login(alpha_client, "alpha1")
    beta_client = TestClient(create_app(store))
    _login(beta_client, "beta1")
    lonely_client = TestClient(create_app(store))
    _login(lonely_client, "lonely1")

    # Admin sees all teams, latest 10 by updated_at / created_at.
    admin_resp = admin.get("/api/dashboard")
    assert admin_resp.status_code == 200, admin_resp.text
    admin_data = admin_resp.json()
    assert set(admin_data) == {"recent_projects", "recent_runs", "recent_models"}

    admin_projects = admin_data["recent_projects"]
    assert [p["id"] for p in admin_projects] == [f"p_{i:02d}" for i in range(11, 1, -1)]
    assert all(p["my_role"] == "owner" for p in admin_projects)
    projects_by_id = {p["id"]: p for p in admin_projects}
    assert projects_by_id["p_11"]["team_id"] == beta_id
    assert projects_by_id["p_11"]["team_name"] == "Beta"
    assert projects_by_id["p_11"]["updated_at"] == _ts(project_base, 11)
    p10 = projects_by_id["p_10"]
    assert p10["team_id"] == alpha_id
    assert p10["team_name"] == "Alpha"
    assert p10["last_run"]["id"] == runs["p10_new"]
    assert p10["last_run"]["status"] == "success"
    assert p10["last_run"]["finished_at"] == _ts(run_base, 12)
    assert p10["latest_run_id"] == runs["p10_new"]
    assert p10["last_run_status"] == "success"
    assert p10["last_run_finished_at"] == _ts(run_base, 12)
    assert projects_by_id["p_02"]["last_run"] is None
    assert projects_by_id["p_02"]["last_run_status"] is None

    admin_runs = admin_data["recent_runs"]
    assert len(admin_runs) == 10
    assert [r["id"] for r in admin_runs] == [
        runs["p11"],
        runs["p10_new"],
        runs["p10_old"],
        runs["p9"],
        runs["p8"],
        runs["p7"],
        runs["p6"],
        runs["p5"],
        runs["p4"],
        runs["p3"],
    ]
    assert admin_runs[0]["project_id"] == "p_11"
    assert admin_runs[0]["project_name"] == "Project 11"
    assert admin_runs[0]["status"] == "success"
    assert admin_runs[0]["created_at"] == _ts(run_base, 11)
    assert admin_runs[0]["started_at"] == _ts(run_base, 12)
    assert admin_runs[0]["finished_at"] == _ts(run_base, 13)
    assert admin_runs[2]["status"] == "failed"
    assert admin_runs[2]["error"] == "p10 old"

    admin_models = admin_data["recent_models"]
    assert [m["id"] for m in admin_models] == [f"model_{i:02d}" for i in range(11, 1, -1)]
    m11 = admin_models[0]
    assert m11["name"] == "Model 11"
    assert m11["project_id"] == "p_11"
    assert m11["project_name"] == "Project 11"
    assert m11["team_id"] == beta_id
    assert m11["team_name"] == "Beta"
    assert m11["model_type"] == "random_forest_classifier"
    assert m11["task"] == "classification"
    assert m11["target"] == "churn"
    assert m11["created_at"] == _ts(model_base, 11)
    assert m11["run_id"] == runs["p11"]
    assert m11["version"] == 31
    assert m11["stage"] == "production"

    # Alpha editor sees only Alpha data, still limited to latest 10.
    alpha_resp = alpha_client.get("/api/dashboard")
    assert alpha_resp.status_code == 200, alpha_resp.text
    alpha_data = alpha_resp.json()
    assert [p["id"] for p in alpha_data["recent_projects"]] == [
        f"p_{i:02d}" for i in range(10, 0, -1)
    ]
    assert all(p["team_id"] == alpha_id for p in alpha_data["recent_projects"])
    assert all(p["team_name"] == "Alpha" for p in alpha_data["recent_projects"])
    assert all(p["my_role"] == "editor" for p in alpha_data["recent_projects"])
    assert all(p["id"] != "p_11" for p in alpha_data["recent_projects"])
    alpha_p1 = next(p for p in alpha_data["recent_projects"] if p["id"] == "p_01")
    assert alpha_p1["last_run"]["status"] == "failed"
    assert alpha_p1["latest_run_id"] == runs["p1"]

    alpha_run_ids = [r["id"] for r in alpha_data["recent_runs"]]
    assert len(alpha_run_ids) == 10
    assert alpha_run_ids == [
        runs["p10_new"],
        runs["p10_old"],
        runs["p9"],
        runs["p8"],
        runs["p7"],
        runs["p6"],
        runs["p5"],
        runs["p4"],
        runs["p3"],
        runs["p1"],
    ]
    assert runs["p0"] not in alpha_run_ids
    assert all(r["project_id"] != "p_11" for r in alpha_data["recent_runs"])
    assert all(r["project_id"] in {f"p_{i:02d}" for i in range(11)} for r in alpha_data["recent_runs"])

    alpha_model_ids = [m["id"] for m in alpha_data["recent_models"]]
    assert alpha_model_ids == [f"model_{i:02d}" for i in range(10, 0, -1)]
    assert all(m["team_id"] == alpha_id for m in alpha_data["recent_models"])
    assert all(m["id"] != "model_11" for m in alpha_data["recent_models"])

    # Beta viewer sees only Beta; role viewer is preserved.
    beta_resp = beta_client.get("/api/dashboard")
    assert beta_resp.status_code == 200, beta_resp.text
    beta_data = beta_resp.json()
    assert [p["id"] for p in beta_data["recent_projects"]] == ["p_11"]
    assert beta_data["recent_projects"][0]["my_role"] == "viewer"
    assert [r["id"] for r in beta_data["recent_runs"]] == [runs["p11"]]
    assert [m["id"] for m in beta_data["recent_models"]] == ["model_11"]

    # User without team membership gets empty lists.
    lonely_resp = lonely_client.get("/api/dashboard")
    assert lonely_resp.status_code == 200, lonely_resp.text
    assert lonely_resp.json() == {"recent_projects": [], "recent_runs": [], "recent_models": []}

    # Unauthenticated request is rejected by auth middleware.
    assert TestClient(create_app(store)).get("/api/dashboard").status_code == 401
