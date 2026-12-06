"""The strict trailing 7-resolved-round rule over retained round records."""

import shutil

import pytest

from noah.reports.forecast_collector import (
    ForecastStateRefused, round_path, score_records, trailing_records,
)
from noah.reports.forecast_score import MinerInput
from noah.reports.tests import forecast_chain_fixture as f

A, B, C, OWNER = (f.hotkey(i) for i in (1, 2, 3, 4))
EVERYONE = [MinerInput(A, True), MinerInput(B, True), MinerInput(C, True), MinerInput(OWNER, False)]


def window(directory, last_day, miners=EVERYONE):
    return score_records(trailing_records(directory, f.round_date(last_day)), miners)


def by_id(score):
    return {row.miner_id: row for row in score.miners}


@pytest.fixture(scope="module")
def state(tmp_path_factory):
    """Ten rounds. A reveals every day; B misses day 4; C reveals late on day 8; OWNER reveals all."""
    root = tmp_path_factory.mktemp("forecast-state")
    f.build_state(root, 10, {
        A: lambda day: 0,
        B: lambda day: "skip" if day == 4 else 3_000,
        C: lambda day: "late" if day == 8 else 6_000,
        OWNER: lambda day: 0,
    })
    return root


def test_fewer_than_seven_resolved_rounds_pay_nothing(state):
    for last in range(0, 6):
        score = window(state, last)
        assert score.status == "insufficient_history" and score.resolved_rounds == last + 1
        assert all(row.points_milli == 0 and row.status == "insufficient_history" for row in score.miners)
    assert trailing_records(state, "2027-01-02") == []                # before the first round


def test_seven_valid_reveals_score_and_any_gap_in_the_window_is_zero(state):
    # Window = days 0..6: B's missing reveal on day 4 is inside.
    rows = by_id(window(state, 6))
    assert rows[A].status == "scored" and rows[A].points_milli > 0
    assert (rows[B].status, rows[B].points_milli) == ("withheld_missing_reveal", 0)
    assert rows[C].status == "scored"
    assert (rows[OWNER].status, rows[OWNER].points_milli) == ("ineligible", 0)
    # Window = days 2..8: B's day 4 and C's late day 8 are both inside.
    rows = by_id(window(state, 8))
    assert rows[A].status == "scored"
    assert rows[B].points_milli == rows[C].points_milli == 0
    assert rows[B].status == rows[C].status == "withheld_missing_reveal"


def test_best_edge_is_taken_over_eligible_miners_only(state):
    score = window(state, 6)
    rows = by_id(score)
    assert score.best_edge_micronats == max(rows[A].edge_micronats, rows[C].edge_micronats)
    # The owner's identical perfect forecast neither scores nor sets the denominator.
    assert rows[A].points_milli == (100_000 * rows[A].edge_micronats) // max(score.best_edge_micronats, 50_000)
    without_owner = by_id(window(state, 6, [MinerInput(A, True), MinerInput(B, True), MinerInput(C, True)]))
    assert {k: v.points_milli for k, v in without_owner.items()} == {
        k: rows[k].points_milli for k in (A, B, C)}


def test_a_miner_absent_from_every_round_is_never_committed_and_zero(state):
    stranger = f.hotkey(99)
    rows = by_id(window(state, 6, [MinerInput(stranger, True), MinerInput(A, True)]))
    assert (rows[stranger].status, rows[stranger].points_milli) == ("withheld_missing_reveal", 0)


def test_void_round_is_skipped_for_everyone_and_is_not_a_missing_reveal(tmp_path):
    f.build_state(tmp_path, 9, {A: lambda day: 0, B: lambda day: 4_000}, void_days={3})
    records = trailing_records(tmp_path, f.round_date(7))
    assert [r["status"] for r in records] == ["resolved"] * 3 + ["void"] + ["resolved"] * 4
    miners = [MinerInput(A, True), MinerInput(B, True)]
    # Days 0..7 hold only 7 resolved rounds because day 3 is void: both still score.
    score = score_records(records, miners)
    assert score.status == "ready" and all(row.status == "scored" for row in score.miners)
    # One day earlier there are only 6 resolved rounds.
    assert score_records(trailing_records(tmp_path, f.round_date(6)), miners).status == "insufficient_history"
    # Day 8: the window is days 1..8 without day 3.
    later = trailing_records(tmp_path, f.round_date(8))
    assert [r["round"]["round_date"] for r in later][0] == f.round_date(1) and len(later) == 8


def test_a_gap_skips_the_date_and_keeps_the_previous_resolved_rounds(tmp_path):
    f.build_state(tmp_path, 8, {A: lambda day: 0})
    assert score_records(trailing_records(tmp_path, f.round_date(7)), [MinerInput(A, True)]).status == "ready"
    round_path(tmp_path, f.round_date(5)).unlink()
    skipped = []
    records = trailing_records(tmp_path, f.round_date(9), skipped_dates=skipped)
    assert set(skipped) == {f.round_date(5), f.round_date(8), f.round_date(9)}
    assert [record["round"]["round_date"] for record in records] == [
        f.round_date(day) for day in (0, 1, 2, 3, 4, 6, 7)]
    assert score_records(records, [MinerInput(A, True)]).status == "ready"


def test_altered_or_misfiled_retained_record_is_refused(tmp_path):
    f.build_state(tmp_path, 7, {A: lambda day: 0})
    path = round_path(tmp_path, f.round_date(2))
    original = path.read_bytes()
    path.write_bytes(original.replace(b'"status":"revealed"', b'"status":"missing"'))
    with pytest.raises(ForecastStateRefused):
        trailing_records(tmp_path, f.round_date(6))
    path.write_bytes(b"{not json")
    with pytest.raises(ForecastStateRefused, match="not JSON"):
        trailing_records(tmp_path, f.round_date(6))
    shutil.copyfile(round_path(tmp_path, f.round_date(1)), path)
    with pytest.raises(ForecastStateRefused, match="filed under another date"):
        trailing_records(tmp_path, f.round_date(6))
