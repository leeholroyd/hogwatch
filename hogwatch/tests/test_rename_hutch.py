"""Renaming a hutch from Manage hutches."""
import uuid

from app import models
from tests.test_locations import PREFIX, _client_at, _hog_at, _loc


def _label(prefix="Hutch"):
    return f"{prefix}-{uuid.uuid4().hex[:6]}"


def test_rename_keeps_occupants_and_updates_pages():
    a = _loc()
    c = _client_at(a)
    old, new = _label("Old"), _label("New")
    hutch = models.create_hutch(old, "by the shed", location_id=a)
    hog_id = _hog_at(a, "Lodger")
    models.move_hog(hog_id, hutch)
    assert f'action="/hutches/{hutch}"' in c.get("/hutches/manage").text

    r = c.post(f"/hutches/{hutch}", data={"label": f"  {new} ", "notes": "heated"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/hutches/manage"
    row = models.get_hutch(hutch)
    assert (row["label"], row["notes"]) == (new, "heated")
    assert models.get_hedgehog_row(hog_id)["hutch_id"] == hutch
    board = c.get("/hutches").text
    assert new in board and old not in board


def test_rename_rejects_blank_and_duplicate_labels():
    a, b = _loc(), _loc()
    c = _client_at(a)
    mine, taken, elsewhere = _label(), _label(), _label()
    hutch = models.create_hutch(mine, location_id=a)
    models.create_hutch(taken, location_id=a)
    models.create_hutch(elsewhere, location_id=b)
    assert c.post(f"/hutches/{hutch}", data={"label": "   "}).status_code == 400
    assert c.post(f"/hutches/{hutch}", data={"label": taken}).status_code == 400
    assert models.get_hutch(hutch)["label"] == mine
    # saving unchanged, or using another location's label, is fine
    for label in (mine, elsewhere):
        assert c.post(f"/hutches/{hutch}", data={"label": label}, follow_redirects=False).status_code == 303


def test_rename_only_at_the_hutchs_own_location():
    a, b = _loc(), _loc()
    label = _label()
    hutch = models.create_hutch(label, location_id=a)
    assert _client_at(b).post(f"/hutches/{hutch}", data={"label": "Stolen"}).status_code == 400
    assert _client_at(a).post("/hutches/999999", data={"label": "Ghost"}).status_code == 400
    assert models.get_hutch(hutch)["label"] == label


def test_rename_redirect_under_ingress_and_move_still_routes():
    a = _loc()
    c = _client_at(a)
    hutch = models.create_hutch(_label(), location_id=a)
    r = c.post(f"/hutches/{hutch}", data={"label": _label()}, headers={"X-Ingress-Path": PREFIX}, follow_redirects=False)
    assert r.headers["location"] == f"{PREFIX}/hutches/manage"
    hog_id = _hog_at(a, "Mover")
    r = c.post("/hutches/move", data={"hog_id": hog_id, "hutch_id": hutch}, follow_redirects=False)
    assert r.status_code == 303 and models.get_hedgehog_row(hog_id)["hutch_id"] == hutch
