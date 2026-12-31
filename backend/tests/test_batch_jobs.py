from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import joblib
import pandas as pd
from fastapi.testclient import TestClient
from sklearn.linear_model import LogisticRegression

from mlstudio.batch import run_due_batch_jobs
from mlstudio.main import create_app
from mlstudio.scheduler import parse_utc_timestamp, run_due
from mlstudio.storage import Store

BOOTSTRAP = "batch-jobs-bootstrap-token-123"
PASS = "very-long-password-123"


def _add_model(store: Store, model_id: str, team_id: str = "default", name: str = "Batch Model") -> dict:
    path = store.artifacts_root / "models" / f"{model_id}.joblib"
    path.parent.mkdir(parents=True, exist_ok=True)
    X = [[0.0, 0.0], [0.0, 1.0], [1.0, 0.0], [1.0, 1.0], [2.0, 2.0], [2.0, 1.0], [1.0, 2.0], [3.0, 3.0]]
    y = [0, 0, 0, 1, 1, 1, 1, 1]
    clf = LogisticRegression().fit(X, y)
    joblib.dump(clf, path)
    return store.add_model(
        {
            "id": model_id,
            "name": name,
            "model_type": "logistic_regression",
            "task": "classification",
            "target": "y",
            "features": ["x1", "x2"],
            "meta": {"has_proba": True},
            "path": str(path),
            "team_id": team_id,
        }
    )


def _upload(client: TestClient, filename: str, data: bytes, *, name: str, team_id: str | None = None, headers=None):
    fields = {"name": name}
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

    return store, alpha, beta, {
        "admin": (admin, ah),
        "alpha_ed": login("alpha_ed"),
        "alpha_view": login("alpha_view"),
        "beta_ed": login("beta_ed"),
    }


