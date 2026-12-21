"""Forecast collection: Day-0 commit lookup, Day-7 reveal, one resolved round.

Why call history and not the storage slot
-----------------------------------------
``Commitments.CommitmentOf`` holds one value per hotkey. A miner writes a new
forecast commit every day, so by Day 7 the Day-0 commit has been overwritten
seven times. The storage slot cannot answer "what did this miner commit on
Day 0". The decoded ``set_commitment`` *calls* can: every call stays in its
block. ``select_forecast`` therefore works on decoded calls and binds a commit
to its round by the round id inside the 79-byte envelope, not by recency.

Selection for one hotkey and one round
--------------------------------------
* Commit: the earliest successful, finalized ``noah-fct-c1`` envelope from
  this signer on the mining subnet that names this round id and whose
  inclusion block is in the commit window. A later commit never replaces it.
* Reveal: the earliest call from the same signer whose bytes hash to that
  commit and whose inclusion block is in ``[T, T + 7200)``. The window opens
  when the finalized head reaches the target block T and closes 7,200 blocks
  later by inclusion block number. Anything later is missing.

Statuses match ``forecast_score``: ``revealed``, ``missing``, ``late``,
``invalid``, ``never_committed``. Only ``revealed`` counts toward the
7-round rule; every other status pays 0 forecast points for the window.

Fail closed
-----------
``resolve_round`` reads through ``forecast_archive.ArchiveReader`` only. If any
required read is incomplete the round is void for everyone: not scored, no
points lost or gained (S0 B19). A failed read is never taken as an absent
commit or a zero share.

Read-only. No key, no signing, no submission. Shipping default: lane off.
"""

from __future__ import annotations

import json
import os
import re
from datetime import date, timedelta
from pathlib import Path

from .forecast_archive import ArchiveIncomplete
from .forecast_baselines import daily_hurdle, roll_forward
from .forecast_int_math import rhu, score_error
from .forecast_round import (
    BASELINE_VERSION, LEGACY_BASELINE_VERSION, inclusion_status, round_id, validate_round, window_state,
)
from .forecast_score import (
    SCORED_GROUPS, ForecastDay, day_error, day_void_reason, group_of, score_trailing_days,
)
from .forecast_truth import sample_block_numbers, truth_ppm
from .forecast_verification import (
    _bytes, call_problem, commit_status, commit_window, is_round_commit,
    verify_reveal,
)
from .backing.protocol.forecast_preimage import commitment_matches

RECORD_SCHEMA = "noah.forecast.resolved-round/1"
STATE_DIRECTORY = "forecast-state"
WINDOW_ROUNDS = 7
MAX_LOOKBACK_DAYS = 35
MAX_RECORD_BYTES = 8 * 1024 * 1024
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
MINER_STATUSES = ("revealed", "missing", "late", "invalid")


class RoundPending(Exception):
    """The reveal window has not closed (or the head is unknown). Try later."""


class ForecastStateRefused(ValueError):
    """Retained forecast state is absent, altered or inconsistent."""


def _order(call):
    return call["block_number"], call["extrinsic_index"]


def _position(call):
    return None if call is None else {"block_number": call["block_number"],
                                      "extrinsic_index": call["extrinsic_index"]}


def select_forecast(calls, *, hotkey_hex, document) -> dict:
    """Choose this signer's commit and reveal for this round from decoded calls."""
    validate_round(document)
    if type(hotkey_hex) is not str or _HEX64.fullmatch(hotkey_hex.lower()) is None:
        raise ValueError("hotkey")
    hotkey = hotkey_hex.lower()
    own = [call for call in calls if isinstance(call, dict) and call.get("signer") == hotkey]
    commits = sorted((call for call in own if is_round_commit(call, document)), key=_order)
    timely = [call for call in commits if commit_status(call["block_number"], document) == "on_time"]

    def result(status, reason, commit=None, reveal=None, ppm=None):
        return {"status": status, "reason": reason, "commit": commit, "reveal": reveal, "ppm": ppm,
                "diagnostics": {"round_commits": len(commits),
                                "later_commits": len([c for c in commits if c is not commit]),
                                "other_signers": len(calls) - len(own)}}

    if not timely:
        return result("never_committed", "commit_outside_window" if commits else "no_commit")
    chosen = timely[0]
    commit_raw = _bytes(chosen)
    matching = []
    for call in sorted((c for c in own if call_problem(c, document) is None), key=_order):
        if call is chosen or _order(call) <= _order(chosen):
            continue
        try:
            if commitment_matches(commit_raw, _bytes(call)):
                matching.append(call)
        except ValueError:
            continue
    timing = {id(call): inclusion_status(call["block_number"], document) for call in matching}
    on_time = [call for call in matching if timing[id(call)] == "on_time"]
    if on_time:
        # Every matching reveal has the same bytes, so the first decides.
        reveal = on_time[0]
        verdict = verify_reveal(document, chosen, reveal)
        if verdict["status"] == "VERIFIED":
            return result("revealed", "exact_match", chosen, reveal,
                          {int(netuid): value for netuid, value in verdict["ppm"].items()})
        return result("invalid", verdict["reason"], chosen, reveal)
    late = [call for call in matching if timing[id(call)] == "late"]
    if late:
        return result("late", "reveal_late", chosen, late[0])
    early = [call for call in matching if timing[id(call)] == "early"]
    return result("missing", "reveal_early" if early else "no_reveal", chosen, early[0] if early else None)


