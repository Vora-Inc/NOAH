"""Offline exporter for the public forecast feed ``noah.forecast.public.v1``.

Reads only retained round records (``forecast_collector``) and a roster file.
It opens no connection, uploads nothing, signs nothing and reads no key. It
writes two files into a local directory (S0 B17):

* ``noah-forecast-<generated date>.json``: written once; a retry must produce
  the same bytes or it is refused.
* ``latest.json``: replaced atomically with the same bytes.

Every record is re-verified (its scores are recomputed) before use, and the
finished document is checked against the schema file beside this module
before anything is written.

Schema and the one deliberate difference
----------------------------------------
``schemas/noah.forecast.public.v1.schema.json`` is the frozen dashboard schema
(SHA-256 ``2220110b...809c``) with exactly one number changed: the maximum of
``$defs.micronats`` is 9,210,440 instead of 9,210,340.

Reason. One forecast error is ``|ln((p + 100) / (t + 100))|`` with p and t
from 0 through 1,000,000 ppm. Its largest value is ``ln(1,000,100 / 100)`` =
9.210440 (9,210,440 micronats). The frozen file's 9,210,340 is
``ln(1,000,000 / 100)``, which leaves out the +100 in the numerator. A day or
group error is a mean of such values, so it can lie in the 100-micronat gap.
The exporter does not clamp: it reports the computed integer, and the limit
here admits the true maximum. The dashboard's copy of the schema needs the
same one-number change before it reads a live feed; until then a value in
that gap would fail the dashboard's own check. That is a listed review item.

What is and is not in the feed
------------------------------
* Rounds: one entry per retained record. A resolved record is ``resolved``. A
  void record (incomplete read, empty group, void truth) is ``unresolved``
  and never shown as zero. Rounds that are still open or waiting for their
  target are not exported by this version; it has no chain access to observe
  them.
* When the roll baseline was unavailable for a round, the feed's
  ``roll_micronats`` and ``roll_ppm`` repeat the carry values (the hurdle was
  the carry error alone).
* Leaderboard: bonus-eligible roster miners that committed in at least one
  window round. ``never_committed`` is shown as ``missing``. Ineligible rows
  (owner seat, shut door) are left out. No wallet or key material appears.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from .forecast_collector import (
    WINDOW_ROUNDS, ForecastStateRefused, load_round, retained_dates, score_records, trailing_records,
)
from .forecast_round import BASELINE_VERSION
from .forecast_score import MinerInput, group_of

FEED_SCHEMA = "noah.forecast.public.v1"
SCHEMA_PATH = Path(__file__).with_name("schemas") / "noah.forecast.public.v1.schema.json"
FROZEN_SCHEMA_SHA256 = "2220110b986225cbab40edb792dbdcffe37a01561cf63be2280d49cd1d00809c"
FROZEN_MICRONATS_MAX = 9_210_340
MICRONATS_MAX = 9_210_440
MAX_ROUNDS = 400
DETAIL_ROUNDS = 8
MAX_ROSTER_BYTES = 2 * 1024 * 1024
GROUPS = ("large", "mid", "near", "tail")
_UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")


class ForecastExportError(ValueError):
    """The feed cannot be produced from the retained state."""


def _require(condition, message):
    if not condition:
        raise ForecastExportError("forecast public export: " + message)


def canonical_bytes(value) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def load_schema() -> dict:
    return json.loads(SCHEMA_PATH.read_bytes())


# --- A small validator for the JSON Schema keywords this schema uses ---------

_SUPPORTED = frozenset({
    "$schema", "$id", "$defs", "$ref", "title", "description", "type", "const", "enum", "required",
    "properties", "additionalProperties", "items", "minItems", "maxItems", "minimum", "maximum",
    "minLength", "maxLength", "pattern", "oneOf", "allOf", "if", "then", "else"})


def _type_ok(value, name):
    if name == "object":
        return type(value) is dict
    if name == "array":
        return type(value) is list
    if name == "string":
        return type(value) is str
    if name == "integer":
        return type(value) is int
    if name == "null":
        return value is None
    if name == "boolean":
        return type(value) is bool
    raise ForecastExportError(f"forecast public export: unsupported schema type {name}")


def _errors(value, schema, root, where):
    unknown = set(schema) - _SUPPORTED
    if unknown:
        raise ForecastExportError(f"forecast public export: unsupported schema keyword {sorted(unknown)[0]}")
    found = []
    if "$ref" in schema:
        prefix = "#/$defs/"
        _require(schema["$ref"].startswith(prefix), "unsupported schema reference")
        found += _errors(value, root["$defs"][schema["$ref"][len(prefix):]], root, where)
    if "type" in schema and not _type_ok(value, schema["type"]):
        return found + [f"{where}: not {schema['type']}"]
    if "const" in schema and (value != schema["const"] or type(value) is not type(schema["const"])):
        found.append(f"{where}: not the fixed value")
    if "enum" in schema and value not in schema["enum"]:
        found.append(f"{where}: not an allowed value")
    if type(value) is int:
        if "minimum" in schema and value < schema["minimum"]:
            found.append(f"{where}: below minimum")
        if "maximum" in schema and value > schema["maximum"]:
            found.append(f"{where}: above maximum")
    if type(value) is str:
        if "minLength" in schema and len(value) < schema["minLength"]:
            found.append(f"{where}: too short")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            found.append(f"{where}: too long")
        if "pattern" in schema and re.search(schema["pattern"], value) is None:
            found.append(f"{where}: pattern")
    if type(value) is list:
        if "minItems" in schema and len(value) < schema["minItems"]:
            found.append(f"{where}: too few items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            found.append(f"{where}: too many items")
        if "items" in schema:
            for index, item in enumerate(value):
                found += _errors(item, schema["items"], root, f"{where}[{index}]")
    if type(value) is dict:
        for name in schema.get("required", ()):
            if name not in value:
                found.append(f"{where}: missing {name}")
        properties = schema.get("properties", {})
        for name, item in value.items():
            if name in properties:
                found += _errors(item, properties[name], root, f"{where}.{name}")
            elif schema.get("additionalProperties") is False:
                found.append(f"{where}: unexpected {name}")
    if "oneOf" in schema:
        if sum(1 for option in schema["oneOf"] if not _errors(value, option, root, where)) != 1:
            found.append(f"{where}: not exactly one alternative")
    for part in schema.get("allOf", ()):
        found += _errors(value, part, root, where)
    if "if" in schema:
        branch = "then" if not _errors(value, schema["if"], root, where) else "else"
        if branch in schema:
            found += _errors(value, schema[branch], root, where)
    return found


def schema_errors(document, schema=None) -> list[str]:
    schema = load_schema() if schema is None else schema
    return _errors(document, schema, schema, "$")


def validate_feed(document, schema=None) -> dict:
    """Schema check, then the cross-field rules the schema states in words."""
    problems = schema_errors(document, schema)
    _require(not problems, "feed does not match the schema: " + "; ".join(problems[:5]))
    dates = [row["round_date"] for row in document["rounds"]]
    _require(dates == sorted(set(dates)), "rounds are not ascending and unique")
    for row in document["rounds"]:
        _require(row["participation"]["revealed"] <= row["participation"]["committed"], "participation counts")
        _require(row["target"]["number"] == row["snapshot"]["number"] + document["protocol"]["horizon_blocks"],
                 "target block")
        if row["subnets"] is not None:
            netuids = [subnet["netuid"] for subnet in row["subnets"]]
            _require(len(netuids) == row["eligible_count"] and netuids == sorted(set(netuids)), "subnet detail")
            counts = {name: 0 for name in GROUPS}
            for subnet in row["subnets"]:
                _require(subnet["group"] == group_of(subnet["origin_ppm"]), "subnet group")
                counts[subnet["group"]] += 1
            _require(counts == row["group_counts"], "group counts")
        if row["baselines"] is not None:
            _require(row["baselines"]["hurdle_micronats"]
                     == min(row["baselines"]["carry_micronats"], row["baselines"]["roll_micronats"]), "hurdle")
    board = document["leaderboard"]
    hurdles = {row["round_date"]: row["baselines"]["hurdle_micronats"]
               for row in document["rounds"] if row["baselines"] is not None}
    scored = [entry for entry in board["entries"] if entry["status"] == "scored"]
    _require(board["entries"][:len(scored)] == scored
             and [entry["rank"] for entry in scored] == list(range(1, len(scored) + 1)), "leaderboard order")
    uids = [entry["miner"]["uid"] for entry in board["entries"]]
    _require(len(set(uids)) == len(uids) and uids[len(scored):] == sorted(uids[len(scored):]), "leaderboard miners")
    for entry in board["entries"]:
        for result in entry["rounds"]:
            _require((result["error_micronats"] is not None) == (result["reveal_status"] == "revealed")
                     and hurdles.get(result["round_date"]) == result["hurdle_micronats"], "leaderboard round")
    _require((board["hurdle_7d_micronats"] is not None) == (board["window"]["resolved_rounds"] == WINDOW_ROUNDS),
             "window hurdle")
    return document


# --- Building the feed --------------------------------------------------------


def load_roster(path) -> list[dict]:
    """``[{"uid": int, "hotkey": ss58, "eligible": bool}, ...]`` from a private file."""
    path = Path(path)
    _require(path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_ROSTER_BYTES, "roster file")
    try:
        rows = json.loads(path.read_bytes())
    except (ValueError, RecursionError):
        raise ForecastExportError("forecast public export: roster is not JSON") from None
    return checked_roster(rows)


def checked_roster(rows) -> list[dict]:
    from ..chain.ss58 import NotAnAddress, public_key_of
    _require(type(rows) is list, "roster list")
    checked, uids, keys = [], set(), set()
    for row in rows:
        _require(type(row) is dict and set(row) == {"uid", "hotkey", "eligible"}
                 and type(row["uid"]) is int and 0 <= row["uid"] <= 65535
                 and type(row["hotkey"]) is str and type(row["eligible"]) is bool, "roster row")
        try:
            key = public_key_of(row["hotkey"]).hex()
        except (NotAnAddress, Exception):
            raise ForecastExportError("forecast public export: roster hotkey") from None
        _require(row["uid"] not in uids and key not in keys, "duplicate roster identity")
        uids.add(row["uid"])
        keys.add(key)
        checked.append({**row, "key": key})
    return sorted(checked, key=lambda row: row["uid"])


def _counts(origin):
    counts = {name: 0 for name in GROUPS}
    for ppm in origin.values():
        counts[group_of(ppm)] += 1
    return counts


def _round_entry(record, detail):
    document = record["round"]
    snapshot = {"number": document["block_number"], "hash": "0x" + document["block_hash"],
                "timestamp_ms": document["block_timestamp_ms"]}
    if record["status"] != "resolved":
        return {"round_date": document["round_date"], "status": "unresolved", "snapshot": snapshot,
                "target": {"number": document["target_block"], "hash": None, "timestamp_ms": None},
                "eligible_count": len(document["eligible_netuids"]),
                "group_counts": {name: 0 for name in GROUPS},
                "participation": {"committed": 0, "revealed": 0}, "baselines": None, "subnets": None}
    origin = {int(netuid): ppm for netuid, ppm in record["origin_ppm"].items()}
    truth = {int(netuid): ppm for netuid, ppm in record["truth_ppm"].items()}
    roll = origin if record["roll_ppm"] is None else {int(n): ppm for n, ppm in record["roll_ppm"].items()}
    base = record["baselines"]

    def or_carry(pair):
        return pair["carry_micronats"] if pair["roll_micronats"] is None else pair["roll_micronats"]

    return {
        "round_date": document["round_date"], "status": "resolved", "snapshot": snapshot,
        "target": {"number": record["target"]["number"], "hash": "0x" + record["target"]["hash"],
                   "timestamp_ms": record["target"]["timestamp_ms"]},
        "eligible_count": len(origin), "group_counts": _counts(origin),
        "participation": dict(record["participation"]),
        "baselines": {"carry_micronats": base["carry_micronats"], "roll_micronats": or_carry(base),
                      "hurdle_micronats": base["hurdle_micronats"],
                      "groups": {name: {"carry_micronats": base["groups"][name]["carry_micronats"],
                                        "roll_micronats": or_carry(base["groups"][name])}
                                 for name in ("large", "mid", "near")}},
        "subnets": ([{"netuid": netuid, "group": group_of(origin[netuid]), "origin_ppm": origin[netuid],
                      "roll_ppm": roll[netuid], "truth_ppm": truth[netuid]} for netuid in sorted(origin)]
                    if detail else None)}


def _leaderboard(directory, dates, roster):
    empty = {"as_of_round_date": None,
             "window": {"first_round_date": None, "last_round_date": None, "resolved_rounds": 0},
             "hurdle_7d_micronats": None, "best_edge_micronats": None, "entries": []}
    if not dates:
        return empty
    records = [record for record in trailing_records(directory, dates[-1]) if record["status"] == "resolved"]
    if not records:
        return empty
    window = score_records(records, [MinerInput(row["key"], row["eligible"]) for row in roster])
    scores = {row.miner_id: row for row in window.miners}
    ready = window.status == "ready"
    entries = []
    for row in roster:
        if not row["eligible"] or not any(row["key"] in record["miners"] for record in records):
            continue
        score = scores[row["key"]]
        results = []
        for record in records:
            mine = record["miners"].get(row["key"])
            status = "missing" if mine is None else mine["status"]
            results.append({"round_date": record["round"]["round_date"], "reveal_status": status,
                            "error_micronats": mine["error_micronats"] if status == "revealed" else None,
                            "hurdle_micronats": record["baselines"]["hurdle_micronats"]})
        scored = ready and score.status == "scored"
        entries.append({
            "rank": None, "miner": {"uid": row["uid"], "hotkey": row["hotkey"]},
            "status": "scored" if scored else ("withheld_missing_reveal" if ready else "insufficient_history"),
            "error_7d_micronats": score.error_7d_micronats if scored else None,
            "edge_micronats": score.edge_micronats if scored else None,
            "forecast_points_milli": score.points_milli if scored else 0, "rounds": results})
    ranked = sorted((entry for entry in entries if entry["status"] == "scored"),
                    key=lambda entry: (-entry["edge_micronats"], entry["miner"]["uid"]))
    for rank, entry in enumerate(ranked, 1):
        entry["rank"] = rank
    rest = sorted((entry for entry in entries if entry["status"] != "scored"),
                  key=lambda entry: entry["miner"]["uid"])
    return {"as_of_round_date": records[-1]["round"]["round_date"],
            "window": {"first_round_date": records[0]["round"]["round_date"],
                       "last_round_date": records[-1]["round"]["round_date"],
                       "resolved_rounds": len(records)},
            "hurdle_7d_micronats": window.hurdle_7d_micronats if ready else None,
            "best_edge_micronats": max((entry["edge_micronats"] for entry in ranked), default=None),
            "entries": ranked + rest}


PROTOCOL = {
    "forecast_domain": "noah-fct-v1", "truth_version": "noah-emission-share-v1",
    "baseline_version": BASELINE_VERSION, "eligibility_policy_version": "noah-forecast-eligible-v1",
    "reward_policy": "bonus-110-split-v1", "horizon_blocks": 50400, "truth_samples": 20,
    "truth_sample_spacing_blocks": 360, "epsilon_ppm": 100, "error_scale": 1000000,
    "window_resolved_rounds": 7, "forecast_points_max": 100, "report_bonus_points": 10,
    "best_edge_floor_micronats": 50000, "group_min_ppm": {"large": 10000, "mid": 1000, "near": 100},
    "scored_groups": ["large", "mid", "near"]}


def build_feed(directory, *, roster, spec_version, generated_at) -> dict:
    """The complete public document from retained state. Raises rather than guess."""
    _require(type(generated_at) is str and _UTC.fullmatch(generated_at), "explicit UTC generation time required")
    try:
        parsed = datetime.strptime(generated_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        raise ForecastExportError("forecast public export: invalid generation time") from None
    _require(parsed.strftime("%Y-%m-%dT%H:%M:%SZ") == generated_at, "invalid generation time")
    _require(type(spec_version) is int and spec_version >= 1, "runtime spec version")
    roster = checked_roster([{k: row[k] for k in ("uid", "hotkey", "eligible")} for row in roster])
    try:
        dates = retained_dates(directory)[-MAX_ROUNDS:]
        records = [load_round(directory, name) for name in dates]
        board = _leaderboard(directory, dates, roster)
    except ForecastStateRefused as error:
        raise ForecastExportError(f"forecast public export: {error}") from None
    _require(records, "no retained forecast round")
    chains = {(record["round"]["genesis_hash"], record["round"]["mining_netuid"]) for record in records}
    _require(len(chains) == 1, "retained rounds belong to more than one chain or subnet")
    genesis, netuid = next(iter(chains))
    detail_from = len(records) - DETAIL_ROUNDS
    document = {
        "schema": FEED_SCHEMA, "data_mode": "live", "sample_notice": None, "generated_at": generated_at,
        "chain": {"network": "finney", "genesis_hash": "0x" + genesis, "spec_version": spec_version},
        "mining_netuid": netuid, "protocol": json.loads(json.dumps(PROTOCOL)),
        "rounds": [_round_entry(record, index >= detail_from) for index, record in enumerate(records)],
        "leaderboard": board}
    return validate_feed(document)


def export_feed(directory, *, roster, spec_version, generated_at) -> dict:
    document = build_feed(directory, roster=roster, spec_version=spec_version, generated_at=generated_at)
    raw = canonical_bytes(document)
    return {"feed": document, "json_bytes": raw, "sha256": hashlib.sha256(raw).hexdigest(),
            "dated_filename": f"noah-forecast-{generated_at[:10]}.json", "latest_filename": "latest.json"}


def write_feed(out_dir, result) -> dict:
    """Dated file once (same bytes on retry), then ``latest.json`` by atomic replace."""
    out = Path(out_dir)
    _require(not out.is_symlink(), "output directory symlink")
    out.mkdir(parents=True, exist_ok=True)
    raw = result["json_bytes"]
    dated, latest = out / result["dated_filename"], out / result["latest_filename"]
    created = False
    if dated.exists() or dated.is_symlink():
        _require(not dated.is_symlink() and dated.read_bytes() == raw,
                 "a different feed already exists for this date; it is not overwritten")
    else:
        temporary = out / f".{dated.name}.{os.getpid()}.tmp"
        try:
            with open(temporary, "xb") as handle:
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
            os.link(temporary, dated)
            created = True
        finally:
            if temporary.exists():
                temporary.unlink()
    _require(not latest.is_symlink(), "latest feed symlink")
    temporary = out / f".{latest.name}.{os.getpid()}.tmp"
    with open(temporary, "xb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, latest)
    descriptor = os.open(out, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    return {"dated_file": str(dated), "dated_file_created": created, "latest_file": str(latest)}
