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
- Multiple locations sharing one database, with two-step transfers between them (see below)

## Locations

One hogwatch install can serve several rescue locations (e.g. a main site and volunteers' home units).

- **Locations** page: add, rename, and delete unused locations. A fresh or upgraded install starts with
  one location, "Main site", holding every existing hog and hutch, so nothing changes until a second
  location is added.
- **Choosing where you are**: once there is more than one location, a menu in the header picks the
  location this browser is working at (remembered in a cookie). Home, Weigh, Hutches and Archive show
  that location's hogs; hutches belong to a location.
- **Read-only elsewhere**: any hog's full record (weights, notes, photos, timeline) can be viewed from
  any location, but it can only be changed from the location that holds it. This prevents accidental
  edits; it is not access control, since anyone can switch location.
- **Transfers** take two steps. The sending location requests one from the hog's page (optional
  reason); the hog stays there, marked as in transit, until the receiving location accepts it from
  "Incoming transfers" on its home page. Either side can cancel or decline. On acceptance the record
  moves (the hog leaves its old hutch) and the sender keeps it under "Transferred out".
- The `transferred` *status* still means a hog left the rescue altogether (e.g. to a vet or another
  rescue); moves between your own locations are recorded as transfers in the timeline and CSV export.

The schema upgrade runs automatically at startup and is idempotent: it adds a `location_id` to hogs
and hutches, makes hutch labels unique per location, and creates the `locations` and `transfers`
tables. Take a backup first if you want a way back to an older version.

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
| `CSRF_TRUSTED_ORIGINS` | (empty) | Extra allowed browser origins for the fallback CSRF check, e.g. `https://ha.example.com` |
| `SEED` | `false` | Seed ~10 fake hogs on startup if DB empty |

## Auth

hogwatch trusts a forwarded user header (default `X-Forwarded-User`) set by
your upstream proxy / Pocket ID. Set `AUTH_REQUIRED=true` to enforce it.

## CSRF

State-changing requests must be same-origin. The check uses the browser's `Sec-Fetch-Site` header, which
works behind Home Assistant ingress and Host-rewriting proxies. Browsers without it fall back to comparing
`Origin` with `Host`. If a legitimate user is ever rejected, the add-on log shows the origin/host/fetch-site
that were seen; add the browser-facing origin to `CSRF_TRUSTED_ORIGINS` (comma-separated) to allow it.

## Backup and restore

Daily backup copies `/data/hogwatch.db` to `/data/backups/hogwatch-*.db`,
keeping the last 14. To run a backup now:

```sh
python3 -c "import sys; sys.path.insert(0,'.'); from app import backup; backup.run_backup_now()"
```

Restore: stop the app, replace `/data/hogwatch.db` with a chosen backup, start.

## Performance

Measured with `python scripts/bench.py --hogs 4000` (80k weight rows, laptop-class CPU):

| Request | Before | After |
|---|---|---|
| Home | 288 ms | 24 ms |
| Hutches | 1,040 ms | 14 ms |
| Hog detail | 125 ms | 7 ms |
| Home over the wire | 1.1 MB | 14 KB (gzip, Released list capped) |

What makes this fast, and what to preserve when changing things:

- **Latest/previous weight** comes from correlated subqueries that use `idx_weights_hog`
  (see `models._HOG_SELECT`). Do not reintroduce a `ROW_NUMBER()` CTE over `weight_entries`: it scans and
  sorts the whole weight history on every call. `tests/test_performance.py` checks the query plan.
- Use `models.get_hedgehog_row()` when you only need status/tag; `get_hedgehog()` adds weight data.
- **Compression** is applied to text responses only (level 6). Photos bypass it.
- **Lists are bounded**: home shows the 30 most recent released hogs (`?all_released=1` for all), the
  archive is paginated at 50.
- **Thumbnails** (`thumb_*.jpg`, 240 px) are used for lists, the gallery and the timeline. Any missing
  thumbnail (photos uploaded before they existed) is created at startup.
- Upload routes are plain `def` so image processing runs in the threadpool, not on the event loop.

## Tests

CI runs on Python 3.12 with the versions pinned in `requirements.txt`. Newer local libraries can hide
incompatibilities (a Starlette-only `TestClient` argument once broke the release build), so reproduce CI before pushing:

```sh
uv venv --python 3.12 .ci && uv pip install --python .ci/bin/python -r requirements.txt -r requirements-dev.txt
BACKUP_ENABLED=false .ci/bin/python -m pytest -q
```

## Seed data

```sh
SEED=true docker compose up   # seeds on first start if DB empty
# or locally:
python3 seed.py
```

## Out of scope (v1)

Offline mode, Home Assistant readings, reminders, multi-rescue support.
