# ML Studio

[Русский](README.md) | **English**

A local visual ML pipeline builder: SQL sources → transformations → models → metrics → export to a standalone Python script.

MVP: runs on Linux and in a browser; modular architecture with team and collaboration support.

## Screenshots

Projects page:

![ML Studio projects page](docs/screenshots/projects.png)

Editor: graph, block palette, inspector and run results:

![ML Studio editor](docs/screenshots/editor.png)

## Quick start

Requirements: Python 3.11+, `uv`, Node.js + npm.

```sh
./run.sh
```

Open http://127.0.0.1:8000.

On first launch `run.sh`:

1. creates `.venv` and installs Python dependencies (`uv sync`);
2. installs frontend dependencies and builds the frontend;
3. starts a single FastAPI process: API + static frontend.

LAN access:

```sh
HOST=0.0.0.0 PORT=8000 ./run.sh
```

Access is protected by login by default (`MLSTUDIO_AUTH_REQUIRED=1`). On first launch the server creates a bootstrap token in `data/bootstrap_token` (mode `0600`) and prints its path to stderr. Open the UI, enter the token and create an administrator. Passwords are stored only as `scrypt` hashes with a random salt. A session is a random token in an `HttpOnly; SameSite=Strict` cookie (with `Secure` added on HTTPS); only SHA-256 is stored in the database. Mutating requests from the UI require the `X-CSRF-Token` header; scripts can use `Authorization: Bearer <session-token>` or personal API tokens (`/api/auth/tokens`, created in the "Account" modal): the `mlst_...` secret is shown once, only SHA-256 is stored, expiry and revocation are managed in the same modal, usage updates `last_used_at` and is written to the audit log. An API token acts on behalf of the user but cannot manage sessions, password or other tokens (a normal login session is required); changing the password or disabling a user revokes their API tokens. Login/setup rate limits, security headers (CSP, `X-Frame-Options`, `X-Content-Type-Options`, `Referrer-Policy`) and an audit log are enabled. In the "Account" modal a user can see their active sessions (IP, browser, login/last activity time), terminate an individual session, terminate all other sessions and change their password; changing the password and disabling a user by an administrator terminate the user's sessions. For network access use an HTTPS proxy: terminate TLS with nginx/Caddy in front of `127.0.0.1:8000`. Set `MLSTUDIO_TRUST_PROXY=1` behind a proxy so the client IP for the audit log and login limiter is taken from `X-Forwarded-For`/`X-Real-IP` (headers are not trusted by default).

Environment variables:

- `MLSTUDIO_DATA_DIR` — metadata, cache and artifact directory (default `./data` in the project root);
- `HOST`, `PORT` — server address and port;
- `MLSTUDIO_CORS_ORIGINS` — comma-separated allowed origins (default only local `http://127.0.0.1:8000` and `http://localhost:8000`);
- `MLSTUDIO_AUTH_REQUIRED` — `1` (default) enables login and CSRF; `0` keeps an open local debugging mode;
- `MLSTUDIO_BOOTSTRAP_TOKEN` — explicit bootstrap token instead of the file (convenient for automated deployment);
- `MLSTUDIO_SESSION_HOURS` — session lifetime in hours (default 12);
- `MLSTUDIO_COOKIE_SECURE` — `1` forces a `Secure` cookie when running behind a reverse proxy.

## Current features

