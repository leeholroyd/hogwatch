"""Guards for the performance work: correctness of the rewritten queries, no N+1 regressions,
compression, bounded lists, thumbnails and non-blocking upload routes."""
import inspect
import io
import os
import random
import sqlite3

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import db, models, photos
from app import main as main_mod
from app.main import app
from app.settings import settings

client = TestClient(app)


def _jpeg(color="green", size=(300, 200)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG")
    buf.seek(0)
    return buf


def _hog(name, intake="2025-03-01", status=None, outcome=None, weight=300):
    hog_id = models.create_hedgehog({"name": name, "intake_date": intake, "intake_weight_g": weight})
    if status:
        models.change_status(hog_id, status, outcome_date=outcome or "2025-04-01")
    return hog_id


class ConnCounter:
    def __init__(self, monkeypatch):
        self.n = 0
        real = db.get_conn

        def counting():
            self.n += 1
            return real()
        monkeypatch.setattr(db, "get_conn", counting)


# ---------- the rewritten latest/previous-weight SQL must match an independent oracle ----------
def _oracle(hog_id):
    ws = sorted(models.list_weights(hog_id), key=lambda w: (w["weighed_at"], w["id"]))
    latest = ws[-1] if ws else None
    prev = ws[-2] if len(ws) > 1 else None
    return (
        latest["grams"] if latest else None,
        latest["weighed_at"] if latest else None,
        prev["grams"] if prev else None,
    )


def test_latest_and_previous_weight_match_oracle():
    rnd = random.Random(7)
    ids = []
    for i in range(25):
        hog_id = _hog(f"ORACLE-{i}", intake="2025-01-01", weight=rnd.randint(100, 900))
        ids.append(hog_id)
        for _ in range(rnd.randint(0, 6)):
            # back-dated and same-day entries: "latest" must follow the date, ties broken by id
            day = f"2025-02-{rnd.randint(1, 5):02d}"
            models.add_weight(hog_id, rnd.randint(100, 900), day)
    by_list = {h["id"]: h for h in models.list_hedgehogs(status="in_care", search="ORACLE-")}
    assert set(ids) <= set(by_list)
    for hog_id in ids:
        exp_latest, exp_date, exp_prev = _oracle(hog_id)
        for got in (by_list[hog_id], models.get_hedgehog(hog_id)):
            assert got["latest_weight"] == exp_latest
            assert got["latest_weighed_at"] == exp_date
            assert got["prev_weight"] == exp_prev
            assert got["weight_change"] == (None if exp_prev is None else exp_latest - exp_prev)


def test_single_weight_hog_has_no_change():
    hog = models.get_hedgehog(_hog("ONE-WEIGHT", weight=412))
    assert hog["latest_weight"] == 412 and hog["prev_weight"] is None and hog["weight_change"] is None


def test_archive_rows_include_latest_weight():
    hog_id = _hog("ARCH-LW", status="released")
    models.change_status(hog_id, "archived", outcome_date="2025-04-01")
    models.add_weight(hog_id, 777, "2025-03-20")
    row = next(h for h in models.archive_hogs(search="ARCH-LW") if h["id"] == hog_id)
    assert row["latest_weight"] == 777


def test_query_plan_uses_weight_index_without_full_scan_or_sort():
    with db.db() as conn:
        plan = " | ".join(r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + models._HOG_SELECT + " WHERE h.id=1"))
    assert "idx_weights_hog" in plan
    assert "TEMP B-TREE" not in plan
    assert "MATERIALIZE" not in plan and "CO-ROUTINE" not in plan


# ---------- no N+1: connection counts must not grow with the number of rows ----------
def test_hutches_page_connections_independent_of_hutch_count(monkeypatch):
    c = ConnCounter(monkeypatch)
    assert client.get("/hutches").status_code == 200
    base = c.n
    for i in range(10):
        models.create_hutch(f"PERF-H{i}-{random.random()}")
    c.n = 0
    assert client.get("/hutches").status_code == 200
    assert c.n == base
    assert base <= 4


def test_home_and_detail_connection_budget(monkeypatch):
    hog_id = _hog("BUDGET")
    for i in range(30):
        _hog(f"BUDGET-FILL-{i}")
    c = ConnCounter(monkeypatch)
    assert client.get("/").status_code == 200
    assert c.n <= 4
    c.n = 0
    assert client.get(f"/hogs/{hog_id}").status_code == 200
    assert c.n <= 6


