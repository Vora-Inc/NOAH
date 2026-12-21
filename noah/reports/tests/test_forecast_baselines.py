"""Carry baseline, spot-only roll-forward, and the carry-only gate fallback."""

import json
from pathlib import Path

import pytest

from noah.reports.forecast_baselines import baseline_pair, carry_baseline, daily_hurdle, roll_forward


def row(spot, burn=0, enabled=True, eligible=True):
    return {"spot": spot, "burn": burn, "enabled": enabled, "eligible": eligible}


def test_carry_is_the_origin_truth_in_integer_ppm():
    origin = {1: 0, 4: 1_000_000, 9: 123}
    assert carry_baseline(origin) == origin
    assert carry_baseline(origin) is not origin
    with pytest.raises(ValueError):
        carry_baseline({0: 1})
    with pytest.raises(ValueError):
        carry_baseline({1: 1_000_001})


def test_two_subnet_roll_matches_the_hand_computed_gate():
    # Prices 2000 and 1000, burn 0, rank 1, exponent 1.
    # Shares 2/3 and 1/3. Gate then renormalize to 3/4 and 1/4.
    subnets = {1: row(2000), 2: row(1000), 0: row(10**9), 3: row(999_999, eligible=False)}
    result = roll_forward(subnets, 1, 1)
    assert result.available is True and result.reason is None
    assert result.ppm == {1: 750_000, 2: 250_000}
    assert all(type(value) is int for value in result.ppm.values())


def test_disabled_subnet_is_zeroed_and_the_rest_renormalized():
    subnets = {1: row(2000, enabled=True), 2: row(1000, enabled=False)}
    assert roll_forward(subnets, 1, 1).ppm == {1: 1_000_000, 2: 0}


def test_spot_is_clamped_and_a_zero_price_book_is_an_available_zero_baseline():
    clamped = roll_forward({1: row(2 * 10**9), 2: row(10**9)}, 1, 1)
    flat = roll_forward({1: row(10**9), 2: row(10**9)}, 1, 1)
    assert clamped.ppm == flat.ppm == {1: 500_000, 2: 500_000}
    zeros = roll_forward({1: row(0), 2: row(0)}, 48, 3)
    assert zeros.available is True and zeros.ppm == {1: 0, 2: 0}


@pytest.mark.parametrize(("rank", "exponent"), [(1.5, 3), (1, 3.0), (True, 1), (1, True), (0, 1), (1, 0), ("1", 3)])
def test_non_integer_gate_parameters_fall_back_without_raising(rank, exponent):
    result = roll_forward(None, rank, exponent)
    assert result.available is False and result.ppm is None and result.reason == "non_integer_gate"
    pair = baseline_pair({1: 400_000, 2: 600_000}, None, rank, exponent)
    assert pair.carry_ppm == {1: 400_000, 2: 600_000}
    assert pair.roll_available is False and pair.roll_ppm is None
    assert daily_hurdle(123, None) == 123


def test_daily_hurdle_is_the_minimum_when_both_baselines_exist():
    assert daily_hurdle(10, 7) == 7
    assert daily_hurdle(4, 9) == 4
    assert daily_hurdle(4, 4) == 4
    with pytest.raises(ValueError):
        daily_hurdle(-1, 1)
    with pytest.raises(ValueError):
        daily_hurdle(True, 1)


def test_malformed_snapshot_still_fails_when_the_gate_itself_is_usable():
    with pytest.raises(ValueError):
        roll_forward({1: {"spot": -1, "burn": 0, "enabled": True, "eligible": True}}, 1, 1)


@pytest.mark.parametrize("burn", [0, 1, 2**30, 2**32, 2**40])
def test_miner_burn_never_changes_the_roll(burn):
    subnets = {1: row(2000, burn=burn), 2: row(1000)}
    assert roll_forward(subnets, 1, 1).ppm == {1: 750_000, 2: 250_000}


def test_versioned_no_burn_golden_vectors():
    from noah.reports.forecast_round import BASELINE_VERSION
    vectors = json.loads((Path(__file__).parent / "fixtures/synthetic/forecast-roll-no-burn-v2.json").read_text())
    assert vectors["baseline_version"] == BASELINE_VERSION
    for case in vectors["cases"]:
        rows = {int(n): row for n, row in case["subnets"].items()}
        expected = {int(n): ppm for n, ppm in case["expected_ppm"].items()}
        assert roll_forward(rows, case["rank"], case["exponent"]).ppm == expected, case["name"]
