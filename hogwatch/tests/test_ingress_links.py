"""Every URL the app emits must work when served through Home Assistant ingress.

Supervisor strips the ingress prefix ONCE before forwarding, so a URL that carries the prefix twice (or
not at all) reaches the app as a 404 and the page breaks. These tests crawl the rendered pages and check
each link, form action and htmx URL against the real routing table.
"""
import io
import re
import uuid
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from starlette.routing import Match

from app import models
from app.main import app

client = TestClient(app)
PREFIX = "/api/hassio_ingress/TOKEN123"
URL_ATTRS = ("href", "src", "action", "hx-get", "hx-post")


class _Collect(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []  # (tag, attr, url, http_method)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        for attr in URL_ATTRS:
            url = a.get(attr)
            if not url or url.startswith(("#", "mailto:", "http://", "https://", "javascript:")):
                continue
            if attr == "action" or attr == "hx-post":
                method = "POST"
            else:
                method = "GET"
            if tag == "form" and attr == "action":
                method = (a.get("method") or "get").upper()
            self.urls.append((tag, attr, url, method))


def _routes_match(path, method):
    scope = {"type": "http", "path": path, "method": method, "root_path": "", "headers": [], "query_string": b""}
    return any(r.matches(scope)[0] == Match.FULL for r in app.router.routes)


def _fixture_ids():
    buf = io.BytesIO()
    Image.new("RGB", (60, 40), "red").save(buf, "JPEG")
    buf.seek(0)
    models.create_hutch(f"LINKS-H-{uuid.uuid4().hex[:8]}")
    hog_id = models.create_hedgehog({"name": "LinkHog", "intake_date": "2025-03-01", "intake_weight_g": 300})
    client.post(f"/hogs/{hog_id}/photos", files={"photo": ("a.jpg", buf, "image/jpeg")})
    models.add_weight(hog_id, 320, "2025-03-05")
    models.add_note(hog_id, "feeding", "fed", None)
    released = models.create_hedgehog({"name": "LinkReleased", "intake_date": "2025-03-01", "intake_weight_g": 300})
    models.change_status(released, "released", outcome_date="2025-04-01")
    weight_id = models.list_weights(hog_id)[-1]["id"]
    return hog_id, released, weight_id


def _pages():
    hog_id, released, weight_id = _fixture_ids()
    return [
        "/", "/weigh", f"/weigh?hog_id={released}", "/hogs/new", f"/hogs/{hog_id}", f"/hogs/{released}",
        f"/hogs/{hog_id}/edit", "/hutches", "/hutches/manage", "/archive", "/archive?year=", "/settings",
        f"/weights/{weight_id}/edit",
    ]


@pytest.mark.parametrize("prefix", [PREFIX, ""])
def test_every_url_on_every_page_is_routable_and_prefixed_exactly_once(prefix):
    headers = {"X-Ingress-Path": prefix} if prefix else {}
    checked = 0
    for page in _pages():
        r = client.get(page, headers=headers)
        assert r.status_code == 200, page
        parser = _Collect()
        parser.feed(r.text)
        assert parser.urls, page
        for tag, attr, url, method in parser.urls:
            where = f"{page}: <{tag} {attr}={url!r}> ({method})"
            if prefix:
                assert url.startswith(prefix + "/"), "missing ingress prefix - " + where
                assert url.count(prefix) == 1, "ingress prefix doubled - " + where
            else:
                assert url.startswith("/") and "hassio_ingress" not in url, where
            # what the app receives once Supervisor has removed the prefix
            path = url[len(prefix):].split("?")[0]
            assert _routes_match(path, method), "no route for " + where
            checked += 1
    assert checked > 100


def test_edit_and_intake_forms_submit_through_ingress():
    """Follow the real browser -> Supervisor -> app path for the two multipart forms."""
    hdr = {"X-Ingress-Path": PREFIX}
    hog_id, _, _ = _fixture_ids()

    def form_action(page):
        html = client.get(page, headers=hdr).text
        return re.search(r'<form method="post" action="([^"]+)" enctype="multipart/form-data"', html).group(1)

    edit_url = form_action(f"/hogs/{hog_id}/edit")
    r = client.post(edit_url[len(PREFIX):], headers=hdr, follow_redirects=False,
                    data={"name": "Renamed", "intake_date": "2025-03-01", "intake_weight_g": 310, "status": "in_care"})
    assert r.status_code == 303, r.text
    assert r.headers["location"] == f"{PREFIX}/hogs/{hog_id}"
    assert models.get_hedgehog_row(hog_id)["name"] == "Renamed"

    new_url = form_action("/hogs/new")
    r = client.post(new_url[len(PREFIX):], headers=hdr, follow_redirects=False,
                    data={"name": "Fresh", "intake_date": "2025-03-01", "intake_weight_g": 250})
    assert r.status_code == 303, r.text
    assert re.fullmatch(rf"{PREFIX}/hogs/\d+", r.headers["location"])


def test_htmx_fragments_are_prefixed_exactly_once_too():
    hdr = {"X-Ingress-Path": PREFIX, "HX-Request": "true"}
    hog_id, _, weight_id = _fixture_ids()
    fragments = [
        client.post("/partials/weight", data={"hog_id": hog_id, "grams": 333}, headers=hdr),
        client.post(f"/partials/weights/{models.list_weights(hog_id)[-1]['id']}/delete", headers=hdr),
        client.post("/partials/note", data={"hog_id": hog_id, "type": "feeding", "text": "x"}, headers=hdr),
    ]
    checked = 0
    for r in fragments:
        assert r.status_code == 200
        parser = _Collect()
        parser.feed(r.text)
        for tag, attr, url, method in parser.urls:
            assert url.startswith(PREFIX + "/") and url.count(PREFIX) == 1, (tag, attr, url)
            assert _routes_match(url[len(PREFIX):].split("?")[0], method), (tag, attr, url)
            checked += 1
    assert checked >= 4
