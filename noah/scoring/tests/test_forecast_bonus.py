"""bonus-110-split-v1 arithmetic. Pure integers; no SDK, chain or report access."""

import json
import random
import subprocess

import pytest

from noah.scoring import forecast_bonus as fb
from noah.scoring.forecast_bonus import (
    forecast_part, forecast_points, report_part, split_bonus_pay,
)
from noah.scoring.pay import weights_u16

P = 10**9  # one point on the pay wire


def row(pay=100 * P, maturity=10**6, missed=0, door=True):
    return dict(payWeightFp=str(pay), doorOpen=door,
                state=dict(maturity=str(maturity), missed=str(missed)))


def pay(r, report=True, forecast=True, milli=0):
    return split_bonus_pay(r, report_awarded=report, forecast_awarded=forecast,
                           forecast_points_milli=milli)


@pytest.mark.parametrize("maturity,missed,expected", [
    (10**6, 0, 10 * P),          # full maturity: 10 points
    (10**6, 1, 5 * P),           # first uncovered day: half
    (10**6, 2, 0),               # later uncovered days: nothing
    (10**6, 7, 0),
    (10**4, 0, P // 10),         # 1% maturity: 0.1 point
    (10**4, 1, P // 20),
    (500_001, 0, 5_000_010_000),
    (500_001, 1, 2_500_005_000),  # 10 x odd maturity still halves exactly
    (1, 1, 5_000),
    (0, 0, 0),
])
def test_report_part_is_ten_points_times_maturity_under_the_debt_rule(maturity, missed, expected):
    r = row(maturity=maturity, missed=missed)
    assert report_part(r, True) == expected
    assert report_part(r, False) == 0
    assert pay(r, forecast=False) == 100 * P + expected


@pytest.mark.parametrize("milli,missed,expected", [
    (100_000, 0, 100 * P),
    (100_000, 1, 50 * P),
    (100_000, 2, 0),
    (1, 0, 10**6),
    (1, 1, 500_000),             # smallest score still halves without rounding
    (33_333, 1, 16_666_500_000),
    (0, 0, 0),
])
@pytest.mark.parametrize("maturity", [0, 1, 10**4, 10**6])
def test_forecast_part_ignores_maturity_and_follows_the_debt_rule(milli, missed, expected, maturity):
    r = row(maturity=maturity, missed=missed)
    assert forecast_part(r, True, milli) == expected
    assert forecast_part(r, False, milli) == 0
    assert pay(r, report=False, milli=milli) == 100 * P + expected


def test_parts_are_independent_and_add():
    r = row(pay=37 * P, maturity=250_000, missed=1)
    both = pay(r, milli=40_000)
    assert both == 37 * P + report_part(r, True) + forecast_part(r, True, 40_000)
    assert both == 37 * P + 1_250_000_000 + 20 * P
    assert pay(r, report=False, forecast=False, milli=40_000) == 37 * P
    assert pay(r, forecast=False, milli=40_000) == 37 * P + 1_250_000_000
    assert pay(r, report=False, milli=40_000) == 37 * P + 20 * P


def test_maximum_is_210_points_and_far_inside_u64():
    best = pay(row(), milli=100_000)
    assert best == fb.MAX_TOTAL_WIRE == 210 * P
    assert (fb.MAX_REPORT_WIRE, fb.MAX_FORECAST_WIRE, fb.MAX_BONUS_WIRE) == (10 * P, 100 * P, 110 * P)
    assert fb.MAX_TOTAL_WIRE < 2**38 < 2**64 - 1
    # Every one of 65,536 UIDs at the maximum still sums inside u64, and so
    # does that sum's per-miner product with the u16 quantizer's 65,535.
    assert fb.MAX_TOTAL_WIRE * 65_536 < 2**64 - 1
    assert fb.MAX_TOTAL_WIRE * 65_535 < 2**64 - 1
    full = weights_u16({uid: fb.MAX_TOTAL_WIRE for uid in range(256)})
    assert sum(full.values()) == 65_535 and max(full.values()) - min(full.values()) <= 1


def test_amount_that_would_leave_u64_is_refused_not_wrapped():
    edge = row(pay=2**64 - 1 - 110 * P)
    assert pay(edge, milli=100_000) == 2**64 - 1
    with pytest.raises(ValueError, match="u64"):
        pay(row(pay=2**64 - 110 * P), milli=100_000)


@pytest.mark.parametrize("door", [False, None, 1, "true"])
def test_shut_or_unproven_door_receives_neither_part(door):
    r = row(door=door)
    assert pay(r, milli=100_000) == 100 * P
    assert report_part(r, True) == forecast_part(r, True, 100_000) == 0


def test_unawarded_row_is_returned_unchanged_whatever_its_state():
    legacy = dict(payWeightFp="123", doorOpen=True)  # no points state at all
    assert pay(legacy, report=False, forecast=False, milli=100_000) == 123


def test_missing_or_invalid_state_refuses_instead_of_guessing():
    with pytest.raises(ValueError, match="requires points"):
        pay(dict(payWeightFp="1", doorOpen=True))
    for state in (dict(maturity="1000001", missed="0"), dict(maturity="-1", missed="0"),
                  dict(maturity="1", missed="-1"), dict(maturity=True, missed=0),
                  dict(maturity=1.0, missed=0), dict(maturity="01", missed="0"), dict(missed="0")):
        with pytest.raises(ValueError):
            pay(dict(payWeightFp="1", doorOpen=True, state=state))


@pytest.mark.parametrize("milli", [-1, 100_001, True, 1.0, "5", None])
def test_out_of_range_or_non_integer_forecast_score_is_refused_not_clamped(milli):
    with pytest.raises(ValueError):
        pay(row(), milli=milli)
    with pytest.raises(ValueError):
        forecast_points({3: milli})


def test_forecast_points_boundary_defaults_to_no_scores_and_validates_uids():
    assert forecast_points() == forecast_points(None) == forecast_points({}) == {}
    assert list(forecast_points({9: 1, 2: 100_000, 0: 0})) == [0, 2, 9]
    for bad in ({-1: 1}, {65_536: 1}, {"3": 1}, {True: 1}, [(1, 1)], "x"):
        with pytest.raises(ValueError):
            forecast_points(bad)


def test_equal_inputs_give_equal_amounts_and_ties_go_to_the_lowest_uid():
    amounts = {uid: pay(row(pay=10 * P, maturity=123_457, missed=1), milli=77_777) for uid in (9, 4, 6)}
    assert len(set(amounts.values())) == 1
    weights = weights_u16(amounts)
    assert weights == {4: 21845, 6: 21845, 9: 21845}
    amounts[11] = amounts[4]
    assert weights_u16(amounts) == {4: 16384, 6: 16384, 9: 16384, 11: 16383}


def test_does_not_touch_the_bonus_20_module():
    from noah.scoring import reporting_bonus
    assert (reporting_bonus.REWARD, reporting_bonus.BONUS_FP) == ("bonus-20", 20 * P)
    assert fb.REWARD == "bonus-110-split-v1"
    r = row(pay=5 * P, maturity=400_000, missed=1)
    assert reporting_bonus.bonus_pay(r, True) == 5 * P + 4 * P  # 20 x 0.4 halved


def test_matches_independent_javascript_bigint_across_edges():
    rng = random.Random(110_210)
    cases = []
    for _ in range(400):
        cases.append(dict(
            payWeightFp=str(rng.randrange(101 * P)), doorOpen=rng.random() > 0.1,
            state=dict(maturity=str(rng.choice([0, 1, 9_999, 10**6, rng.randrange(10**6 + 1)])),
                       missed=str(rng.randrange(4))),
            report=rng.random() > 0.3, forecast=rng.random() > 0.3,
            milli=rng.choice([0, 1, 99_999, 100_000, rng.randrange(100_001)])))
    script = """
const fs=require('fs');const rows=JSON.parse(fs.readFileSync(0,'utf8'));
const debt=(x,d)=>d===0n?x:d===1n?x/2n:0n;
console.log(JSON.stringify(rows.map(r=>{
  let total=BigInt(r.payWeightFp);
  if(r.doorOpen!==true)return total.toString();
  const m=BigInt(r.state.maturity),d=BigInt(r.state.missed);
  if(r.report)total+=debt(10n*m,d)*1000n;
  if(r.forecast)total+=debt(BigInt(r.milli)*1000000n,d);
  if(total>18446744073709551615n)throw new Error('u64');
  return total.toString();
})));
"""
    proc = subprocess.run(["node", "-e", script], input=json.dumps(cases), text=True,
                          capture_output=True, check=True, timeout=15)
    assert list(map(int, json.loads(proc.stdout))) == [
        pay(c, report=c["report"], forecast=c["forecast"], milli=c["milli"]) for c in cases]
