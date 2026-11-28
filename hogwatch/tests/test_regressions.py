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
