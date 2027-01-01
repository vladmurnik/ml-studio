# Changelog

All notable changes to ML Studio are documented in this file.

## Unreleased

### Security
- Security audit and fixes (see `docs/SECURITY_AUDIT.md`): API tokens can no longer manage users or service tokens; local SQLite/DuckDB connections cannot read `data/app.db*`; DuckDB runs with external file access disabled; global request body limit (`MLSTUDIO_MAX_REQUEST_BYTES`, 413 `PAYLOAD_TOO_LARGE`) and streaming upload limits; host runs require host/project in the same team, delete uploaded remote scripts and hide `identity_file` from viewers; rightmost `X-Forwarded-For` parsing; invite registration records rate-limit failures and checks invites before hashing; project export excludes foreign-team resources and import collisions are generic; `MLSTUDIO_CORS_ORIGINS=*` is rejected.
- Frontend security fixes: serialized editor saves read the latest project version (no false 409), bounded run polling, host file list scoped to the selected host, user-scoped drafts flushed on unload, URL-encoded node IDs, CSV formula injection protection, viewer-only UI restrictions and fail-closed role defaults.
- Container/CI hardening: runtime runs as UID/GID 1000 with `/app/data` ownership and `HEALTHCHECK`, pip/setuptools/wheel removed from the runtime image; CI read-only permissions and SHA-pinned actions.
- Regression tests in `backend/tests/test_security_regressions.py`.

### Changed
- Frontend split from a single `App.tsx`/`styles.css` into pages, editor components, modals, hooks, shared graph helpers and stylesheet sections without visual or behavior changes.
- Backend split into `deps.py`, `schemas.py`, `services.py`, and per-domain routers under `mlstudio/routers/` (`auth`, `users`, `teams`, `projects`, `connections`, `models`, `runs`, `hosts`, `system`); `main.py` now only assembles the app.
- Database schema moved into versioned migrations (`schema_migrations`, `mlstudio/migrations.py`). Existing databases are upgraded automatically. Model, run script and run output paths are stored relative to the data directory and resolved through `resolve_model_path()`, so `data/` can be moved between machines.
- UI strings moved to a lightweight `i18n.tsx` with Russian and English dictionaries; the language switch is available in the header and on the sign-in screen and persists in `localStorage`.
- API errors now include a stable `code` field (`AUTH_REQUIRED`, `FORBIDDEN`, `NOT_FOUND`, `PROJECT_VERSION_CONFLICT`, `RATE_LIMITED`, `CSRF`, `VALIDATION_ERROR`, …) while keeping the existing `detail` field for compatibility.
- Worker runs use a dedicated process group and enforce `MLSTUDIO_RUN_TIMEOUT_SECONDS`; logs are bounded by `MLSTUDIO_MAX_LOG_BYTES` with rotation.

### Added
- Detailed model evaluation reports (`GET /api/models/{id}/evaluation`): classification confusion matrix, per-class precision/recall/F1/support, ROC/PR curves with AUC; regression MAE/RMSE/R², predicted-vs-actual and residual points; native feature importance with permutation-importance fallback. Reports are stored in model metadata after an `evaluate` run, are strict JSON (finite values, capped curves/points), and do not fail a run if report generation is skipped. New evaluation tab in the models modal with inline SVG charts and tables; regression tests in `backend/tests/test_evaluation.py`.
- Experiment comparison now allows selecting 2–5 runs, choosing which metrics appear in the side-by-side table, and enforces the selection limit in the UI.
- GitHub Actions CI (backend tests, frontend type-check and build), multi-stage `Dockerfile`, `docker-compose.yml` with `/api/health` healthcheck and `.dockerignore`.
- Backup and restore CLI: `python -m mlstudio.backup create --out <archive.tar.gz>` and `python -m mlstudio.backup restore <archive.tar.gz>`, with a consistent SQLite backup, model artifacts, optional checkpoints, manifest metadata and path-traversal protection.
- Retention and cleanup: `python -m mlstudio.maintenance cleanup [--dry-run]` and `POST /api/maintenance/cleanup` (admin), configured by `MLSTUDIO_RUN_RETENTION_DAYS`, `MLSTUDIO_CACHE_MAX_GB` and `MLSTUDIO_MAX_LOG_BYTES`; active runs are preserved and cleanup results are audited. Admin UI button in the account modal.
- Expanded audit events for session and API-token revocation, failed permission checks on mutating requests, backup/restore/cleanup, external hosts and remote runs. Invite tokens are redacted from audit targets.
- External host run history (`host_runs`): list/delete/cancel remote runs, history limit and cleanup, stdout/stderr/exit status, path traversal validation and shell-free SSH calls; UI tab in the hosts modal.
- Team invitations (`team_invites`): owner/admin invite creation with one-time SHA-256 token, expiry (default 7 days), revocation, acceptance by existing users, optional registration via `MLSTUDIO_INVITE_SIGNUP=1`, audit events, and UI section with copyable link plus invite acceptance in the sign-in screen.
- Editor improvements: graph undo/redo (Ctrl+Z, Ctrl+Shift+Z, Ctrl+Y), localStorage draft autosave bound to project id and version, restore/discard draft, unsaved-changes indicator, explicit 409 conflict dialog (load server version, reload, download local JSON) and project templates (blank, classification, regression, cross-validation, tuning).
- Dashboard `/api/dashboard` with recent accessible projects, runs and models, project cards showing the latest run status and quick navigation.
- Datasets (`datasets`): CSV/Parquet upload, list, preview, delete, recalculate schema/rows when the file changes, save a run node output as a dataset, and file-based `file_source` block with team-scoped validation, DuckDB schema inference and standalone export with embedded dataset bytes. Project JSON export includes dataset metadata and a warning instead of dataset contents.
- Data preparation blocks: one-hot encoding with category limit and stable `col__value` names, rule-based missing-value filling, stratified train/test split, duplicate removal, and column renaming/type casting.
- `cross_validate` block (2–10 folds, mean/std metrics stored in model metadata) and `tune_model` block (grid/random search, scoring, time limit, best model saved with report).
- Experiment comparison API `/api/projects/{id}/experiments` and UI table with best-metric highlighting, CSS/SVG chart, training parameters, model links and CSV export.
- Model versions and stages (`version`, `parent_model_id`, `stage` development/staging/production, `archived_at`), lineage endpoint and UI stage badges, lineage view and production deletion confirmation.
- Service tokens (`service_tokens`, `mlsvc_` prefix): team-scoped and optional model-scoped tokens usable only for prediction/batch inference, shown once, SHA-256 stored, expiry/revoke/last-used tracking, audit events and UI management in the models modal.
- Run schedules (`schedules`): cron and IANA timezone validation, next-run calculation, manual "run now", linked run history, scheduler heartbeat/status warning when the scheduler is not running, atomic claim preventing double execution, and a standalone scheduler process (`python -m mlstudio.scheduler`).
- Batch scoring (`batch_jobs`): model + dataset + optional schedule/cron, results saved as a new dataset, optional write to a SQLite/SQL table, row/error/duration report, execution history, scheduler execution and API/UI management.
