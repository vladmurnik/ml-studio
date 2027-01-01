# ML Studio security audit

Date: 2027-01-01

Baseline: `4751c57` plus the fixes listed below.

Scope: backend (`backend/src/mlstudio`), frontend (`frontend/src`), uploads and inference endpoints, SSH host integration, project import/export, auth/roles/teams/invites/sessions, Docker image, CI workflow, dependencies and repository secrets.

## Method

- Manual review of auth, CSRF, roles/team boundaries, hosts/SSH, file serving, schedules, batch jobs, import/export and frontend editor state.
- Static analysis: Semgrep (`p/default`), Bandit, Ruff (`F,E9,B`), hadolint, actionlint, gitleaks.
- Dependency and container scans: pip-audit, npm audit, OSV-scanner, Trivy filesystem and image scans.
- Dynamic verification on an isolated instance: API proof-of-concepts for every fixed backend issue plus a Playwright browser smoke test.
- Regression tests in `backend/tests/test_security_regressions.py` and existing suites.

## Fixed findings

### Backend

| Severity | Finding | Fix |
|---|---|---|
| High | Personal API tokens could manage users and service tokens (create admin user, reset passwords, mint/revoke service tokens). | `require_session` added to `POST/PATCH /api/users` and `POST/DELETE /api/service-tokens`; API tokens keep read/run/prediction access only. |
| High | Local SQLite/DuckDB connections could point at the platform database (`data/app.db*`, including symlinks) and read users, hashes and sessions. | `ensure_local_db_path_allowed` rejects `app.db*` in the data directory (resolving symlinks) in connection validation, graph validation, schema inference, project import, batch scoring and generated worker scripts. DuckDB engines enforce `enable_external_access=false`, blocking `read_text`/`read_blob` style file reads while normal tables still work. |
| Medium | Request bodies were unbounded on JSON endpoints and read without limit before checking upload limits. | Global `BodySizeLimitMiddleware` (`MLSTUDIO_MAX_REQUEST_BYTES`, default 256 MiB, `413 PAYLOAD_TOO_LARGE`) and streaming `_read_request_body_limited` for dataset multipart uploads and `/predict/csv` (5 MB). |
| Medium | Host scripts could run against a project of another team; uploaded remote scripts stayed on the server; viewers received `identity_file`. | Host and project must belong to the same team; uploaded script is removed with fixed-argument `rm -f --` after execution; `identity_file` is stripped from the host list for viewers. |
| Medium | `MLSTUDIO_TRUST_PROXY=1` used the leftmost `X-Forwarded-For` value, allowing a client to rotate a spoofed value and bypass login/invite rate limits. | Client IP uses the rightmost parsed `X-Forwarded-For` entry (then `X-Real-IP`). |
| Medium | Invite registration did not record failures in the rate limiter and hashed passwords before validating the invite. | Failed invokes increment the per-IP limiter (5 failures → 429); invite lookup, state and username checks run before `hash_password`. |
| Medium | Project JSON export included connection/dataset metadata belonging to another team; import collision error revealed cross-team resource existence. | Export skips foreign-team resources and adds a warning; import collision message is generic. |
| Medium | `MLSTUDIO_CORS_ORIGINS=*` was accepted while cookie credentials are enabled. | Startup rejects `*` in `MLSTUDIO_CORS_ORIGINS`. |

### Frontend

- Editor save queue now reads `projectVersionRef` inside the serialized save task, so rapid save/autosave/undo does not send a stale version and does not trigger a false `409 PROJECT_VERSION_CONFLICT`; queued saves stop after a real conflict.
- Run polling stops on terminal `401/403/404/410` and after 5 transient failures, resets the running lock and shows the error instead of retrying forever.
- Hosts modal reloads files when the host changes, ignores stale responses, hides files from the previously selected host and blocks downloading from a mismatched host.
- Draft keys are scoped by username (`mlstudio_draft_<user>_<project>`), and pending drafts flush on `pagehide` and unmount.
- Node IDs are URL-encoded in preview and CSV URLs.
- Experiments CSV export neutralizes formula cells starting with `=`, `+`, `-`, `@`, tab or CR, and duration formatting rounds seconds before splitting minutes (no `1m 60s`).
- Model batch download revokes the object URL asynchronously; viewer roles no longer see connection test/edit/delete actions; missing roles default to `viewer` instead of `owner`.

