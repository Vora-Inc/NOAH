"""Forecast points for one scoring day, from retained and re-verified rounds.

This is the source behind ``report_runtime.forecast_points_for``. It is
attached only when ``NOAH_FORECAST_LANE_ENABLED`` is true, and asked only on a
``bonus-110-split-v1`` day. Shipping default: off, so nothing here runs.

It reads no chain. The forecast collector (``reports.forecast_collector``)
resolves each round once and retains a record under
``<record dir>/forecast-state/rounds/<round date>.json``. Here every record in
the window is loaded, its scores are recomputed, and the strict trailing
7-resolved-round rule is applied:

* A round with date R has its target 7 days later and its reveal window
  closes one day after that. So scoring day D can use rounds dated D - 8 or
  earlier. The first paid day is day 14 of the lane (S0 B7).
* A miner needs a valid reveal in every one of those 7 rounds. One missing,
  late, invalid or never-committed round gives 0 for the window (A2, B5).
* Void rounds and dates with no retained round are skipped for everyone.
* ``best_edge`` is taken only over bonus-eligible miners: a scored, non-owner
  seat with an open door (B8, B9).
* Policy /8: a seat whose current registration day is on or after the
  maintenance deposit day has no forecast history before that day. Its rows in
  rounds dated before its registration day are ignored, so it is scored as
  never having committed to them. A seat registered before the maintenance day
  keeps its history.

Fail closed: if a present record is altered or does not recompute, no miner gets forecast points for the day. The reason is kept on
``adapter.forecast_points_status`` for the operator; payment of the ordinary
allocation and of the report part is not blocked.
"""

from datetime import datetime, timedelta, timezone

from ..chain.ss58 import public_key_of
from .calculation_record import artifact, verify

RESOLUTION_LAG_DAYS = 8


def configure(adapter, settings):
    """Attach the provider only when the lane is switched on."""
    enabled = getattr(settings, "forecast_lane_enabled", False) is True
    adapter.forecast_lane_enabled = enabled
    adapter.forecast_points_status = None
    if enabled:
        adapter.forecast_points_provider = lambda day: points_for_adapter(adapter, day)
    elif hasattr(adapter, "forecast_points_provider"):
        del adapter.forecast_points_provider


def last_round_date(day_anchor_ts, day):
    """Latest round date whose reveal window has closed by the end of ``day``."""
    scoring_date = datetime.fromtimestamp(day_anchor_ts + day * 86400, timezone.utc).date()
    return (scoring_date - timedelta(days=RESOLUTION_LAG_DAYS)).isoformat()


def roster_from_score(score, fixture_hotkeys, owner_uids):
    """Seated rows of the day's calculation as ``(uid, hotkey hex, bonus-eligible)``."""
    owners = set(owner_uids)
    rows = []
    for row in score["miners"]:
        uid = row.get("uid")
        if uid is None:
            continue
        hotkey = fixture_hotkeys.get(uid, fixture_hotkeys.get(str(uid)))
        if hotkey is None:
            continue
        rows.append((uid, public_key_of(hotkey).hex(), row.get("doorOpen") is True and uid not in owners))
    return rows


def day_date(day_anchor_ts, day):
    """The UTC calendar date of scoring day ``day``; a round with this date belongs to it."""
    return datetime.fromtimestamp(day_anchor_ts + day * 86400, timezone.utc).date().isoformat()


def history_starts(fixture, day):
    """``{uid: first scoring day of forecast history}`` for seats that restart under policy /8.

    Read from the day's own calculation fixture. Only a current registration
    day on or after the maintenance deposit day restarts history; every other
    seat keeps its full history and is left out. Raises ValueError if the
    fields are malformed or only one of them is present.
    """
    from ..points import onboarding
    maintenance = fixture.get(onboarding.MAINTENANCE_FIELD)
    registrations = fixture.get(onboarding.REGISTRATION_FIELD)
    if maintenance is None and registrations is None:
        return {}
    if maintenance is None or registrations is None:
        raise ValueError("registration days need the maintenance deposit day")
    onboarding.validate_switch_day(maintenance)
    live = [row["uid"] for row in fixture["miners"] if row.get("uid") is not None]
    days = onboarding.validate_registration_days(registrations, live, day)
    return {uid: start for uid, start in days.items()
            if onboarding.registration_start(maintenance, start) is not None}


