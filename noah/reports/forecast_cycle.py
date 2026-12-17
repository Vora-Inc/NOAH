"""One forecast collection cycle: accept round documents, resolve closed rounds.

The validator loop starts this as a separate process (``core.forecast_cycle_runtime``)
only when the forecast lane is on. It is the scheduled half of the lane; the
scoring half (``core.forecast_runtime``) reads what this retains and reads no
chain.

Each cycle does three things, in this order:

1. Accept. Every ``<YYYY-MM-DD>.json`` in the configured documents directory
   that is not yet retained is checked and, if it passes, written once to
   ``forecast-state/documents/``. The checks are: SR25519 signature against the
   independently configured public key; this chain's genesis hash and mining
   subnet; the snapshot block hash and timestamp as read from the chain; and
   the eligible subnet list equal to the list derived from the chain's own
   subnets at that block. This process only verifies. It cannot sign and loads
   no key; whoever signs the daily document does so elsewhere (S0 C2).
2. Record daily commits (policy /8). Every retained document without a daily
   commit record gets one once its UTC date has ended at the finalized head:
   which hotkeys sent an on-time commit for that round within that date
   (``forecast_daily``), written once to ``forecast-state/daily-commits/``. An
   incomplete read is retried by the next cycle, never recorded.

   The scoring side also writes into ``forecast-state/daily-commits/``: when a
   scored day still has no accepted round document once the finalized chain
   reaches 00:00 UTC two days after that day began (24 hours after it closed),
   scoring saves a "no round" record for it (``core.chain_adapter``). A saved
   record is final. A round document for such a date is refused in step 1 and
   is not retained; one retained anyway (a race with scoring) is refused in
   step 2 on every cycle. Both carry the reason
   ``forecast_daily.NO_ROUND_CONFLICT``, which the monitor reports.
3. Resolve. Every retained document without a round record is resolved once
   its reveal window is closed at the finalized head, oldest first, and the
   record is written once to ``forecast-state/rounds/``.

Fail closed, with one retry rule. An incomplete read makes a round void for
everyone (S0 B19), and a retained void is final. So that a short outage or a
cycle that ran out of time does not void a round by itself, an incomplete read
is not retained until the finalized head is ``RESOLVE_GRACE_BLOCKS`` past the
close of the reveal window. Before that the round stays pending and the next
cycle reads it again. A cycle that simply ran out of its own time never voids
a round, before or after that point. Reads that did complete are kept in a scratch cache
(``forecast-state/work/``), so a retry continues instead of starting over.
The cache holds finalized blocks only and is never evidence: every cached
value passes the same shape checks as a fresh read, and deleting the cache
changes nothing but speed.

All chain access is read-only and goes through ``ArchiveReader``.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import sqlite3
import time
from datetime import date, timedelta
from pathlib import Path

from .forecast_archive import ArchiveIncomplete, ArchiveReader, DEFAULT_REQUEST_BUDGET
from .forecast_collector import (
    ForecastStateRefused, RoundPending, load_round, resolve_round, retain_round, retained_dates,
)
from .forecast_daily import NO_ROUND_CONFLICT, collect_pending
from .forecast_daily import load as load_daily
from .forecast_round_doc import ForecastRoundRefused, eligible_subnets, verify_publication
from .forecast_state import DOCUMENTS, MAX_DOCUMENT_BYTES, WORK, canonical, validate_member

STATUS_SCHEMA = "noah.forecast.cycle-status/1"
# Half a day of blocks. The record for a round is first needed a full day
# after its reveal window closes, so a void decided at this point is in time.
RESOLVE_GRACE_BLOCKS = 3_600
DEFAULT_DEADLINE_SECONDS = 1_500
MAX_INBOX_FILES = 64
_NAME = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})\.json\Z")
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_CACHED = ("block_ref", "block_calls", "emission_sample", "baseline_snapshot")


class CycleDeadline(ArchiveIncomplete):
    """This cycle's time is used up. Reads stop; nothing is retained as void for it."""


# --- scratch read cache ---------------------------------------------------------------