### Container and CI

- Runtime image runs as UID/GID `1000`, owns `/app/data`, defines a `HEALTHCHECK` against `/api/health`, and removes `pip`, `setuptools` and `wheel` from the runtime stage.
- CI has top-level `permissions: contents: read`; `actions/checkout`, `astral-sh/setup-uv` and `actions/setup-node` are pinned to full commit SHAs.
- README/README.ru document `MLSTUDIO_MAX_REQUEST_BYTES` and the new security behavior.

## Scanner results

| Scanner | Result |
|---|---|
| pytest | 134 passed (125 before audit + 9 new security regression tests). |
| `npx tsc --noEmit`, `npm run build` | exit 0. |
| Semgrep `p/default` | 32 findings after fixes (37 before), all reviewed/accepted (see below). |
| Bandit | 97 findings (0 HIGH, 62 MEDIUM, 35 LOW), all reviewed/accepted (see below). |
| pip-audit | 0 vulnerabilities across 58 dependencies. |
| npm audit | 0 vulnerabilities. |
| OSV-scanner | 0 vulnerabilities (`uv.lock` 69 packages, `frontend/package-lock.json` 143 packages). |
| gitleaks | 0 findings in repository sources. |
| Trivy filesystem | 0 misconfigurations/secrets after Dockerfile fixes (before: `DS-0002` root user, `DS-0026` missing HEALTHCHECK). |
| Trivy image | 54 HIGH / 109 MEDIUM / 71 LOW / 23 UNKNOWN after (59/111/72/23 before); all remaining are base-image Debian 13.8 packages plus 2 fixable `rsa 0.9.10 → 0.10.0` findings in `/usr/bin/uv`/`uvx` tooling. No app dependency findings. |
| hadolint, actionlint | exit 0. |

## Dynamic verification

- 15/15 API checks on isolated server: 413 by `Content-Length`, `app.db` rejection, allowed normal SQLite file, API token 403 for users/service tokens, invite limiter 429, login limiter lockout with spoofed leftmost XFF, host/project team mismatch 403, viewer hides `identity_file`, DuckDB `read_text` rejected, export excludes foreign connection, generic import collision.
- 9/9 Playwright checks: login, create project, editor opens, repeated save has no 409/error banner, reload stays healthy, no page errors.
- Container smoke: container runs as `uid=1000(mlstudio) gid=1000(mlstudio)`, config user `1000:1000`, `/api/health` returns 200.

## Reviewed and accepted

- Semgrep: SQLAlchemy/raw SQL construction is limited to validated identifiers, internal migrations and allowlisted schema inspection; `exec` in `worker.py` executes the generated pipeline script inside the worker process; non-literal imports are fixed plugin/module paths; the JavaScript `express-data-exfiltration` rule hits a benign parameter copy in `frontend/src/lib/graph.ts`.
- Bandit: B608 SQL string construction (validated identifiers/internal migrations), B110/B112 exception handling, B404/B603 fixed-argument subprocess calls without shell, B102 generated worker script `exec`, B105 `mlsvc_` token prefix constant, B311 non-cryptographic sampling in preview helpers.

## Residual notes

- `MLSTUDIO_TRUST_PROXY=1` expects a single trusted reverse proxy that appends the client address to `X-Forwarded-For`; behind multiple proxies configure one trusted hop or `X-Real-IP`. Never expose the app directly with trust-proxy enabled.
- Docker data volumes must be writable by UID/GID 1000 (`./data` in `docker-compose.yml`).
- Base-image CVEs are tracked by refreshing the `python:3.13-slim` tag; `uv`/`uvx` `rsa` is tooling-only and should be updated when a newer uv image is available.
- Pre-existing Ruff lint debt (unused imports after router split, B904/B905 style) remains; no new findings were introduced by this audit.
