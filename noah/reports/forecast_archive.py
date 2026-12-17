"""The one read boundary for forecast chain history (S0 B19). Read-only.

Every forecast read of the chain goes through ``ArchiveReader``. It adds
three things to whatever ``source`` actually talks to a node:

* a cache, so a block that is already read is not read again (finalized
  history does not change);
* a request budget, counted per read that reaches the source;
* bounded retries for transport faults. A source whose session timed out,
  was closed or lost its connection (``ArchiveSessionLost``) is reopened
  through its ``reopen()`` before the retry; the retry still counts against
  the retries and the budget.

When the budget runs out, the retries run out, a block is above the finalized
head, or a response has the wrong shape, the reader raises
``ArchiveIncomplete``. The collector turns that into a void round for
everyone. A failed read is never treated as "no commitment" or "zero share".

A ``source`` offers six read methods and nothing else:

``genesis_hash() -> 64 hex``
``finalized_head() -> int``
``block_ref(number) -> {"hash": 64 hex, "timestamp_ms": int}``
``block_calls(number) -> [decoded Commitments.set_commitment call, ...]``
``emission_sample(number) -> {netuid: [tao_in_emission, excess_tao]}``
``baseline_snapshot(number) -> {"subnets": {netuid: {...}}, "rank": int, "exponent": int | str}``

A source may also offer ``reopen()``, which replaces a dead node session with
a new one. It reads nothing from the chain.

No method signs, submits or writes. ``SubstrateArchiveSource`` is the live
implementation; tests use an in-memory source and never open a socket.
"""

from __future__ import annotations

import functools
import re

_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
TRANSIENT = (OSError, TimeoutError, ConnectionError)
DEFAULT_REQUEST_BUDGET = 60_000
DEFAULT_RETRIES = 2
DEFAULT_CACHE_ENTRIES = 40_000


class ArchiveIncomplete(Exception):
    """A required read did not complete. The round is void for everyone."""


class ArchiveUnavailable(Exception):
    """A source's retryable fault (timeout, dropped connection, busy node)."""


class ArchiveSessionLost(ArchiveUnavailable):
    """The source's session timed out or is closed: reopen it, then retry."""


def _require(condition, message):
    if not condition:
        raise ArchiveIncomplete("forecast archive: " + message)


def _block(number):
    _require(type(number) is int and 0 <= number < 2**32, "block number")
    return number


def _check_ref(value, number):
    _require(type(value) is dict and set(value) == {"hash", "timestamp_ms"}, "block reference shape")
    _require(type(value["hash"]) is str and _HEX64.fullmatch(value["hash"]), "block hash")
    _require(type(value["timestamp_ms"]) is int and value["timestamp_ms"] > 0, "block timestamp")
    return {"hash": value["hash"], "timestamp_ms": value["timestamp_ms"]}


def _check_calls(value, number):
    _require(type(value) is list, "block calls shape")
    rows = []
    for call in value:
        _require(type(call) is dict and call.get("block_number") == number
                 and type(call.get("extrinsic_index")) is int and call["extrinsic_index"] >= 0,
                 "call does not belong to the requested block")
        rows.append(dict(call))
    _require(len({row["extrinsic_index"] for row in rows}) == len(rows), "duplicate extrinsic index")
    return sorted(rows, key=lambda row: row["extrinsic_index"])


def _check_sample(value, number):
    _require(type(value) is dict, "emission sample shape")
    sample = {}
    for netuid, pair in value.items():
        _require(type(netuid) is int and 0 <= netuid <= 65535, "emission subnet id")
        _require(isinstance(pair, (list, tuple)) and len(pair) == 2
                 and all(type(part) is int and part >= 0 for part in pair), "emission value")
        sample[netuid] = (pair[0], pair[1])
    return sample


def _check_snapshot(value, number):
    _require(type(value) is dict and set(value) == {"subnets", "rank", "exponent"}
             and type(value["subnets"]) is dict, "baseline snapshot shape")
    subnets = {}
    for netuid, row in value["subnets"].items():
        _require(type(netuid) is int and 0 <= netuid <= 65535 and type(row) is dict
                 and set(row) == {"spot", "burn", "enabled"}
                 and type(row["spot"]) is int and row["spot"] >= 0
                 and type(row["burn"]) is int and row["burn"] >= 0
                 and type(row["enabled"]) is bool, "baseline subnet row")
        subnets[netuid] = dict(row)
    # rank and exponent are passed through unchecked: a non-integer gate makes
    # the roll baseline unavailable (carry alone), it does not void the round.
    return {"subnets": subnets, "rank": value["rank"], "exponent": value["exponent"]}