- Projects: create, rename, duplicate graph (`POST /api/projects/{id}/duplicate`), open, delete, move to another team, search by name/id/owner and filter by team on the projects page. Moving (`POST /api/projects/{id}/transfer`, "В команду" button for the project owner) requires owner rights in the source team and owner/editor rights in the target team; connections and models referenced by the graph move to the target team automatically unless another project of the source team uses them (otherwise 409 with the list of blocking projects), while connections/models of other teams in the graph are rejected.
- Export/import project as JSON (`mlstudio.project` format, version 1). The file contains only connections used by SQL blocks; passwords are not exported, only `password_env`. Import creates a new project in the team selected in the UI (or from `?team_id=`, otherwise the first editable team) and restores missing connections. Saved models are not included in JSON: the "Saved model" block references the shared model library, so on another machine retrain the model or export the project to a Python script (the artifact is embedded there).
- Graph editor: block palette grouped by sections with colored categories, collapsible groups and search; canvas with minimap, validation status and category colors; parameters, port wiring, column and row selection on edges, delete blocks/edges via button, node cross, edge double-click or Delete/Backspace.
- Teams and collaboration: teams, members with owner/editor/viewer roles, project owner, graph versions with 409 conflicts, soft edit locks, audit log (login, sessions, API tokens, users, teams, projects and their export/import, runs, connections, models, external machines). Connections and saved models belong to a team: users see only resources of their teams, viewers can read resources and call inference, while only team owners/editors can create, edit, duplicate and delete them (administrators can manage all teams). A project graph can reference only connections and models of its own team; importing a project into a team with a foreign connection id is rejected. Deleting a team moves its projects, connections and models to the `default` team.
- External machines: registry in the "Machines" modal (`/api/hosts`); machines belong to a team and are visible to its members; the registry is managed by administrators, while working with a machine (test, files, run) is allowed to team owners and editors. SSH via key or agent only, `BatchMode=yes`, strict host key checking through `known_hosts` (add manually: `ssh-keyscan -p PORT HOST >> data/known_hosts`). Supports connection test, listing/uploading/downloading files up to 16 MB in the configured remote directory and running a project standalone script via `python3` (timeout 30–900 s, output up to 64 KB). Arbitrary commands and SSH passwords are not accepted; all actions are written to the audit log.
- UI themes: dark (default), light, warm and cold. The switcher in the header persists the choice in `localStorage`; the theme is applied before rendering via `/theme-init.js` without flashing. All UI colors use CSS variables.
- Project comments: comments from team members (`/api/projects/{id}/comments`) with author and time; viewers can comment too; deletion is allowed to the author, project owner or administrator. "Обсуждение" button in the editor header.
- Project activity: team event feed (`GET /api/projects/{id}/activity`, action prefix filter, up to 200 events): project create/rename/duplicate/transfer/import/export, graph save, comments, runs, run cancellation/deletion, external machine runs. Available to all team members including viewers; IP addresses are not included. "Активность" button in the editor header.
- Draft blocks: a new block from the palette appears as a draft (dashed border, "черновик" badge). Drafts are saved on the canvas and in project JSON but are excluded from validation, runs and Python export. The inspector can include a block in runs or turn it back into a draft; an active block connected to a draft gets a clear validation error. Starting a run up to a draft node is forbidden.
- Data transfer over an edge: select columns with checkboxes; select rows — all, first N, range N with offset or an SQL filter (DuckDB WHERE condition). Settings are applied before the target block and included in the fingerprint.
- Schema checks while editing: SQL queries run wrapped with a 500-row limit (for SQL Server via `sys.dm_exec_describe_first_result_set` without executing the query), empty/all-NULL columns are refined with a separate probe query; transformations use DuckDB `DESCRIBE`.
- Run the whole graph, run up to a selected node, cancel, re-read SQL sources.
- Result cache by fingerprint: unchanged nodes are not recomputed.
- Checkpoint: pins a snapshot of everything above. Pins and snapshots are isolated per project. Changing the graph above marks it stale, but the snapshot is used until a manual "Recompute checkpoint".
- Metrics, preview of first rows with column profile (unique count, nulls, min/max/avg via DuckDB `SUMMARIZE`) and export of the full node table to CSV (`GET /api/projects/{id}/nodes/{node}/preview.csv`, "Download CSV" button), run history and metric comparison across runs; from the history table you can download the Python script of a run (`GET /api/runs/{id}/script`) and open the worker log (`GET /api/runs/{id}/log`); a finished run can be deleted from history (`DELETE /api/runs/{id}`), active runs are protected (409), saved models and cache remain.
- Standalone Python script export (DuckDB + pandas + scikit-learn + SQLAlchemy; server databases need the driver: `psycopg`, `pymssql`, `oracledb`, `pymysql`, `clickhouse-sqlalchemy` or `snowflake-sqlalchemy`; DuckDB sources additionally need `duckdb-engine`). Used SQLite/DuckDB files and saved model artifacts are embedded into the script, so it can be moved separately. The exported script accepts an optional command-line argument — output directory (default `out`).
- Saved models (joblib + metadata) — team-scoped library: the "Saved model" block applies them in another pipeline; deleting the origin project does not delete the model.
- Feature importance: for trained models with `feature_importances_` or `coef_`, normalized feature importance (sum 1) is stored in metadata and available in `GET /api/models/{id}` (`feature_importance`) and shown in the model card.
- Meta-models: the "Meta-model (ensemble)" block trains stacking (meta-model on top of base model predictions with CV) or voting (majority/average of two or more base models). For voting classification the `auto` / `soft` (requires probabilities from all base models) / `hard` strategy is available. All models must share the same task; for stacking the meta-model must solve the same task. For stacking on training data, ensemble OOF metrics (`oof_metrics`: accuracy/f1 or rmse/mae/r2) are computed, stored in metadata, returned by `GET /api/models/{id}` and shown in the model card. The ensemble is saved to the model library and works with evaluation, apply and API blocks like a regular model.
- Fine-tuning: the "Fine-tune model" block takes a model and new data. `partial_fit` mode continues training incremental models (SGD, MLP, Naive Bayes) in batches (`batch_size`, 0 — whole dataset) for several epochs (`epochs`, 1–100); `warm_start` mode enables warm_start and continues models supporting it (MLP, Random Forest, etc.); `refit` mode retrains any model with the same hyperparameters on new data. Features and target come from model metadata; the result is saved to the library as a new model with an incremented `version` and a `parent_model_id` reference when fine-tuning a saved model; both are shown in the card and API.
- REST API for saved models: `GET /api/models/{id}` returns metadata, features, seed, hyperparameters, metrics, feature importance and classes; `POST /api/models/{id}/predict` accepts a single JSON object with features, a list of objects or `{"records": [...]}` and returns `predictions`, and for classification `probabilities` (class order in `classes`). The "Models and API" button in the UI shows the model library with search by name/tag/type, model evaluation metrics (from the linked "Evaluate model" block in the same run), model library metadata export (`GET /api/models/export/json`), a request example, ready curl / Python (requests) / JavaScript (fetch) snippets with copy, the last 5 prediction checks in memory, CSV/JSONL upload for batch inference with result download, and allows testing the endpoint, downloading the artifact (`GET /api/models/{id}/download`), renaming the model, setting description and tags (`PATCH /api/models/{id}`), duplicating the model with its artifact (`POST /api/models/{id}/duplicate`, "Duplicate" button) or deleting it with its artifact (`DELETE /api/models/{id}`).
- Interactive API docs: Swagger UI at `/docs`, ReDoc at `/redoc`, OpenAPI schema at `/openapi.json` (endpoints grouped by tags `system`, `projects`, `connections`, `models`, `runs`).
- Batch inference: `POST /api/models/{id}/predict/csv` accepts CSV or JSONL as text (`Content-Type: text/csv` / `application/x-ndjson`) or as a file in the multipart `file` field (up to 10000 rows, 5 MB) and returns CSV with source columns, `prediction` and, for classification, `proba_<class>`. Empty/NaN/Inf/non-numeric feature values are rejected with 400; `detail.errors` lists up to 20 problematic rows (`row` starting at 1, `feature`, `message`).
- Loaded models are cached in process memory (LRU up to 8 models) with mtime/size validation; replacing or deleting the artifact reloads the model.
- Connections: SQLite, DuckDB, PostgreSQL/Redshift (`psycopg`), MySQL/MariaDB (`pymysql`), Microsoft SQL Server (`pymssql`), Oracle (`oracledb`), ClickHouse (`clickhouse-sqlalchemy`) and Snowflake (`snowflake-sqlalchemy`). A connection belongs to a team (`team_id` in `/api/connections`, team selector in the connections dialog); the `/api/connections` list is filtered by accessible teams. SQLite/DuckDB need no password; for server databases specify a `MLSTUDIO_*` environment variable. Server databases accept extra connection options as a JSON object (e.g. `warehouse`/`role` for Snowflake or `service_name`/`sid` for Oracle); keys resembling passwords/tokens are rejected. The password is not stored: specify an environment variable name with the `MLSTUDIO_` prefix (e.g. `MLSTUDIO_DB_PASSWORD`) read by the backend/script. A connection can be edited in place (`PUT /api/connections/{id}`, "Edit" button in the connections dialog) keeping its id; the SQL source fingerprint includes the new connection profile and invalidates cache. For SQLite/DuckDB there is a "Test" button (`POST /api/connections/{id}/test`): the file is opened read-only and `SELECT 1` is checked.

