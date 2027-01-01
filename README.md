# ML Studio
**English** | [Русский](README.ru.md)

Visual ML pipeline builder: SQL and file sources → transformations → scikit-learn models → metrics → standalone Python script.
FastAPI backend, React UI, SQLite metadata, Parquet/joblib artifacts. Runs on Linux.

## Screenshots

![Projects page](docs/screenshots/projects.png)
![Pipeline editor](docs/screenshots/editor.png)

## Quick start

Requirements: Python 3.11+, [`uv`](https://docs.astral.sh/uv/), Node.js + npm.

```sh
./run.sh
```

Open http://127.0.0.1:8000.

`run.sh` creates `.venv`, installs dependencies, builds the frontend and starts one FastAPI process (API + static UI). For LAN access:

```sh
HOST=0.0.0.0 PORT=8000 ./run.sh
```

On first launch the server writes a bootstrap token to `data/bootstrap_token` (`0600`) and prints its path. Enter the token in the UI and create an admin account.

For network access, terminate HTTPS with nginx/Caddy in front of `127.0.0.1:8000`.

Docker:

```sh
docker compose up --build -d
```

The image builds the frontend and runs the API with `uvicorn` on port `8000`. Compose mounts `./data` to `/app/data` and uses `/api/health` for the healthcheck.

For scheduled runs and batch scoring, run the scheduler process alongside the server:

```sh
uv run python -m mlstudio.scheduler
```

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `MLSTUDIO_DATA_DIR` | `./data` | SQLite DB, cache, checkpoints, models, runs, datasets |
| `HOST`, `PORT` | `127.0.0.1`, `8000` | Server address and port |
| `MLSTUDIO_AUTH_REQUIRED` | `1` | `1` enables login and CSRF; `0` is open local mode |
| `MLSTUDIO_BOOTSTRAP_TOKEN` | — | Explicit first-run token instead of the file |
| `MLSTUDIO_SESSION_HOURS` | `12` | Session lifetime |
| `MLSTUDIO_COOKIE_SECURE` | — | `1` forces `Secure` cookies behind HTTPS |
| `MLSTUDIO_CORS_ORIGINS` | local origins | Comma-separated allowed origins; `*` is rejected with credentials enabled |
| `MLSTUDIO_TRUST_PROXY` | — | `1` trusts rightmost `X-Forwarded-For`/`X-Real-IP` behind a trusted proxy |
| `MLSTUDIO_INVITE_SIGNUP` | — | `1` allows new-user registration through team invites (off by default) |
| `MLSTUDIO_RUN_TIMEOUT_SECONDS` | `3600` | Maximum worker run duration |
| `MLSTUDIO_RUN_RETENTION_DAYS` | `30` | Retention for finished runs in cleanup |
| `MLSTUDIO_CACHE_MAX_GB` | `10` | Cache size limit for cleanup |
| `MLSTUDIO_MAX_LOG_BYTES` | `5000000` | Maximum `worker.log` size before rotation |
| `MLSTUDIO_MAX_DATASET_BYTES` | `209715200` | Dataset upload size limit (200 MB) |
| `MLSTUDIO_MAX_REQUEST_BYTES` | `268435456` | Global HTTP request body limit (256 MiB, 413 above it) |
| `MLSTUDIO_HOST_RUN_HISTORY_LIMIT` | `100` | Remote host run history cap |
| `MLSTUDIO_SCHEDULER_POLL_SECONDS` | `10` | Scheduler polling interval |
| `MLSTUDIO_SSH_KNOWN_HOSTS` | — | Custom `known_hosts` file for external hosts |

## Security

See [docs/SECURITY_AUDIT.md](docs/SECURITY_AUDIT.md) for the latest audit and scanner results.

- Passwords use salted `scrypt`; sessions use random tokens in an `HttpOnly; SameSite=Strict` cookie, stored as SHA-256.
- UI mutations require `X-CSRF-Token`; scripts can use session or personal API tokens with `Authorization: Bearer`.
- Personal API tokens (`mlst_...`) are shown once, stored as SHA-256, can expire or be revoked, and cannot manage sessions, passwords, users or service tokens.
- Request bodies are limited globally (`MLSTUDIO_MAX_REQUEST_BYTES`, default 256 MiB, 413 `PAYLOAD_TOO_LARGE`) and upload endpoints enforce their limits while reading the stream.
- Local SQLite/DuckDB connections cannot target the platform database (`data/app.db*`, including symlinks); DuckDB connections run with external file access disabled.
- Host runs require the external host and project to belong to the same team; uploaded remote scripts are deleted after execution and SSH key paths are hidden from viewers.
- Invite registration is rate-limited per IP, and invite lookup/username checks happen before password hashing.
- Behind a proxy, `MLSTUDIO_TRUST_PROXY=1` uses the rightmost `X-Forwarded-For` entry so clients cannot rotate a spoofed leftmost value to bypass limits.
- Project JSON export excludes connections and datasets belonging to another team.
- Login/setup rate limits, CSP and security headers, audit log with filters and CSV export. Audit covers session/token revocation, permission denials, backup/restore/cleanup, hosts and remote runs; secrets and invite tokens are never logged.
- Account modal: active sessions, per-session revocation, password change and admin cleanup. Password change or user disable revokes sessions and API tokens.
- Roles: global `admin`/`member`; team `owner`/`editor`/`viewer`. Projects, connections, saved models, datasets and external hosts are team-scoped.
- Team invites are one-time, expire after 7 days by default, store only SHA-256 hashes, and can be accepted by existing users; new-user registration via invite requires `MLSTUDIO_INVITE_SIGNUP=1`.
- Service tokens (`mlsvc_...`) are team-scoped (optionally model-scoped), shown once, stored as SHA-256, and can only call prediction and batch inference endpoints.
- Projects have optimistic versions (`?version=N`, `409` on conflict) and a 120-second edit lock.
- External hosts use SSH keys/agent only, `BatchMode=yes`, strict `known_hosts` with manual key trust; no arbitrary shell commands in the UI. Remote run history is stored with a bounded cap, and filenames/remote directories are validated against path traversal.
- API error responses include a stable `code` field alongside `detail` for UI localization and programmatic handling.
- Backup archives exclude `data/bootstrap_token`, `cache/`, old run logs by default, guard against tar path traversal, and can move `data/` between machines.

## Features

- **Projects**: create from templates (blank, classification, regression, cross-validation, tuning), rename, duplicate, search, filter by team, delete, move between teams with automatic transfer of unshared connections/models, JSON export/import (`mlstudio.project` v1), standalone Python export.
- **Editor**: SQL and dataset file sources → transforms → train/evaluate/apply; undo/redo, localStorage draft autosave bound to project version, unsaved indicator, 409 conflict dialog, draft blocks excluded from validation, runs and export; row/column selection on edges; drafts and runs cached by fingerprint; checkpoints; previews with column profiles, CSV download and "save node result as dataset".
- **Runs**: whole graph or up to a selected node, cancel, re-read sources, history, metric comparison, side-by-side comparison of 2–5 experiments with metric selection, chart with CSV export, run script and worker log download, timeout and log rotation.
- **Models**: 32 sklearn regressors/classifiers, stacking/voting ensembles, cross-validation (`cross_validate`), grid/random hyperparameter tuning (`tune_model`), fine-tuning (`partial_fit`, `warm_start`, `refit`), feature importance (native or permutation fallback), detailed evaluation report (confusion matrix, per-class metrics, ROC/PR curves, residuals), saved model library, versions/stages (`development`/`staging`/`production`) with lineage, REST prediction and CSV/JSONL batch inference, service tokens.
- **Data**: dataset library (CSV/Parquet upload, preview, delete, save node output), `file_source` block, one-hot encoding, rule-based missing value filling, stratified split, duplicate removal, column rename/casting.
- **Scheduling**: cron schedules with IANA timezones, manual run now, history, scheduler heartbeat warning; batch scoring jobs with dataset results and optional SQL table write.
- **Collaboration**: teams and roles, team invitations, project comments, project activity feed, audit log, RU/EN interface, four UI themes (dark, light, warm, cold), dashboard with recent projects, runs and models.
- **Connections**: SQLite, DuckDB, PostgreSQL/Redshift, MySQL/MariaDB, SQL Server, Oracle, ClickHouse, Snowflake. Database passwords are referenced by `MLSTUDIO_*` environment variable name and never stored.

### Blocks

- **Sources**: SQL query, saved model, dataset file (`file_source`).
- **Preparation**: filter, computed column, drop/fill missing (including per-column rules), encode categories, one-hot encoding, drop duplicates, rename/cast columns.
- **Combine/resample**: join, group and aggregate, union, sample, sort.
- **ML**: stratified train/test split, train model, cross-validation, hyperparameter tuning, ensemble, fine-tune, evaluate, apply.
- **Utility**: checkpoint.

### Models

Regression: LinearRegression, Ridge, Lasso, ElasticNet, SGDRegressor, HuberRegressor, BayesianRidge, DecisionTreeRegressor, RandomForestRegressor, ExtraTreesRegressor, GradientBoostingRegressor, HistGradientBoostingRegressor, AdaBoostRegressor, KNeighborsRegressor, SVR, LinearSVR, MLPRegressor.

Classification: LogisticRegression, SGDClassifier, DecisionTreeClassifier, RandomForestClassifier, ExtraTreesClassifier, GradientBoostingClassifier, HistGradientBoostingClassifier, AdaBoostClassifier, KNeighborsClassifier, SVC, LinearSVC, GaussianNB, MLPClassifier, LDA, QDA.

Metrics: accuracy, precision, recall, F1, ROC-AUC; RMSE, MAE, R². The evaluation report also includes a confusion matrix, per-class metrics, ROC/PR curve points, regression residuals and feature importance; it is available at `GET /api/models/<model_id>/evaluation` after an `evaluate` run.

## API

Interactive docs: `/docs`, `/redoc`, schema at `/openapi.json`.

```sh
curl -X POST http://127.0.0.1:8000/api/models/<model_id>/predict \
  -H "Authorization: Bearer mlst_..." \
  -H "Content-Type: application/json" \
  -d '{"records": [{"feature1": 1.5, "feature2": 0.2}]}'
```

## Operations

```sh
# Backup and restore (SQLite backup API, model artifacts, optional checkpoints)
uv run python -m mlstudio.backup create --out backups/mlstudio-YYYYMMDD.tar.gz
uv run python -m mlstudio.backup restore backups/mlstudio-YYYYMMDD.tar.gz

# Retention/cache/log cleanup (also available in the admin UI and API)
uv run python -m mlstudio.maintenance cleanup --dry-run
uv run python -m mlstudio.maintenance cleanup

# Run schedules and due batch scoring jobs
uv run python -m mlstudio.scheduler
```

## Execution and storage

- Each block compiles to Python; tables are Parquet, models are joblib + `.meta.json`, metrics are `.metrics.json`.
- Runs execute in a worker process (`python -m mlstudio.worker <run_id>`); the API polls status. Workers run in their own process group and are killed on timeout or cancellation.
- Metadata: `data/app.db` (schema versioned through `schema_migrations`). Files: `data/cache/`, `data/checkpoints/`, `data/artifacts/models/`, `data/runs/<id>/`, `data/datasets/`.
- Exported scripts use DuckDB, pandas, scikit-learn and SQLAlchemy. SQLite/DuckDB files, model artifacts and referenced dataset files are embedded. Server DB sources need the matching driver and network access.

## Tests

```sh
uv run pytest -q
cd frontend && npx tsc --noEmit && npm run build
```

## Limitations

- Model features must be numeric/boolean; encode categories first. Category codes depend on the training data.
- Schedules and batch scoring require running a separate `mlstudio.scheduler` process; the API warns when its heartbeat is stale.
- No drift monitoring or built-in TLS.
- Linux only (`run.sh`).
