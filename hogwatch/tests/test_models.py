import datetime
from app import db, models


def test_create_hutch_and_list():
    hid = models.create_hutch("H1", "notes")
    assert hid > 0
    hutches = models.list_hutches()
    assert any(h["label"] == "H1" for h in hutches)


def test_create_hedgehog_intake_weight_entry():
    hid = models.create_hutch("H2")
    hog_id = models.create_hedgehog({
        "name": "Pip",
        "intake_date": datetime.date.today().isoformat(),
        "intake_weight_g": 300,
        "hutch_id": hid,
    })
    hog = models.get_hedgehog(hog_id)
    assert hog["tag"].startswith("HH-")
    assert hog["status"] == "in_care"
    weights = models.list_weights(hog_id)
    assert len(weights) == 1
    assert weights[0]["grams"] == 300
    assert weights[0]["note"] == "intake weight"


def test_list_in_care_enrichment():
    models.create_hedgehog({
        "name": "Bramble",
        "intake_date": datetime.date.today().isoformat(),
        "intake_weight_g": 400,
    })
    hogs = models.list_hedgehogs(status="in_care")
    assert len(hogs) >= 1
    h = hogs[0]
    assert "latest_weight" in h
    assert "days_in_care" in h


def test_add_weight_and_latest():
    hog_id = models.create_hedgehog({
        "intake_date": datetime.date.today().isoformat(),
        "intake_weight_g": 200,
    })
    models.add_weight(hog_id, 220, note="weekly")
    w = models.latest_weight(hog_id)
    assert w["grams"] == 220


def test_change_status_and_archive():
    hog_id = models.create_hedgehog({
        "intake_date": "2025-01-01",
        "intake_weight_g": 500,
    })
    models.change_status(hog_id, "released", outcome_date="2025-02-01", release_site="Wood")
    models.change_status(hog_id, "archived", outcome_date="2025-02-01")
    hog = models.get_hedgehog(hog_id)
    assert hog["status"] == "archived"
    archived = models.archive_hogs()
    assert any(h["id"] == hog_id for h in archived)


def test_season_stats():
    stats = models.season_stats(datetime.date.today().year)
    assert "admissions" in stats
    assert "release_rate" in stats


def test_export_csv():
    csv = models.export_csv()
    assert "tag" in csv
    assert "WEIGHTS" in csv


def test_settings_row():
    row = db.get_settings_row()
    assert row["target_release_weight_g"] == 1000.0
    assert row["overwinter_weight_threshold_g"] == 1200.0