class ArchiveReader:
    """Cache, budget and retries around a read-only ``source``."""

    def __init__(self, source, *, request_budget=DEFAULT_REQUEST_BUDGET, retries=DEFAULT_RETRIES,
                 cache_entries=DEFAULT_CACHE_ENTRIES):
        for name, value, low in (("request budget", request_budget, 1), ("retries", retries, 0),
                                 ("cache entries", cache_entries, 0)):
            if type(value) is not int or value < low:
                raise ValueError(f"forecast archive {name}")
        self._source = source
        self._budget, self._retries, self._cache_entries = request_budget, retries, cache_entries
        self._cache = {}
        self._head = None
        self._genesis = None
        self.requests = self.cache_hits = self.retried = 0

    def stats(self):
        return {"requests": self.requests, "cache_hits": self.cache_hits, "retries": self.retried,
                "request_budget": self._budget}

    def _reopen(self, name):
        reopen = getattr(self._source, "reopen", None)
        if reopen is None:
            return
        try:
            reopen()
        except ArchiveIncomplete:
            raise
        except Exception as error:
            raise ArchiveIncomplete(f"forecast archive: {name} session could not be reopened "
                                    f"({type(error).__name__})") from None

    def _call(self, name, *args):
        last = None
        lost = False
        for _ in range(self._retries + 1):
            _require(self.requests < self._budget, "request budget exhausted")
            if lost:
                self._reopen(name)
                lost = False
            self.requests += 1
            try:
                return getattr(self._source, name)(*args)
            except ArchiveSessionLost as error:
                last, lost = error, True
                self.retried += 1
            except (ArchiveUnavailable, *TRANSIENT) as error:
                last = error
                self.retried += 1
            except ArchiveIncomplete:
                raise
            except Exception as error:  # A malformed or refused read is not retried.
                raise ArchiveIncomplete(f"forecast archive: {name} failed ({type(error).__name__})") from None
        self.retried -= 1  # The final failed attempt was not followed by a retry.
        raise ArchiveIncomplete(f"forecast archive: {name} unavailable after retries "
                                f"({type(last).__name__})") from None

    def genesis_hash(self):
        """The chain's block-0 hash, read once per reader."""
        if self._genesis is None:
            value = self._call("genesis_hash")
            _require(type(value) is str and _HEX64.fullmatch(value) is not None, "genesis hash")
            self._genesis = value
        return self._genesis

    def finalized_head(self):
        """Read once per reader, so one resolution judges every block by one head."""
        if self._head is None:
            head = self._call("finalized_head")
            _require(type(head) is int and 0 <= head < 2**32, "finalized head")
            self._head = head
        return self._head

    def _read(self, name, number, check):
        number = _block(number)
        key = (name, number)
        if key in self._cache:
            self.cache_hits += 1
            return self._cache[key]
        _require(number <= self.finalized_head(), f"block {number} is not finalized")
        value = check(self._call(name, number), number)
        if len(self._cache) < self._cache_entries:
            self._cache[key] = value
        return value

    def block_ref(self, number):
        return self._read("block_ref", number, _check_ref)

    def block_calls(self, number):
        return self._read("block_calls", number, _check_calls)

    def emission_sample(self, number):
        return self._read("emission_sample", number, _check_sample)

    def baseline_snapshot(self, number):
        return self._read("baseline_snapshot", number, _check_snapshot)

    def calls_between(self, first, end):
        """Every decoded commitment call with ``first <= block < end``, in chain order."""
        _require(type(first) is int and type(end) is int and 0 <= first <= end, "block range")
        calls = []
        for number in range(first, end):
            calls.extend(self.block_calls(number))
        return calls


def _guarded(read):
    """Report a lost session as ``ArchiveSessionLost``; leave every other error as it is.

    This includes an ``ArchiveIncomplete`` raised after the session closed: a
    decoder that catches ``ValueError`` (``ReportRpcTimeout`` is one) would
    otherwise turn a timeout into "unreadable"."""
    @functools.wraps(read)
    def guarded(self, *args):
        try:
            return read(self, *args)
        except ArchiveUnavailable:
            raise
        except Exception as error:
            if self._session_lost(error):
                raise ArchiveSessionLost(f"{read.__name__} ({type(error).__name__})") from None
            raise
    return guarded


