import io
import json
import os
import contextlib

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import db, models
from app.main import app, _load_ha_options
from app.settings import settings

client = TestClient(app)


def client_from(host):
    """TestClient whose requests appear to come from `host` (works on every Starlette version)."""
    async def wrapper(scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            scope = dict(scope, client=(host, 5000))
        await app(scope, receive, send)
    return TestClient(wrapper)


INGRESS = {"X-Ingress-Path": "/api/hassio_ingress/abc"}


def _jpeg():
    buf = io.BytesIO()
    Image.new("RGB", (80, 80), "green").save(buf, "JPEG")
    buf.seek(0)
    return buf


def _new_hog(**extra):
    data = {"intake_date": "2025-03-01", "intake_weight_g": 300}
    data.update(extra)
    r = client.post("/hogs", data=data, follow_redirects=False)
    assert r.status_code == 303
    return int(r.headers["location"].rsplit("/", 1)[-1])


@pytest.mark.parametrize("path", ["/", "/weigh", "/hogs/new", "/hutches", "/hutches/manage", "/archive", "/settings", "/export.csv"])
def test_every_page_under_ingress(path):
    r = client.get(path, headers=INGRESS)
    assert r.status_code == 200


def test_detail_and_edit_under_ingress_use_prefix():
    hog_id = _new_hog()
    for path in (f"/hogs/{hog_id}", f"/hogs/{hog_id}/edit"):
        r = client.get(path, headers=INGRESS)
        assert r.status_code == 200
        assert "/api/hassio_ingress/abc/" in r.text
        assert 'href="/hogs' not in r.text


@pytest.mark.parametrize("bad", ["//evil.example", "https://evil.example", "/a/../b", "/a\\b"])
def test_bad_ingress_path_ignored(bad):
    r = client.post("/hogs", data={"intake_date": "2025-03-01", "intake_weight_g": 300},
                    headers={"X-Ingress-Path": bad}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].startswith("/hogs/")


def test_nonexistent_hutch_on_update_and_move_is_400():
    hog_id = _new_hog()
    r = client.post("/hutches/move", data={"hog_id": hog_id, "hutch_id": "99999"})
    assert r.status_code == 400
    r = client.post(f"/hogs/{hog_id}", data={"intake_date": "2025-03-01", "intake_weight_g": 300,
                                              "hutch_id": "99999", "status": "in_care"})
    assert r.status_code == 400


@pytest.mark.parametrize("field,value", [("sex", "alien"), ("age_class", "ancient"), ("intake_weight_g", "-4"),
                                         ("intake_weight_g", "nan"), ("intake_weight_g", "inf")])
def test_bad_create_fields_are_400(field, value):
    data = {"intake_date": "2025-03-01", "intake_weight_g": 300}
    data[field] = value
    assert client.post("/hogs", data=data).status_code == 400


def test_bad_status_and_dates_are_400():
    hog_id = _new_hog()
    assert client.post(f"/hogs/{hog_id}/status", data={"status": "banana"}).status_code == 400
    assert client.post(f"/hogs/{hog_id}/status", data={"status": "released", "outcome_date": "2020-99-99"}).status_code == 400
    assert client.post("/partials/note", data={"hog_id": hog_id, "type": "feeding", "text": "x", "noted_at": "garbage"}).status_code == 400
    assert client.post("/partials/note", data={"hog_id": hog_id, "type": "nonsense", "text": "x"}).status_code == 400


def test_failed_create_with_photo_leaves_no_orphans():
    before = set(os.listdir(settings.photos_dir))
    r = client.post("/hogs", data={"intake_date": "2025-03-01", "intake_weight_g": 300, "hutch_id": "99999"},
                    files={"photo": ("a.jpg", _jpeg(), "image/jpeg")})
    assert r.status_code == 400
    assert set(os.listdir(settings.photos_dir)) == before


def test_failed_update_with_photo_leaves_no_orphans():
    hog_id = _new_hog()
    before = set(os.listdir(settings.photos_dir))
    n_photos = len(models.list_photos(hog_id))
    r = client.post(f"/hogs/{hog_id}", data={"intake_date": "2025-03-01", "intake_weight_g": 300, "status": "banana"},
                    files={"photo": ("a.jpg", _jpeg(), "image/jpeg")})
    assert r.status_code == 400
    assert set(os.listdir(settings.photos_dir)) == before
    assert len(models.list_photos(hog_id)) == n_photos


def test_invalid_image_upload_is_400():
    hog_id = _new_hog()
    r = client.post(f"/hogs/{hog_id}/photos", files={"photo": ("a.jpg", io.BytesIO(b"not an image"), "image/jpeg")})
    assert r.status_code == 400


def test_photo_delete_reassigns_profile_and_removes_files():
    hog_id = _new_hog()
    for day in ("2025-03-02", "2025-03-03"):
        assert client.post(f"/hogs/{hog_id}/photos", data={"taken_at": day},
                           files={"photo": ("a.jpg", _jpeg(), "image/jpeg")}, follow_redirects=False).status_code == 303
    photos = models.list_photos(hog_id)
    newest, older = photos[0], photos[1]
    assert models.get_hedgehog(hog_id)["photo_path"] == newest["path"]
    models.delete_photo(newest["id"])
    assert models.get_hedgehog(hog_id)["photo_path"] == older["path"]
    assert not os.path.exists(os.path.join(settings.photos_dir, newest["path"]))
    assert not os.path.exists(os.path.join(settings.photos_dir, "thumb_" + newest["path"]))
    models.delete_photo(older["id"])
    assert models.get_hedgehog(hog_id)["photo_path"] is None


def test_intake_weight_row_has_no_delete_button_and_is_protected():
    hog_id = _new_hog()
    html = client.get(f"/hogs/{hog_id}").text
    intake_id = models.list_weights(hog_id)[0]["id"]
    assert f"/weights/{intake_id}/delete" not in html
    client.post(f"/weights/{intake_id}/edit", data={"grams": 321, "note": ""})
    assert models.get_weight(intake_id)["note"] == "intake weight"
    assert client.post(f"/weights/{intake_id}/delete").status_code == 400
    assert models.get_hedgehog(hog_id)["intake_weight_g"] == 321


def test_update_weight_validation():
    hog_id = _new_hog()
    wid = models.add_weight(hog_id, 310, "2025-03-02")
    for data in ({"grams": -5}, {"grams": "nan"}, {"grams": 300, "weighed_at": "2099-01-01"}, {"grams": 300, "weighed_at": "2025-13-45"}):
        assert client.post(f"/weights/{wid}/edit", data=data).status_code == 400


def test_home_uses_thumbnails():
    hog_id = _new_hog()
    client.post(f"/hogs/{hog_id}/photos", files={"photo": ("a.jpg", _jpeg(), "image/jpeg")})
    path = models.get_hedgehog(hog_id)["photo_path"]
    html = client.get("/").text
    assert f"/photos/thumb_{path}" in html
    assert f'/photos/{path}"' not in html


def test_archive_all_years_has_no_misleading_stats():
    html = client.get("/archive?year=").text
    assert "Season stats" not in html
    assert "Season stats" in client.get("/archive?year=2025").text


def test_healthz_503_when_db_broken(monkeypatch):
    @contextlib.contextmanager
    def broken():
        raise RuntimeError("db down")
        yield
    monkeypatch.setattr(db, "db", broken)
    r = client.get("/healthz")
    assert r.status_code == 503
    assert r.json()["ok"] is False


def test_xss_escaped_in_error_page():
    r = client.post("/hogs", data={"intake_date": "2025-03-01", "intake_weight_g": 300, "hutch_id": "<script>alert(1)</script>"})
    assert r.status_code == 400
    assert "<script" not in r.text


def test_static_not_immutable_but_photos_are():
    assert "immutable" not in client.get("/static/style.css").headers.get("cache-control", "")


def test_header_auth_only_trusted_from_configured_proxy(monkeypatch):
    monkeypatch.setattr(settings, "auth_required", True)
    monkeypatch.delenv("TRUSTED_PROXIES", raising=False)
    outsider = client_from("172.18.0.1")
    assert outsider.get("/", headers={"X-Forwarded-User": "attacker"}).status_code == 401
    monkeypatch.setenv("TRUSTED_PROXIES", "172.30.32.2/32")
    gateway = client_from("172.30.32.2")
    assert gateway.get("/", headers={"X-Remote-User-Name": "mum"}).status_code == 200
    assert client_from("172.18.0.1").get("/", headers={"X-Forwarded-User": "attacker"}).status_code == 401


def test_csrf_blocks_cross_origin_post_even_with_ingress_header():
    r = client.post("/hogs", data={"intake_date": "2025-03-01", "intake_weight_g": 300},
                    headers={"Origin": "https://evil.example", **INGRESS})
    assert r.status_code == 403


def test_ha_options_validated_and_applied(tmp_path, monkeypatch):
    for attr in ("data_dir", "target_release_weight_g", "weigh_overdue_days", "photo_max_px", "backup_keep"):
        monkeypatch.setattr(settings, attr, getattr(settings, attr))
    (tmp_path / "options.json").write_text(json.dumps({
        "target_release_weight_g": 900, "weigh_overdue_days": -5, "photo_max_px": 0, "backup_keep": 7}))
    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    assert _load_ha_options() is True
    assert settings.target_release_weight_g == 900      # applied
    assert settings.backup_keep == 7                     # applied
    assert settings.weigh_overdue_days != -5             # rejected
    assert settings.photo_max_px != 0                    # rejected


def test_not_ha_when_no_options_file(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    assert _load_ha_options() is False


# ---------- CSRF: legitimate requests behind HA ingress / a Host-rewriting proxy must work ----------
# What the add-on really sees: Supervisor forwards the browser's Origin and Sec-Fetch-Site unchanged,
# but a proxy in front of Home Assistant may have rewritten Host.
HA_BROWSER = {
    "X-Ingress-Path": "/api/hassio_ingress/abc",
    "Origin": "https://ha.example.com",
    "Host": "192.168.1.10:8123",
    "Sec-Fetch-Site": "same-origin",
}


def test_save_and_release_work_behind_ingress_with_rewritten_host():
    r = client.post("/hogs", data={"intake_date": "2025-03-01", "intake_weight_g": 300},
                    headers=HA_BROWSER, follow_redirects=False)
    assert r.status_code == 303, r.text
    hog_id = int(r.headers["location"].rsplit("/", 1)[-1])
    r = client.post(f"/hogs/{hog_id}/status", data={"status": "released"}, headers=HA_BROWSER, follow_redirects=False)
    assert r.status_code == 303, r.text
    assert models.get_hedgehog(hog_id)["status"] == "released"
    r = client.post(f"/hogs/{hog_id}/archive", headers=HA_BROWSER, follow_redirects=False)
    assert r.status_code == 303, r.text


@pytest.mark.parametrize("site", ["cross-site", "same-site"])
def test_csrf_blocks_cross_and_same_site_by_fetch_metadata(site):
    r = client.post("/hogs", data={"intake_date": "2025-03-01", "intake_weight_g": 300},
                    headers={**HA_BROWSER, "Origin": "https://evil.example", "Sec-Fetch-Site": site})
    assert r.status_code == 403


def test_csrf_fallback_for_browsers_without_fetch_metadata(monkeypatch):
    base = {"Host": "hogs.example.com"}
    ok = lambda h: client.post("/hogs", data={"intake_date": "2025-03-01", "intake_weight_g": 300},
                               headers=h, follow_redirects=False).status_code
    assert ok({**base, "Origin": "https://hogs.example.com"}) == 303          # same origin
    assert ok(base) == 303                                                     # no Origin header at all
    assert ok({**base, "Origin": "https://evil.example"}) == 403               # mismatch
    assert ok({**base, "Origin": "https://evil.example", "HX-Request": "true"}) == 303  # htmx cannot be sent cross-site
    monkeypatch.setenv("CSRF_TRUSTED_ORIGINS", "https://ha.example.com, https://other.example")
    assert ok({**base, "Origin": "https://ha.example.com"}) == 303             # explicit allow-list escape hatch
    assert ok({**base, "Origin": "https://evil.example"}) == 403


def test_csrf_rejection_is_logged_with_diagnostics(caplog):
    with caplog.at_level("WARNING", logger="hogwatch"):
        client.post("/hogs", data={"intake_date": "2025-03-01", "intake_weight_g": 300},
                    headers={"Origin": "https://evil.example", "Host": "hogs.example.com"})
    msg = " ".join(r.getMessage() for r in caplog.records)
    assert "CSRF rejected" in msg and "evil.example" in msg and "hogs.example.com" in msg


def test_ha_option_csrf_trusted_origins_reaches_the_check(tmp_path, monkeypatch):
    monkeypatch.delenv("CSRF_TRUSTED_ORIGINS", raising=False)
    real_dir = settings.data_dir
    (tmp_path / "options.json").write_text(json.dumps({"csrf_trusted_origins": "https://ha.example.com"}))
    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    assert _load_ha_options() is True
    monkeypatch.setattr(settings, "data_dir", real_dir)  # the request below needs the real database
    try:
        r = client.post("/hogs", data={"intake_date": "2025-03-01", "intake_weight_g": 300},
                        headers={"Origin": "https://ha.example.com", "Host": "10.0.0.5:8123"}, follow_redirects=False)
        assert r.status_code == 303
    finally:
        os.environ.pop("CSRF_TRUSTED_ORIGINS", None)


# ---------- weights on released (and other non-died) hogs ----------
def _hog_with_status(status):
    hog_id = _new_hog()
    if status != "in_care":
        models.change_status(hog_id, status, outcome_date="2025-04-01")
    return hog_id


@pytest.mark.parametrize("status", ["in_care", "released", "archived", "transferred"])
def test_can_add_weights_for_every_status_except_died(status):
    hog_id = _hog_with_status(status)
    before = len(models.list_weights(hog_id))
    # the detail page's htmx quick-weigh form
    r = client.post("/partials/weight", data={"hog_id": hog_id, "grams": 555, "weighed_at": "2025-05-01"},
                    headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert "555" in r.text                                   # chart + table refreshed with the new entry
    # the standalone Weigh page
    r = client.post("/weigh", data={"hog_id": hog_id, "grams": 560}, follow_redirects=False)
    assert r.status_code == 303
    assert len(models.list_weights(hog_id)) == before + 2
    assert models.get_hedgehog(hog_id)["status"] == status   # weighing never changes the status


def test_cannot_add_weight_to_a_hog_that_died_and_says_why():
    hog_id = _hog_with_status("died")
    for path in ("/partials/weight", "/weigh"):
        r = client.post(path, data={"hog_id": hog_id, "grams": 300})
        assert r.status_code == 400
        assert "died" in r.text
    assert client.post("/weigh", data={"hog_id": 999999, "grams": 300}).status_code == 404


def test_weigh_page_preselects_a_released_hog_and_labels_it():
    hog_id = _hog_with_status("released")
    html = client.get(f"/weigh?hog_id={hog_id}").text
    tag = models.get_hedgehog_row(hog_id)["tag"]
    option = [l for l in html.splitlines() if f'value="{hog_id}"' in l]
    assert option and "selected" in option[0] and tag in option[0] and "(released)" in option[0]
    died = _hog_with_status("died")
    assert f'value="{died}"' not in client.get(f"/weigh?hog_id={died}").text


def test_detail_page_offers_weigh_form_unless_died():
    for status, expected in (("in_care", True), ("released", True), ("archived", True), ("died", False)):
        html = client.get(f"/hogs/{_hog_with_status(status)}").text
        assert ("Quick weigh" in html) is expected, status


def test_rejected_htmx_requests_are_shown_to_the_user_not_swallowed():
    html = client.get("/").text
    assert "htmx:responseError" in html and 'id="toast"' in html
