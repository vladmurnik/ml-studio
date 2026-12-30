# ML Studio

**English** | [Русский](README.ru.md)

Visual ML pipeline builder: SQL sources → transformations → scikit-learn models → metrics → standalone Python script.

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

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `MLSTUDIO_DATA_DIR` | `./data` | SQLite DB, cache, checkpoints, models, runs |
| `HOST`, `PORT` | `127.0.0.1`, `8000` | Server address and port |
| `MLSTUDIO_AUTH_REQUIRED` | `1` | `1` enables login and CSRF; `0` is open local mode |
| `MLSTUDIO_BOOTSTRAP_TOKEN` | — | Explicit first-run token instead of the file |
| `MLSTUDIO_SESSION_HOURS` | `12` | Session lifetime |
| `MLSTUDIO_COOKIE_SECURE` | — | `1` forces `Secure` cookies behind HTTPS |
| `MLSTUDIO_CORS_ORIGINS` | local origins | Comma-separated allowed origins |
| `MLSTUDIO_TRUST_PROXY` | — | `1` trusts `X-Forwarded-For`/`X-Real-IP` behind a proxy |

## Security

- Passwords use salted `scrypt`; sessions use random tokens in an `HttpOnly; SameSite=Strict` cookie, stored as SHA-256.
- UI mutations require `X-CSRF-Token`; scripts can use session or personal API tokens with `Authorization: Bearer`.
- Personal API tokens (`mlst_...`) are shown once, stored as SHA-256, can expire or be revoked, and cannot manage sessions, passwords or other tokens.
- Login/setup rate limits, CSP and security headers, audit log with filters and CSV export.
- Account modal: active sessions, per-session revocation, password change. Password change or user disable revokes sessions and API tokens.
- Roles: global `admin`/`member`; team `owner`/`editor`/`viewer`. Projects, connections, saved models and external hosts are team-scoped.
- Projects have optimistic versions (`?version=N`, `409` on conflict) and a 120-second edit lock.
- External hosts use SSH keys/agent only, `BatchMode=yes`, strict `known_hosts`; no arbitrary shell commands in the UI.

## Features

- **Projects**: create, rename, duplicate, search, filter by team, delete, move between teams with automatic transfer of unshared connections/models, JSON export/import (`mlstudio.project` v1), standalone Python export.
- **Editor**: SQL sources → transforms → train/evaluate/apply; draft blocks excluded from validation, runs and export; row/column selection on edges; drafts and runs cached by fingerprint; checkpoints; previews with column profiles and CSV download.
- **Runs**: whole graph or up to a selected node, cancel, re-read sources, history, metric comparison, run script and worker log download.
- **Models**: 32 sklearn regressors/classifiers, stacking/voting ensembles, fine-tuning (`partial_fit`, `warm_start`, `refit`), feature importance, saved model library, REST prediction and CSV/JSONL batch inference.
- **Collaboration**: teams and roles, project comments, project activity feed, audit log, four UI themes (dark, light, warm, cold).
- **Connections**: SQLite, DuckDB, PostgreSQL/Redshift, MySQL/MariaDB, SQL Server, Oracle, ClickHouse, Snowflake. Database passwords are referenced by `MLSTUDIO_*` environment variable name and never stored.

### Blocks

- **Sources**: SQL query, saved model.
- **Preparation**: filter, computed column, drop/fill missing, encode categories, rename columns.
- **Combine/resample**: join, group and aggregate, union, sample, sort.
- **ML**: train/test split, train model, ensemble, fine-tune, evaluate, apply.
- **Utility**: checkpoint.

### Models

Regression: LinearRegression, Ridge, Lasso, ElasticNet, SGDRegressor, HuberRegressor, BayesianRidge, DecisionTreeRegressor, RandomForestRegressor, ExtraTreesRegressor, GradientBoostingRegressor, HistGradientBoostingRegressor, AdaBoostRegressor, KNeighborsRegressor, SVR, LinearSVR, MLPRegressor.

Classification: LogisticRegression, SGDClassifier, DecisionTreeClassifier, RandomForestClassifier, ExtraTreesClassifier, GradientBoostingClassifier, HistGradientBoostingClassifier, AdaBoostClassifier, KNeighborsClassifier, SVC, LinearSVC, GaussianNB, MLPClassifier, LDA, QDA.

Metrics: accuracy, precision, recall, F1, ROC-AUC; RMSE, MAE, R².

## API

Interactive docs: `/docs`, `/redoc`, schema at `/openapi.json`.

```sh
curl -X POST http://127.0.0.1:8000/api/models/<model_id>/predict \
  -H "Authorization: Bearer mlst_..." \
  -H "Content-Type: application/json" \
  -d '{"records": [{"feature1": 1.5, "feature2": 0.2}]}'
```

## Execution and storage

- Each block compiles to Python; tables are Parquet, models are joblib + `.meta.json`, metrics are `.metrics.json`.
- Runs execute in a worker process (`python -m mlstudio.worker <run_id>`); the API polls status.
- Metadata: `data/app.db`. Files: `data/cache/`, `data/checkpoints/`, `data/artifacts/models/`, `data/runs/<id>/`.
- Exported scripts use DuckDB, pandas, scikit-learn and SQLAlchemy. SQLite/DuckDB files and model artifacts are embedded. Server DB sources need the matching driver and network access.

## Tests

```sh
uv run pytest -q
cd frontend && npx tsc --noEmit && npm run build
```

## Limitations

- Model features must be numeric/boolean; encode categories first. Category codes depend on the training data.
- No CV/hyperparameter tuning, schedules, drift monitoring or built-in TLS.
- Linux only (`run.sh`).
