import os
import logging
import sqlite3
import datetime
from contextlib import contextmanager

from .settings import settings


DEFAULT_LOCATION_NAME = "Main site"

SCHEMA = """
CREATE TABLE IF NOT EXISTS locations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    notes TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hutches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL,
    notes TEXT,
    created_at TEXT NOT NULL,
    location_id INTEGER REFERENCES locations(id),
    UNIQUE (location_id, label)
);

CREATE TABLE IF NOT EXISTS hedgehogs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tag TEXT NOT NULL UNIQUE,
    name TEXT,
    intake_date TEXT NOT NULL,
    found_location TEXT,
    finder_name TEXT,
    finder_contact TEXT,
    reason TEXT,
    sex TEXT NOT NULL DEFAULT 'unknown',
    age_class TEXT NOT NULL DEFAULT 'adult',
    intake_weight_g REAL NOT NULL,
    hutch_id INTEGER REFERENCES hutches(id),
    status TEXT NOT NULL DEFAULT 'in_care',
    outcome_date TEXT,
    release_site TEXT,
    photo_path TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    location_id INTEGER REFERENCES locations(id)
);

CREATE TABLE IF NOT EXISTS weight_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hedgehog_id INTEGER NOT NULL REFERENCES hedgehogs(id) ON DELETE CASCADE,
    weighed_at TEXT NOT NULL,
    grams REAL NOT NULL,
    note TEXT,
    by_user TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS care_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hedgehog_id INTEGER NOT NULL REFERENCES hedgehogs(id) ON DELETE CASCADE,
    noted_at TEXT NOT NULL,
    type TEXT NOT NULL,
    text TEXT NOT NULL,
    by_user TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS photos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hedgehog_id INTEGER NOT NULL REFERENCES hedgehogs(id) ON DELETE CASCADE,
    taken_at TEXT NOT NULL,
    path TEXT NOT NULL,
    note TEXT,
    by_user TEXT,
    created_at TEXT NOT NULL
);

-- A hog moving between locations. status: pending -> accepted | cancelled.
-- The hog stays at from_location until the receiving location accepts it.
CREATE TABLE IF NOT EXISTS transfers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hedgehog_id INTEGER NOT NULL REFERENCES hedgehogs(id) ON DELETE CASCADE,
    from_location_id INTEGER NOT NULL REFERENCES locations(id),
    to_location_id INTEGER NOT NULL REFERENCES locations(id),
    status TEXT NOT NULL DEFAULT 'pending',
    reason TEXT,
    requested_by TEXT,
    requested_at TEXT NOT NULL,
    resolved_by TEXT,
    resolved_at TEXT
);

-- A location no longer wants a hog it transferred out listed under "Transferred out".
-- Purely a per-location view preference; the hog's record is untouched.
CREATE TABLE IF NOT EXISTS hidden_transfers (
    location_id INTEGER NOT NULL REFERENCES locations(id) ON DELETE CASCADE,
    hedgehog_id INTEGER NOT NULL REFERENCES hedgehogs(id) ON DELETE CASCADE,
    hidden_at TEXT NOT NULL,
    hidden_by TEXT,
    PRIMARY KEY (location_id, hedgehog_id)
);

-- A released hog seen again in the wild.
CREATE TABLE IF NOT EXISTS sightings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hedgehog_id INTEGER NOT NULL REFERENCES hedgehogs(id) ON DELETE CASCADE,
    seen_at TEXT NOT NULL,
    place TEXT,
    note TEXT,
    by_user TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    target_release_weight_g REAL NOT NULL,
    overwinter_weight_threshold_g REAL NOT NULL,
    weigh_overdue_days INTEGER NOT NULL,
    photo_max_px INTEGER NOT NULL,
    backup_keep INTEGER NOT NULL
);
"""