def _pack(kind, value):
    if kind == "emission_sample":
        return [[netuid, list(pair)] for netuid, pair in value.items()]
    if kind == "baseline_snapshot":
        return {"subnets": [[netuid, row] for netuid, row in value["subnets"].items()],
                "rank": value["rank"], "exponent": value["exponent"]}
    return value


def _unpack(kind, value):
    if kind == "emission_sample":
        return {netuid: pair for netuid, pair in value}
    if kind == "baseline_snapshot":
        return {"subnets": {netuid: row for netuid, row in value["subnets"]},
                "rank": value["rank"], "exponent": value["exponent"]}
    return value


class ReadCache:
    """Completed reads of finalized blocks, kept between cycles. Scratch only."""

    def __init__(self, path, genesis_hash):
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            self._open(genesis_hash)
        except sqlite3.DatabaseError:
            # A damaged scratch file is dropped, not repaired and not trusted.
            self._path.unlink(missing_ok=True)
            self._open(genesis_hash)

    def _open(self, genesis_hash):
        self._db = sqlite3.connect(self._path, isolation_level=None)
        # Scratch only: speed matters, durability does not. A torn file is
        # dropped on the next open and the blocks are simply read again.
        self._db.execute("PRAGMA synchronous = OFF")
        self._db.execute("PRAGMA journal_mode = MEMORY")
        self._db.execute("CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value TEXT NOT NULL)")
        self._db.execute("CREATE TABLE IF NOT EXISTS reads (kind TEXT NOT NULL, block INTEGER NOT NULL, "
                         "value TEXT NOT NULL, PRIMARY KEY (kind, block))")
        row = self._db.execute("SELECT value FROM meta WHERE name = 'genesis'").fetchone()
        if row is None or row[0] != genesis_hash:
            self._db.execute("DELETE FROM reads")
            self._db.execute("INSERT OR REPLACE INTO meta VALUES ('genesis', ?)", (genesis_hash,))

    def get(self, kind, block):
        try:
            row = self._db.execute("SELECT value FROM reads WHERE kind = ? AND block = ?", (kind, block)).fetchone()
            return None if row is None else (_unpack(kind, json.loads(row[0])),)
        except (sqlite3.DatabaseError, ValueError, TypeError, KeyError):
            return None

    def put(self, kind, block, value):
        try:
            encoded = json.dumps(_pack(kind, value), allow_nan=False)
            self._db.execute("INSERT OR REPLACE INTO reads VALUES (?, ?, ?)", (kind, block, encoded))
        except (sqlite3.DatabaseError, ValueError, TypeError, AttributeError):
            pass  # Not cached; the read itself still stands.

    def prune(self, below):
        """Drop blocks under ``below``; drop everything when ``below`` is ``None``."""
        try:
            if below is None:
                self._db.execute("DELETE FROM reads")
            else:
                self._db.execute("DELETE FROM reads WHERE block < ?", (below,))
        except sqlite3.DatabaseError:
            pass

    def count(self):
        try:
            return self._db.execute("SELECT COUNT(*) FROM reads").fetchone()[0]
        except sqlite3.DatabaseError:
            return 0

    def close(self):
        self._db.close()


class CachedSource:
    """A read-only source that answers from the scratch cache first and stops at a deadline."""

    def __init__(self, source, cache, *, deadline=None, clock=time.monotonic):
        self._source, self._cache, self._deadline, self._clock = source, cache, deadline, clock
        self.cached = self.fetched = 0

    def _alive(self):
        if self._deadline is not None and self._clock() >= self._deadline:
            raise CycleDeadline("forecast cycle: time for this cycle is used up")

    def expired(self):
        return self._deadline is not None and self._clock() >= self._deadline

    def reopen(self):
        """Pass a dead-session reopen to the live source. Reads nothing."""
        self._alive()
        reopen = getattr(self._source, "reopen", None)
        if reopen is not None:
            reopen()

    def genesis_hash(self):
        self._alive()
        return self._source.genesis_hash()

    def finalized_head(self):
        self._alive()
        return self._source.finalized_head()

    def _read(self, kind, number):
        if self._cache is not None:
            hit = self._cache.get(kind, number)
            if hit is not None:
                self.cached += 1
                return hit[0]
        self._alive()
        value = getattr(self._source, kind)(number)
        self.fetched += 1
        if self._cache is not None:
            self._cache.put(kind, number, value)
        return value

    def block_ref(self, number):
        return self._read("block_ref", number)

    def block_calls(self, number):
        return self._read("block_calls", number)

    def emission_sample(self, number):
        return self._read("emission_sample", number)

    def baseline_snapshot(self, number):
        return self._read("baseline_snapshot", number)


