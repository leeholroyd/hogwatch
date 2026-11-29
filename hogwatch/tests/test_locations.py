"""Multi-location support: per-location lists, read-only records elsewhere, two-step transfers,
and upgrading a single-site database."""
import re
import sqlite3
import uuid

import pytest
from fastapi.testclient import TestClient

from app import db, models
from app.main import app, LOCATION_COOKIE
from app.settings import settings

PREFIX = "/api/hassio_ingress/LOCTOKEN"


def _client_at(location_id):
    c = TestClient(app)
    c.cookies.set(LOCATION_COOKIE, str(location_id))
    return c


def _loc(name=None):
    return models.create_location(name or f"Loc-{uuid.uuid4().hex[:8]}")


def _hog_at(location_id, name="Hog", **extra):
    data = {"name": name, "intake_date": "2025-03-01", "intake_weight_g": 300, "location_id": location_id}
    data.update(extra)
    return models.create_hedgehog(data)


@pytest.fixture
def two_sites():
    a, b = _loc(), _loc()
    return a, b, _client_at(a), _client_at(b)


# ---------- upgrade of an existing single-site database ----------
OLD_SCHEMA = """
CREATE TABLE hutches (id INTEGER PRIMARY KEY AUTOINCREMENT, label TEXT NOT NULL UNIQUE, notes TEXT, created_at TEXT NOT NULL);
CREATE TABLE hedgehogs (id INTEGER PRIMARY KEY AUTOINCREMENT, tag TEXT NOT NULL UNIQUE, name TEXT, intake_date TEXT NOT NULL,
  found_location TEXT, finder_name TEXT, finder_contact TEXT, reason TEXT, sex TEXT NOT NULL DEFAULT 'unknown',
  age_class TEXT NOT NULL DEFAULT 'adult', intake_weight_g REAL NOT NULL, hutch_id INTEGER REFERENCES hutches(id),
  status TEXT NOT NULL DEFAULT 'in_care', outcome_date TEXT, release_site TEXT, photo_path TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE weight_entries (id INTEGER PRIMARY KEY AUTOINCREMENT, hedgehog_id INTEGER NOT NULL REFERENCES hedgehogs(id) ON DELETE CASCADE,
  weighed_at TEXT NOT NULL, grams REAL NOT NULL, note TEXT, by_user TEXT, created_at TEXT NOT NULL);
CREATE TABLE settings (id INTEGER PRIMARY KEY CHECK (id = 1), target_release_weight_g REAL NOT NULL,
  overwinter_weight_threshold_g REAL NOT NULL, weigh_overdue_days INTEGER NOT NULL, photo_max_px INTEGER NOT NULL, backup_keep INTEGER NOT NULL);
INSERT INTO settings VALUES (1, 950, 1100, 3, 1200, 14);
INSERT INTO hutches (label, created_at) VALUES ('Hutch 1', '2025-01-01T00:00:00Z');
INSERT INTO hedgehogs (tag, name, intake_date, intake_weight_g, hutch_id, created_at, updated_at)
  VALUES ('HH-0001', 'Old Pip', '2025-02-01', 420, 1, '2025-02-01T00:00:00Z', '2025-02-01T00:00:00Z');
INSERT INTO weight_entries (hedgehog_id, weighed_at, grams, note, created_at) VALUES (1, '2025-02-01', 420, 'intake weight', '2025-02-01T00:00:00Z');
"""


