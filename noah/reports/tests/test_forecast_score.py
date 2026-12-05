"""Three-group day score, all-or-nothing window, and eligible-only points."""

import ast
from pathlib import Path

import pytest

from noah.reports.forecast_int_math import rhu, score_error
from noah.reports.forecast_score import (
    BEST_EDGE_FLOOR,
    POINTS_NUMERATOR,
    ForecastDay,
    MinerInput,
    ResolvedRound,
    day_error,
    day_void_reason,
    group_of,
    score_trailing_days,
    score_window,
)

ORIGIN = {1: 20_000, 2: 5_000, 3: 500, 4: 10}
TRUTH = {1: 20_000, 2: 5_000, 3: 500, 4: 10}


def people():
    return (
        MinerInput("A", True),
        MinerInput("B", True),
        MinerInput("C", False),
    )


def rounds(errors, hurdle=200, statuses=None):
    built = []
    for index in range(7):
        status = {}
        error = {}
        for miner, daily in errors.items():
            state = "revealed" if statuses is None else statuses[miner][index]
            status[miner] = state
            if state == "revealed":
                error[miner] = daily
        built.append(ResolvedRound(hurdle, status, error))
    return built


def test_group_boundaries_and_tail():
    assert [group_of(ppm) for ppm in (10_000, 9_999, 1_000, 999, 100, 99, 0)] == [
        "large",
        "mid",
        "mid",
        "near",
        "near",
        "tail",
        "tail",
    ]


def test_tail_is_unscored_and_an_empty_group_voids_the_day():
    perfect = day_error(ORIGIN, TRUTH, TRUTH)
    assert perfect == 0
    wild_tail = dict(TRUTH)
    wild_tail[4] = 1_000_000
    prediction = dict(TRUTH)
    prediction[4] = 0
    assert day_error(ORIGIN, prediction, wild_tail) == 0
    near_prediction = dict(TRUTH)
    near_prediction[3] = 0
    expected = rhu(score_error(0, 500), 3)
    assert day_error(ORIGIN, near_prediction, TRUTH) == expected
    assert expected > 0
    no_near = {1: 20_000, 2: 5_000, 4: 10}
    assert day_void_reason(no_near) == "empty_group"
    with pytest.raises(ValueError, match="void"):
        day_error(no_near, no_near, no_near)
    swapped = {netuid: ORIGIN[netuid] for netuid in (4, 3, 2, 1)}
    assert day_error(swapped, swapped, swapped) == 0


def test_points_use_eligible_miners_only_and_floor():
    window = score_window(rounds({"A": 100, "B": 150, "C": 0}), people())
    assert window.status == "ready"
    assert window.hurdle_7d_micronats == 200
    assert window.best_edge_micronats == 100
    by_id = {row.miner_id: row for row in window.miners}
    assert by_id["A"].edge_micronats == 100
    assert by_id["A"].points_milli == (POINTS_NUMERATOR * 100) // BEST_EDGE_FLOOR == 200
    assert by_id["B"].points_milli == 100
    assert by_id["C"].status == "ineligible" and by_id["C"].points_milli == 0
    wide = score_window(rounds({"A": 20_000, "B": 60_000, "C": 0}, hurdle=100_000), people())
    assert wide.best_edge_micronats == 80_000
    wide_rows = {row.miner_id: row for row in wide.miners}
    assert wide_rows["A"].points_milli == 100_000
    assert wide_rows["B"].points_milli == 50_000
    assert wide_rows["C"].points_milli == 0


def test_edge_zero_is_zero_points_and_a_tiny_edge_can_floor_to_zero():
    window = score_window(rounds({"A": 100, "B": 90, "C": 0}, hurdle=100), people())
    rows = {row.miner_id: row for row in window.miners}
    assert rows["A"].edge_micronats == 0 and rows["A"].points_milli == 0
    assert rows["B"].points_milli == (POINTS_NUMERATOR * 10) // BEST_EDGE_FLOOR
    tiny = score_window(rounds({"A": 0, "B": 150_000, "C": 0}, hurdle=150_001), people())
    tiny_rows = {row.miner_id: row for row in tiny.miners}
    assert tiny_rows["A"].edge_micronats == 150_001
    assert tiny_rows["B"].edge_micronats == 1
    assert tiny_rows["B"].points_milli == 0


@pytest.mark.parametrize("bad", ["missing", "late", "invalid", "never_committed"])
def test_any_bad_reveal_in_the_seven_zeroes_that_miner(bad):
    statuses = {
        "A": ["revealed"] * 6 + [bad],
        "B": ["revealed"] * 7,
        "C": ["never_committed"] * 7,
    }
    window = score_window(rounds({"A": 100, "B": 150, "C": 0}, statuses=statuses), people())
    rows = {row.miner_id: row for row in window.miners}
    assert rows["A"].status == "withheld_missing_reveal" and rows["A"].points_milli == 0
    assert window.best_edge_micronats == 50
    assert rows["B"].points_milli == (POINTS_NUMERATOR * 50) // BEST_EDGE_FLOOR
    assert rows["C"].status == "ineligible"


def test_only_the_latest_seven_resolved_rounds_count():
    early = rounds(
        {"A": 0, "B": 0, "C": 0},
        statuses={"A": ["missing"] * 7, "B": ["revealed"] * 7, "C": ["revealed"] * 7},
    )[:1]
    window = score_window(early + rounds({"A": 100, "B": 150, "C": 0}), people())
    rows = {row.miner_id: row for row in window.miners}
    assert window.resolved_rounds == 7
    assert rows["A"].status == "scored" and rows["A"].points_milli == 200


def test_fewer_than_seven_resolved_rounds_zeroes_everyone():
    window = score_window(rounds({"A": 0, "B": 0, "C": 0})[:6], people())
    assert window.status == "insufficient_history"
    assert window.resolved_rounds == 6
    assert window.best_edge_micronats is None
    assert all(row.status == "insufficient_history" and row.points_milli == 0 for row in window.miners)


def test_a_void_day_is_skipped_and_is_not_a_missing_reveal():
    ready = ForecastDay(
        False,
        200,
        {"A": "revealed", "B": "revealed"},
        {"A": 100, "B": 100},
    )
    void = ForecastDay(True)
    scored = score_trailing_days([void, *([ready] * 7)], (MinerInput("A", True), MinerInput("B", True)))
    assert scored.status == "ready" and scored.best_edge_micronats == 100
    short = score_trailing_days([void, *([ready] * 6)], (MinerInput("A", True),))
    assert short.status == "insufficient_history"
    assert all(row.points_milli == 0 for row in short.miners)
    with pytest.raises(ValueError):
        score_trailing_days([ForecastDay(True, 1)], (MinerInput("A", True),))


def test_new_modules_do_not_import_ordinary_scorers_or_float_literals():
    root = Path(__file__).parents[1]
    paths = [
        root / "forecast_int_math.py",
        root / "forecast_truth.py",
        root / "forecast_baselines.py",
        root / "forecast_round.py",
        root / "forecast_score.py",
        root / "backing" / "protocol" / "forecast_preimage.py",
    ]
    for path in paths:
        source = path.read_text()
        assert "noah.scoring" not in source
        assert "noah.points" not in source
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant):
                assert not isinstance(node.value, float)