# --- retained round documents ---------------------------------------------------------

def document_path(directory, round_date) -> Path:
    if type(round_date) is not str or _NAME.fullmatch(f"{round_date}.json") is None:
        raise ForecastStateRefused("forecast state: round document date")
    root = Path(directory).resolve()
    folder = root / DOCUMENTS
    if folder.resolve() != folder:
        raise ForecastStateRefused("forecast state: aliased round document directory")
    return folder / f"{round_date}.json"


def document_dates(directory) -> list[str]:
    folder = Path(directory) / DOCUMENTS
    if not folder.is_dir():
        return []
    return sorted(match.group(1) for match in map(_NAME.fullmatch, os.listdir(folder)) if match)


def load_publication(directory, round_date):
    """The retained publication for one date (shape-checked), or ``None``."""
    path = document_path(directory, round_date)
    if not path.exists() and not path.is_symlink():
        return None
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_DOCUMENT_BYTES:
        raise ForecastStateRefused("forecast state: round publication file")
    return validate_member(f"{DOCUMENTS}/{round_date}.json", path.read_bytes())


def retain_publication(directory, publication) -> Path:
    """Write one verified publication once. A different one for the same date is refused."""
    round_date = publication["round"]["round_date"]
    data = canonical(publication)
    validate_member(f"{DOCUMENTS}/{round_date}.json", data)
    path = document_path(directory, round_date)
    if path.exists() or path.is_symlink():
        if path.is_symlink() or path.read_bytes() != data:
            raise ForecastStateRefused("forecast state: a different publication exists for this round")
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


def check_against_chain(reader, document, *, mining_netuid):
    """Compare a signed round with the chain. Returns a refusal reason or ``None``.

    Raises ``RoundPending`` when the snapshot block is not finalized yet and
    ``ArchiveIncomplete`` when a read did not complete; both mean "try later".
    """
    if document["mining_netuid"] != mining_netuid:
        return "another_mining_subnet"
    if document["genesis_hash"] != reader.genesis_hash():
        return "another_chain"
    if document["block_number"] > reader.finalized_head():
        raise RoundPending("forecast snapshot block is not finalized")
    reference = reader.block_ref(document["block_number"])
    if reference["hash"] != document["block_hash"]:
        return "snapshot_block_hash_differs"
    if reference["timestamp_ms"] != document["block_timestamp_ms"]:
        return "snapshot_timestamp_differs"
    snapshot = reader.baseline_snapshot(document["block_number"])
    try:
        expected = eligible_subnets([netuid for netuid in snapshot["subnets"]], mining_netuid=mining_netuid)
    except ForecastRoundRefused:
        return "chain_subnet_list_refused"
    if expected != document["eligible_netuids"]:
        return "eligible_list_differs_from_chain"
    return None


