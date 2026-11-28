import os
import sqlite3
import datetime
from contextlib import contextmanager

from .settings import settings


SCHEMA = """
CREATE TABLE IF NOT EXISTS hutches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL UNIQUE,
    notes TEXT,
    created_at TEXT NOT NULL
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
    updated_at TEXT NOT NULL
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
