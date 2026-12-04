"""Recount file for the NOAH (SN82) holder vote (slice 4).

One JSON file holding everything needed to rerun the count: the proposal,
the snapshot references, the per-wallet weights, the current votes, and the
result. Check one with:

    python3 -m noah_vote.recount < path/to/recount.json

Exit status 0 = the rerun matches, 1 = mismatch, 2 = the file is unreadable.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping, Sequence

from .proposal import CHOICE, ProposalError, parse_number, parse_proposal, strict_key
import datetime as dt

from .snapshot import CloseLocks, Snapshot, SnapshotError, read_json, read_json_text
from .tally import TallyInputError, TallyResult, WeightRow, tally
from .votes import KIND_ABSTAIN, KIND_NUMBER, KIND_OPTION, Vote, VoteCount

RECOUNT_FORMAT = "noah-holder-vote/recount/v2"
INPUT_KEYS = ("proposal", "snapshots", "weights", "votes")
# Non-negative plain decimal, applied with fullmatch().
_DEC_RE = re.compile(r"(0|[1-9][0-9]*)(\.[0-9]+)?", re.ASCII)
MAX_SIGNIFICANT_DIGITS = 28  # slice 1 weights never carry more
_DAY_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", re.ASCII)
_HASH_RE = re.compile(r"0x[0-9a-f]{64}", re.ASCII)
# The open snapshot is the daily snapshot of the UTC day that contains the
# proposal's open_block: that day's first block at or after 00:00 UTC. So it is
# at or before the open block, and at most 7,200 blocks before it: a UTC day is
# 86,400 s, which holds at most 7,200 twelve-second block slots, and both blocks
# are in that day. When the file records the open block's own time
# (snapshots.open_block), its UTC day must be the open snapshot's day.
MAX_OPEN_SNAPSHOT_AGE_BLOCKS = 7_200


class RecountError(ValueError):
    """A recount file cannot be read or does not fit together."""


# --------------------------------------------------------------------------
# helpers


def dec(d: Decimal) -> str:
    """Decimal as a plain string, never in exponent form."""
    return format(d, "f")


def _parse_dec(value: Any, where: str) -> Decimal:
    """A weight: non-negative, canonical (exactly as dec() writes it), and at
    most 28 significant digits so that tally sums stay exact."""
    if not isinstance(value, str) or len(value) > 120 or not _DEC_RE.fullmatch(value):
        raise RecountError(f"{where}: expected a plain non-negative decimal string,"
                           f" got {value!r}")
    d = Decimal(value)
    if dec(d) != value:
        raise RecountError(f"{where}: not in canonical form: {value!r}")
    if len(value.replace(".", "").lstrip("0")) > MAX_SIGNIFICANT_DIGITS:
        raise RecountError(f"{where}: more than {MAX_SIGNIFICANT_DIGITS} significant digits")
    return d


def _require(obj: Any, fields: Sequence[str], where: str) -> None:
    if not isinstance(obj, dict):
        raise RecountError(f"{where}: expected a JSON object")
    missing = [f for f in fields if f not in obj]
    unknown = sorted(set(obj) - set(fields))
    if missing:
        raise RecountError(f"{where}: missing field(s) {', '.join(missing)}")
    if unknown:
        raise RecountError(f"{where}: unknown field(s) {', '.join(unknown)}")


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def inputs_digest(doc: Mapping[str, Any]) -> str:
    """SHA-256 of the canonical JSON of the four input sections."""
    return hashlib.sha256(canonical({k: doc[k] for k in INPUT_KEYS}).encode()).hexdigest()


def snapshot_ref(day, block_number: int, block_hash: str) -> dict:
    return {"day": day.isoformat(), "block_number": block_number, "block_hash": block_hash}


def snapshot_refs(open_snapshot: Snapshot, window: Sequence[Snapshot],
                  history: Sequence[Snapshot] = (),
                  close_locks: CloseLocks | None = None, open_block: dict | None = None) -> dict:
    """References to the slice 1 inputs: the open snapshot, the first day of
    the 30-day window, the first day of any earlier history, and the
    close-of-window lock read. ``open_block``, when given, is the open block's
    own time: {"block_number", "day", "timestamp_ms"} (the refresh always gives it)."""
    first = history[0] if history else window[0]
    extra = {} if open_block is None else {"open_block": {
        "block_number": open_block["block_number"], "day": open_block["day"],
        "timestamp_ms": open_block["timestamp_ms"]}}
    return {**extra,
        "open": snapshot_ref(open_snapshot.day, open_snapshot.block_number,
                             open_snapshot.block_hash),
        "window_start": snapshot_ref(window[0].day, window[0].block_number,
                                     window[0].block_hash),
        "history_start": snapshot_ref(first.day, first.block_number, first.block_hash),
        "close_locks": None if close_locks is None else snapshot_ref(
            close_locks.day, close_locks.block_number, close_locks.block_hash),
    }


def vote_value(vote) -> str | None:
    if vote.kind == KIND_OPTION:
        return vote.option
    if vote.kind == KIND_NUMBER:
        return dec(vote.number)
    return None


# --------------------------------------------------------------------------
# result <-> JSON


def result_to_json(r: TallyResult) -> dict:
    out = {
        "proposal_id": r.proposal_id,
        "type": r.type,
        "outcome": r.outcome,
        "eligible_weight_total": dec(r.eligible_weight_total),
        "eligible_weight_exact": dec(r.eligible_weight_exact),
        "voted_weight": dec(r.voted_weight),
        "turnout": None if r.turnout is None else dec(r.turnout),
        "turnout_bar": "0.20",
        "turnout_met": r.turnout_met,
        "missed_turnout_rule": r.missed_turnout_rule,
        "missed_turnout_rule_applied": False,
        "min_base_weight": None if r.min_base_weight is None else dec(r.min_base_weight),
        "abstain_weight": dec(r.abstain_weight),
        "votes": [
            {
                "coldkey": l.coldkey,
                "kind": l.kind,
                "value": vote_value(l),
                "block_number": l.block_number,
                "event_index": l.event_index,
                "wallet_base": dec(l.wallet_base),
                "wallet_total_weight": dec(l.wallet_total_weight),
                "counted_weight": dec(l.counted_weight),
                "status": l.status,
            }
            for l in r.votes
        ],
    }
    if r.type == CHOICE:
        out["option_weights"] = {o: dec(w) for o, w in r.option_weights.items()}
        out["leaders"] = list(r.leaders)
        out["winner"] = r.winner
    else:
        out["number_weight"] = dec(r.number_weight)
        out["median"] = None if r.median is None else dec(r.median)
    return out


# --------------------------------------------------------------------------
# building a recount file


def build_recount(proposal, weights: Mapping[str, WeightRow], eligible_weight_total: Decimal,
                  vote_count: VoteCount, snapshots: dict) -> dict:
    """The recount document for a vote. ``snapshots`` comes from snapshot_refs()."""
    if vote_count.proposal_id != proposal.proposal_id:
        raise RecountError("vote count is for a different proposal")
    for ck, v in vote_count.current_votes.items():
        if not proposal.open_block <= v.block_number <= proposal.close_block:
            raise RecountError(f"vote for {ck} at block {v.block_number} is outside the"
                               f" proposal window {proposal.open_block}..{proposal.close_block}"
                               "; count the votes again for this proposal")
    _check_snapshot_refs(proposal, snapshots)
    result = tally(proposal, weights, eligible_weight_total, vote_count.current_votes)
    doc = {
        "format": RECOUNT_FORMAT,
        "proposal": json.loads(json.dumps(proposal.raw)),
        "snapshots": snapshots,
        "weights": {
            "eligible_weight_total": dec(eligible_weight_total),
            "wallets": {
                ck: {
                    "base": dec(row.base),
                    "total_weight": dec(row.total_weight),
                    "excluded": row.excluded,
                    "exclusion_reason": row.exclusion_reason,
                }
                for ck, row in sorted(weights.items())
            },
        },
        "votes": [
            {"coldkey": v.coldkey, "kind": v.kind, "value": vote_value(v),
             "block_number": v.block_number, "event_index": v.event_index}
            for _, v in sorted(vote_count.current_votes.items())
        ],
        "result": result_to_json(result),
    }
    doc["inputs_sha256"] = inputs_digest(doc)
    # Never write a file the reader would refuse or not reproduce.
    report = check_recount(doc)  # raises RecountError for anything it cannot read
    if not report.matches:
        raise RecountError("the recount file would not reproduce: " + "; ".join(report.problems))
    return doc


def write_recount(path: str | Path, doc: dict) -> None:
    Path(path).write_text(json.dumps(doc, indent=2, sort_keys=False) + "\n", encoding="utf-8")


def _check_open_block(proposal, snaps: dict) -> None:
    """snapshots.open_block: the open block's own time, and its UTC day."""
    ob = snaps["open_block"]
    _require(ob, ("block_number", "day", "timestamp_ms"), "snapshots.open_block")
    for k in ("block_number", "timestamp_ms"):
        if isinstance(ob[k], bool) or not isinstance(ob[k], int) or ob[k] < 0:
            raise RecountError(f"snapshots.open_block.{k} must be a non-negative integer")
    if ob["block_number"] != proposal.open_block:
        raise RecountError(f"snapshots.open_block is block {ob['block_number']}, not the proposal's"
                           f" open block {proposal.open_block}")
    day = dt.datetime.fromtimestamp(ob["timestamp_ms"] / 1000, dt.timezone.utc).date().isoformat()
    if ob["day"] != day:
        raise RecountError(f"snapshots.open_block.day is {ob['day']!r}, but its time falls on the UTC"
                           f" day {day}")
    if snaps["open"]["day"] != day:
        raise RecountError(f"the open snapshot is for {snaps['open']['day']}, not {day}, the UTC day of"
                           " the open block")


