import datetime
import random

from . import db, models

HUTCHES = ["Hutch 1", "Hutch 2", "Hutch 3", "Hutch 4", "Hutch 5"]
NAMES = ["Bramble", "Pip", "Hazel", "Conker", "Moss", "Thistle", "Acorn", "Clover", "Bramble2", "Nibble"]
LOCATIONS = ["Garden, Oak St", "Park verge", "Driveway", "School field", "Roadside verge", "Hedge, allotments"]
REASONS = ["underweight", "injured leg", "orphaned hoglet", "dog attack", "fly strike", "found in daytime"]
SEXES = ["unknown", "male", "female"]
AGES = ["hoglet", "juvenile", "adult"]


def run():
    with db.db() as conn:
        count = conn.execute("SELECT COUNT(*) c FROM hedgehogs").fetchone()["c"]
    if count and count > 0:
        return
    hutch_ids = []
    for label in HUTCHES:
        try:
            hutch_ids.append(models.create_hutch(label, "Seed hutch"))
        except Exception:
            pass
    if not hutch_ids:
        hutch_ids = [h["id"] for h in models.list_hutches()]
    random.seed(42)
    today = datetime.date.today()
    for i in range(10):
        intake = today - datetime.timedelta(days=random.randint(3, 60))
        status = "in_care"
        outcome = None
        if i >= 7:
            status = random.choice(["released", "transferred"])
            outcome = (intake + datetime.timedelta(days=random.randint(10, 40))).isoformat()
        hog_data = {
            "name": NAMES[i],
            "intake_date": intake.isoformat(),
            "found_location": random.choice(LOCATIONS),
            "finder_name": f"Volunteer {i+1}",
            "finder_contact": "07700 900000",
            "reason": random.choice(REASONS),
            "sex": random.choice(SEXES),
            "age_class": random.choice(AGES),
            "intake_weight_g": random.choice([120, 250, 400, 550, 700]),
            "hutch_id": random.choice(hutch_ids) if status == "in_care" else None,
            "status": status,
            "outcome_date": outcome,
            "release_site": "Woodland copse" if status == "released" else None,
        }
        hog_id = models.create_hedgehog(hog_data, by_user="seed")
        # weights
        w = hog_data["intake_weight_g"]
        for j in range(random.randint(2, 5)):
            w = max(100, w + random.randint(-20, 40))
            d = intake + datetime.timedelta(days=7 * (j + 1))
            if d > today:
                break
            models.add_weight(hog_id, w, d.isoformat(), note="weekly weigh", by_user="seed")
        # notes
        models.add_note(hog_id, "observation", "Bright and active.", (intake + datetime.timedelta(days=1)).isoformat() + "T09:00:00Z", by_user="seed")
        if status in ("released", "transferred"):
            models.add_note(hog_id, "observation", f"Outcome: {status}.", outcome + "T10:00:00Z", by_user="seed")
    # ensure some overdue: set a hog's last weight older
    print("seeded")
