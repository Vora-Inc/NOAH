"""Carry and spot-only roll-forward baselines, in integer ppm.

Carry repeats the origin-block truth. Roll-forward holds each eligible
subnet's spot price, clamped to 1.0, and applies the chain's burn, hill
gate, and enabled-subnet steps with exact fractions. One floor at the end
converts the share to ppm. The moving-price residual is not included.

``rank`` and ``exponent`` must be integers greater than or equal to 1.
Anything else, including a bool or a float, makes the roll baseline
unavailable. The daily hurdle is then the carry error alone.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from .forecast_int_math import MICRO, PPM_MAX

ONE = 10**9
BURN_SCALE = 2**32


@dataclass(frozen=True)
class RollBaseline:
    available: bool
    ppm: dict[int, int] | None
    reason: str | None


@dataclass(frozen=True)
class BaselinePair:
    carry_ppm: dict[int, int]
    roll_ppm: dict[int, int] | None
    roll_available: bool
    roll_reason: str | None


def _ppm_map(origin_ppm) -> dict[int, int]:
    if not isinstance(origin_ppm, dict):
        raise ValueError("origin ppm")
    checked = {}
    for netuid, ppm in origin_ppm.items():
        if type(netuid) is not int or not 1 <= netuid <= 65535:
            raise ValueError("origin netuid")
        if type(ppm) is not int or not 0 <= ppm <= PPM_MAX:
            raise ValueError("origin ppm")
        checked[netuid] = ppm
    return checked


def carry_baseline(origin_ppm) -> dict[int, int]:
    """No-change baseline: the origin truth, in integer ppm."""
    return _ppm_map(origin_ppm)


def _gate_supported(rank, exponent) -> bool:
    return type(rank) is int and rank >= 1 and type(exponent) is int and exponent >= 1


def _subnet_rows(subnets) -> dict[int, dict]:
    if not isinstance(subnets, dict):
        raise ValueError("subnet snapshot")
    rows = {}
    for netuid, row in subnets.items():
        if type(netuid) is not int or not 0 <= netuid <= 65535:
            raise ValueError("subnet id")
        if not isinstance(row, dict):
            raise ValueError("subnet row")
        spot = row.get("spot")
        burn = row.get("burn")
        enabled = row.get("enabled")
        eligible = row.get("eligible")
        if type(spot) is not int or spot < 0 or type(burn) is not int or burn < 0:
            raise ValueError("spot or burn")
        if type(enabled) is not bool or type(eligible) is not bool:
            raise ValueError("enabled or eligible flag")
        rows[netuid] = {"spot": spot, "burn": burn, "enabled": enabled, "eligible": eligible}
    return rows


def roll_forward(subnets, rank, exponent) -> RollBaseline:
    """Spot-only mechanical roll-forward. Non-integer gate parameters do not raise."""
    if not _gate_supported(rank, exponent):
        return RollBaseline(False, None, "non_integer_gate")
    rows = _subnet_rows(subnets)
    nets = [netuid for netuid, row in rows.items() if row["eligible"] and netuid != 0]
    price = {netuid: min(rows[netuid]["spot"], ONE) for netuid in nets}
    total = sum(price.values())
    if total == 0:
        return RollBaseline(True, {netuid: 0 for netuid in nets}, None)
    share = {netuid: Fraction(price[netuid], total) for netuid in nets}
    weighted = {
        netuid: share[netuid] * Fraction(BURN_SCALE - min(rows[netuid]["burn"], BURN_SCALE), BURN_SCALE)
        for netuid in nets
    }
    weight_total = sum(weighted.values())
    weighted = (
        {netuid: value / weight_total for netuid, value in weighted.items()} if weight_total > 0 else share
    )
    positive = sorted((value for value in weighted.values() if value > 0), reverse=True)
    if not positive:
        theta = Fraction(0)
    elif len(positive) >= rank:
        theta = positive[rank - 1]
    else:
        theta = positive[-1]
    if theta > 0:
        gated = {}
        for netuid, value in weighted.items():
            if value > 0:
                gated[netuid] = value ** (exponent + 1) / (value**exponent + theta**exponent)
            else:
                gated[netuid] = Fraction(0)
        gated_total = sum(gated.values())
        weighted = (
            {netuid: value / gated_total for netuid, value in gated.items()} if gated_total > 0 else weighted
        )
    if any(not rows[netuid]["enabled"] for netuid in nets):
        enabled_total = sum(value for netuid, value in weighted.items() if rows[netuid]["enabled"])
        weighted = {
            netuid: (value / enabled_total if rows[netuid]["enabled"] and enabled_total > 0 else Fraction(0))
            for netuid, value in weighted.items()
        }
    ppm = {}
    for netuid, value in weighted.items():
        if value < 0:
            raise ValueError("negative roll share")
        whole = (MICRO * value.numerator) // value.denominator
        if whole > PPM_MAX:
            raise ValueError("roll ppm")
        ppm[netuid] = whole
    return RollBaseline(True, ppm, None)


def baseline_pair(origin_ppm, subnets, rank, exponent) -> BaselinePair:
    carry = carry_baseline(origin_ppm)
    roll = roll_forward(subnets, rank, exponent)
    return BaselinePair(carry, roll.ppm, roll.available, roll.reason)


def daily_hurdle(carry_error: int, roll_error: int | None) -> int:
    """``min(carry, roll)``. A missing roll leaves the carry error as the hurdle."""
    if type(carry_error) is not int or carry_error < 0:
        raise ValueError("carry error")
    if roll_error is None:
        return carry_error
    if type(roll_error) is not int or roll_error < 0:
        raise ValueError("roll error")
    return min(carry_error, roll_error)