def accept_documents(directory, inbox, reader, *, trusted_public_key, mining_netuid) -> dict:
    """Verify and retain new publications from ``inbox``. Reads; never writes to ``inbox``."""
    result = {"accepted": [], "refused": [], "waiting": []}
    folder = Path(inbox)
    if not folder.is_dir() or folder.is_symlink():
        result["refused"].append({"round_date": None, "reason": "documents_directory_missing"})
        return result
    names = sorted(name for name in os.listdir(folder) if _NAME.fullmatch(name))
    retained = set(document_dates(directory))
    # Newest first within the cap: an old backlog cannot crowd out today's round.
    for name in sorted(names, reverse=True)[:MAX_INBOX_FILES][::-1]:
        round_date = name[:-5]
        path = folder / name

        def refuse(reason):
            result["refused"].append({"round_date": round_date, "reason": reason})

        if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= MAX_DOCUMENT_BYTES:
            refuse("not_a_plain_file_within_size")
            continue
        try:
            publication = json.loads(path.read_bytes())
        except (ValueError, RecursionError, OSError):
            refuse("not_json")
            continue
        if round_date in retained:
            try:
                kept = load_publication(directory, round_date)
            except ForecastStateRefused:
                kept = None
            # SR25519 signatures are randomized, so the same round signed twice
            # is the same publication; only different signed content is reported.
            if kept is None or not isinstance(publication, dict) or (
                    {key: value for key, value in kept.items() if key != "signature"}
                    != {key: value for key, value in publication.items() if key != "signature"}):
                refuse("a_different_publication_is_already_retained")
            continue
        try:
            document = verify_publication(publication, trusted_public_key=trusted_public_key)
        except ForecastRoundRefused as error:
            refuse(f"not_verified: {error}")
            continue
        if document["round_date"] != round_date:
            refuse("filed_under_another_date")
            continue
        try:
            reason = check_against_chain(reader, document, mining_netuid=mining_netuid)
        except (RoundPending, ArchiveIncomplete) as error:
            result["waiting"].append({"round_date": round_date, "reason": str(error)})
            continue
        if reason is not None:
            refuse(reason)
            continue
        try:
            saved = load_daily(directory, round_date)
        except ForecastStateRefused as error:
            refuse(str(error))
            continue
        if saved is not None and saved["status"] == "no_round":
            # Checked after the chain: a document the chain refuses keeps its own
            # reason. Scoring already saved "no round" for this date after its
            # deadline; that record is final. Refused on every cycle while the
            # file is here.
            refuse(NO_ROUND_CONFLICT)
            continue
        retain_publication(directory, publication)
        retained.add(round_date)
        result["accepted"].append(round_date)
    return result


# --- resolution -------------------------------------------------------------------------

def missing_dates(directory) -> list[str]:
    """Calendar dates between the first and last retained document that have none."""
    dates = document_dates(directory)
    if len(dates) < 2:
        return []
    have, cursor, last = set(dates), date.fromisoformat(dates[0]), date.fromisoformat(dates[-1])
    gaps = []
    while cursor < last:
        if cursor.isoformat() not in have:
            gaps.append(cursor.isoformat())
        cursor += timedelta(days=1)
    return gaps


def resolve_pending(directory, make_reader, *, trusted_public_key, expired=lambda: False) -> dict:
    """Resolve every retained document that has no round record yet, oldest first."""
    result = {"resolved": [], "pending": [], "refused": []}
    for round_date in document_dates(directory):
        try:
            if load_round(directory, round_date) is not None:
                continue
            publication = load_publication(directory, round_date)
            document = (verify_publication(publication, trusted_public_key=trusted_public_key)
                        if trusted_public_key else publication["round"])
        except (ForecastStateRefused, ForecastRoundRefused) as error:
            result["refused"].append({"round_date": round_date, "reason": str(error)})
            continue
        if expired():
            result["pending"].append({"round_date": round_date, "reason": "cycle_time_used_up"})
            continue
        reader = make_reader()
        try:
            record = resolve_round(reader, document)
        except RoundPending as error:
            result["pending"].append({"round_date": round_date, "reason": str(error)})
            continue
        if record["status"] == "void" and record["void_reason"] == "incomplete_read":
            if expired():
                # This cycle ran out of time. That is never a reason to void.
                result["pending"].append({"round_date": round_date, "reason": "cycle_time_used_up"})
                continue
            if record["finalized_head"] < document["reveal_close_block"] + RESOLVE_GRACE_BLOCKS:
                result["pending"].append({"round_date": round_date, "reason": "incomplete_read_will_retry",
                                          "detail": record["void_detail"]})
                continue
        try:
            retain_round(directory, record)
        except ForecastStateRefused as error:
            result["refused"].append({"round_date": round_date, "reason": str(error)})
            continue
        result["resolved"].append({"round_date": round_date, "status": record["status"],
                                   "void_reason": record["void_reason"], "reads": record["reads"]})
    return result


