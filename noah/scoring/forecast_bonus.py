"""Optional split work reward ``bonus-110-split-v1``; off unless selected.

Two independent additions to a miner's ordinary V2 pay amount. Neither is
carried into earnings, deposits, maturity or any later day, and the ordinary
scoring ledger is never modified.

    report part    10 points x maturity      (0 .. 10 points)
    forecast part  forecast_points_milli     (0 .. 100 points, NOT x maturity)

Ordinary V2 pay is at most 100 points, so one miner's daily amount is at most
100 + 10 + 100 = 210 points.

Units. Points use 1e6 internally (maturity is a 0..1e6 fraction, so
``10 * maturity`` is the report part in internal units) and 1e9 on the pay
wire. A forecast score arrives as integer milli-points: 100_000 = 100.000
points. One milli-point is exactly 1e6 wire units.

Debt rule, identical to ``bonus-20`` and applied to each part separately:
``missed == 0`` pays the part in full, ``missed == 1`` (first uncovered day)
pays half, and any later uncovered day pays zero.

Rounding. Every operation is integer arithmetic and none of them rounds:
``10 * maturity`` halves to ``5 * maturity`` exactly, and a forecast part of
``milli * 1e6`` wire units is always even. Equal inputs therefore give equal
amounts; there is no tie to break here. Ties between miners are resolved only
later, by the unchanged largest-remainder ``weights_u16`` (lowest UID first).

Callers decide eligibility before calling: the report part needs the day's
authenticated report outcome (``earns_reporting_bonus``), the forecast part a
seated identity (``earns_forecast_bonus``), and neither is ever awarded to an
owner UID. This module additionally refuses both parts while the door is shut.
"""

from __future__ import annotations

from collections.abc import Mapping

REWARD = "bonus-110-split-v1"

REPORT_POINTS = 10
FORECAST_MILLI_MAX = 100_000  # 100.000 points
MATURITY_SCALE = 10**6  # internal points precision; maturity 1.0
WIRE_PER_INTERNAL = 1000  # 1e6 internal -> 1e9 wire
WIRE_PER_MILLI = 10**6  # one milli-point on the 1e9 wire
POINT_WIRE = 10**9

MAX_REPORT_WIRE = REPORT_POINTS * POINT_WIRE
MAX_FORECAST_WIRE = FORECAST_MILLI_MAX * WIRE_PER_MILLI
MAX_BONUS_WIRE = MAX_REPORT_WIRE + MAX_FORECAST_WIRE  # 110 points
MAX_TOTAL_WIRE = 100 * POINT_WIRE + MAX_BONUS_WIRE  # 210 points
U64_MAX = 2**64 - 1
U16_MAX = 65_535


def _integer(value, name):
    # JSON-style rows carry decimal strings; bool is never an integer here.
    if type(value) is int:
        return value
    if type(value) is str and value.isascii() and value.isdigit() and (value == "0" or value[0] != "0"):
        return int(value)
    raise ValueError(f"invalid {name}")


def forecast_points(forecast_points_milli: Mapping[int, int] | None = None) -> dict[int, int]:
    """Validate the Slice 1/3 input boundary; ``None`` means no forecast scores.

    Keys are miner UIDs, values integer milli-points in ``0..100_000``. A
    value outside the range is refused rather than clamped, so a scoring bug
    upstream can never be silently turned into a payable amount.
    """
    if forecast_points_milli is None:
        return {}
    if not isinstance(forecast_points_milli, Mapping):
        raise ValueError("forecast points must be a uid -> milli-points mapping")
    checked = {}
    for uid, milli in forecast_points_milli.items():
        if type(uid) is not int or not 0 <= uid <= U16_MAX:
            raise ValueError("invalid forecast points uid")
        if type(milli) is not int or not 0 <= milli <= FORECAST_MILLI_MAX:
            raise ValueError("forecast points outside 0..100000 milli-points")
        checked[uid] = milli
    return dict(sorted(checked.items()))


def _debt(amount: int, missed: int) -> int:
    return amount if missed == 0 else amount // 2 if missed == 1 else 0


def _state(row):
    state = row.get("state")
    if state is None:
        raise ValueError("bonus-110-split-v1 requires points maturity/debt state")
    maturity = _integer(state.get("maturity"), "bonus maturity")
    missed = _integer(state.get("missed"), "bonus debt")
    if maturity > MATURITY_SCALE:
        raise ValueError("invalid bonus maturity/debt state")
    return maturity, missed


def report_part(row, awarded) -> int:
    """Wire amount of the report part: ``10 x maturity`` under the debt rule."""
    if not awarded or row.get("doorOpen") is not True:
        return 0
    maturity, missed = _state(row)
    return _debt(REPORT_POINTS * maturity, missed) * WIRE_PER_INTERNAL


def forecast_part(row, awarded, milli=0) -> int:
    """Wire amount of the forecast part: milli-points under the debt rule only."""
    if type(milli) is not int or not 0 <= milli <= FORECAST_MILLI_MAX:
        raise ValueError("forecast points outside 0..100000 milli-points")
    if not awarded or row.get("doorOpen") is not True:
        return 0
    _, missed = _state(row)
    return _debt(milli * WIRE_PER_MILLI, missed)


def split_bonus_pay(row, *, report_awarded, forecast_awarded, forecast_points_milli=0) -> int:
    """Ordinary pay plus both parts. An unawarded row returns its pay unchanged."""
    original = _integer(row["payWeightFp"], "raw pay amount")
    bonus = report_part(row, report_awarded) + forecast_part(row, forecast_awarded, forecast_points_milli)
    assert 0 <= bonus <= MAX_BONUS_WIRE
    total = original + bonus
    if total > U64_MAX:
        raise ValueError("bonus pay amount exceeds u64")
    return total