def _check_snapshot_refs(proposal, snaps: Any) -> None:
    if isinstance(snaps, dict) and "open_block" in snaps:
        _require(snaps, ("open", "window_start", "history_start", "close_locks", "open_block"), "snapshots")
    else:  # files written before the open block's time was recorded
        _require(snaps, ("open", "window_start", "history_start", "close_locks"), "snapshots")
    for key in ("open", "window_start", "history_start", "close_locks"):
        ref = snaps[key]
        if ref is None and key == "close_locks":
            continue
        _require(ref, ("day", "block_number", "block_hash"), f"snapshots.{key}")
        day = ref["day"]
        if not isinstance(day, str) or not _DAY_RE.fullmatch(day):
            raise RecountError(f"snapshots.{key}.day must be YYYY-MM-DD")
        try:
            dt.date.fromisoformat(day)
        except ValueError:
            raise RecountError(f"snapshots.{key}.day is not a date: {day!r}") from None
        if not isinstance(ref["block_hash"], str) or not _HASH_RE.fullmatch(ref["block_hash"]):
            raise RecountError(f"snapshots.{key}.block_hash must be 0x and 64 lower-case hex")
        bn = ref["block_number"]
        if isinstance(bn, bool) or not isinstance(bn, int) or bn < 0:
            raise RecountError(f"snapshots.{key}.block_number must be a non-negative integer")
    if snaps["open"]["block_number"] > proposal.open_block:
        raise RecountError("the open snapshot is after the proposal's open block")
    age = proposal.open_block - snaps["open"]["block_number"]
    if age > MAX_OPEN_SNAPSHOT_AGE_BLOCKS:
        raise RecountError(
            f"the open snapshot (block {snaps['open']['block_number']}) is {age} blocks"
            f" before the proposal's open block {proposal.open_block}; it must be at most"
            f" {MAX_OPEN_SNAPSHOT_AGE_BLOCKS} blocks (one day) before it")
    if not (snaps["history_start"]["block_number"] <= snaps["window_start"]["block_number"]
            <= snaps["open"]["block_number"]):
        raise RecountError("snapshot references are out of order")
    day = {k: dt.date.fromisoformat(snaps[k]["day"]) for k in ("open", "window_start",
                                                               "history_start")}
    if day["open"] - day["window_start"] != dt.timedelta(days=29):
        raise RecountError("window_start must be 29 days before the open snapshot")
    if day["history_start"] > day["window_start"]:
        raise RecountError("history_start must not be after window_start")
    cl = snaps["close_locks"]
    if cl is not None and cl["block_number"] != proposal.close_block:
        when = "before" if cl["block_number"] < proposal.close_block else "after"
        raise RecountError(
            f"close-of-window locks were read at block {cl['block_number']}, {when} the"
            f" proposal's close block {proposal.close_block}; they must be read at the close"
            " block itself")
    if cl is not None and dt.date.fromisoformat(cl["day"]) < day["open"]:
        raise RecountError("close-of-window lock day is before the open snapshot day")
    if "open_block" in snaps:
        _check_open_block(proposal, snaps)


