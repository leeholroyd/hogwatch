"""Hiding transferred-out hogs per location, and sightings of released hogs."""
import sqlite3
import uuid

import pytest

from app import db, models
from app.settings import settings
from tests.test_locations import PREFIX, _client_at, _hog_at, _loc


def _moved(a, b, name):
    hog_id = _hog_at(a, name)
    models.accept_transfer(models.request_transfer(hog_id, b))
    return hog_id


# ---------- hide from "Transferred out" ----------
def test_hide_only_affects_the_sending_location():
    a, b = _loc(), _loc()
    ca, cb = _client_at(a), _client_at(b)
    name = f"Hidey-{uuid.uuid4().hex[:6]}"
    hog_id = _moved(a, b, name)
    assert name in ca.get("/").text

    r = ca.post(f"/hogs/{hog_id}/hide", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    home_a = ca.get("/").text
    assert name not in home_a and "Show hidden (1)" in home_a
    # receiving location: business as usual
    assert name in cb.get("/").text
    assert cb.post("/weigh", data={"hog_id": hog_id, "grams": 410}, follow_redirects=False).status_code == 303
    # still viewable (read-only) from the sender, and still in all-locations views and the export
    assert ca.get(f"/hogs/{hog_id}").status_code == 200
    assert name in ca.get("/export.csv").text

    shown = ca.get("/?show_hidden=1").text
    assert name in shown and f"/hogs/{hog_id}/unhide" in shown
    r = ca.post(f"/hogs/{hog_id}/unhide", follow_redirects=False)
    assert r.status_code == 303
    home_a = ca.get("/").text
    assert name in home_a and "Show hidden" not in home_a


def test_hiding_is_idempotent_and_needs_a_hog_you_sent():
    a, b, c = _loc(), _loc(), _loc()
    hog_id = _moved(a, b, "Idem")
    ca = _client_at(a)
    assert ca.post(f"/hogs/{hog_id}/hide", follow_redirects=False).status_code == 303
    assert ca.post(f"/hogs/{hog_id}/hide", follow_redirects=False).status_code == 303
    assert _client_at(c).post(f"/hogs/{hog_id}/hide").status_code == 400   # never had it
    assert _client_at(b).post(f"/hogs/{hog_id}/hide").status_code == 400   # holds it now
    assert ca.post("/hogs/999999/hide").status_code == 400
    never_sent = _hog_at(a, "Homebody")
    assert ca.post(f"/hogs/{never_sent}/hide").status_code == 400


def test_returning_hog_is_unhidden_and_reappears_if_it_leaves_again():
    a, b = _loc(), _loc()
    name = f"Boomerang-{uuid.uuid4().hex[:6]}"
    hog_id = _moved(a, b, name)
    models.hide_transferred(a, hog_id)
    models.accept_transfer(models.request_transfer(hog_id, a))   # comes back
    with db.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM hidden_transfers WHERE hedgehog_id=?", (hog_id,)).fetchone()[0] == 0
    models.accept_transfer(models.request_transfer(hog_id, b))   # and leaves again
    home_a = _client_at(a).get("/").text
    assert name in home_a and "Show hidden" not in home_a


def test_hidden_list_is_routable_under_ingress():
    from tests.test_ingress_links import _Collect, _routes_match
    a, b = _loc(), _loc()
    hog_id = _moved(a, b, "Ingress")
    models.hide_transferred(a, hog_id)
    ca = _client_at(a)
    r = ca.get("/?show_hidden=1", headers={"X-Ingress-Path": PREFIX})
    p = _Collect()
    p.feed(r.text)
    urls = [(u, m) for _, _, u, m in p.urls]
    assert (f"{PREFIX}/hogs/{hog_id}/unhide", "POST") in urls
    for url, method in urls:
        assert url.startswith(PREFIX + "/") and url.count(PREFIX) == 1, url
        assert _routes_match(url[len(PREFIX):].split("?")[0], method), url


# ---------- sightings ----------
def _released_at(loc, name="Freed", outcome="2025-04-01"):
    hog_id = _hog_at(loc, name)
    models.change_status(hog_id, "released", outcome_date=outcome, release_site="Oak St copse")
    return hog_id


def test_add_sighting_from_home_card_and_last_seen():
    a = _loc()
    c = _client_at(a)
    name = f"Seen-{uuid.uuid4().hex[:6]}"
    hog_id = _released_at(a, name)
    home = c.get("/").text
    assert "Not seen since release" in home and f"/hogs/{hog_id}/sighting" in home

    form = c.get(f"/hogs/{hog_id}/sighting")
    assert form.status_code == 200 and 'value="Oak St copse"' in form.text   # place prefilled
    r = c.post(f"/hogs/{hog_id}/sightings", data={"place": "Back garden", "note": "Looked plump", "next": "/"},
               follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert "Last seen today" in c.get("/").text
    models.add_sighting(hog_id, "2025-05-01", "Hedge")      # older one doesn't change "last seen"
    assert "Last seen today" in c.get("/").text

    detail = c.get(f"/hogs/{hog_id}").text
    assert "Sightings" in detail and "Back garden" in detail and "Looked plump" in detail
    assert "Seen at Back garden" in detail                   # timeline
    assert "--- SIGHTINGS ---" in c.get("/export.csv").text


def test_sighting_validation():
    a, b = _loc(), _loc()
    hog_id = _released_at(a, outcome="2025-04-01")
    c = _client_at(a)
    assert c.post(f"/hogs/{hog_id}/sightings", data={"seen_at": "2999-01-01"}).status_code == 400
    assert c.post(f"/hogs/{hog_id}/sightings", data={"seen_at": "2025-03-01"}).status_code == 400  # before release
    assert c.post(f"/hogs/{hog_id}/sightings", data={"seen_at": "not-a-date"}).status_code == 400
    in_care = _hog_at(a, "Inside")
    assert c.get(f"/hogs/{in_care}/sighting").status_code == 400
    assert c.post(f"/hogs/{in_care}/sightings", data={}).status_code == 400
    # only the holding location
    assert _client_at(b).post(f"/hogs/{hog_id}/sightings", data={}).status_code == 403
    sid = models.add_sighting(hog_id, "2025-04-02")
    assert _client_at(b).post(f"/sightings/{sid}/delete").status_code == 403
    assert c.post(f"/sightings/{sid}/delete", follow_redirects=False).status_code == 303
    assert models.list_sightings(hog_id) == []
    assert c.post(f"/sightings/{sid}/delete").status_code == 404


def test_archived_hog_can_still_be_sighted_but_not_shown_a_button_when_in_care():
    a = _loc()
    c = _client_at(a)
    hog_id = _released_at(a)
    models.change_status(hog_id, "archived", outcome_date="2025-04-01")
    assert c.post(f"/hogs/{hog_id}/sightings", data={}, follow_redirects=False).status_code == 303
    in_care = _hog_at(a, "NoButton")
    assert "Add sighting" not in c.get(f"/hogs/{in_care}").text


def test_new_tables_are_added_to_an_existing_database(tmp_path, monkeypatch):
    from tests.test_locations import OLD_SCHEMA
    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    with sqlite3.connect(settings.db_path) as conn:
        conn.executescript(OLD_SCHEMA)
    db.init_db()
    with db.db() as conn:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"sightings", "hidden_transfers", "locations", "transfers"} <= names