def test_batch_job_manual_run_report_result_dataset_and_sqlite_target(tmp_path: Path):
    store = Store(tmp_path / "data")
    client = TestClient(create_app(store))
    model = _add_model(store, "model_batch", "default")
    dataset = _upload(client, "score.csv", b"id,x1,x2\n1,0,0\n2,1,1\n3,2,2\n", name="Score DS")
    assert dataset.status_code == 200, dataset.text
    ds_id = dataset.json()["id"]

    created = client.post(
        "/api/batch-jobs",
        json={"model_id": model["id"], "dataset_id": ds_id, "output_name": "Scored"},
    )
    assert created.status_code == 200, created.text
    job = created.json()
    jid = job["id"]
    assert job["status"] == "pending" and job["enabled"] is True
    assert job["cron"] is None and job["next_run_at"] is None
    assert job["name"] == "Scored" and job["output_name"] == "Scored"
    assert job["model_id"] == model["id"] and job["dataset_id"] == ds_id

    ran = client.post(f"/api/batch-jobs/{jid}/run")
    assert ran.status_code == 200, ran.text
    report = ran.json()
    assert report["status"] == "success", report
    assert report["rows_processed"] == 3
    assert report["error_count"] == 0 and report["errors"] == []
    assert report["duration_ms"] >= 0
    assert report["result_dataset_id"].startswith("ds_")
    assert report["run_id"] == report["id"]
    result_id = report["result_dataset_id"]
    result_ds = store.get_dataset(result_id)
    assert result_ds is not None and result_ds["format"] == "parquet"
    assert result_ds["rows"] == 3 and result_ds["team_id"] == "default"
    result_df = pd.read_parquet(result_ds["path"])
    assert result_df["id"].tolist() == [1, 2, 3]
    assert "prediction" in result_df.columns
    assert result_df["prediction"].isin([0, 1]).all()
    assert "proba_0" in result_df.columns and "proba_1" in result_df.columns

    fetched = client.get(f"/api/batch-jobs/{jid}").json()
    assert fetched["status"] == "success"
    assert fetched["rows_processed"] == 3
    assert fetched["result_dataset_id"] == result_id
    assert fetched["last_run_at"] and fetched["duration_ms"] >= 0
    history = client.get(f"/api/batch-jobs/{jid}/runs").json()
    assert len(history) == 1 and history[0]["id"] == report["id"] and history[0]["status"] == "success"
    assert any(e["action"] == "batch_job.run" and "rows=3" in e["detail"] for e in store.list_audit(100))
    # Result dataset is visible through normal dataset endpoints.
    preview = client.get(f"/api/datasets/{result_id}/preview")
    assert preview.status_code == 200, preview.text
    assert "prediction" in [c["name"] for c in preview.json()["columns"]]

    # Optional SQLite target table write via connections.
    db_file = tmp_path / "target.sqlite"
    con = sqlite3.connect(db_file)
    con.execute("CREATE TABLE seed (x INTEGER)")
    con.commit()
    con.close()
    conn_resp = client.post(
        "/api/connections",
        json={"name": "Target DB", "kind": "sqlite", "database": str(db_file), "team_id": "default"},
    )
    assert conn_resp.status_code == 200, conn_resp.text
    conn_id = conn_resp.json()["id"]
    # Invalid target combos and identifier injection are rejected.
    assert client.post(
        "/api/batch-jobs",
        json={"model_id": model["id"], "dataset_id": ds_id, "target_table": "scored_rows"},
    ).status_code == 400
    assert client.post(
        "/api/batch-jobs",
        json={"model_id": model["id"], "dataset_id": ds_id, "target_connection_id": conn_id},
    ).status_code == 400
    for bad_table in ("bad-name", "x; DROP TABLE seed", "1table", "a.b"):
        assert client.post(
            "/api/batch-jobs",
            json={
                "model_id": model["id"],
                "dataset_id": ds_id,
                "target_connection_id": conn_id,
                "target_table": bad_table,
            },
        ).status_code == 400
    assert client.post(
        "/api/batch-jobs",
        json={
            "model_id": model["id"],
            "dataset_id": ds_id,
            "target_connection_id": "missing-conn",
            "target_table": "scored_rows",
        },
    ).status_code == 404

    sql_job = client.post(
        "/api/batch-jobs",
        json={
            "model_id": model["id"],
            "dataset_id": ds_id,
            "target_connection_id": conn_id,
            "target_table": "scored_rows",
            "output_name": "To SQL",
        },
    ).json()
    sql_report = client.post(f"/api/batch-jobs/{sql_job['id']}/run").json()
    assert sql_report["status"] == "success", sql_report
    assert sql_report["target_table"] == "scored_rows"
    sql_df = pd.read_sql_query("SELECT * FROM scored_rows", sqlite3.connect(db_file))
    assert len(sql_df) == 3
    assert "prediction" in sql_df.columns and "proba_1" in sql_df.columns
    assert "seed" in pd.read_sql_query("SELECT name FROM sqlite_master WHERE type='table'", sqlite3.connect(db_file))["name"].tolist()


def test_batch_job_invalid_rows_missing_features_and_all_failed(tmp_path: Path):
    store = Store(tmp_path / "data")
    client = TestClient(create_app(store))
    model = _add_model(store, "model_rows", "default")

    mixed = _upload(
        client,
        "mixed.csv",
        b"id,x1,x2\n1,0,0\n2,oops,1\n3,1,\n4,1,1\n5,2,2\n",
        name="Mixed",
    ).json()
    job = client.post(
        "/api/batch-jobs", json={"model_id": model["id"], "dataset_id": mixed["id"], "output_name": "Mixed"}
    ).json()
    report = client.post(f"/api/batch-jobs/{job['id']}/run").json()
    assert report["status"] == "success", report
    assert report["rows_processed"] == 3
    assert report["error_count"] == 2
    assert [(e["row"], e["feature"]) for e in report["errors"]] == [(2, "x1"), (3, "x2")]
    out = pd.read_parquet(store.get_dataset(report["result_dataset_id"])["path"])
    assert out["id"].tolist() == [1, 4, 5]
    assert len(out) == 3

    all_bad_ds = _upload(client, "bad.csv", b"id,x1,x2\n1,oops,1\n2,1,inf\n", name="Bad").json()
    bad_job = client.post(
        "/api/batch-jobs", json={"model_id": model["id"], "dataset_id": all_bad_ds["id"]}
    ).json()
    bad_report = client.post(f"/api/batch-jobs/{bad_job['id']}/run").json()
    assert bad_report["status"] == "failed"
    assert bad_report["rows_processed"] == 0 and bad_report["error_count"] == 2
    assert bad_report["result_dataset_id"] is None
    assert bad_report["errors"]
    bad_fetched = client.get(f"/api/batch-jobs/{bad_job['id']}").json()
    assert bad_fetched["status"] == "failed" and bad_fetched["error"]

    missing_ds = _upload(client, "missing.csv", b"id,x1\n1,0\n2,1\n", name="Missing feature").json()
    missing_job = client.post(
        "/api/batch-jobs", json={"model_id": model["id"], "dataset_id": missing_ds["id"]}
    ).json()
    missing_report = client.post(f"/api/batch-jobs/{missing_job['id']}/run").json()
    assert missing_report["status"] == "failed"
    assert missing_report["rows_processed"] == 0
    assert missing_report["error_count"] == 2
    assert "x2" in missing_report["error"]
    assert missing_report["errors"]

    # Invalid model/dataset references at creation.
    assert client.post("/api/batch-jobs", json={"model_id": "nope", "dataset_id": mixed["id"]}).status_code == 404
    assert client.post("/api/batch-jobs", json={"model_id": model["id"], "dataset_id": "nope"}).status_code == 404
    assert client.post(
        "/api/batch-jobs",
        json={"model_id": model["id"], "dataset_id": mixed["id"], "cron": "bad"},
    ).status_code == 400
    assert client.post(
        "/api/batch-jobs",
        json={"model_id": model["id"], "dataset_id": mixed["id"], "cron": "0 1 * * *", "timezone": "Bad/Zone"},
    ).status_code == 400