def test_status_checks_do_not_load_weight_history(monkeypatch):
    hog_id = _hog("CHEAP")
    seen = []
    real = models.get_hedgehog
    monkeypatch.setattr(models, "get_hedgehog", lambda *a, **k: seen.append(a) or real(*a, **k))
    assert client.post("/weigh", data={"hog_id": hog_id, "grams": 310}, follow_redirects=False).status_code == 303
    assert client.post("/partials/weight", data={"hog_id": hog_id, "grams": 320}).status_code == 200
    assert client.get(f"/weigh?hog_id={hog_id}").status_code == 200
    assert seen == []


# ---------- compression: text only ----------
def test_html_is_gzipped_but_photos_are_not():
    r = client.get("/", headers={"Accept-Encoding": "gzip"})
    assert r.headers.get("content-encoding") == "gzip"
    hog_id = _hog("GZ-PHOTO")
    client.post(f"/hogs/{hog_id}/photos", files={"photo": ("a.jpg", _jpeg(), "image/jpeg")})
    path = models.get_hedgehog(hog_id)["photo_path"]
    r = client.get(f"/photos/{path}", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200
    assert r.headers.get("content-encoding") is None
    assert r.headers["content-type"] == "image/jpeg"


def test_gzip_level_is_not_the_slow_default():
    assert main_mod.TextGZip(app).gzip.compresslevel == 6


def test_css_and_js_are_gzipped():
    for path in ("/static/style.css", "/static/htmx.min.js"):
        assert client.get(path, headers={"Accept-Encoding": "gzip"}).headers.get("content-encoding") == "gzip"


# ---------- bounded lists ----------
def test_home_caps_released_list_and_can_show_all():
    n = main_mod.RELEASED_PAGE + 7
    for i in range(n):
        _hog(f"RELCAP-{i:03d}", status="released")
    html = client.get("/?q=RELCAP").text
    assert html.count("RELCAP-") >= main_mod.RELEASED_PAGE
    assert f"Showing {main_mod.RELEASED_PAGE} of {n} released" in html
    assert "all_released=1" in html
    full = client.get("/?q=RELCAP&all_released=1").text
    assert "Showing" not in full
    assert all(f"RELCAP-{i:03d}" in full for i in range(n))


def test_archive_is_paginated():
    n = main_mod.ARCHIVE_PAGE * 2 + 5
    for i in range(n):
        hog_id = _hog(f"PGTEST-{i:03d}", status="released")
        models.change_status(hog_id, "archived", outcome_date="2025-04-01")
    seen = set()
    for page in (1, 2, 3):
        html = client.get(f"/archive?year=&q=PGTEST&page={page}").text
        names = {f"PGTEST-{i:03d}" for i in range(n) if f"PGTEST-{i:03d}" in html}
        assert 0 < len(names) <= main_mod.ARCHIVE_PAGE
        assert not (names & seen)
        seen |= names
        assert f"Page {page} of 3" in html
    assert len(seen) == n
    assert client.get("/archive?year=&q=PGTEST&page=999").status_code == 200  # clamped, not an error


# ---------- thumbnails ----------
def test_gallery_tiles_use_thumbnails_and_link_to_full_size():
    hog_id = _hog("TILES")
    client.post(f"/hogs/{hog_id}/photos", files={"photo": ("a.jpg", _jpeg(), "image/jpeg")})
    path = models.list_photos(hog_id)[0]["path"]
    html = client.get(f"/hogs/{hog_id}").text
    assert f'src="/photos/thumb_{path}"' in html
    assert f'href="/photos/{path}"' in html


def test_ensure_thumbnails_backfills_missing_only():
    name = photos.save_photo(_jpeg("blue"), "BACKFILL-1")
    thumb = os.path.join(settings.photos_dir, f"thumb_{name}")
    os.remove(thumb)
    broken = os.path.join(settings.photos_dir, "BACKFILL-BAD.jpg")
    with open(broken, "wb") as fh:
        fh.write(b"not a jpeg")
    assert photos.ensure_thumbnails() >= 1
    assert os.path.exists(thumb)
    assert Image.open(thumb).size[0] <= photos.THUMB_PX
    assert not os.path.exists(os.path.join(settings.photos_dir, "thumb_BACKFILL-BAD.jpg"))
    first = os.path.getmtime(thumb)
    assert photos.ensure_thumbnails() == 0  # idempotent
    assert os.path.getmtime(thumb) == first


# ---------- uploads must not block the event loop ----------
@pytest.mark.parametrize("fn", [main_mod.create_hog, main_mod.update_hog, main_mod.add_photo])
def test_upload_routes_run_in_threadpool(fn):
    assert not inspect.iscoroutinefunction(fn)