def _filled(ppm, eligible):
    return {netuid: ppm.get(netuid, 0) for netuid in eligible}


def group_errors(origin, prediction, truth) -> dict:
    """Mean error of each scored group, half-up, for display beside the day score."""
    sums = {name: 0 for name in SCORED_GROUPS}
    counts = {name: 0 for name in SCORED_GROUPS}
    for netuid, ppm in origin.items():
        name = group_of(ppm)
        if name in sums:
            sums[name] += score_error(prediction[netuid], truth[netuid])
            counts[name] += 1
    return {name: rhu(sums[name], counts[name]) for name in SCORED_GROUPS}


def _baselines(origin, roll, truth):
    carry_error = day_error(origin, origin, truth)
    roll_error = None if roll is None else day_error(origin, roll, truth)
    carry_groups = group_errors(origin, origin, truth)
    roll_groups = None if roll is None else group_errors(origin, roll, truth)
    return {"carry_micronats": carry_error, "roll_micronats": roll_error,
            "hurdle_micronats": daily_hurdle(carry_error, roll_error),
            "groups": {name: {"carry_micronats": carry_groups[name],
                              "roll_micronats": None if roll_groups is None else roll_groups[name]}
                       for name in SCORED_GROUPS}}


def _keys(mapping):
    return None if mapping is None else {str(netuid): value for netuid, value in sorted(mapping.items())}


def _ints(mapping):
    return {int(netuid): value for netuid, value in mapping.items()}


def _void(document, head, reason, reads, detail=None):
    return {"schema": RECORD_SCHEMA, "round": document, "round_id": round_id(document).hex(),
            "baseline_version": BASELINE_VERSION,
            "status": "void", "void_reason": reason, "void_detail": detail, "finalized_head": head,
            "target": None, "origin_ppm": None, "truth_ppm": None, "roll_ppm": None,
            "roll_reason": None, "baselines": None, "miners": {},
            "participation": {"committed": 0, "revealed": 0}, "reads": reads}


def resolve_round(reader, document) -> dict:
    """Read one closed round and return its record. Void if any read is incomplete."""
    validate_round(document)
    try:
        head = reader.finalized_head()
    except ArchiveIncomplete as error:
        raise RoundPending(str(error)) from None
    if window_state(head, document) != "closed":
        raise RoundPending("forecast reveal window is not closed at the finalized head")
    snapshot_block, target_block = document["block_number"], document["target_block"]
    eligible = document["eligible_netuids"]
    try:
        reference = reader.block_ref(snapshot_block)
        if reference["hash"] != document["block_hash"]:
            raise ArchiveIncomplete("forecast archive: snapshot block differs from the round document")
        target = reader.block_ref(target_block)
        opened, closed = commit_window(document)
        calls = reader.calls_between(opened, closed)
        calls += reader.calls_between(document["reveal_open_block"], document["reveal_close_block"])
        origin_samples = [reader.emission_sample(number) for number in sample_block_numbers(snapshot_block)]
        truth_samples = [reader.emission_sample(number) for number in sample_block_numbers(target_block)]
        snapshot = reader.baseline_snapshot(snapshot_block)
    except (ArchiveIncomplete, ValueError) as error:
        return _void(document, head, "incomplete_read", reader.stats(), str(error))

    def restricted(sample):
        return {netuid: sample[netuid] for netuid in eligible if netuid in sample}

    origin_result = truth_ppm([restricted(sample) for sample in origin_samples])
    if origin_result.status != "ok":
        return _void(document, head, "origin_" + origin_result.reason, reader.stats())
    origin = _filled(origin_result.ppm, eligible)
    if day_void_reason(origin):
        return _void(document, head, day_void_reason(origin), reader.stats())
    truth_result = truth_ppm([restricted(sample) for sample in truth_samples])
    if truth_result.status != "ok":
        return _void(document, head, "truth_" + truth_result.reason, reader.stats())
    truth = _filled(truth_result.ppm, eligible)

    rows = {netuid: {**row, "eligible": netuid in set(eligible)} for netuid, row in snapshot["subnets"].items()}
    roll, roll_reason = None, None
    if not set(eligible) <= set(rows):
        roll_reason = "snapshot_missing_subnet"
    else:
        try:
            rolled = roll_forward(rows, snapshot["rank"], snapshot["exponent"])
        except ValueError:
            rolled, roll_reason = None, "roll_not_computable"
        if rolled is not None:
            if rolled.available and set(rolled.ppm) == set(eligible):
                roll = dict(rolled.ppm)
            else:
                roll_reason = rolled.reason or "roll_subnet_mismatch"

    signers = sorted({call["signer"] for call in calls
                      if is_round_commit(call, document)
                      and commit_status(call["block_number"], document) == "on_time"})
    miners = {}
    for signer in signers:
        chosen = select_forecast(calls, hotkey_hex=signer, document=document)
        row = {"status": chosen["status"], "reason": chosen["reason"], "error_micronats": None,
               "ppm": None, "commit": _position(chosen["commit"]), "reveal": _position(chosen["reveal"])}
        if chosen["status"] == "revealed":
            row["ppm"] = [chosen["ppm"][netuid] for netuid in eligible]
            row["error_micronats"] = day_error(origin, chosen["ppm"], truth)
        miners[signer] = row
    record = {"schema": RECORD_SCHEMA, "round": document, "round_id": round_id(document).hex(),
              "baseline_version": BASELINE_VERSION,
              "status": "resolved", "void_reason": None, "void_detail": None, "finalized_head": head,
              "target": {"number": target_block, **target},
              "origin_ppm": _keys(origin), "truth_ppm": _keys(truth), "roll_ppm": _keys(roll),
              "roll_reason": roll_reason, "baselines": _baselines(origin, roll, truth), "miners": miners,
              "participation": {"committed": len(miners),
                                "revealed": sum(1 for row in miners.values() if row["status"] == "revealed")},
              "reads": reader.stats()}
    return validate_record(record)