## Blocks

- **Data sources**: `SQL query`, `Saved model`.
- **Data preparation**: `Filter`, `Computed column`, `Drop missing`, `Fill missing` (mean/median/mode/constant), `Encode categories` (DENSE_RANK, NULL preserved), `Rename columns`.
- **Joining and sampling**: `JOIN tables`, `Group and aggregate`, `Union UNION ALL`, `Sample rows` (random %, first N %, date range), `Sort`.
- **Models and evaluation**: `Train / Test split`, `Train model`, `Meta-model (ensemble)`, `Fine-tune model`, `Evaluate model`, `Apply model`.
- The "Apply model" block writes predictions to the node Parquet output (available in preview) and, when a path is set, also saves the table to SQLite (table from `sqlite_table`, default `predictions`, overwritten on repeat).
- **Utility**: `Checkpoint`.

Models (32): regression — LinearRegression, Ridge, Lasso, ElasticNet, SGDRegressor, HuberRegressor, BayesianRidge, DecisionTreeRegressor, RandomForestRegressor, ExtraTreesRegressor, GradientBoostingRegressor, HistGradientBoostingRegressor, AdaBoostRegressor, KNeighborsRegressor, SVR, LinearSVR, MLPRegressor; classification — LogisticRegression, SGDClassifier, DecisionTreeClassifier, RandomForestClassifier, ExtraTreesClassifier, GradientBoostingClassifier, HistGradientBoostingClassifier, AdaBoostClassifier, KNeighborsClassifier, SVC, LinearSVC, GaussianNB, MLPClassifier, LDA, QDA. Hyperparameters are passed as a JSON object.