def test_batch_job_scheduled_claim_double_run_and_scheduler_integration(tmp_path: Path):
    store = Store(tmp_path / "data")
    client = TestClient(create_app(store))
    model = _add_model(store, "model_sched", "default")
    ds = _upload(client, "sched.csv", b"id,x1,x2\n1,0,0\n2,1,1\n3,2,2\n", name="Scheduled DS").json()

    created = client.post(
        "/api/batch-jobs",
        json={
            "model_id": model["id"],
            "dataset_id": ds["id"],
            "cron": "*/5 * * * *",
            "timezone": "UTC",
            "output_name": "Scheduled",
        },
    )
    assert created.status_code == 200, created.text
    job = created.json()
    jid = job["id"]
    assert job["cron"] == "*/5 * * * *" and job["timezone"] == "UTC"
    assert job["next_run_at"] and job["next_run_at"].endswith("+00:00")
    due_at = parse_utc_timestamp(job["next_run_at"])

    assert run_due_batch_jobs(store, due_at - timedelta(seconds=1)) == []
    assert store.list_batch_job_runs(jid) == []
    assert run_due_batch_jobs(store, due_at) == [jid]
    runs = store.list_batch_job_runs(jid)
    assert len(runs) == 1 and runs[0]["status"] == "success" and runs[0]["triggered_by"] == "scheduler"
    assert runs[0]["rows_processed"] == 3 and runs[0]["result_dataset_id"]
    after = store.get_batch_job(jid)
    assert after["status"] == "success"
    assert parse_utc_timestamp(after["next_run_at"]) == due_at + timedelta(minutes=5)
    assert parse_utc_timestamp(after["last_run_at"]) is not None
    # Second call at same instant does not execute again.
    assert run_due_batch_jobs(store, due_at) == []
    assert len(store.list_batch_job_runs(jid)) == 1
    audit = [e for e in store.list_audit(200) if e["action"] == "batch_job.run" and e["target"] == jid]
    assert audit and "triggered_by=scheduler" in audit[0]["detail"]

    # Combined scheduler helper processes batch jobs too.
    assert client.patch(f"/api/batch-jobs/{jid}", json={"enabled": False}).status_code == 200
    second = client.post(
        "/api/batch-jobs",
        json={
            "model_id": model["id"],
            "dataset_id": ds["id"],
            "cron": "0 * * * *",
            "timezone": "UTC",
        },
    ).json()
    second_due = parse_utc_timestamp(second["next_run_at"])
    combined = run_due(store, second_due)
    assert combined["batch_jobs"] == [second["id"]]
    assert combined["schedules"] == []
    assert store.get_batch_job(second["id"])["status"] == "success"

    # Schedule reference can supply cadence; batch_job owns its copy of cron/timezone.
    project = client.post("/api/projects", json={"name": "Batch Schedule Project"}).json()["project"]
    schedule = client.post(
        f"/api/projects/{project['id']}/schedules",
        json={"cron": "0 4 * * *", "timezone": "Europe/Moscow"},
    ).json()
    linked = client.post(
        "/api/batch-jobs",
        json={"model_id": model["id"], "dataset_id": ds["id"], "schedule_id": schedule["id"]},
    )
    assert linked.status_code == 200, linked.text
    linked_body = linked.json()
    assert linked_body["schedule_id"] == schedule["id"]
    assert linked_body["cron"] == "0 4 * * *" and linked_body["timezone"] == "Europe/Moscow"
    assert linked_body["next_run_at"] and linked_body["next_run_at"].endswith("T01:00:00+00:00")
    filtered = client.get("/api/batch-jobs", params={"schedule_id": schedule["id"]}).json()
    assert [item["id"] for item in filtered] == [linked_body["id"]]
    # Deleting the referenced schedule clears the reference but keeps the job cadence.
    assert client.delete(f"/api/schedules/{schedule['id']}").status_code == 200
    detached = client.get(f"/api/batch-jobs/{linked_body['id']}").json()
    assert detached["schedule_id"] is None and detached["cron"] == "0 4 * * *"