RECORD_KEYS = frozenset({
    "schema", "round", "round_id", "status", "void_reason", "void_detail", "finalized_head", "target",
    "origin_ppm", "truth_ppm", "roll_ppm", "roll_reason", "baselines", "miners", "participation", "reads"})
VERSIONED_RECORD_KEYS = RECORD_KEYS | {"baseline_version"}


def _refuse(condition, message):
    if not condition:
        raise ForecastStateRefused("forecast state: " + message)


def validate_record(record) -> dict:
    """Shape check plus an offline recomputation of every score in the record."""
    _refuse(type(record) is dict and set(record) in (RECORD_KEYS, VERSIONED_RECORD_KEYS)
            and record["schema"] == RECORD_SCHEMA,
            "round record fields")
    try:
        document = record["round"]
        identity = round_id(document).hex()
    except ValueError as error:
        raise ForecastStateRefused(f"forecast state: {error}") from None
    # Signed open documents retain their original ID. Resolution, rather than
    # the document's date/version, chooses the current roll. Old retained
    # records have no resolution marker and keep their recorded baseline.
    _refuse((set(record) == VERSIONED_RECORD_KEYS and record["baseline_version"] == BASELINE_VERSION)
            or (set(record) == RECORD_KEYS and document["baseline_version"] == LEGACY_BASELINE_VERSION),
            "resolution baseline version")
    _refuse(record["round_id"] == identity, "round id differs from the document")
    head = record["finalized_head"]
    _refuse(type(head) is int and head >= document["reveal_close_block"], "round was recorded before it closed")
    miners, participation = record["miners"], record["participation"]
    _refuse(type(miners) is dict and type(participation) is dict
            and set(participation) == {"committed", "revealed"}, "round participation")
    if record["status"] == "void":
        _refuse(type(record["void_reason"]) is str and record["void_reason"]
                and all(record[key] is None for key in
                        ("target", "origin_ppm", "truth_ppm", "roll_ppm", "roll_reason", "baselines"))
                and miners == {} and participation == {"committed": 0, "revealed": 0}, "void round carries scores")
        return record
    _refuse(record["status"] == "resolved" and record["void_reason"] is None and record["void_detail"] is None,
            "round status")
    eligible = document["eligible_netuids"]
    target = record["target"]
    _refuse(type(target) is dict and set(target) == {"number", "hash", "timestamp_ms"}
            and target["number"] == document["target_block"]
            and type(target["hash"]) is str and _HEX64.fullmatch(target["hash"])
            and type(target["timestamp_ms"]) is int and target["timestamp_ms"] > 0, "target block")
    try:
        maps = {}
        for name in ("origin_ppm", "truth_ppm", "roll_ppm"):
            value = record[name]
            if value is None:
                _refuse(name == "roll_ppm", "missing share map")
                maps[name] = None
                continue
            _refuse(type(value) is dict and set(value) == {str(netuid) for netuid in eligible}, "share map subnets")
            maps[name] = _ints(value)
        origin, truth, roll = maps["origin_ppm"], maps["truth_ppm"], maps["roll_ppm"]
        _refuse((roll is None) == (record["roll_reason"] is not None), "roll baseline reason")
        _refuse(day_void_reason(origin) is None, "resolved round has an empty group")
        _refuse(record["baselines"] == _baselines(origin, roll, truth), "baselines do not recompute")
        revealed = 0
        for hotkey, row in miners.items():
            _refuse(type(hotkey) is str and _HEX64.fullmatch(hotkey) and type(row) is dict
                    and set(row) == {"status", "reason", "error_micronats", "ppm", "commit", "reveal"}
                    and row["status"] in MINER_STATUSES and type(row["commit"]) is dict, "miner row")
            if row["status"] == "revealed":
                revealed += 1
                _refuse(type(row["ppm"]) is list and len(row["ppm"]) == len(eligible), "revealed forecast")
                _refuse(row["error_micronats"] == day_error(origin, dict(zip(eligible, row["ppm"])), truth),
                        "miner error does not recompute")
            else:
                _refuse(row["ppm"] is None and row["error_micronats"] is None, "unrevealed row carries a score")
        _refuse(participation == {"committed": len(miners), "revealed": revealed}, "participation counts")
    except (TypeError, ValueError, KeyError) as error:
        if isinstance(error, ForecastStateRefused):
            raise
        raise ForecastStateRefused(f"forecast state: malformed round record ({type(error).__name__})") from None
    return record