# --------------------------------------------------------------------------
# reading and rechecking


@dataclass(frozen=True)
class RecountReport:
    matches: bool
    problems: tuple[str, ...]
    result: dict | None  # the recomputed result


def _parse_inputs(doc: Any):
    _require(doc, ("format", "proposal", "snapshots", "weights", "votes", "result",
                   "inputs_sha256"), "recount")
    if doc["format"] != RECOUNT_FORMAT:
        raise RecountError(f"recount: format must be {RECOUNT_FORMAT!r}")
    try:
        proposal = parse_proposal(doc["proposal"], "recount.proposal")
    except ProposalError as err:
        raise RecountError(str(err)) from None
    _check_snapshot_refs(proposal, doc["snapshots"])

    w = doc["weights"]
    _require(w, ("eligible_weight_total", "wallets"), "weights")
    eligible = _parse_dec(w["eligible_weight_total"], "weights.eligible_weight_total")
    if not isinstance(w["wallets"], dict):
        raise RecountError("weights.wallets must be an object")
    rows = {}
    for ck, row in w["wallets"].items():
        where = f"weights.wallets[{ck}]"
        try:
            strict_key(ck, where)
        except ProposalError as err:
            raise RecountError(str(err)) from None
        _require(row, ("base", "total_weight", "excluded", "exclusion_reason"), where)
        if not isinstance(row["excluded"], bool):
            raise RecountError(f"{where}.excluded must be true or false")
        reason = row["exclusion_reason"]
        if reason is not None and not isinstance(reason, str):
            raise RecountError(f"{where}.exclusion_reason must be a string or null")
        rows[ck] = WeightRow(ck, _parse_dec(row["base"], f"{where}.base"),
                             _parse_dec(row["total_weight"], f"{where}.total_weight"),
                             row["excluded"], reason)

    if not isinstance(doc["votes"], list):
        raise RecountError("votes must be a list")
    votes: dict[str, Vote] = {}
    for i, v in enumerate(doc["votes"]):
        where = f"votes[{i}]"
        _require(v, ("coldkey", "kind", "value", "block_number", "event_index"), where)
        try:
            ck = strict_key(v["coldkey"], where)
        except ProposalError as err:
            raise RecountError(str(err)) from None
        if ck in votes:
            raise RecountError(f"{where}: two current votes for {ck}")
        for f in ("block_number", "event_index"):
            if isinstance(v[f], bool) or not isinstance(v[f], int) or v[f] < 0:
                raise RecountError(f"{where}.{f} must be a non-negative integer")
        if not proposal.in_window(v["block_number"]):
            raise RecountError(f"{where}: block outside the proposal window")
        kind, value = v["kind"], v["value"]
        option = number = None
        if kind == KIND_ABSTAIN:
            if value is not None:
                raise RecountError(f"{where}: abstain has no value")
        elif kind == KIND_OPTION:
            if proposal.type != CHOICE or value not in proposal.option_ids:
                raise RecountError(f"{where}: not an option of this proposal")
            option = value
        elif kind == KIND_NUMBER:
            rng = proposal.number_range
            if rng is None:
                raise RecountError(f"{where}: number vote on a choice proposal")
            try:
                number = parse_number(value, rng.decimal_places)
            except ValueError as err:
                raise RecountError(f"{where}: {err}") from None
            if not rng.min <= number <= rng.max:
                raise RecountError(f"{where}: number outside the proposal range")
        else:
            raise RecountError(f"{where}: unknown kind {kind!r}")
        votes[ck] = Vote(ck, kind, option, number, v["block_number"], v["event_index"],
                         True, ck in proposal.excluded_coldkeys)
    return proposal, rows, eligible, votes


