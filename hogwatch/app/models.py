import csv
import io
import datetime
import math

from .db import db, now_iso, today
from .settings import settings

VALID_SEX = ("unknown", "male", "female")
VALID_AGE = ("hoglet", "juvenile", "adult")
VALID_STATUS = ("in_care", "released", "archived", "transferred", "died")
VALID_NOTE_TYPES = ("feeding", "treatment", "observation", "cleaning")


def _row_to_dict(row):
    if row is None:
        return None
    return {k: row[k] for k in row.keys()}


# Latest / previous weight per hog via correlated subqueries. These use idx_weights_hog
# (hedgehog_id, weighed_at) directly, so cost depends on the hogs returned, not on the total
# size of the weight history (a ROW_NUMBER() CTE had to scan and sort every weight row).
_HOG_SELECT = """
SELECT h.*,
  (SELECT label FROM hutches WHERE id = h.hutch_id) AS hutch_label,
  (SELECT grams      FROM weight_entries w WHERE w.hedgehog_id = h.id
     ORDER BY w.weighed_at DESC, w.id DESC LIMIT 1)            AS latest_weight,
  (SELECT weighed_at FROM weight_entries w WHERE w.hedgehog_id = h.id
     ORDER BY w.weighed_at DESC, w.id DESC LIMIT 1)            AS latest_weighed_at,
  (SELECT grams      FROM weight_entries w WHERE w.hedgehog_id = h.id
     ORDER BY w.weighed_at DESC, w.id DESC LIMIT 1 OFFSET 1)   AS prev_weight
FROM hedgehogs h
"""


def _enrich(hog: dict, today_d: datetime.date, overdue_days: int) -> dict:
    lw, pw = hog.get("latest_weight"), hog.get("prev_weight")
    hog["weight_change"] = (lw - pw) if (lw is not None and pw is not None) else None
    hog["days_in_care"] = days_in_care(hog)
    if hog["status"] != "in_care":
        hog["weigh_overdue"] = False
    else:
        w = hog.get("latest_weighed_at")
        if not w:
            hog["weigh_overdue"] = True
        else:
            try:
                hog["weigh_overdue"] = (today_d - datetime.date.fromisoformat(w)).days >= overdue_days
            except ValueError:
                hog["weigh_overdue"] = False
    return hog


def next_tag(conn) -> str:
    row = conn.execute("SELECT MAX(id) AS m FROM hedgehogs").fetchone()
    n = (row["m"] or 0) + 1
    return f"HH-{n:04d}"


def create_hutch(label: str, notes: str = None) -> int:
    with db() as conn:
        row = conn.execute("SELECT id FROM hutches WHERE label=?", (label,)).fetchone()
        if row:
            raise ValueError("hutch label already exists")
        cur = conn.execute(
            "INSERT INTO hutches (label, notes, created_at) VALUES (?, ?, ?)",
            (label, notes, now_iso()),
        )
        return cur.lastrowid


def list_hutches() -> list[dict]:
    with db() as conn:
        rows = conn.execute("SELECT * FROM hutches ORDER BY label").fetchall()
        return [_row_to_dict(r) for r in rows]


def get_hutch(hutch_id: int):
    with db() as conn:
        row = conn.execute("SELECT * FROM hutches WHERE id=?", (hutch_id,)).fetchone()
        return _row_to_dict(row)


def delete_hutch(hutch_id: int) -> None:
    with db() as conn:
        conn.execute("UPDATE hedgehogs SET hutch_id=NULL WHERE hutch_id=?", (hutch_id,))
        conn.execute("DELETE FROM hutches WHERE id=?", (hutch_id,))


