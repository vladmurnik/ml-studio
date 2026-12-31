from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path

from mlstudio.storage import Store, resolve_model_path


def _old_database(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE projects (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            graph_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE connections (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            kind TEXT NOT NULL,
            host TEXT,
            port INTEGER,
            database TEXT,
            username TEXT,
            password_env TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE runs (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            status TEXT NOT NULL,
            target_node_id TEXT,
            refresh_sources INTEGER NOT NULL DEFAULT 0,
            refresh_checkpoints TEXT NOT NULL DEFAULT '[]',
            graph_json TEXT NOT NULL,
            code_path TEXT,
            error TEXT,
            pid INTEGER,
            created_at TEXT NOT NULL,
            started_at TEXT,
            finished_at TEXT
        );
        CREATE TABLE run_nodes (
            run_id TEXT NOT NULL,
            node_id TEXT NOT NULL,
            status TEXT NOT NULL,
            fingerprint TEXT,
            outputs_json TEXT,
            metrics_json TEXT,
            error TEXT,
            duration_ms REAL,
            stale INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (run_id, node_id)
        );
        CREATE TABLE run_metrics (
            run_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            node_id TEXT NOT NULL,
            metric TEXT NOT NULL,
            value REAL NOT NULL,
            PRIMARY KEY (run_id, node_id, metric)
        );
        CREATE TABLE models (
            id TEXT PRIMARY KEY,
            project_id TEXT,
            node_id TEXT,
            run_id TEXT,
            name TEXT NOT NULL,
            model_type TEXT NOT NULL,
            task TEXT NOT NULL,
            target TEXT NOT NULL,
            features_json TEXT NOT NULL,
            meta_json TEXT NOT NULL,
            path TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE sessions (
            token_hash TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            csrf_token TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            last_seen_at TEXT
        );
        CREATE TABLE audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            actor TEXT,
            action TEXT NOT NULL,
            target TEXT,
            detail TEXT,
            ip TEXT,
            created_at TEXT NOT NULL
        );
        """
    )
    root = path.parent
    model_abs = str((root / "artifacts" / "models" / "old.joblib").resolve())
    code_abs = str((root / "runs" / "run_old" / "pipeline.py").resolve())
    out_abs = str((root / "checkpoints" / "p" / "node" / "fp" / "out.parquet").resolve())
    conn.execute("INSERT INTO projects VALUES ('p1', 'Old', '{\"nodes\": [], \"edges\": []}', '2026-01-01', '2026-01-01')")
    conn.execute(
        "INSERT INTO models VALUES ('m1', 'p1', 'n1', 'run_old', 'old model', 'logistic_regression', "
        "'classification', 'y', '[]', '{}', ?, '2026-01-01')",
        (model_abs,),
    )
    conn.execute(
        "INSERT INTO runs (id, project_id, status, target_node_id, refresh_sources, refresh_checkpoints, "
        "graph_json, code_path, created_at) VALUES ('run_old', 'p1', 'success', NULL, 0, '[]', "
        "'{\"nodes\": [], \"edges\": []}', ?, '2026-01-01')",
        (code_abs,),
    )
    conn.execute(
        "INSERT INTO run_nodes (run_id, node_id, status, outputs_json) VALUES ('run_old', 'n1', 'success', ?)",
        (json.dumps({"out": out_abs}),),
    )
    conn.execute(
        "INSERT INTO audit_events (actor, action, target, created_at) VALUES ('u', 'project.created', 'p1', '2026-01-01')"
    )
    conn.commit()
    conn.close()


def test_fresh_database_applies_all_migrations(tmp_path: Path) -> None:
    store = Store(tmp_path)
    with store.connect() as conn:
        versions = [r[0] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version")]
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        model_cols = {r[1] for r in conn.execute("PRAGMA table_info(models)")}
        project_cols = {r[1] for r in conn.execute("PRAGMA table_info(projects)")}
        dataset_cols = {r[1] for r in conn.execute("PRAGMA table_info(datasets)")}
        default_team = conn.execute("SELECT name FROM teams WHERE id = 'default'").fetchone()
    assert versions == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
    assert {
        "projects", "models", "runs", "run_nodes", "audit_events", "teams",
        "schema_migrations", "host_runs", "team_invites", "service_tokens", "datasets",
        "schedules", "scheduler_state", "batch_jobs", "batch_job_runs",
    } <= tables
    run_cols = {r[1] for r in conn.execute("PRAGMA table_info(runs)")}
    assert "schedule_id" in run_cols
    assert {"team_id", "version", "parent_model_id", "stage", "archived_at"} <= model_cols
    assert {"team_id", "owner_id", "version"} <= project_cols
    assert {
        "id", "name", "team_id", "path", "format", "size_bytes", "rows", "columns_json", "created_by", "created_at",
    } <= dataset_cols
    assert default_team is not None
    # Re-opening does not re-apply migrations and preserves data.
    Store(tmp_path)
    with store.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 10


def test_old_database_is_upgraded_and_paths_relativized(tmp_path: Path) -> None:
    _old_database(tmp_path / "app.db")
    model_file = tmp_path / "artifacts" / "models" / "old.joblib"
    model_file.parent.mkdir(parents=True)
    model_file.write_bytes(b"model")

    store = Store(tmp_path)
    record = store.get_model("m1")
    assert record is not None
    assert record["version"] == 1
    assert record["stage"] == "development"
    assert record["parent_model_id"] is None
    assert record["archived_at"] is None
    assert Path(record["path"]) == model_file.resolve()
    assert Path(record["path"]).exists()
    with store.connect() as conn:
        assert conn.execute("SELECT path FROM models WHERE id = 'm1'").fetchone()[0] == "artifacts/models/old.joblib"
        row = conn.execute("SELECT code_path FROM runs WHERE id = 'run_old'").fetchone()
        assert row["code_path"] == "runs/run_old/pipeline.py"
        outputs = json.loads(conn.execute("SELECT outputs_json FROM run_nodes").fetchone()[0])
        assert outputs["out"] == "checkpoints/p/node/fp/out.parquet"
        audit = conn.execute("SELECT project_id FROM audit_events").fetchone()
        assert audit["project_id"] == "p1"
        assert conn.execute("SELECT team_id FROM projects WHERE id = 'p1'").fetchone()[0] == "default"
        assert conn.execute("SELECT actor FROM audit_events").fetchone()[0] == "u"
    run = store.get_run("run_old")
    assert run is not None
    assert Path(run["code_path"]) == (tmp_path / "runs" / "run_old" / "pipeline.py").resolve()
    assert Path(run["nodes"]["n1"]["outputs"]["out"]) == (tmp_path / "checkpoints" / "p" / "node" / "fp" / "out.parquet").resolve()


def test_model_paths_survive_data_directory_move(tmp_path: Path) -> None:
    first = tmp_path / "data-a"
    store = Store(first)
    model_file = store.artifacts_root / "models" / "portable.joblib"
    model_file.write_bytes(b"portable model")
    record = store.add_model(
        {
            "id": "model_move",
            "name": "Portable",
            "model_type": "logistic_regression",
            "task": "classification",
            "target": "y",
            "path": str(model_file),
        }
    )
    assert record["path"] == str(model_file)
    with store.connect() as conn:
        stored = conn.execute("SELECT path FROM models WHERE id = 'model_move'").fetchone()[0]
    assert stored == "artifacts/models/portable.joblib"

    second = tmp_path / "data-b"
    shutil.move(str(first), str(second))
    moved = Store(second)
    moved_record = moved.get_model("model_move")
    assert moved_record is not None
    expected = (second / "artifacts" / "models" / "portable.joblib").resolve()
    assert Path(moved_record["path"]) == expected
    assert expected.is_file()
    assert resolve_model_path("artifacts/models/portable.joblib", second) == Path(second) / "artifacts/models/portable.joblib"