INDEXES = """
CREATE INDEX IF NOT EXISTS idx_hedgehogs_status ON hedgehogs(status);
CREATE INDEX IF NOT EXISTS idx_hedgehogs_hutch ON hedgehogs(hutch_id);
CREATE INDEX IF NOT EXISTS idx_hedgehogs_intake ON hedgehogs(intake_date);
CREATE INDEX IF NOT EXISTS idx_weights_hog ON weight_entries(hedgehog_id, weighed_at);
CREATE INDEX IF NOT EXISTS idx_notes_hog ON care_notes(hedgehog_id, noted_at);
CREATE INDEX IF NOT EXISTS idx_photos_hog ON photos(hedgehog_id, taken_at);
CREATE INDEX IF NOT EXISTS idx_hedgehogs_loc_status ON hedgehogs(location_id, status);
CREATE INDEX IF NOT EXISTS idx_hutches_loc ON hutches(location_id);
CREATE INDEX IF NOT EXISTS idx_transfers_hog ON transfers(hedgehog_id, status);
CREATE INDEX IF NOT EXISTS idx_transfers_from ON transfers(from_location_id, status);
CREATE INDEX IF NOT EXISTS idx_transfers_to ON transfers(to_location_id, status);
CREATE INDEX IF NOT EXISTS idx_sightings_hog ON sightings(hedgehog_id, seen_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_transfers_one_pending ON transfers(hedgehog_id) WHERE status = 'pending';
"""


def now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def today() -> str:
    return datetime.datetime.now(datetime.timezone.utc).date().isoformat()


