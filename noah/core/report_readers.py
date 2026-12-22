"""Operator-listed standby reader pairs for one frozen daily report collection.

Off unless ``/etc/noah-validator/report-reader-pairs.json`` exists. The file is
read only after the configured pair has failed on availability, so a day whose
readers answer never reads it. Each listed pair keeps the two-reader rule: the
worker still collects from, and requires agreement between, both readers of
the pair. A pair is never mixed with another pair's reader.

The file is operator controlled (root-owned, not group/world writable) and is
bound to this chain's genesis. An invalid file disables switching for that
attempt and is reported; it never stops or changes ordinary publication.

{"schema": "noah-report-reader-pairs/1", "genesis_hash": "<64 hex>",
 "pairs": [["ws://127.0.0.1:9101", "ws://127.0.0.1:9102"]]}
"""
from pathlib import Path
from urllib.parse import urlsplit

READERS = Path('/etc/noah-validator/report-reader-pairs.json')
SCHEMA = 'noah-report-reader-pairs/1'
MAX_PAIRS = 4
SCHEMES = ('ws', 'wss', 'http', 'https')


class ReaderPairsRefused(ValueError):
    pass


def _require(ok, reason):
    if not ok:
        raise ReaderPairsRefused(reason)


def _read():
    from .report_source_handoff import read_bytes
    try:
        return read_bytes(READERS, protected=True)
    except FileNotFoundError:
        return None


def parse(raw, *, genesis_hash, primary):
    """Validated standby pairs (lists of two URLs), excluding the configured pair."""
    from ..chain.sources import canonical_endpoint
    from ..reports.adjudication_contract import strict_json
    try:
        value = strict_json(raw)
    except (ValueError, TypeError) as error:
        raise ReaderPairsRefused('reader pair file is not strict JSON') from error
    _require(type(value) is dict and set(value) == {'schema', 'genesis_hash', 'pairs'}
             and value['schema'] == SCHEMA, 'reader pair fields differ')
    _require(type(value['genesis_hash']) is str
             and value['genesis_hash'] == genesis_hash.removeprefix('0x'), 'reader pair genesis differs')
    pairs = value['pairs']
    _require(type(pairs) is list and 0 < len(pairs) <= MAX_PAIRS, 'reader pair count differs')
    seen = {frozenset(canonical_endpoint(endpoint) for endpoint in primary)}
    accepted = []
    for pair in pairs:
        _require(type(pair) is list and len(pair) == 2
                 and all(type(endpoint) is str for endpoint in pair), 'reader pair shape differs')
        for endpoint in pair:
            try:
                parts = urlsplit(endpoint)
                valid = parts.scheme in SCHEMES and bool(parts.hostname)
            except ValueError:
                valid = False
            _require(valid, 'reader endpoint refused')
        canonical = frozenset(canonical_endpoint(endpoint) for endpoint in pair)
        _require(len(canonical) == 2, 'reader pair repeats one endpoint')
        _require(canonical not in seen, 'reader pair duplicates another pair')
        seen.add(canonical)
        accepted.append(list(pair))
    return accepted


def standby_pairs(adapter, primary):
    """Standby pairs for a switch, or ``[]`` when none are usable. Never raises."""
    from ..diagnostics import write as diagnostic
    try:
        raw = _read()
        if raw is None:
            return []
        pairs = parse(raw, genesis_hash=adapter.runner_chain.genesis_hash(), primary=primary)
    except Exception as error:
        diagnostic(f"[report] standby reader pairs not used ({type(error).__name__}: "
                   f"{error if isinstance(error, ReaderPairsRefused) else 'unreadable'})",
                   severity="error")
        return []
    try:
        from ..secretscrub import register_endpoint
        for pair in pairs:
            for endpoint in pair:
                register_endpoint(endpoint)
    except Exception:
        pass
    return pairs
