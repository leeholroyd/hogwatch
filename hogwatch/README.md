# hogwatch

A mobile-first web app for logging hedgehog rescue patients from intake to
release. Built with FastAPI, SQLite, Jinja2 and HTMX. No JavaScript build step.

## Features (v1)

- Intake form with optional photo (resized server-side to max 1200px)
- Home list of hogs in care: name, hutch, latest weight, change since last
  weigh, days in care, overdue weigh flag
- Quick weigh-in (under 10 seconds)
- Hog detail with weight chart, target line, care notes timeline, edit, status change
- Hutch view with move hog
- Archive with season stats (calendar year) and search by name/tag
- CSV export of hedgehogs, weights and care notes
- Daily SQLite backup to `/data/backups`, keeping 14
- Auth via forwarded user header (Pocket ID / OIDC upstream, or HA ingress `X-Remote-User-Name`)

## Stack

- Python 3.12, FastAPI, SQLite (single file in `/data`), Jinja2 + HTMX
- Mobile-first CSS, no framework
- Dockerfile + compose.yaml, config via env vars, data volume at `/data`

## Quick start (local)

```sh
cd hogwatch
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
DATA_DIR=/tmp/hogwatch-data python3 seed.py
DATA_DIR=/tmp/hogwatch-data python3 -m uvicorn main:app --reload
```

Open http://127.0.0.1:8000

## Docker

```sh
cd hogwatch
cp .env.example .env
# edit .env
docker compose up -d --build
```

Data is stored in the `hogwatch_data` volume at `/data`.

## Environment variables

| Variable | Default | Description |
|---|---|---|
| `DATA_DIR` | `/data` | Directory for SQLite DB, photos and backups |
| `PORT` | `8000` | Listen port |
| `AUTH_USER_HEADER` | `X-Forwarded-User` | Header carrying the authenticated user |
| `AUTH_REQUIRED` | `false` | Require the user header (401 if missing) |
| `TARGET_RELEASE_WEIGHT_G` | `1000` | Target release weight (g) |
| `OVERWINTER_WEIGHT_THRESHOLD_G` | `1200` | Overwinter weight threshold (g) |
| `WEIGH_OVERDUE_DAYS` | `2` | Days before a hog is flagged as not weighed |
| `PHOTO_MAX_PX` | `1200` | Max photo dimension (px) |
| `BACKUP_KEEP` | `14` | Number of daily backups to keep |
| `BACKUP_TIME` | `02:00` | Daily backup time (HH:MM) |
| `BACKUP_ENABLED` | `true` | Enable scheduled backups |
| `SEED` | `false` | Seed ~10 fake hogs on startup if DB empty |

## Auth

hogwatch trusts a forwarded user header (default `X-Forwarded-User`) set by
your upstream proxy / Pocket ID. Set `AUTH_REQUIRED=true` to enforce it.

## Backup and restore

Daily backup copies `/data/hogwatch.db` to `/data/backups/hogwatch-*.db`,
keeping the last 14. To run a backup now:

```sh
python3 -c "import sys; sys.path.insert(0,'.'); from app import backup; backup.run_backup_now()"
```

Restore: stop the app, replace `/data/hogwatch.db` with a chosen backup, start.

## Tests

```sh
cd hogwatch
BACKUP_ENABLED=false python3 -m pytest -q
```

## Seed data

```sh
SEED=true docker compose up   # seeds on first start if DB empty
# or locally:
python3 seed.py
```

## Out of scope (v1)

Offline mode, Home Assistant readings, reminders, multi-rescue support.