class SubstrateArchiveSource:
    """Live source over an already connected read-only SDK session.

    Uses the existing collector's block decoder, so a forecast call is decoded
    exactly like a report call (signer, proxy routing, success events). The
    session is supplied by the caller; this class opens no connection, holds no
    wallet and issues only state and block reads.

    Not yet run against a live node. ``baseline_snapshot`` decodes raw storage
    through ``forecast_chain_reader`` and is covered offline against recorded
    runtime-483 metadata; confirming it against a node is a rehearsal (S5) step.
    Any read it cannot decode exactly makes the round void for everyone.
    """

    def __init__(self, substrate, *, mining_netuid, reopen=None):
        self._substrate = substrate
        self._netuid = mining_netuid
        self._open_session = reopen

    def reopen(self):
        """Replace the session with a new one from the caller's own ``reopen``
        (the same constructor that opened the first). Reads nothing."""
        if self._open_session is None:
            raise ArchiveIncomplete("forecast archive: the node session is lost and cannot be reopened")
        self._substrate = self._open_session()

    def _session_lost(self, error):
        """The session is dead, so a retry on it would fail the same way.

        That is: a timeout (the bounded SDK then closes its session and refuses
        every request); any failure once it has closed; a dropped websocket
        (closed with no close frame, or reset), which the SDK does not
        reconnect because it runs with ``auto_reconnect=False``; and any failure
        once the websocket reports it is no longer connected (a close frame
        surfaces as an undecodable empty reply). A malformed reply on a
        connected socket is not a lost session."""
        from .backing.sdk_client import ReportRpcTimeout
        lost = (ReportRpcTimeout, OSError)
        try:
            from websocket import WebSocketException
        except ImportError:   # No websocket client installed: only the other checks apply.
            pass
        else:
            lost += (WebSocketException,)
        socket = getattr(self._substrate, "websocket", None)
        return (isinstance(error, lost)
                or getattr(self._substrate, "_report_closed", False) is True
                or (socket is not None and getattr(socket, "connected", True) is False))

    def _rpc(self, method, params):
        response = self._substrate.rpc_request(method, params)
        if type(response) is not dict or "result" not in response or response.get("error"):
            raise ArchiveUnavailable(method)
        return response["result"]

    def _hash(self, number):
        value = self._rpc("chain_getBlockHash", [number])
        if type(value) is not str or re.fullmatch(r"0x[0-9a-f]{64}", value) is None:
            raise ArchiveUnavailable("block hash")
        return value

    @_guarded
    def genesis_hash(self):
        return self._hash(0)[2:]

    @_guarded
    def finalized_head(self):
        header = self._rpc("chain_getHeader", [self._rpc("chain_getFinalizedHead", [])])
        return int(header["number"], 16)

    def _row(self, number):
        from .backing.collector import _timestamp_ms
        block_hash = self._hash(number)
        timestamp = _timestamp_ms(self._substrate.get_block(block_hash=block_hash))
        # Canonical hash at a height at or below the finalized head.
        return {"hash": block_hash, "number": number, "timestamp_ms": timestamp,
                "finalized": True, "finality": {"matches": True, "method": "canonical-below-finalized-head"}}

    @_guarded
    def block_ref(self, number):
        row = self._row(number)
        return {"hash": row["hash"][2:], "timestamp_ms": row["timestamp_ms"]}

    @_guarded
    def block_calls(self, number):
        from .backing.collector import _decode_block
        calls, _raw = _decode_block(self._substrate, self._row(number), mining_netuid=self._netuid)
        return calls

    @_guarded
    def emission_sample(self, number):
        block_hash = self._hash(number)
        sample = {}
        for name, index in (("SubnetTaoInEmission", 0), ("SubnetExcessTao", 1)):
            for key, value in self._substrate.query_map("SubtensorModule", name, block_hash=block_hash):
                netuid = getattr(key, "value", key)
                amount = getattr(value, "value", value)
                pair = sample.setdefault(int(netuid), [0, 0])
                pair[index] = int(amount)
        return sample

    @_guarded
    def baseline_snapshot(self, number):
        from .forecast_chain_reader import read_baseline_snapshot, sdk_layout
        block_hash = self._hash(number)
        return read_baseline_snapshot(self._rpc, block_hash, sdk_layout(self._substrate, block_hash))