def _write_status(directory, status):
    folder = Path(directory) / WORK
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = folder / f".cycle-status.json.{os.getpid()}.tmp"
    temporary.write_bytes(canonical(status))
    os.replace(temporary, folder / "cycle-status.json")


def run_cycle(directory, source, *, mining_netuid, documents=None, trusted_public_key=None,
              deadline_seconds=DEFAULT_DEADLINE_SECONDS, request_budget=DEFAULT_REQUEST_BUDGET,
              clock=time.monotonic) -> dict:
    """Run one cycle under an exclusive lock and return (and record) its status."""
    if type(mining_netuid) is not int or not 1 <= mining_netuid <= 65535:
        raise ValueError("forecast cycle mining subnet")
    if trusted_public_key is not None and (type(trusted_public_key) is not str
                                           or _HEX64.fullmatch(trusted_public_key) is None):
        raise ValueError("forecast cycle round signer")
    work = Path(directory) / WORK
    work.mkdir(parents=True, exist_ok=True, mode=0o700)
    status = {"schema": STATUS_SCHEMA, "outcome": "completed", "detail": None, "finalized_head": None,
              "accepted": [], "waiting": [], "refused": [], "resolved": [], "pending": [],
              "missing_documents": [], "retained_rounds": 0, "reads": None,
              "daily_recorded": [], "daily_pending": []}
    lock = os.open(work / "cycle.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return {**status, "outcome": "busy", "detail": "another forecast cycle holds the lock"}
        cache = None
        try:
            deadline = None if deadline_seconds is None else clock() + deadline_seconds
            probe = ArchiveReader(CachedSource(source, None, deadline=deadline, clock=clock),
                                  request_budget=request_budget)
            genesis = probe.genesis_hash()
            status["finalized_head"] = probe.finalized_head()
            cache = ReadCache(work / "read-cache.sqlite", genesis)
            shared = CachedSource(source, cache, deadline=deadline, clock=clock)

            def make_reader():
                return ArchiveReader(shared, request_budget=request_budget)

            if documents is not None and trusted_public_key is not None:
                accepted = accept_documents(directory, documents, make_reader(),
                                            trusted_public_key=trusted_public_key, mining_netuid=mining_netuid)
                for name in ("accepted", "waiting", "refused"):
                    status[name] += accepted[name]
            else:
                status["detail"] = "no round signer or documents directory is configured; no new round is accepted"
            def document_for(round_date):
                publication = load_publication(directory, round_date)
                try:
                    return (verify_publication(publication, trusted_public_key=trusted_public_key)
                            if trusted_public_key else publication["round"])
                except ForecastRoundRefused as error:
                    raise ForecastStateRefused(f"forecast state: {error}") from None

            daily = collect_pending(directory, document_dates(directory), make_reader,
                                    document_for=document_for, expired=shared.expired)
            status["daily_recorded"], status["daily_pending"] = daily["recorded"], daily["pending"]
            status["refused"] += daily["refused"]
            resolved = resolve_pending(directory, make_reader, trusted_public_key=trusted_public_key,
                                       expired=shared.expired)
            status["resolved"], status["pending"] = resolved["resolved"], resolved["pending"]
            status["refused"] += resolved["refused"]
            open_blocks = [load_publication(directory, row["round_date"])["round"]["block_number"]
                           for row in status["pending"] + status["daily_pending"]]
            cache.prune(min(open_blocks) if open_blocks else None)
            status["reads"] = {"fetched": shared.fetched, "cached": shared.cached, "kept": cache.count()}
        except ArchiveIncomplete as error:
            status["outcome"], status["detail"] = "chain_unavailable", str(error)
        except (ForecastStateRefused, ForecastRoundRefused) as error:
            status["outcome"], status["detail"] = "state_refused", str(error)
        finally:
            if cache is not None:
                cache.close()
        status["missing_documents"] = missing_dates(directory)
        status["retained_rounds"] = len(retained_dates(directory))
        _write_status(directory, status)
        return status
    finally:
        os.close(lock)
