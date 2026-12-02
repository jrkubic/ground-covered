import pytest

from groundcovered.sports import CATEGORIES, category_of, public, sports_for


@pytest.mark.parametrize("sport,cat", [
    ("Run", "run"), ("TrailRun", "run"), ("Walk", "walk"), ("Hike", "walk"),
    ("Ride", "ride"), ("MountainBikeRide", "ride"), ("SomeNewRide", "ride"),
    ("WeightTraining", "strength"), ("Workout", "strength"),
    ("Rowing", "other"), ("Swim", "other"), (None, "other"), ("", "other"),
])
def test_category_of(sport, cat):
    assert category_of(sport) == cat


def test_every_sport_belongs_to_one_category():
    seen = {}
    for key, c in CATEGORIES.items():
        for s in c["sports"]:
            assert s not in seen, f"{s} in both {seen[s]} and {key}"
            seen[s] = key


def test_public_settings_shape():
    p = {c["key"]: c for c in public()}
    assert p["ride"]["measure"] == "speed" and p["ride"]["has_efforts"]
    assert p["strength"]["measure"] == "time" and not p["strength"]["has_efforts"]
    assert sports_for(["ride"])[0] == "Ride"