def test_batch_job_team_permissions_patch_delete_and_audit(tmp_path: Path, monkeypatch):
    store, alpha, beta, clients = _secure_setup(tmp_path, monkeypatch)
    admin, ah = clients["admin"]
    alpha_ed, aeh = clients["alpha_ed"]
    alpha_view, avh = clients["alpha_view"]
    beta_ed, beh = clients["beta_ed"]

    alpha_model = _add_model(store, "model_alpha_b", alpha, "Alpha Model")
    beta_model = _add_model(store, "model_beta_b", beta, "Beta Model")
    alpha_ds = _upload(alpha_ed, "alpha.csv", b"id,x1,x2\n1,0,0\n2,1,1\n", name="Alpha DS", team_id=alpha, headers=aeh).json()
    beta_ds = _upload(beta_ed, "beta.csv", b"id,x1,x2\n1,0,0\n2,1,1\n", name="Beta DS", team_id=beta, headers=beh).json()

    # Cross-team resources are rejected on create.
    assert beta_ed.post(
        "/api/batch-jobs", json={"model_id": alpha_model["id"], "dataset_id": alpha_ds["id"]}, headers=beh
    ).status_code == 403
    assert beta_ed.post(
        "/api/batch-jobs", json={"model_id": beta_model["id"], "dataset_id": alpha_ds["id"]}, headers=beh
    ).status_code == 403
    assert alpha_view.post(
        "/api/batch-jobs", json={"model_id": alpha_model["id"], "dataset_id": alpha_ds["id"]}, headers=avh
    ).status_code == 403
    assert admin.post(
        "/api/batch-jobs", json={"model_id": alpha_model["id"], "dataset_id": beta_ds["id"]}, headers=ah
    ).status_code == 400

    created = alpha_ed.post(
        "/api/batch-jobs",
        json={"model_id": alpha_model["id"], "dataset_id": alpha_ds["id"], "output_name": "Alpha Job"},
        headers=aeh,
    )
    assert created.status_code == 200, created.text
    job = created.json()
    jid = job["id"]
    assert job["team_id"] == alpha and job["my_role"] == "editor"
    assert job["next_run_at"] is None

    # Visibility and role checks.
    assert [item["id"] for item in alpha_ed.get("/api/batch-jobs").json()] == [jid]
    assert alpha_view.get(f"/api/batch-jobs/{jid}").json()["my_role"] == "viewer"
    assert alpha_view.get(f"/api/batch-jobs/{jid}/runs").status_code == 200
    assert beta_ed.get("/api/batch-jobs").json() == []
    assert beta_ed.get(f"/api/batch-jobs/{jid}").status_code == 403
    assert beta_ed.get(f"/api/batch-jobs/{jid}/runs").status_code == 403
    assert beta_ed.get("/api/batch-jobs", params={"team_id": alpha}).status_code == 403
    assert beta_ed.get("/api/batch-jobs", params={"team_id": "missing"}).status_code == 404
    assert [item["id"] for item in admin.get("/api/batch-jobs", params={"team_id": alpha}).json()] == [jid]
    assert {item["id"] for item in admin.get("/api/batch-jobs").json()} >= {jid}
    assert alpha_view.patch(f"/api/batch-jobs/{jid}", json={"enabled": False}, headers=avh).status_code == 403
    assert alpha_view.post(f"/api/batch-jobs/{jid}/run", headers=avh).status_code == 403
    assert alpha_view.delete(f"/api/batch-jobs/{jid}", headers=avh).status_code == 403
    assert beta_ed.patch(f"/api/batch-jobs/{jid}", json={"enabled": False}, headers=beh).status_code == 403
    assert beta_ed.post(f"/api/batch-jobs/{jid}/run", headers=beh).status_code == 403
    assert beta_ed.delete(f"/api/batch-jobs/{jid}", headers=beh).status_code == 403

    # Manual run by editor and audit.
    ran = alpha_ed.post(f"/api/batch-jobs/{jid}/run", headers=aeh)
    assert ran.status_code == 200, ran.text
    assert ran.json()["status"] == "success" and ran.json()["rows_processed"] == 2
    assert alpha_view.get(f"/api/batch-jobs/{jid}/runs").json()

    # Target connection team-scoped.
    db_file = tmp_path / "team_target.sqlite"
    con = sqlite3.connect(db_file)
    con.execute("CREATE TABLE t (x INTEGER)")
    con.commit()
    con.close()
    alpha_conn = alpha_ed.post(
        "/api/connections",
        json={"name": "Alpha DB", "kind": "sqlite", "database": str(db_file), "team_id": alpha},
        headers=aeh,
    )
    assert alpha_conn.status_code == 200, alpha_conn.text
    alpha_conn_id = alpha_conn.json()["id"]
    assert beta_ed.post(
        "/api/batch-jobs",
        json={
            "model_id": beta_model["id"],
            "dataset_id": beta_ds["id"],
            "target_connection_id": alpha_conn_id,
            "target_table": "out_rows",
        },
        headers=beh,
    ).status_code == 403
    assert admin.post(
        "/api/batch-jobs",
        json={
            "model_id": alpha_model["id"],
            "dataset_id": alpha_ds["id"],
            "target_connection_id": alpha_conn_id,
            "target_table": "out_rows",
        },
        headers=ah,
    ).status_code == 200

    # PATCH validates and recalculates schedule fields.
    assert alpha_ed.patch(f"/api/batch-jobs/{jid}", json={"cron": "bad"}, headers=aeh).status_code == 400
    assert alpha_ed.patch(f"/api/batch-jobs/{jid}", json={"timezone": "Bad/Zone"}, headers=aeh).status_code == 400
    assert alpha_ed.patch(
        f"/api/batch-jobs/{jid}",
        json={"cron": "0 5 * * *", "timezone": "UTC", "enabled": False, "output_name": "Renamed"},
        headers=aeh,
    ).status_code == 200
    updated = alpha_ed.get(f"/api/batch-jobs/{jid}", headers=aeh).json()
    assert updated["name"] == "Renamed" and updated["cron"] == "0 5 * * *"
    assert updated["timezone"] == "UTC" and updated["enabled"] is False
    assert updated["next_run_at"].endswith("T05:00:00+00:00")

    # Schedule from another team is rejected.
    beta_project = beta_ed.post("/api/projects", json={"name": "Beta Batch Project", "team_id": beta}, headers=beh).json()["project"]
    beta_schedule = beta_ed.post(
        f"/api/projects/{beta_project['id']}/schedules",
        json={"cron": "0 6 * * *", "timezone": "UTC"},
        headers=beh,
    ).json()
    assert alpha_ed.post(
        "/api/batch-jobs",
        json={
            "model_id": alpha_model["id"],
            "dataset_id": alpha_ds["id"],
            "schedule_id": beta_schedule["id"],
        },
        headers=aeh,
    ).status_code == 403

    # Delete job and history; audit trail remains and holds no secrets.
    assert alpha_ed.delete(f"/api/batch-jobs/{jid}", headers=aeh).status_code == 200
    assert alpha_ed.get(f"/api/batch-jobs/{jid}", headers=aeh).status_code == 404
    events = store.list_audit(500)
    actions = {event["action"] for event in events}
    assert {"batch_job.created", "batch_job.updated", "batch_job.run", "batch_job.deleted"} <= actions
    dump = str(events)
    assert PASS not in dump and BOOTSTRAP not in dump
