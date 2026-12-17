"""Policy /8 daily forecast commits: who sent an on-time commit for one UTC day's round.

The V2.3 daily requirement asks every scored seat for an on-time forecast commit
on each UTC day. This module keeps one record per round date under
``forecast-state/daily-commits/<YYYY-MM-DD>.json``, written once:

``round``
    A round document was accepted for that date. ``hotkeys`` lists every signer
    with a successful, finalized ``noah-fct-c1`` commit on the mining subnet that
    names that round's id, inside the round's own commit window and included no
    later than ``last_block``: the last block whose timestamp is inside that UTC
    date. Only whether a commit was sent counts. Reveals and forecast content are
    not read here, and the round's own commit window and reward are unchanged.
``no_round``
    No round document had been accepted for that date when the validator first
    scored the day. The forecast part of the requirement is skipped for everyone.

The forecast cycle writes ``round`` records once the date has ended at the
finalized head; an incomplete read is retried, never recorded. The validator's
day read writes ``no_round`` records. A retained record is final either way.

No key. Chain reads go through ``ArchiveReader`` only.
"""

from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .forecast_collector import STATE_DIRECTORY, ForecastStateRefused, RoundPending
from .forecast_round import round_id, validate_round
from .forecast_verification import commit_status, is_round_commit

SCHEMA = "noah.forecast.daily-commits/1"
DAILY = f"{STATE_DIRECTORY}/daily-commits"
MAX_DAILY_BYTES = 4 * 1024 * 1024
SEARCH_STEP_BLOCKS = 7_200
KEYS = frozenset({"schema", "round_date", "genesis_hash", "mining_netuid", "status", "round", "round_id",
                  "last_block", "hotkeys"})
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")


def _refuse(condition, message):
    if not condition:
        raise ForecastStateRefused("forecast state: " + message)


def _date(value):
    _refuse(type(value) is str and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) is not None,
            "daily commit date")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise ForecastStateRefused("forecast state: daily commit date") from None
    _refuse(parsed.isoformat() == value, "daily commit date")
    return parsed


def date_end_ms(round_date) -> int:
    """00:00:00 UTC on the day after ``round_date``, in milliseconds."""
    following = _date(round_date) + timedelta(days=1)
    return int(datetime(following.year, following.month, following.day, tzinfo=timezone.utc).timestamp()) * 1000


def validate_daily(record) -> dict:
    """Shape check of one daily commit record. Raises ``ForecastStateRefused``."""
    _refuse(type(record) is dict and set(record) == KEYS and record["schema"] == SCHEMA, "daily commit fields")
    _date(record["round_date"])
    _refuse(type(record["genesis_hash"]) is str and _HEX64.fullmatch(record["genesis_hash"]) is not None
            and type(record["mining_netuid"]) is int and 1 <= record["mining_netuid"] <= 65535,
            "daily commit chain")
    hotkeys = record["hotkeys"]
    _refuse(type(hotkeys) is list and all(type(h) is str and _HEX64.fullmatch(h) for h in hotkeys)
            and hotkeys == sorted(set(hotkeys)), "daily commit hotkeys")
    if record["status"] == "no_round":
        _refuse(record["round"] is None and record["round_id"] is None and record["last_block"] is None
                and hotkeys == [], "a no-round record carries a round")
        return record
    _refuse(record["status"] == "round", "daily commit status")
    document = record["round"]
    try:
        identity = round_id(document).hex()
    except ValueError as error:
        raise ForecastStateRefused(f"forecast state: {error}") from None
    _refuse(document["round_date"] == record["round_date"]
            and document["genesis_hash"] == record["genesis_hash"]
            and document["mining_netuid"] == record["mining_netuid"]
            and record["round_id"] == identity, "daily commit round differs")
    last = record["last_block"]
    _refuse(type(last) is int and document["block_number"] <= last, "daily commit last block")
    return record


def no_round(round_date, *, genesis_hash, mining_netuid) -> dict:
    return validate_daily({"schema": SCHEMA, "round_date": round_date,
                           "genesis_hash": genesis_hash.removeprefix("0x"), "mining_netuid": mining_netuid,
                           "status": "no_round", "round": None, "round_id": None, "last_block": None,
                           "hotkeys": []})


