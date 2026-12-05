"""Three-group forecast score and the trailing 7-day points rule.

Groups come from the origin-block 20-sample share: large at or above 10,000
ppm, mid from 1,000 up to but not including 10,000, near-cutoff from 100 up
to but not including 1,000. The tail, below 100 ppm, is submitted and not
scored. If any scored group is empty, the day is void for everyone.

A day score is the equal average of the three group means. Per-forecast
errors stay exact until one round-half-up. The 7-day means do the same.

Points need a valid reveal on all 7 most recent resolved rounds. A missing,
late, invalid, or never-committed day zeroes that miner. Fewer than 7
resolved rounds zeroes everyone with reason ``insufficient_history``. A void
day is skipped and is not a missing reveal.

``points_milli = floor(100_000 * edge / max(best_edge, 50_000))`` over
eligible miners only. ``edge == 0`` yields 0. This module does not pay anyone
and does not read ordinary V2.1 scorers.
"""

from __future__ import annotations

from dataclasses import dataclass

from .forecast_baselines import daily_hurdle
from .forecast_int_math import PPM_MAX, equal_group_mean, rhu, score_error

LARGE_MIN_PPM = 10_000
MID_MIN_PPM = 1_000
NEAR_MIN_PPM = 100
SCORED_GROUPS = ("large", "mid", "near")
WINDOW_ROUNDS = 7
BEST_EDGE_FLOOR = 50_000
POINTS_NUMERATOR = 100_000
REVEAL_STATUSES = frozenset({"revealed", "missing", "late", "invalid", "never_committed"})


def group_of(origin_ppm: int) -> str:
    if type(origin_ppm) is not int or not 0 <= origin_ppm <= PPM_MAX:
        raise ValueError("origin ppm")
    if origin_ppm >= LARGE_MIN_PPM:
        return "large"
    if origin_ppm >= MID_MIN_PPM:
        return "mid"
    if origin_ppm >= NEAR_MIN_PPM:
        return "near"
    return "tail"


def _ppm_map(values, label: str) -> dict[int, int]:
    if not isinstance(values, dict):
        raise ValueError(label)
    checked = {}
    for netuid, ppm in values.items():
        if type(netuid) is not int or not 1 <= netuid <= 65535:
            raise ValueError(label)
        if type(ppm) is not int or not 0 <= ppm <= PPM_MAX:
            raise ValueError(label)
        checked[netuid] = ppm
    return checked


def day_void_reason(origin_ppm) -> str | None:
    """``empty_group`` when large, mid, or near-cutoff has no subnet."""
    origin = _ppm_map(origin_ppm, "origin ppm")
    counts = {name: 0 for name in SCORED_GROUPS}
    for ppm in origin.values():
        name = group_of(ppm)
        if name in counts:
            counts[name] += 1
    if any(counts[name] == 0 for name in SCORED_GROUPS):
        return "empty_group"
    return None


def day_error(origin_ppm, prediction_ppm, truth_ppm) -> int:
    """Micronat day score. The tail must be present and does not enter the mean."""
    origin = _ppm_map(origin_ppm, "origin ppm")
    prediction = _ppm_map(prediction_ppm, "prediction ppm")
    truth = _ppm_map(truth_ppm, "truth ppm")
    if set(origin) != set(prediction) or set(origin) != set(truth):
        raise ValueError("subnet list mismatch")
    if day_void_reason(origin):
        raise ValueError("void day")
    sums = {name: 0 for name in SCORED_GROUPS}
    counts = {name: 0 for name in SCORED_GROUPS}
    for netuid, ppm in origin.items():
        name = group_of(ppm)
        if name not in sums:
            continue
        sums[name] += score_error(prediction[netuid], truth[netuid])
        counts[name] += 1
    return equal_group_mean([sums[name] for name in SCORED_GROUPS], [counts[name] for name in SCORED_GROUPS])


@dataclass(frozen=True)
class MinerInput:
    miner_id: str
    eligible: bool


@dataclass(frozen=True)
class ResolvedRound:
    hurdle_micronats: int
    reveal_status: dict
    error_micronats: dict


@dataclass(frozen=True)
class ForecastDay:
    void: bool
    hurdle_micronats: int | None = None
    reveal_status: dict | None = None
    error_micronats: dict | None = None


@dataclass(frozen=True)
class MinerScore:
    miner_id: str
    eligible: bool
    status: str
    error_7d_micronats: int | None
    edge_micronats: int | None
    points_milli: int


@dataclass(frozen=True)
class WindowScore:
    status: str
    resolved_rounds: int
    hurdle_7d_micronats: int | None
    best_edge_micronats: int | None
    miners: tuple[MinerScore, ...]


