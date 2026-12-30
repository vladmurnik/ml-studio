# Changelog

All notable changes to ML Studio are documented in this file.

## Unreleased

### Changed
- Frontend split from a single `App.tsx`/`styles.css` into pages, editor components, modals, hooks, shared graph helpers and stylesheet sections without visual or behavior changes.
- Backend split into `deps.py`, `schemas.py`, `services.py`, and per-domain routers under `mlstudio/routers/` (`auth`, `users`, `teams`, `projects`, `connections`, `models`, `runs`, `hosts`, `system`); `main.py` now only assembles the app.
- Database schema moved into versioned migrations (`schema_migrations`, `mlstudio/migrations.py`). Existing databases are upgraded automatically. Model, run script and run output paths are stored relative to the data directory and resolved through `resolve_model_path()`, so `data/` can be moved between machines.

### Added
- GitHub Actions CI (backend tests, frontend type-check and build), multi-stage `Dockerfile`, `docker-compose.yml` with `/api/health` healthcheck and `.dockerignore`.
