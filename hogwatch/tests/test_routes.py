from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)


def test_healthz():
    r = client.get("/healthz")
    assert r.status_code == 200


def test_home():
    r = client.get("/")
    assert r.status_code == 200


def test_intake_and_detail():
    r = client.post("/hogs", data={
        "name": "Testy",
        "intake_date": "2025-03-01",
        "intake_weight_g": 350,
        "sex": "unknown",
        "age_class": "adult",
    }, follow_redirects=False)
    assert r.status_code in (303, 200)
    # find id via redirect location
    loc = r.headers.get("location", "")
    assert "/hogs/" in loc
    hog_id = loc.split("/hogs/")[-1]
    r2 = client.get(f"/hogs/{hog_id}")
    assert r2.status_code == 200
    assert "Testy" in r2.text


def test_weigh_flow():
    # create hog first
    r = client.post("/hogs", data={"intake_date": "2025-03-01", "intake_weight_g": 300}, follow_redirects=False)
    hog_id = r.headers["location"].split("/hogs/")[-1]
    r2 = client.post("/weigh", data={"hog_id": hog_id, "grams": 320, "weighed_at": "2025-03-05"}, follow_redirects=False)
    assert r2.status_code in (303, 200)


def test_hutches_page():
    r = client.get("/hutches")
    assert r.status_code == 200


def test_archive_page():
    r = client.get("/archive")
    assert r.status_code == 200


def test_export_csv():
    r = client.get("/export.csv")
    assert r.status_code == 200
    assert "text/csv" in r.headers["content-type"]


def test_settings_page():
    r = client.get("/settings")
    assert r.status_code == 200
