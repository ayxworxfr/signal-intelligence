# Signal Intelligence Engine (SIE)

SIE collects public information from a small set of sources, normalizes it, applies deterministic rules, deduplicates and bundles signals, and sends only the useful bundles to a model through a single AI Gateway. Every conclusion in the weekly report can be traced back to a contiguous quote in an original signal.

## Requirements

- Python 3.12
- A writable SQLite database path
- DeepSeek API key (only needed by `sie analyze` / worker analysis)
- Optional Telegram bot token and chat id for outbound alerts

## Install

```bash
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"
cp .env.example .env
.venv/bin/sie db migrate
```

`sie db migrate` applies `migrations/001_schema_core.sql`, `002_schema_opportunity.sql`, and `003_internal_scheduler.sql` in filename order. It is idempotent and refuses to continue if an applied migration file changed.

## Configuration

Configuration comes from environment variables and an optional `.env` in the working directory (or the file named by `SIE_ENV_FILE`). Never commit `.env`.

Main variables:

- `SIE_DB_PATH` (default `data/sie.db`)
- `SIE_BACKUP_DIR` (default `backup`)
- `SIE_MIGRATIONS_DIR` (optional override for the SQL migrations directory)
- `DEEPSEEK_API_KEY`, `SIE_MODEL_NAME`, `SIE_MODEL_BASE_URL`
- `SIE_INPUT_PRICE_PER_MTOK`, `SIE_OUTPUT_PRICE_PER_MTOK`
- `SIE_DAILY_CALL_LIMIT`, `SIE_MONTHLY_USD_LIMIT`, `SIE_MAX_INPUT_TOKENS`, `SIE_MAX_OUTPUT_TOKENS` (default `3000`), `SIE_MAX_JOBS_PER_BUILD` (default `120`, excess bundles stay `backlog`)
- `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`
- `GITHUB_TOKEN` (read-only PAT for the GitHub Search adapter)

## CLI overview

All write commands support `--dry-run`. Exit codes are `0` success, `1` business failure, `2` argument/configuration error.

```bash
sie db migrate [--dry-run]
sie source add --key hn --file config/sources.yaml
sie source add --key hn --name "Hacker News" --kind api --schedule '{"kind":"interval","minutes":60}' --terms-url URL --verified-at 2026-12-17 --dry-run
sie source update --key hn --config '{"queries":["looking for an alternative to"]}'
sie source list
sie source enable hn
sie source disable hn
sie source test hn
sie collect --source hn --limit 200
sie import csv path/to/jd.csv --source jd_csv
sie process --limit 500
sie build --window 14d --min-members 3
sie analyze --limit 20
sie bundle feedback --bundle-id 1 --label good --note "useful cluster"
sie bundle merge --into 1 --from 2
sie bundle split --bundle-id 1 --signal-id 12
sie opportunity list
sie opportunity show 1
sie opportunity event add --opportunity-id 1 --type interview --note "talked to buyer"
sie report weekly [--week 2026-W51]
sie report daily
sie report source-quality
sie backup [--retain 14] [--verify backup/sie-2026-12-17.db]
sie health
sie worker --poll 30
```

## Data model

The 17 business tables follow `docs/SIE-方案设计.md` with one naming adjustment requested for this implementation: timestamp columns that were `created_at` / `updated_at` are named `create_time` / `update_time` throughout. An internal `worker_tasks` table (migration `003`) stores maintenance schedules for the daily pipeline and backup; it is not a business table.

## Worker

`sie worker --poll 30` performs due source collection, scheduled maintenance, analysis queue consumption, and health checks. The internal `worker_tasks` schedule runs `pipeline` every 120 minutes (processing up to 2000 signals and building 14-day bundles), `pipeline_full` daily at 02:20 Asia/Shanghai (30-day bundle rebuild), `backup` at 03:10, `report_daily` at 07:10, and `report_weekly` at 08:10 (skipped unless Monday). Reports are written to `<db directory>/reports/<task_key>-<YYYYMMDD>.md` and sent as a 15-line Telegram summary when Telegram is configured. A systemd unit is provided at `deploy/sie-worker.service` (`Restart=always`, `MemoryMax=1G`). Logs are single-line JSON on stderr/journald with `run_id` and never contain message bodies, tokens, or API keys.

## Tests

```bash
.venv/bin/pytest -q
```

Tests use temporary SQLite databases, `httpx.MockTransport`, a deterministic fake gateway, and an injected clock. They do not access the network or need real credentials.

## Make targets

```bash
make install        # create .venv and install editable package with dev dependencies
make test           # run pytest
make lint           # compile-check src and tests
make migrate        # apply SQL migrations
make run            # run the resident worker (alias: make worker)
make docker         # build signal-intelligence:dev
make docker-run     # build and start the worker container using .env
make docker-logs    # follow container logs
make docker-stop    # stop the container
make clean          # remove build artifacts and Python caches
```

`make` with no target runs `test` and `build`. `POLL`, `IMAGE`, `CONTAINER`, `PYPI_INDEX_URL` and `DEBIAN_MIRROR` can be overridden on the command line.

## Docker

```bash
cp .env.example .env   # fill in secrets

# Use the published image from a v* release tag:
docker compose pull && docker compose up -d

# Or build the image from the current checkout:
docker compose build && docker compose up -d
```

`make docker` / `make docker-run` are local-build shortcuts for the same image. The container runs `sie worker --poll 30`, applies pending migrations on startup, and stores `/data` (SQLite database) and `/backup` in the named volumes `sie-data` and `sie-backup`. Because `.env.example` uses host-relative paths, override the paths for one-off containers (as `make docker-run` and Compose do):

```bash
docker run --rm --env-file .env \
  -e SIE_DB_PATH=/data/sie.db -e SIE_BACKUP_DIR=/backup \
  -v sie-data:/data -v sie-backup:/backup \
  signal-intelligence:dev report weekly
```

Set `SIE_AUTO_MIGRATE=0` to skip startup migration handling. The image exposes no HTTP port; use the CLI inside the container or browse a SQLite copy with Datasette (below).

## CI

`.github/workflows/ci.yml` runs source compilation, the full pytest suite, a Docker image build, and image smoke tests (`--version` and `db migrate`) on pushes to `main`, pull requests, and `v*` tags. Tag pushes also publish `ghcr.io/ayxworxfr/signal-intelligence:<tag>` and `:latest` to GHCR so `docker compose pull` works.

## Datasette

Datasette is an optional read-only browser over the SQLite database. Install it in a separate virtualenv so it is not a runtime dependency:

```bash
python3 -m venv /opt/datasette-venv
/opt/datasette-venv/bin/pip install datasette
/opt/datasette-venv/bin/datasette data/sie.db \
  --host 0.0.0.0 --port 8080 --setting sql_time_limit_ms 8000
```

The database contains original posts and author names; expose the port only on a trusted network or put authentication in front of it.