def check_recount(doc: Any) -> RecountReport:
    """Rerun the count from a recount document and compare."""
    proposal, rows, eligible, votes = _parse_inputs(doc)
    problems = []
    digest = inputs_digest(doc)
    if digest != doc["inputs_sha256"]:
        problems.append(f"inputs_sha256 is {doc['inputs_sha256']!r} but the inputs hash to"
                        f" {digest!r}: proposal, snapshots, weights or votes were altered")
    try:
        result = result_to_json(tally(proposal, rows, eligible, votes))
    except TallyInputError as err:
        problems.append(f"the inputs do not fit together: {err}")
        return RecountReport(False, tuple(problems), None)
    stored = doc["result"]
    # Compare as canonical JSON, so that 1 and true (or 0 and false) differ.
    if canonical(result) != canonical(stored):
        if not isinstance(stored, dict):
            problems.append("stored result is not an object")
        else:
            for key in sorted(set(result) | set(stored)):
                if key not in stored:
                    problems.append(f"result.{key}: missing from the file, recount gives"
                                    f" {result[key]!r}")
                elif key not in result:
                    problems.append(f"result.{key}: in the file ({stored[key]!r}) but not"
                                    " in the recount")
                elif canonical(result.get(key)) != canonical(stored.get(key)):
                    problems.append(f"result.{key}: file has {stored.get(key)!r},"
                                    f" recount gives {result.get(key)!r}")
    return RecountReport(not problems, tuple(problems), result)


def check_recount_file(path: str | Path) -> RecountReport:
    try:
        doc = read_json(path)
    except (SnapshotError, ValueError) as err:  # includes bad JSON and bad UTF-8
        raise RecountError(f"{path}: {err}") from None
    return check_recount(doc)


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    usage = "usage: python3 -m noah_vote.recount < RECOUNT.json"
    if args in (["-h"], ["--help"]):
        print(usage)
        return 0
    if args or sys.stdin.isatty():
        print(usage, file=sys.stderr)
        return 2
    try:
        doc = read_json_text(sys.stdin.buffer.read().decode("utf-8"))
        report = check_recount(doc)
    except (ValueError, OSError) as err:
        print(f"ERROR: {err}", file=sys.stderr)
        return 2
    if report.matches:
        r = report.result
        summary = r.get("winner") if r["type"] == CHOICE else r.get("median")
        print(f"MATCH: {r['proposal_id']} outcome={r['outcome']}"
              f" turnout={r['turnout']} met={r['turnout_met']}"
              f"{f' result={summary}' if summary is not None else ''}")
        return 0
    print("MISMATCH:")
    for p in report.problems:
        print(f"  - {p}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