def create_hedgehog(data: dict, photo_path: str = None, by_user: str = None) -> int:
    if data.get("sex", "unknown") not in VALID_SEX:
        raise ValueError("invalid sex")
    if data.get("age_class", "adult") not in VALID_AGE:
        raise ValueError("invalid age class")
    if data.get("status", "in_care") not in VALID_STATUS:
        raise ValueError("invalid status")
    try:
        w = float(data["intake_weight_g"])
        if not math.isfinite(w) or w <= 0:
            raise ValueError("intake weight must be positive")
    except (KeyError, ValueError, TypeError):
        raise ValueError("invalid intake weight")
    now = now_iso()
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        tag = data.get("tag") or next_tag(conn)
        cur = conn.execute(
            """INSERT INTO hedgehogs
            (tag, name, intake_date, found_location, finder_name, finder_contact, reason,
             sex, age_class, intake_weight_g, hutch_id, status, outcome_date, release_site,
             photo_path, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                tag,
                data.get("name"),
                data["intake_date"],
                data.get("found_location"),
                data.get("finder_name"),
                data.get("finder_contact"),
                data.get("reason"),
                data.get("sex", "unknown"),
                data.get("age_class", "adult"),
                float(data["intake_weight_g"]),
                data.get("hutch_id"),
                data.get("status", "in_care"),
                data.get("outcome_date"),
                data.get("release_site"),
                photo_path,
                now,
                now,
            ),
        )
        hog_id = cur.lastrowid
        conn.execute(
            """INSERT INTO weight_entries (hedgehog_id, weighed_at, grams, note, by_user, created_at)
               VALUES (?,?,?,?,?,?)""",
            (hog_id, data["intake_date"], float(data["intake_weight_g"]), "intake weight", by_user, now),
        )
        return hog_id


def get_hedgehog_row(hog_id: int):
    """Plain hedgehogs row (no weight/hutch enrichment). Use when only status/tag/etc. are needed."""
    with db() as conn:
        return _row_to_dict(conn.execute("SELECT * FROM hedgehogs WHERE id=?", (hog_id,)).fetchone())


def get_hedgehog(hog_id: int):
    with db() as conn:
        row = conn.execute(_HOG_SELECT + " WHERE h.id=?", (hog_id,)).fetchone()
    hog = _row_to_dict(row)
    if hog is None:
        return None
    return _enrich(hog, datetime.date.today(), settings.weigh_overdue_days)


def _filters(status, search):
    conds, params = [], []
    if status and status != "all":
        conds.append("h.status=?")
        params.append(status)
    if search:
        conds.append("(h.name LIKE ? OR h.tag LIKE ? OR h.found_location LIKE ?)")
        like = f"%{search}%"
        params += [like, like, like]
    return (" WHERE " + " AND ".join(conds)) if conds else "", params


def list_hedgehogs(status: str = "in_care", search: str = None, limit: int = None) -> list[dict]:
    where, params = _filters(status, search)
    q = _HOG_SELECT + where + " ORDER BY h.intake_date DESC, h.id DESC"
    if limit:
        q += " LIMIT ?"
        params.append(limit)
    with db() as conn:
        rows = conn.execute(q, params).fetchall()
    today_d, overdue = datetime.date.today(), settings.weigh_overdue_days
    return [_enrich(_row_to_dict(r), today_d, overdue) for r in rows]


def count_hedgehogs(status: str = "in_care", search: str = None) -> int:
    where, params = _filters(status, search)
    with db() as conn:
        return conn.execute("SELECT COUNT(*) AS c FROM hedgehogs h" + where, params).fetchone()["c"]


def list_in_care_brief() -> list[dict]:
    """id/tag/name of hogs in care - for <select> menus; avoids the weight lookups entirely."""
    with db() as conn:
        rows = conn.execute(
            "SELECT id, tag, name FROM hedgehogs WHERE status='in_care' ORDER BY intake_date DESC, id DESC"
        ).fetchall()
    return [_row_to_dict(r) for r in rows]


def days_in_care(hog: dict) -> int:
    if hog["status"] != "in_care":
        end = hog.get("outcome_date") or today()
    else:
        end = today()
    try:
        d0 = datetime.date.fromisoformat(hog["intake_date"])
        d1 = datetime.date.fromisoformat(end)
        return max(0, (d1 - d0).days)
    except Exception:
        return 0


def settings_weigh_overdue() -> int:
    return int(settings.weigh_overdue_days)


def update_hedgehog(hog_id: int, data: dict, photo_path: str = None) -> None:
    if "sex" in data and data["sex"] not in VALID_SEX:
        raise ValueError("invalid sex")
    if "age_class" in data and data["age_class"] not in VALID_AGE:
        raise ValueError("invalid age class")
    if "status" in data and data["status"] not in VALID_STATUS:
        raise ValueError("invalid status")
    if "intake_weight_g" in data:
        try:
            w = float(data["intake_weight_g"])
            if not math.isfinite(w) or w <= 0:
                raise ValueError("intake weight must be positive")
        except (ValueError, TypeError):
            raise ValueError("invalid intake weight")
    if "status" in data:
        if data["status"] == "in_care":
            data["outcome_date"] = None
            data["release_site"] = None
        elif data.get("outcome_date") in (None, ""):
            data["outcome_date"] = today()
    now = now_iso()
    with db() as conn:
        fields = []
        params = []
        for k in ("name", "intake_date", "found_location", "finder_name", "finder_contact",
                  "reason", "sex", "age_class", "intake_weight_g", "hutch_id", "status",
                  "outcome_date", "release_site"):
            if k in data:
                fields.append(f"{k}=?")
                params.append(data[k])
        if photo_path is not None:
            fields.append("photo_path=?")
            params.append(photo_path)
        if not fields:
            return
        fields.append("updated_at=?")
        params.append(now)
        params.append(hog_id)
        conn.execute(f"UPDATE hedgehogs SET {', '.join(fields)} WHERE id=?", params)

        # keep the intake weight entry in sync
        if "intake_weight_g" in data or "intake_date" in data:
            row = conn.execute(
                "SELECT id FROM weight_entries WHERE hedgehog_id=? AND note='intake weight' ORDER BY id LIMIT 1",
                (hog_id,),
            ).fetchone()
            if row:
                w_fields = []
                w_params = []
                if "intake_weight_g" in data:
                    w_fields.append("grams=?")
                    w_params.append(float(data["intake_weight_g"]))
                if "intake_date" in data:
                    w_fields.append("weighed_at=?")
                    w_params.append(data["intake_date"])
                if w_fields:
                    w_params.append(row["id"])
                    conn.execute(f"UPDATE weight_entries SET {', '.join(w_fields)} WHERE id=?", w_params)
            else:
                conn.execute(
                    """INSERT INTO weight_entries (hedgehog_id, weighed_at, grams, note, by_user, created_at)
                       VALUES (?,?,?,?,?,?)""",
                    (hog_id, data.get("intake_date", now[:10]), float(data.get("intake_weight_g", 0)), "intake weight", None, now),
                )


def change_status(hog_id: int, status: str, outcome_date: str = None, release_site: str = None) -> None:
    data = {"status": status}
    if status == "in_care":
        data["outcome_date"] = None
        data["release_site"] = None
    else:
        if not outcome_date:
            outcome_date = today()
        data["outcome_date"] = outcome_date
        if release_site is not None:
            data["release_site"] = release_site
    update_hedgehog(hog_id, data)


def add_weight(hog_id: int, grams: float, weighed_at: str = None, note: str = None, by_user: str = None) -> int:
    try:
        g = float(grams)
        if not math.isfinite(g) or g <= 0:
            raise ValueError("weight must be positive")
    except (ValueError, TypeError):
        raise ValueError("invalid weight")
    if weighed_at is None:
        weighed_at = today()
    else:
        try:
            datetime.date.fromisoformat(weighed_at)
        except ValueError:
            raise ValueError("invalid date")
        if weighed_at > today():
            raise ValueError("weigh date cannot be in the future")
    with db() as conn:
        cur = conn.execute(
            """INSERT INTO weight_entries (hedgehog_id, weighed_at, grams, note, by_user, created_at)
               VALUES (?,?,?,?,?,?)""",
            (hog_id, weighed_at, g, note, by_user, now_iso()),
        )
        return cur.lastrowid


def list_weights(hog_id: int) -> list[dict]:
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM weight_entries WHERE hedgehog_id=? ORDER BY weighed_at, id",
            (hog_id,),
        ).fetchall()
        return [_row_to_dict(r) for r in rows]


def latest_weight(hog_id: int):
    with db() as conn:
        row = conn.execute(
            "SELECT * FROM weight_entries WHERE hedgehog_id=? ORDER BY weighed_at DESC, id DESC LIMIT 1",
            (hog_id,),
        ).fetchone()
        return _row_to_dict(row)


def get_weight(weight_id: int):
    with db() as conn:
        row = conn.execute("SELECT * FROM weight_entries WHERE id=?", (weight_id,)).fetchone()
        return _row_to_dict(row)


def update_weight(weight_id: int, grams: float, weighed_at: str = None, note=None) -> None:
    try:
        g = float(grams)
        if not math.isfinite(g) or g <= 0:
            raise ValueError("weight must be positive")
    except (ValueError, TypeError):
        raise ValueError("invalid weight")
    if weighed_at is not None:
        try:
            datetime.date.fromisoformat(weighed_at)
        except ValueError:
            raise ValueError("invalid date")
        if weighed_at > today():
            raise ValueError("weigh date cannot be in the future")
    with db() as conn:
        row = conn.execute("SELECT hedgehog_id, note FROM weight_entries WHERE id=?", (weight_id,)).fetchone()
        if not row:
            raise ValueError("weight not found")
        is_intake = row["note"] == "intake weight"
        # never clear the intake-weight marker
        final_note = "intake weight" if is_intake else (note if note is not None else (row["note"] if row["note"] else None))
        if weighed_at is None:
            conn.execute("UPDATE weight_entries SET grams=?, note=? WHERE id=?", (g, final_note, weight_id))
        else:
            conn.execute("UPDATE weight_entries SET grams=?, weighed_at=?, note=? WHERE id=?", (g, weighed_at, final_note, weight_id))
        if is_intake:
            if weighed_at is not None:
                conn.execute("UPDATE hedgehogs SET intake_weight_g=?, intake_date=?, updated_at=? WHERE id=?", (g, weighed_at, now_iso(), row["hedgehog_id"]))
            else:
                conn.execute("UPDATE hedgehogs SET intake_weight_g=?, updated_at=? WHERE id=?", (g, now_iso(), row["hedgehog_id"]))


def delete_weight(weight_id: int) -> None:
    with db() as conn:
        row = conn.execute("SELECT hedgehog_id, note FROM weight_entries WHERE id=?", (weight_id,)).fetchone()
        if not row:
            raise ValueError("weight not found")
        if row["note"] == "intake weight":
            raise ValueError("cannot delete the intake weight entry")
        conn.execute("DELETE FROM weight_entries WHERE id=?", (weight_id,))


def add_note(hog_id: int, ntype: str, text: str, noted_at: str = None, by_user: str = None) -> int:
    if ntype not in VALID_NOTE_TYPES:
        raise ValueError("invalid note type")
    if noted_at is None:
        noted_at = now_iso()
    else:
        try:
            datetime.datetime.fromisoformat(noted_at)
        except ValueError:
            raise ValueError("invalid note timestamp")
    with db() as conn:
        cur = conn.execute(
            """INSERT INTO care_notes (hedgehog_id, noted_at, type, text, by_user, created_at)
               VALUES (?,?,?,?,?,?)""",
            (hog_id, noted_at, ntype, text, by_user, now_iso()),
        )
        return cur.lastrowid


def list_notes(hog_id: int) -> list[dict]:
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM care_notes WHERE hedgehog_id=? ORDER BY noted_at DESC, id DESC",
            (hog_id,),
        ).fetchall()
        return [_row_to_dict(r) for r in rows]


def add_photo(hog_id: int, path: str, taken_at: str = None, note: str = None, by_user: str = None) -> int:
    if taken_at is None:
        taken_at = today()
    with db() as conn:
        cur = conn.execute(
            """INSERT INTO photos (hedgehog_id, taken_at, path, note, by_user, created_at)
               VALUES (?,?,?,?,?,?)""",
            (hog_id, taken_at, path, note, by_user, now_iso()),
        )
        conn.execute("UPDATE hedgehogs SET photo_path=?, updated_at=? WHERE id=?", (path, now_iso(), hog_id))
        return cur.lastrowid


def list_photos(hog_id: int) -> list[dict]:
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM photos WHERE hedgehog_id=? ORDER BY taken_at DESC, id DESC",
            (hog_id,),
        ).fetchall()
        return [_row_to_dict(r) for r in rows]


def delete_photo(photo_id: int) -> None:
    from .photos import delete_photo_file
    with db() as conn:
        row = conn.execute("SELECT hedgehog_id, path FROM photos WHERE id=?", (photo_id,)).fetchone()
        if not row:
            return
        hog_id = row["hedgehog_id"]
        path = row["path"]
        conn.execute("DELETE FROM photos WHERE id=?", (photo_id,))
        hog = conn.execute("SELECT photo_path FROM hedgehogs WHERE id=?", (hog_id,)).fetchone()
        if hog and hog["photo_path"] == path:
            new_row = conn.execute(
                "SELECT path FROM photos WHERE hedgehog_id=? ORDER BY taken_at DESC, id DESC LIMIT 1",
                (hog_id,),
            ).fetchone()
            new_path = new_row["path"] if new_row else None
            conn.execute("UPDATE hedgehogs SET photo_path=?, updated_at=? WHERE id=?", (new_path, now_iso(), hog_id))
    delete_photo_file(path)


def move_hog(hog_id: int, hutch_id) -> None:
    update_hedgehog(hog_id, {"hutch_id": hutch_id})


def archive_years() -> list[int]:
    with db() as conn:
        row = conn.execute("SELECT MIN(intake_date) AS d, MAX(intake_date) AS dmax FROM hedgehogs").fetchone()
    current_year = datetime.date.today().year
    if not row or not row["d"]:
        return list(range(current_year - 5, current_year + 1))
    try:
        min_year = int(str(row["d"])[:4])
    except Exception:
        min_year = current_year - 5
    return list(range(min_year, current_year + 2))


def _archive_where(search, year):
    conds = ["h.status IN ('archived','transferred','died')"]
    params = []
    if search:
        conds.append("(h.name LIKE ? OR h.tag LIKE ? OR h.outcome_date LIKE ? OR h.intake_date LIKE ?)")
        like = f"%{search}%"
        params += [like, like, like, like]
    if year:
        conds.append("h.intake_date >= ? AND h.intake_date < ?")
        params += [f"{year}-01-01", f"{year+1}-01-01"]
    return " WHERE " + " AND ".join(conds), params


def archive_hogs(search: str = None, year: int = None, limit: int = None, offset: int = 0) -> list[dict]:
    where, params = _archive_where(search, year)
    q = _HOG_SELECT + where + " ORDER BY h.outcome_date DESC, h.id DESC"
    if limit:
        q += " LIMIT ? OFFSET ?"
        params += [limit, max(0, offset)]
    with db() as conn:
        return [_row_to_dict(r) for r in conn.execute(q, params).fetchall()]


def count_archive(search: str = None, year: int = None) -> int:
    where, params = _archive_where(search, year)
    with db() as conn:
        return conn.execute("SELECT COUNT(*) AS c FROM hedgehogs h" + where, params).fetchone()["c"]


def season_stats(year: int = None) -> dict:
    if year is None:
        year = datetime.date.today().year
    lo = f"{year}-01-01"
    hi = f"{year+1}-01-01"
    with db() as conn:
        row = conn.execute(
            """SELECT
              COUNT(*) AS admissions,
              SUM(CASE WHEN status IN ('released','archived') THEN 1 ELSE 0 END) AS released,
              SUM(CASE WHEN status='transferred' THEN 1 ELSE 0 END) AS transferred,
              SUM(CASE WHEN status='died' THEN 1 ELSE 0 END) AS died,
              AVG(CASE WHEN status IN ('released','archived') AND outcome_date IS NOT NULL
                       THEN julianday(outcome_date) - julianday(intake_date) END) AS avg_stay
            FROM hedgehogs
            WHERE intake_date >= ? AND intake_date < ?""",
            (lo, hi),
        ).fetchone()
    total = row["admissions"] or 0
    released = row["released"] or 0
    release_rate = round((released / total * 100), 1) if total else 0
    avg_stay = round(row["avg_stay"], 1) if row["avg_stay"] is not None else 0
    return {
        "year": year,
        "admissions": total,
        "released": released,
        "transferred": row["transferred"] or 0,
        "died": row["died"] or 0,
        "release_rate": release_rate,
        "avg_stay_days": avg_stay,
    }


def _safe_csv(value):
    if isinstance(value, str) and value and value[0] in ("=", "+", "-", "@"):
        return "'" + value
    return value


def export_csv() -> str:
    buf = io.StringIO()
    buf.write("\ufeff")
    class _SafeWriter:
        def __init__(self, b):
            self._w = csv.writer(b)
        def writerow(self, row):
            return self._w.writerow([_safe_csv(x) for x in row])
    writer = _SafeWriter(buf)
    writer.writerow(["tag", "name", "intake_date", "found_location", "finder_name", "finder_contact",
                     "reason", "sex", "age_class", "intake_weight_g", "hutch", "status",
                     "outcome_date", "release_site", "latest_weight_g", "days_in_care"])
    hogs = list_hedgehogs(status="all")
    for h in hogs:
        writer.writerow([
            h["tag"], h["name"], h["intake_date"], h["found_location"], h["finder_name"],
            h["finder_contact"], h["reason"], h["sex"], h["age_class"], h["intake_weight_g"],
            h.get("hutch_label"), h["status"], h["outcome_date"], h["release_site"],
            h.get("latest_weight"), h.get("days_in_care"),
        ])
    writer.writerow([])
    writer.writerow(["--- WEIGHTS ---"])
    writer.writerow(["tag", "weighed_at", "grams", "note", "by_user"])
    with db() as conn:
        rows = conn.execute(
            """SELECT h.tag, w.weighed_at, w.grams, w.note, w.by_user
               FROM weight_entries w JOIN hedgehogs h ON h.id=w.hedgehog_id
               ORDER BY h.tag, w.weighed_at"""
        ).fetchall()
        for r in rows:
            writer.writerow([r["tag"], r["weighed_at"], r["grams"], r["note"], r["by_user"]])
    writer.writerow([])
    writer.writerow(["--- CARE NOTES ---"])
    writer.writerow(["tag", "noted_at", "type", "text", "by_user"])
    with db() as conn:
        rows = conn.execute(
            """SELECT h.tag, c.noted_at, c.type, c.text, c.by_user
               FROM care_notes c JOIN hedgehogs h ON h.id=c.hedgehog_id
               ORDER BY h.tag, c.noted_at"""
        ).fetchall()
        for r in rows:
            writer.writerow([r["tag"], r["noted_at"], r["type"], r["text"], r["by_user"]])
    return buf.getvalue()


def get_target_weight() -> float:
    return float(settings.target_release_weight_g)


def get_overwinter_threshold() -> float:
    return float(settings.overwinter_weight_threshold_g)