def get_conn() -> sqlite3.Connection:
    os.makedirs(settings.data_dir, exist_ok=True)
    conn = sqlite3.connect(settings.db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA cache_size = -20000")
    conn.execute("PRAGMA temp_store = MEMORY")
    try:
        conn.execute("PRAGMA synchronous = NORMAL")
    except Exception:
        pass
    return conn


@contextmanager
def db():
    conn = get_conn()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    os.makedirs(settings.data_dir, exist_ok=True)
    os.makedirs(settings.photos_dir, exist_ok=True)
    os.makedirs(settings.backups_dir, exist_ok=True)
    # persistent pragmas
    try:
        c = sqlite3.connect(settings.db_path)
        c.execute("PRAGMA journal_mode = WAL")
        c.execute("PRAGMA optimize")
        c.close()
    except Exception:
        pass
    with db() as conn:
        conn.executescript(SCHEMA)
    _migrate_locations()
    with db() as conn:
        conn.executescript(INDEXES)
        row = conn.execute("SELECT COUNT(*) AS c FROM settings").fetchone()
        if row["c"] == 0:
            conn.execute(
                """INSERT INTO settings (id, target_release_weight_g, overwinter_weight_threshold_g,
                   weigh_overdue_days, photo_max_px, backup_keep)
                   VALUES (1, ?, ?, ?, ?, ?)""",
                (
                    settings.target_release_weight_g,
                    settings.overwinter_weight_threshold_g,
                    settings.weigh_overdue_days,
                    settings.photo_max_px,
                    settings.backup_keep,
                ),
            )


def _columns(conn, table: str) -> set:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _migrate_locations() -> None:
    """Bring a single-site database up to the multi-location schema. Idempotent.

    Every existing hog and hutch is assigned to the first (default) location, so an upgraded install
    looks exactly as before until a second location is added. Runs on its own connection with foreign
    keys off because rebuilding `hutches` (to make labels unique per location instead of globally)
    means dropping a table that hedgehogs reference - SQLite's documented table-rebuild procedure.
    """
    conn = sqlite3.connect(settings.db_path, timeout=30, isolation_level=None)
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute("SELECT MIN(id) FROM locations").fetchone()
            loc_id = row[0]
            if loc_id is None:
                loc_id = conn.execute(
                    "INSERT INTO locations (name, notes, created_at) VALUES (?, NULL, ?)",
                    (DEFAULT_LOCATION_NAME, now_iso()),
                ).lastrowid
            if "location_id" not in _columns(conn, "hedgehogs"):
                conn.execute("ALTER TABLE hedgehogs ADD COLUMN location_id INTEGER REFERENCES locations(id)")
            if "location_id" not in _columns(conn, "hutches"):
                conn.execute(
                    """CREATE TABLE hutches_new (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        label TEXT NOT NULL,
                        notes TEXT,
                        created_at TEXT NOT NULL,
                        location_id INTEGER REFERENCES locations(id),
                        UNIQUE (location_id, label))"""
                )
                conn.execute(
                    "INSERT INTO hutches_new (id, label, notes, created_at, location_id) "
                    "SELECT id, label, notes, created_at, ? FROM hutches",
                    (loc_id,),
                )
                conn.execute("DROP TABLE hutches")
                conn.execute("ALTER TABLE hutches_new RENAME TO hutches")
            conn.execute("UPDATE hedgehogs SET location_id=? WHERE location_id IS NULL", (loc_id,))
            conn.execute("UPDATE hutches SET location_id=? WHERE location_id IS NULL", (loc_id,))
            bad = conn.execute("PRAGMA foreign_key_check").fetchall()
            if bad:  # pre-existing orphans: report, but never refuse to start over them
                logging.getLogger("hogwatch").warning("foreign key problems in database: %s", bad[:5])
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()


def get_settings_row(conn=None):
    if conn is None:
        with db() as c:
            return c.execute("SELECT * FROM settings WHERE id=1").fetchone()
    return conn.execute("SELECT * FROM settings WHERE id=1").fetchone()


def sync_settings_from_db() -> None:
    try:
        with db() as conn:
            row = get_settings_row(conn)
        if row:
            settings.target_release_weight_g = float(row["target_release_weight_g"])
            settings.overwinter_weight_threshold_g = float(row["overwinter_weight_threshold_g"])
            settings.weigh_overdue_days = int(row["weigh_overdue_days"])
            settings.photo_max_px = int(row["photo_max_px"])
            settings.backup_keep = int(row["backup_keep"])
    except Exception:
        pass


def update_settings_partial(data: dict) -> None:
    if not data:
        return
    allowed = {"target_release_weight_g", "overwinter_weight_threshold_g", "weigh_overdue_days", "photo_max_px", "backup_keep"}
    cols = [k for k in data if k in allowed]
    if not cols:
        return
    with db() as conn:
        sets = ", ".join(f"{c}=?" for c in cols)
        vals = [data[c] for c in cols]
        vals.append(1)
        conn.execute(f"UPDATE settings SET {sets} WHERE id=?", vals)
        # sync runtime
        if "target_release_weight_g" in data:
            settings.target_release_weight_g = float(data["target_release_weight_g"])
        if "overwinter_weight_threshold_g" in data:
            settings.overwinter_weight_threshold_g = float(data["overwinter_weight_threshold_g"])
        if "weigh_overdue_days" in data:
            settings.weigh_overdue_days = int(data["weigh_overdue_days"])
        if "photo_max_px" in data:
            settings.photo_max_px = int(data["photo_max_px"])
        if "backup_keep" in data:
            settings.backup_keep = int(data["backup_keep"])


def update_settings_row(data: dict) -> None:
    with db() as conn:
        conn.execute(
            """UPDATE settings SET target_release_weight_g=?, overwinter_weight_threshold_g=?,
               weigh_overdue_days=?, photo_max_px=?, backup_keep=? WHERE id=1""",
            (
                data["target_release_weight_g"],
                data["overwinter_weight_threshold_g"],
                data["weigh_overdue_days"],
                data["photo_max_px"],
                data["backup_keep"],
            ),
        )
        # also push to runtime settings
        settings.target_release_weight_g = float(data["target_release_weight_g"])
        settings.overwinter_weight_threshold_g = float(data["overwinter_weight_threshold_g"])
        settings.weigh_overdue_days = int(data["weigh_overdue_days"])
        settings.photo_max_px = int(data["photo_max_px"])
        settings.backup_keep = int(data["backup_keep"])