Metrics: accuracy, precision, recall, F1, ROC-AUC (binary classification only and only if the model supports `predict_proba`); RMSE, MAE, R². The `<prediction>_proba` column is added only for models with probabilities (e.g. `LinearSVC` does not create it); for binary classification it is the positive class probability, for multiclass — the maximum predicted class probability.

## How execution works

- Every block compiles to a Python function. Tables between nodes are Parquet, models are joblib + `.meta.json`, metrics are `.metrics.json`.
- Runtime executes the same generated functions that go into the export. Cache replaces a call with reading the saved result.
- Node fingerprint = block version + params + fingerprint of inputs + selected columns and row rules on edges.
- SQL source fingerprint includes connection profile parameters (kind, host, port, database, username, `password_env`, `options`) — recreating a connection with the same id invalidates cache. "Re-read sources" adds a nonce to source fingerprints, invalidating dependent nodes. The "Saved model" node fingerprint includes model file mtime/size: replacing the artifact invalidates the model node cache and dependent nodes; a missing artifact gives a clear validation error.
- Pipeline runs in a separate worker process (`python -m mlstudio.worker <run_id>`), the API polls run status. On server startup, `running` runs (or `queued` runs with pid) without a live worker process are marked `failed`, and their unfinished nodes become `failed`, so history does not get stuck; a freshly created `queued` run without pid remains available for cancellation.
- Metadata: SQLite (`data/app.db`). Files: `data/cache/`, `data/checkpoints/<project>/<node>/`, `data/artifacts/models/`, `data/runs/<id>/pipeline.py`.

## Structure

```
backend/src/mlstudio/
  blocks.py     block definitions, params, SQL, schemas
  graph.py      graph model, validation, topological sort
  planner.py    fingerprint, cache, checkpoint plan
  compiler.py   generate readable Python
  worker.py     execute a run and record results
  storage.py    SQLite, files, demo data
  project_io.py JSON project export/import
  main.py       FastAPI API and frontend serving
frontend/src/
  App.tsx       projects, editor, inspector, results, history
  api.ts        types and HTTP client
  styles.css
backend/tests/test_pipeline.py
backend/tests/test_project_io.py
backend/tests/test_encoding.py
docs/screenshots/
```

## Tests

```sh
uv run pytest -q
```

Covered: demo pipeline, cache, invalidation (including connection profile and edge param changes), checkpoint (stale/refresh, project isolation), applying a saved model and embedding it into export, API, preview, export and execution of the exported script, JSON project export/import, connection security, category encoding, row/column selection on edges, DuckDB source and empty results, sorting/renaming, SVC/LinearSVC and probabilities, extended database list, stacking/voting meta-models (including soft/hard strategies), fine-tuning with partial_fit/refit and protection against unseen classes, model inference REST API, batch CSV/JSONL inference, model versions on fine-tuning, renaming, description/tags, feature importance, stacking OOF metrics, stacking regression, cache invalidation when replacing a model source, saving predictions to SQLite, deleting and LRU caching of loaded models, auth/CSRF/rate limits/security headers, sessions and password change, personal API tokens, team roles and isolation, resource scoping and project transfer, drafts, external hosts, audit filters and CSV export, project comments and activity.

## MVP limitations and plans

- Teams and roles: global roles `admin`/`member`, team roles `owner`/`editor`/`viewer`. Projects, connections and saved models belong to a team; projects also have an owner. Optimistic graph versioning (`?version=N`, 409 on stale version) and soft edit lock for 120 s (renewed while the editor is open). Viewers can read projects, connections, models and runs and call inference, but cannot change the graph, connections, models or start pipelines. Team, user and audit management is in the "Teams" modal (administrator and team owner). The `/api/audit` log supports filters `q`, `actor`, `action` and CSV export (`/api/audit/export.csv` with the same filters). The audit log records project create/rename/duplicate/delete/import/export, graph save (version and node/edge counts), run start/cancel/delete, model update/duplicate/delete.
- Model features are numeric/boolean; for categories use the `Encode categories` block (DENSE_RANK). One-hot encoding and arbitrary Python blocks are planned. Category codes depend on data: on a new dataset they may not match training codes.
- No CV/hyperparameter tuning, serving API, schedules or drift monitoring.
- Single binary and Windows — later; currently one `run.sh` for Linux.
- Server databases in an exported script require an available driver and network access to the database; DuckDB sources need `duckdb-engine`. SQLite/DuckDB files and models are embedded automatically.