def test_existing_single_site_database_is_upgraded_in_place(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    with sqlite3.connect(settings.db_path) as c:
        c.executescript(OLD_SCHEMA)
    db.init_db()
    db.init_db()  # idempotent
    with db.db() as conn:
        locs = conn.execute("SELECT * FROM locations").fetchall()
        assert [l["name"] for l in locs] == [db.DEFAULT_LOCATION_NAME]
        hog = conn.execute("SELECT * FROM hedgehogs").fetchone()
        assert hog["location_id"] == locs[0]["id"] and hog["hutch_id"] == 1 and hog["name"] == "Old Pip"
        assert conn.execute("SELECT location_id FROM hutches WHERE id=1").fetchone()[0] == locs[0]["id"]
        assert conn.execute("SELECT grams FROM weight_entries").fetchone()[0] == 420
        assert conn.execute("SELECT target_release_weight_g FROM settings").fetchone()[0] == 950
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    # hutch labels are now unique per location, not globally
    other = models.create_location("Second site")
    models.create_hutch("Hutch 1", location_id=other)
    with pytest.raises(ValueError):
        models.create_hutch("Hutch 1", location_id=locs[0]["id"])


def test_fresh_database_gets_a_default_location():
    assert models.list_locations()[0]["id"] == models.default_location_id()


# ---------- scoping ----------
def test_lists_are_scoped_to_the_chosen_location(two_sites):
    a, b, ca, cb = two_sites
    tag_a = f"ALPHA-{uuid.uuid4().hex[:6]}"
    tag_b = f"BRAVO-{uuid.uuid4().hex[:6]}"
    _hog_at(a, tag_a)
    _hog_at(b, tag_b)
    home_a = ca.get("/").text
    assert tag_a in home_a and tag_b not in home_a
    assert tag_b in cb.get("/").text and tag_a not in cb.get("/").text
    assert tag_a in ca.get("/weigh").text and tag_a not in cb.get("/weigh").text
    assert tag_a in ca.get("/hutches").text and tag_a not in cb.get("/hutches").text


def test_intake_lands_at_current_location_and_rejects_other_locations_hutch(two_sites):
    a, b, ca, cb = two_sites
    r = cb.post("/hogs", data={"intake_date": "2025-03-01", "intake_weight_g": 300}, follow_redirects=False)
    hog_id = int(r.headers["location"].rsplit("/", 1)[-1])
    assert models.get_hedgehog_row(hog_id)["location_id"] == b
    hutch_a = models.create_hutch(f"A-{uuid.uuid4().hex[:6]}", location_id=a)
    r = cb.post("/hogs", data={"intake_date": "2025-03-01", "intake_weight_g": 300, "hutch_id": hutch_a})
    assert r.status_code == 400
    assert cb.post("/hutches/move", data={"hog_id": hog_id, "hutch_id": hutch_a}).status_code == 400
    assert cb.post(f"/hutches/{hutch_a}/delete").status_code == 400
    assert models.get_hutch(hutch_a) is not None


def test_switching_location_sets_cookie_and_returns_to_safe_path(two_sites):
    a, b, ca, _ = two_sites
    r = ca.post("/location", data={"location_id": b, "next": "/hutches"}, headers={"X-Ingress-Path": PREFIX},
                follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"{PREFIX}/hutches"
    assert f"{LOCATION_COOKIE}={b}" in r.headers["set-cookie"]
    for bad in ("//evil.example", "https://evil.example/x", "/a/../b", "hutches"):
        r = ca.post("/location", data={"location_id": b, "next": bad}, follow_redirects=False)
        assert r.headers["location"] == "/", bad
    assert ca.post("/location", data={"location_id": 999999}).status_code == 400


def test_unknown_cookie_falls_back_to_default_location():
    c = _client_at(987654)
    assert c.get("/").status_code == 200
    c.cookies.set(LOCATION_COOKIE, "not-a-number")
    assert c.get("/").status_code == 200


# ---------- read-only elsewhere ----------
def test_other_locations_hog_is_viewable_but_not_changeable(two_sites):
    a, b, ca, cb = two_sites
    hog_id = _hog_at(a, "Guarded")
    models.add_weight(hog_id, 333, "2025-03-04")
    weight_id = models.list_weights(hog_id)[-1]["id"]
    page = cb.get(f"/hogs/{hog_id}")
    assert page.status_code == 200 and "read-only" in page.text
    assert f"/hogs/{hog_id}/edit" not in page.text and "/partials/note" not in page.text
    assert f"/weights/{weight_id}/delete" not in page.text

    attempts = [
        cb.get(f"/hogs/{hog_id}/edit"),
        cb.post(f"/hogs/{hog_id}", data={"intake_weight_g": 999, "status": "in_care"}),
        cb.post(f"/hogs/{hog_id}/status", data={"status": "died"}),
        cb.post("/weigh", data={"hog_id": hog_id, "grams": 1}),
        cb.post("/partials/weight", data={"hog_id": hog_id, "grams": 1}),
        cb.post(f"/weights/{weight_id}/edit", data={"grams": 1}),
        cb.post(f"/weights/{weight_id}/delete"),
        cb.post(f"/partials/weights/{weight_id}/delete"),
        cb.post("/partials/note", data={"hog_id": hog_id, "type": "feeding", "text": "x"}),
        cb.post(f"/hogs/{hog_id}/transfer", data={"to_location_id": b}),
    ]
    for r in attempts:
        assert r.status_code == 403, (r.request.method, r.request.url, r.text)
    assert "Switch to" in attempts[1].json()["detail"]
    hog = models.get_hedgehog(hog_id)
    assert hog["status"] == "in_care" and hog["intake_weight_g"] == 300 and hog["latest_weight"] == 333
    assert models.list_notes(hog_id) == []


# ---------- transfers ----------
def test_two_step_transfer_moves_the_hog_and_keeps_history(two_sites):
    a, b, ca, cb = two_sites
    hutch = models.create_hutch(f"T-{uuid.uuid4().hex[:6]}", location_id=a)
    hog_id = _hog_at(a, "Traveller", hutch_id=hutch)
    models.add_weight(hog_id, 350, "2025-03-05")

    r = ca.post(f"/hogs/{hog_id}/transfer", data={"to_location_id": b, "reason": "needs a quieter unit"},
                follow_redirects=False)
    assert r.status_code == 303
    # pending: still at A and editable there, shown as incoming at B
    assert models.get_hedgehog_row(hog_id)["location_id"] == a
    assert ca.post("/weigh", data={"hog_id": hog_id, "grams": 360}, follow_redirects=False).status_code == 303
    assert "Incoming transfers" in cb.get("/").text and "Traveller" in cb.get("/").text
    transfer_id = models.list_hog_transfers(hog_id)[0]["id"]
    # one pending transfer at a time, and no outcome while in transit
    assert ca.post(f"/hogs/{hog_id}/transfer", data={"to_location_id": b}).status_code == 400
    assert ca.post(f"/hogs/{hog_id}/status", data={"status": "released"}).status_code == 400
    # only the receiver accepts
    assert ca.post(f"/transfers/{transfer_id}/accept").status_code == 403

    r = cb.post(f"/transfers/{transfer_id}/accept", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/hogs/{hog_id}"
    hog = models.get_hedgehog_row(hog_id)
    assert hog["location_id"] == b and hog["hutch_id"] is None
    assert cb.post(f"/transfers/{transfer_id}/accept").status_code == 400  # not twice

    # B now owns the record; A keeps a read-only view including everything recorded before
    assert cb.post("/weigh", data={"hog_id": hog_id, "grams": 370}, follow_redirects=False).status_code == 303
    assert ca.post("/weigh", data={"hog_id": hog_id, "grams": 1}).status_code == 403
    home_a = ca.get("/").text
    assert "Transferred out" in home_a and "Traveller" in home_a
    detail_a = ca.get(f"/hogs/{hog_id}").text
    assert "read-only" in detail_a and "360" in detail_a and "370" in detail_a
    assert "Moved from" in detail_a
    assert [w["grams"] for w in models.list_weights(hog_id)] == [300, 350, 360, 370]


@pytest.mark.parametrize("who", ["sender", "receiver"])
def test_transfer_can_be_cancelled_or_declined_and_hog_stays(two_sites, who):
    a, b, ca, cb = two_sites
    hog_id = _hog_at(a, "Stayer")
    tid = models.request_transfer(hog_id, b)
    client = ca if who == "sender" else cb
    assert client.post(f"/transfers/{tid}/cancel", follow_redirects=False).status_code == 303
    assert models.get_transfer(tid)["status"] == "cancelled"
    assert models.get_hedgehog_row(hog_id)["location_id"] == a
    assert cb.post(f"/transfers/{tid}/accept").status_code == 400
    # a third location can't interfere
    c3 = _client_at(_loc())
    tid2 = models.request_transfer(hog_id, b)
    assert c3.post(f"/transfers/{tid2}/cancel").status_code == 403


def test_transfer_validation():
    a, b = _loc(), _loc()
    hog_id = _hog_at(a)
    with pytest.raises(ValueError):
        models.request_transfer(hog_id, a)
    with pytest.raises(ValueError):
        models.request_transfer(hog_id, 999999)
    models.change_status(hog_id, "released", outcome_date="2025-04-01")
    with pytest.raises(ValueError):
        models.request_transfer(hog_id, b)


def test_only_one_pending_transfer_enforced_by_database():
    a, b = _loc(), _loc()
    hog_id = _hog_at(a)
    models.request_transfer(hog_id, b)
    with db.db() as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO transfers (hedgehog_id, from_location_id, to_location_id, status, requested_at) "
                     "VALUES (?, ?, ?, 'pending', 'x')", (hog_id, a, b))


# ---------- locations admin ----------
def test_location_create_rename_delete():
    c = TestClient(app)
    name = f"Site-{uuid.uuid4().hex[:6]}"
    assert c.post("/locations", data={"name": name}, follow_redirects=False).status_code == 303
    assert c.post("/locations", data={"name": name.upper()}).status_code == 400  # case-insensitive unique
    assert c.post("/locations", data={"name": "   "}).status_code == 400
    loc = next(l for l in models.list_locations() if l["name"] == name)
    assert c.post(f"/locations/{loc['id']}", data={"name": name + " renamed"}, follow_redirects=False).status_code == 303
    assert models.get_location(loc["id"])["name"] == name + " renamed"
    assert name + " renamed" in c.get("/locations").text
    used = _loc()
    _hog_at(used)
    assert c.post(f"/locations/{used}/delete").status_code == 400
    assert c.post(f"/locations/{loc['id']}/delete", follow_redirects=False).status_code == 303
    assert models.get_location(loc["id"]) is None


def test_archive_scoped_with_all_locations_option(two_sites):
    a, b, ca, _ = two_sites
    tag = f"GONE-{uuid.uuid4().hex[:6]}"
    hog_id = _hog_at(b, tag)
    models.change_status(hog_id, "died", outcome_date="2025-04-01")
    assert tag not in ca.get("/archive?year=").text
    assert tag in ca.get("/archive?year=&all_locations=1").text


def test_export_includes_location_and_transfers(two_sites):
    a, b, ca, _ = two_sites
    hog_id = _hog_at(a, "Exported")
    models.accept_transfer(models.request_transfer(hog_id, b, reason="space"))
    text = ca.get("/export.csv").text
    assert "--- TRANSFERS ---" in text and "space" in text and "accepted" in text


# ---------- every page and form still works behind HA ingress with several locations ----------
def test_multi_location_pages_are_routable_under_ingress(two_sites):
    from tests.test_ingress_links import _Collect, _routes_match
    a, b, ca, cb = two_sites
    mine = _hog_at(a, "Mine")
    theirs = _hog_at(b, "Theirs")
    pending = _hog_at(b, "Incoming")
    models.request_transfer(pending, a)
    hdr = {"X-Ingress-Path": PREFIX}
    checked = 0
    for page in ("/", "/locations", f"/hogs/{mine}", f"/hogs/{theirs}", f"/hogs/{pending}", "/archive?all_locations=1"):
        r = ca.get(page, headers=hdr)
        assert r.status_code == 200, page
        p = _Collect()
        p.feed(r.text)
        for tag, attr, url, method in p.urls:
            assert url.startswith(PREFIX + "/") and url.count(PREFIX) == 1, (page, tag, attr, url)
            assert _routes_match(url[len(PREFIX):].split("?")[0], method), (page, tag, attr, url)
            checked += 1
    assert checked > 40
    # the switcher posts back the in-app path (ingress prefix already stripped), never the prefixed one
    html = ca.get(f"/hogs/{mine}", headers=hdr).text
    assert re.search(rf'name="next" value="/hogs/{mine}"', html)