def encoded_record(record) -> bytes:
    return (json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def round_path(directory, round_date) -> Path:
    _refuse(type(round_date) is str and date.fromisoformat(round_date).isoformat() == round_date, "round date")
    return Path(directory) / STATE_DIRECTORY / "rounds" / f"{round_date}.json"


def retain_round(directory, record) -> Path:
    """Write one round record once. A different record for the same date is refused."""
    validate_record(record)
    path = round_path(directory, record["round"]["round_date"])
    data = encoded_record(record)
    if path.exists() or path.is_symlink():
        _refuse(not path.is_symlink() and path.read_bytes() == data, "a different record exists for this round")
        return path
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with open(temporary, "xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()
    descriptor = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    return path


def load_round(directory, round_date):
    """The retained record for one date, validated, or ``None`` when absent."""
    path = round_path(directory, round_date)
    if not path.exists() and not path.is_symlink():
        return None
    _refuse(path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_RECORD_BYTES,
            "round record file")
    try:
        record = json.loads(path.read_bytes())
    except (ValueError, RecursionError):
        raise ForecastStateRefused("forecast state: round record is not JSON") from None
    validate_record(record)
    _refuse(record["round"]["round_date"] == round_date, "round record is filed under another date")
    return record


def retained_dates(directory) -> list[str]:
    folder = Path(directory) / STATE_DIRECTORY / "rounds"
    if not folder.is_dir():
        return []
    names = []
    for path in folder.iterdir():
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\.json", path.name):
            names.append(path.name[:-5])
    return sorted(names)


def trailing_records(directory, last_round_date, *, skipped_dates=None) -> list[dict]:
    """Records for the window ending at ``last_round_date``, oldest first.

    Walks back one calendar date at a time until 7 resolved rounds are found,
    the first retained round is passed, or 35 dates are read. Void rounds are
    kept in the list (the scorer skips them). A date without a retained record
    is skipped globally, with its date optionally recorded in skipped_dates.
    A present record must still verify before it enters the window.
    """
    dates = retained_dates(directory)
    if not dates or last_round_date < dates[0]:
        return []
    cursor = date.fromisoformat(last_round_date)
    first = date.fromisoformat(dates[0])
    records, resolved = [], 0
    for _ in range(MAX_LOOKBACK_DAYS):
        if cursor < first or resolved == WINDOW_ROUNDS:
            break
        stamp = cursor.isoformat()
        record = load_round(directory, stamp)
        if record is None:
            if skipped_dates is not None:
                skipped_dates.append(stamp)
        else:
            records.append(record)
            resolved += record["status"] == "resolved"
        cursor -= timedelta(days=1)
    return list(reversed(records))


def forecast_days(records) -> list[ForecastDay]:
    days = []
    for record in records:
        if record["status"] == "void":
            days.append(ForecastDay(True))
            continue
        days.append(ForecastDay(
            False, record["baselines"]["hurdle_micronats"],
            {hotkey: row["status"] for hotkey, row in record["miners"].items()},
            {hotkey: row["error_micronats"] for hotkey, row in record["miners"].items()
             if row["status"] == "revealed"}))
    return days


def score_records(records, miners):
    """The strict trailing-7 score over retained records (A2, B5, B9)."""
    return score_trailing_days(forecast_days(records), miners)