def _miner_inputs(miners) -> tuple[MinerInput, ...]:
    if isinstance(miners, (str, bytes)) or not isinstance(miners, (list, tuple)):
        raise ValueError("miners")
    seen = set()
    checked = []
    for miner in miners:
        if not isinstance(miner, MinerInput) or type(miner.miner_id) is not str or not miner.miner_id:
            raise ValueError("miner")
        if type(miner.eligible) is not bool:
            raise ValueError("miner eligibility")
        if miner.miner_id in seen:
            raise ValueError("duplicate miner")
        seen.add(miner.miner_id)
        checked.append(miner)
    return tuple(checked)


def _round(value: ResolvedRound) -> tuple[int, dict, dict]:
    if not isinstance(value, ResolvedRound):
        raise ValueError("resolved round")
    if type(value.hurdle_micronats) is not int or value.hurdle_micronats < 0:
        raise ValueError("hurdle")
    if not isinstance(value.reveal_status, dict) or not isinstance(value.error_micronats, dict):
        raise ValueError("reveal maps")
    statuses = {}
    errors = {}
    for miner_id, status in value.reveal_status.items():
        if type(miner_id) is not str or status not in REVEAL_STATUSES:
            raise ValueError("reveal status")
        statuses[miner_id] = status
        if status == "revealed":
            error = value.error_micronats.get(miner_id)
            if type(error) is not int or error < 0:
                raise ValueError("reveal error")
            errors[miner_id] = error
        elif miner_id in value.error_micronats:
            raise ValueError("error on an unrevealed day")
    return value.hurdle_micronats, statuses, errors


def _points(edge: int, best_edge: int) -> int:
    if edge == 0:
        return 0
    return (POINTS_NUMERATOR * edge) // max(best_edge, BEST_EDGE_FLOOR)


def _zero_miners(miners: tuple[MinerInput, ...], status: str) -> tuple[MinerScore, ...]:
    return tuple(
        MinerScore(miner.miner_id, miner.eligible, status, None, None, 0) for miner in miners
    )


def score_window(rounds, miners) -> WindowScore:
    """Score the latest 7 resolved rounds. Shorter history pays nothing."""
    if isinstance(rounds, (str, bytes)) or not isinstance(rounds, (list, tuple)):
        raise ValueError("rounds")
    people = _miner_inputs(miners)
    prepared = [_round(item) for item in rounds]
    if len(prepared) < WINDOW_ROUNDS:
        return WindowScore("insufficient_history", len(prepared), None, None, _zero_miners(people, "insufficient_history"))
    window = prepared[-WINDOW_ROUNDS:]
    hurdles = [item[0] for item in window]
    hurdle_7d = rhu(sum(hurdles), WINDOW_ROUNDS)
    scored = []
    results = []
    for miner in people:
        if not miner.eligible:
            results.append(MinerScore(miner.miner_id, False, "ineligible", None, None, 0))
            continue
        statuses = [item[1].get(miner.miner_id, "never_committed") for item in window]
        if any(status != "revealed" for status in statuses):
            results.append(MinerScore(miner.miner_id, True, "withheld_missing_reveal", None, None, 0))
            continue
        errors = [item[2][miner.miner_id] for item in window]
        error_7d = rhu(sum(errors), WINDOW_ROUNDS)
        edge = max(0, hurdle_7d - error_7d)
        scored.append((miner, error_7d, edge))
    best = max((edge for _, _, edge in scored), default=None)
    scored_rows = {
        miner.miner_id: MinerScore(
            miner.miner_id,
            True,
            "scored",
            error_7d,
            edge,
            0 if best is None else _points(edge, best),
        )
        for miner, error_7d, edge in scored
    }
    ordered = []
    for miner in people:
        if miner.miner_id in scored_rows:
            ordered.append(scored_rows[miner.miner_id])
        else:
            ordered.append(next(row for row in results if row.miner_id == miner.miner_id))
    return WindowScore("ready", WINDOW_ROUNDS, hurdle_7d, best, tuple(ordered))


def score_trailing_days(days, miners) -> WindowScore:
    """Drop void days, then apply the 7-resolved-round rule."""
    if isinstance(days, (str, bytes)) or not isinstance(days, (list, tuple)):
        raise ValueError("days")
    resolved = []
    for day in days:
        if not isinstance(day, ForecastDay):
            raise ValueError("day")
        if day.void:
            if day.hurdle_micronats is not None:
                raise ValueError("void day has a hurdle")
            continue
        resolved.append(
            ResolvedRound(
                day.hurdle_micronats,
                {} if day.reveal_status is None else day.reveal_status,
                {} if day.error_micronats is None else day.error_micronats,
            )
        )
    return score_window(resolved, miners)


def hurdle_error(carry_error: int, roll_error: int | None) -> int:
    """Daily hurdle in micronats. Kept next to the score so callers share one rule."""
    return daily_hurdle(carry_error, roll_error)
