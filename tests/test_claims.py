"""Stage 6: claim checker rules (no database)."""

from agent import claims as cl

C = {"city": "Delhi", "source": "PK", "metric": "share_of_fire_smoke", "claimed_min": "0.1",
     "claimed_max": "1.0", "window_from": "2025-10-27", "window_to": "2025-11-03"}  # fmt: skip


def test_share_of_all_pollution_is_cant_tell():
    r = cl.rate({**C, "metric": "share_of_total"}, [0.5], 0.2)
    assert r["rating"] == "can't tell" and "ALL pollution" in r["reasoning"]


def test_overlap_consistent_far_off_not_consistent_near_cant_tell():
    assert cl.rate(C, [0.0, 0.3], 0.2)["rating"] == "consistent"
    assert cl.rate({**C, "claimed_min": "0.6"}, [0.0, 0.1], 0.2)["rating"] == "not consistent"
    assert cl.rate({**C, "claimed_min": "0.25"}, [0.0, 0.1], 0.2)["rating"] == "can't tell"


def test_no_hindcast_days_is_cant_tell():
    assert cl.rate(C, [], 0.2)["rating"] == "can't tell"


def test_curated_claims_have_source_and_quote():
    for c in cl.load():
        assert c["url"].startswith("https://") and c["quote"] and c["said_on"]