def day_last_block(reader, document) -> int:
    """The last block whose timestamp is inside the round's UTC date.

    Raises ``RoundPending`` until a finalized block from the next date exists.
    """
    validate_round(document)
    end = date_end_ms(document["round_date"])
    low = document["block_number"]  # validate_round: inside the round's date
    head = reader.finalized_head()
    high = low
    while True:
        high = min(high + SEARCH_STEP_BLOCKS, head)
        if high > low and reader.block_ref(high)["timestamp_ms"] >= end:
            break
        if high >= head:
            raise RoundPending("the round's UTC date has not ended at the finalized head")
        low = high
    # ts(low) < end <= ts(high); block timestamps never decrease.
    while high - low > 1:
        middle = (low + high) // 2
        if reader.block_ref(middle)["timestamp_ms"] >= end:
            high = middle
        else:
            low = middle
    return low


def collect(reader, document) -> dict:
    """The ``round`` record for one accepted round document. Read-only."""
    validate_round(document)
    last = day_last_block(reader, document)
    calls = reader.calls_between(document["block_number"], last + 1)
    hotkeys = sorted({call["signer"] for call in calls
                      if is_round_commit(call, document)
                      and call["block_number"] <= last
                      and commit_status(call["block_number"], document) == "on_time"})
    return validate_daily({"schema": SCHEMA, "round_date": document["round_date"],
                           "genesis_hash": document["genesis_hash"], "mining_netuid": document["mining_netuid"],
                           "status": "round", "round": document, "round_id": round_id(document).hex(),
                           "last_block": last, "hotkeys": hotkeys})


def encoded(record) -> bytes:
    return (json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def path_for(directory, round_date) -> Path:
    _date(round_date)
    return Path(directory) / DAILY / f"{round_date}.json"


def retain(directory, record) -> dict:
    """Write one record once and return it. A different record for the date is refused."""
    validate_daily(record)
    path = path_for(directory, record["round_date"])
    data = encoded(record)
    if path.exists() or path.is_symlink():
        _refuse(not path.is_symlink() and path.read_bytes() == data, "a different daily commit record exists")
        return record
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with open(temporary, "xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temporary, path)
    except FileExistsError:
        # Another writer won the race; its record is the one kept.
        _refuse(path.read_bytes() == data, "a different daily commit record exists")
    finally:
        if temporary.exists():
            temporary.unlink()
    descriptor = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    return record


def load(directory, round_date):
    """The retained record for one date, validated, or ``None`` when absent."""
    path = path_for(directory, round_date)
    if not path.exists() and not path.is_symlink():
        return None
    _refuse(path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_DAILY_BYTES,
            "daily commit file")
    data = path.read_bytes()
    try:
        record = json.loads(data)
    except (ValueError, RecursionError):
        raise ForecastStateRefused("forecast state: daily commit record is not JSON") from None
    validate_daily(record)
    _refuse(encoded(record) == data, "daily commit record is not canonical")
    _refuse(record["round_date"] == round_date, "daily commit record is filed under another date")
    return record


# Refusal reason when a round document meets a saved "no round" record for its
# date. The saved record is final for scoring; the operator's monitor reports
# this reason from the cycle status.
NO_ROUND_CONFLICT = "no_round_already_recorded"


def collect_pending(directory, dates, make_reader, *, document_for, expired=lambda: False) -> dict:
    """Record every accepted round date in ``dates`` that has no daily record yet.

    A date whose saved record is "no round" (written by scoring after its
    deadline) is refused on every cycle, never silently skipped.
    """
    from .forecast_archive import ArchiveIncomplete

    result = {"recorded": [], "pending": [], "refused": []}
    for round_date in dates:
        try:
            saved = load(directory, round_date)
            if saved is not None:
                if saved["status"] == "no_round":
                    result["refused"].append({"round_date": round_date, "reason": NO_ROUND_CONFLICT})
                continue
            document = document_for(round_date)
        except ForecastStateRefused as error:
            result["refused"].append({"round_date": round_date, "reason": str(error)})
            continue
        if expired():
            result["pending"].append({"round_date": round_date, "reason": "cycle_time_used_up"})
            continue
        try:
            record = collect(make_reader(), document)
        except (RoundPending, ArchiveIncomplete) as error:
            # Never recorded as "no commit": the next cycle reads it again.
            result["pending"].append({"round_date": round_date, "reason": str(error)})
            continue
        try:
            retain(directory, record)
        except ForecastStateRefused as error:
            result["refused"].append({"round_date": round_date, "reason": str(error)})
            continue
        result["recorded"].append({"round_date": round_date, "hotkeys": len(record["hotkeys"])})
    return result