def drop_before_registration(days, round_dates, hotkey_starts):
    """Remove each restarted hotkey's rows from rounds dated before its start date."""
    from ..reports.forecast_score import ForecastDay
    result = []
    for item, round_date in zip(days, round_dates):
        gone = {hotkey for hotkey, start in hotkey_starts.items() if round_date < start}
        if item.void or not gone:
            result.append(item)
            continue
        result.append(ForecastDay(
            False, item.hurdle_micronats,
            {h: s for h, s in item.reveal_status.items() if h not in gone},
            {h: e for h, e in item.error_micronats.items() if h not in gone}))
    return result


def points_for_day(directory, *, day, day_anchor_ts, roster, history_start=None):
    """``({uid: points_milli > 0}, status)`` for one scoring day. Never raises on bad state.

    ``history_start`` maps a uid to the scoring day its forecast history starts
    (policy /8 re-registration); rounds dated before it are ignored for that seat.
    """
    from ..reports.forecast_collector import ForecastStateRefused, forecast_days, trailing_records
    from ..reports.forecast_score import MinerInput, score_trailing_days
    last = last_round_date(day_anchor_ts, day)
    status = {"schema": "noah.forecast.points-status/1", "day": day, "last_round_date": last}
    hotkeys = [hotkey for _uid, hotkey, _eligible in roster]
    if len(set(hotkeys)) != len(hotkeys) or len({uid for uid, _h, _e in roster}) != len(roster):
        return {}, {**status, "result": "refused", "reason": "roster identity is ambiguous"}
    skipped = []
    try:
        records = trailing_records(directory, last, skipped_dates=skipped)
        days = forecast_days(records)
        if history_start:
            hotkey_starts = {hotkey: day_date(day_anchor_ts, history_start[uid])
                             for uid, hotkey, _eligible in roster if uid in history_start}
            days = drop_before_registration(
                days, [record["round"]["round_date"] for record in records], hotkey_starts)
        window = score_trailing_days(days, [MinerInput(hotkey, eligible) for _uid, hotkey, eligible in roster])
    except (ForecastStateRefused, ValueError, OSError) as error:
        return {}, {**status, "result": "refused", "reason": str(error)}
    status.update(result=window.status, resolved_rounds=window.resolved_rounds,
                  round_dates=[record["round"]["round_date"] for record in records],
                  skipped_round_dates=sorted(skipped),
                  best_edge_micronats=window.best_edge_micronats)
    if window.status != "ready":
        return {}, status
    uid_of = {hotkey: uid for uid, hotkey, _eligible in roster}
    points = {uid_of[row.miner_id]: row.points_milli for row in window.miners
              if row.status == "scored" and row.points_milli > 0}
    return points, status


def points_for_adapter(adapter, day):
    """The provider: this day's calculation gives the roster; retained rounds give the score."""
    root = adapter._submitted_record_dir
    manifest = verify(root, adapter._calculation_reference)
    if manifest["day"] != day:
        adapter.forecast_points_status = {"schema": "noah.forecast.points-status/1", "day": day,
                                          "result": "refused", "reason": "calculation is for another day"}
        return None
    score = artifact(root, manifest, "agreed_score")
    from ..chain.sources import Refusal
    try:
        roster = roster_from_score(score, adapter.fixture_hotkeys(manifest["height"]), adapter.owner_uids())
    except (Refusal, KeyError, TypeError, ValueError) as error:
        adapter.forecast_points_status = {"schema": "noah.forecast.points-status/1", "day": day,
                                          "result": "refused", "reason": f"roster unavailable ({type(error).__name__})"}
        return None
    try:
        history_start = history_starts(artifact(root, manifest, "fixture"), day)
    except (KeyError, TypeError, ValueError) as error:
        adapter.forecast_points_status = {"schema": "noah.forecast.points-status/1", "day": day,
                                          "result": "refused",
                                          "reason": f"registration days unavailable ({type(error).__name__})"}
        return None
    points, status = points_for_day(root, day=day, day_anchor_ts=adapter.day_anchor_ts, roster=roster,
                                    history_start=history_start)
    adapter.forecast_points_status = status
    return points or None
