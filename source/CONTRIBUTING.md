# Contributing

## Local Development

This repository is maintained as a Windows-first local application.

1. Use Python `3.11` or `3.14`.
2. Create and activate a virtual environment before running project tasks.
3. Copy `.env.example` to `.env` when you need local overrides.
4. Use `python scripts/tasks.py install` to install dependencies.
5. Install `python -m pip install -e '.[verification]'` and Chromium
   (`python -m playwright install chromium`) for acceptance checks.
6. Run `python scripts/run_verification.py --gate all --output ../reports/<unique-run>`
   before handoff. The runner starts and reaps its own backend and temporary database;
   an occupied port fails explicitly. Add `--source-db runtime/data/trading_system.db`
   to copy only the published strategy-page snapshots, never the full database.
7. Install `python -m pre_commit install` at the Git repository root. Staged
   maintained Python files must pass lint and `ruff format --check`.

## Runtime Defaults

- Local single-user mode is the default and should remain the baseline.
- SQLite is the default database for local work.
- `127.0.0.1` is the default bind target for development.
- `desktop_light` is the default worker profile unless a change specifically needs more background work.

## Change Expectations

- Keep changes focused and easy to review.
- Do not commit secrets, local databases, logs, or generated caches.
- Add or update tests when behavior changes.
- Prefer recoverable failure handling and low-noise logging for background workers.

## Frontend Guardrails

- Keep browser-facing source files in UTF-8, especially `app/templates/*.html` and `app/static/**/*.js`.
- On Windows editors, verify the file encoding stays UTF-8 before saving Chinese copy.
- When page modules change, run `node --check app/static/pages/<page>.js` before handoff.
- New chart pages must always render one of three states: loading, empty, or error. Do not leave blank containers.
