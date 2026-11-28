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


def test_intake_weight_delete_protected():
    hog_id = models.create_hedgehog({
        "intake_date": "2025-01-01",
        "intake_weight_g": 500,
    })
    weights = models.list_weights(hog_id)
    intake_id = weights[0]["id"]
    # edit intake weight clears note but marker stays
    models.update_weight(intake_id, 320, weighed_at="2025-01-02", note=None)
    w = models.get_weight(intake_id)
    assert w["note"] == "intake weight"
    # delete still blocked
    try:
        models.delete_weight(intake_id)
        assert False, "should have raised"
    except ValueError:
        pass
    # hedgehog intake_weight_g synced
    hog = models.get_hedgehog(hog_id)
    assert hog["intake_weight_g"] == 320


def test_nan_weight_rejected():
    hog_id = models.create_hedgehog({
        "intake_date": "2025-01-01",
        "intake_weight_g": 500,
    })
    try:
        models.add_weight(hog_id, float("nan"), note="x")
        assert False, "should have raised"
    except ValueError:
        pass


def test_negative_weight_rejected():
    hog_id = models.create_hedgehog({
        "intake_date": "2025-01-01",
        "intake_weight_g": 500,
    })
    try:
        models.add_weight(hog_id, -5, note="x")
        assert False, "should have raised"
    except ValueError:
        pass


def test_future_weigh_date_rejected():
    hog_id = models.create_hedgehog({
        "intake_date": "2025-01-01",
        "intake_weight_g": 500,
    })
    try:
        models.add_weight(hog_id, 300, weighed_at="2099-01-01")
        assert False, "should have raised"
    except ValueError:
        pass


def test_archive_and_stats_same_cohort():
    hog_id = models.create_hedgehog({
        "intake_date": "2025-01-15",
        "intake_weight_g": 500,
    })
    models.change_status(hog_id, "released", outcome_date="2026-02-01")
    models.change_status(hog_id, "archived", outcome_date="2026-02-01")
    # appears in 2025 archive (intake year)
    arch_2025 = models.archive_hogs(year=2025)
    assert any(h["id"] == hog_id for h in arch_2025)
    # does not appear in 2026 archive
    arch_2026 = models.archive_hogs(year=2026)
    assert not any(h["id"] == hog_id for h in arch_2026)
    # stats count it under 2025 admissions
    stats_2025 = models.season_stats(2025)
    assert stats_2025["admissions"] >= 1
    # my hog is not in the 2026 archive (cohort = intake year)
    arch_2026 = models.archive_hogs(year=2026)
    assert not any(h["id"] == hog_id for h in arch_2026)
