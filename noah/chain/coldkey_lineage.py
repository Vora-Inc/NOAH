"""Coldkey-swap lineage: carry a miner's history to the coldkey it swapped to.

Bittensor's ``swap_coldkey`` keeps every UID and hotkey and changes only the
owning coldkey. Without this module the new coldkey starts with no history and
the old coldkey's history is left as an unclaimed (vacated) row.

Every validator must reach the same answer from chain data alone, so a swap is
accepted only when two independent chain facts agree:

* the ``SubtensorModule.ColdkeySwapped(old, new)`` event, recorded with its
  block by the day collection from the event lists both agreeing readers
  already fetch (only while lineage is configured); and
* the ``ColdkeyRoot`` / ``ColdkeySuccessor`` storage maps, read through both
  readers at the scored day's last block for each seat coldkey and the members
  of its lineage.

Reads this adds per scored day, per reader: one ``ColdkeyRoot`` and one
``ColdkeySuccessor`` storage read, at the scored day's last block, for each
seat coldkey; for each non-repeat coldkey recorded swapping into a seat's
lineage, up to the first one confirmed; for a seat coldkey's own successor;
and, under full collection, for each coldkey on the stored path from a
lineage's origin to its first member. When a recorded swap's old coldkey
names its new coldkey as successor, ``ColdkeySuccessor`` of the old coldkey
is also read at the last block before the first day this store collected
swaps for. Collection reads no extra event lists; on a block that carries a
swap it repeats the block-hash read that already guards recorded findings.

Lineages are walked only from current seat coldkeys, backward through the
recorded swaps into them, ordered by (block, event ordinal). A swap that
touches no seat lineage is kept as unconfirmed and never refuses a day.

The one-way rule. History carries along a chain of swaps out, of any length
(``A -> B``, ``A -> B -> C -> D`` ...), in which each coldkey swaps out at most
once. Since the activation day, a coldkey is a *repeat* if it swaps out more
than once, swaps out into itself, or swaps out into a coldkey that had already
swapped out (``A -> B -> A``). Repeats are decided from swaps out only: a swap
into a coldkey needs no consent from its owner, so nobody can make another
wallet a repeat. Every recorded swap that involves a repeat is unconfirmed:
nothing carries, each coldkey keeps its own rows, and the day is not refused.

A recorded swap ``old -> new`` between two non-repeats is a lineage step when
storage names ``new`` as ``ColdkeySuccessor[old]`` and ``old`` had no
successor at the last block before collection began. Subtensor v501 writes a
successor only when none is in place and only on a swap out of ``old``, so
that one swap wrote it; a merge into a used coldkey writes nothing. For each
coldkey the earliest such step into it is taken; a later swap into a chain
member is someone else's merge and changes nothing for the chain.

Outcomes, for a seat's lineage:

* the steps are accepted. Each member's rows count for the seat's current
  coldkey only inside the member's tenure (between the swap into it and the
  swap out of it). A member's rows outside its tenure stay its own: an old
  coldkey that registers again is scored as itself.
* an unconfirmed swap (a repeat, a merge, or a swap from a coldkey whose
  successor was already in place) moves no history and is recorded.
* storage names steps into the lineage that no recorded event explains:
  under full collection they happened before activation and move no history.

The day is refused for a seat, by name, only for storage subtensor v501
cannot produce, or a store that did not collect what it needs:

* storage contradicts itself (a successor with no ``ColdkeyRoot``, a
  successor cycle, a step's receiver naming another origin with no recorded
  swap into it since), or names a step with no recorded event after a
  recorded step of the same chain, or the store holds no collection for the
  activation day or later: :class:`ColdkeyLineageInconsistent` or
  :class:`ColdkeySwapEventMissing`;
* storage says a coldkey descends from another, no recorded swap touches it,
  and the store has not collected swaps for every day from the activation day
  through the scored day: :class:`ColdkeySwapEventMissing`.

Lineage applies only to scored days at or after a configured activation day.
With no activation day (the default) collection writes none of this module's
tables and callers keep the raw store, so historical scores and receipts stay
byte-identical.
"""

from dataclasses import dataclass
from pathlib import Path
import sqlite3

from .sources import Refusal
from .ss58 import NotAnAddress, address_of, public_key_of

#: Stands in for "no upper bound" in block comparisons (SQLite INTEGER range).
_FOREVER = 2**62

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS coldkey_swap ("
    " block INTEGER NOT NULL CHECK (block > 0),"
    " event_ordinal INTEGER NOT NULL CHECK (event_ordinal >= 0),"
    " day INTEGER NOT NULL CHECK (day >= 0),"
    " old_coldkey TEXT NOT NULL CHECK (length(old_coldkey) > 0),"
    " new_coldkey TEXT NOT NULL CHECK (length(new_coldkey) > 0),"
    " block_hash TEXT NOT NULL,"
    " PRIMARY KEY (block, event_ordinal))",
    "CREATE TABLE IF NOT EXISTS coldkey_swap_scan ("
    " day INTEGER NOT NULL PRIMARY KEY CHECK (day >= 0),"
    " from_block INTEGER NOT NULL CHECK (from_block > 0),"
    " to_block INTEGER NOT NULL CHECK (to_block >= from_block))",
    # ColdkeySuccessor at a block before collection began, written once after
    # both readers agreed, so a later day never asks a node for that old state.
    "CREATE TABLE IF NOT EXISTS coldkey_lineage_read ("
    " block INTEGER NOT NULL CHECK (block >= 0),"
    " coldkey TEXT NOT NULL CHECK (length(coldkey) > 0),"
    " successor TEXT CHECK (successor IS NULL OR length(successor) > 0),"
    " PRIMARY KEY (block, coldkey))",
    # Owner[hotkey] at the block before a recorded swap, written once after
    # both readers agreed: which coldkey held a seat's hotkey when it moved.
    "CREATE TABLE IF NOT EXISTS coldkey_lineage_owner_read ("
    " block INTEGER NOT NULL CHECK (block >= 0),"
    " hotkey TEXT NOT NULL CHECK (length(hotkey) > 0),"
    " owner TEXT CHECK (owner IS NULL OR length(owner) > 0),"
    " PRIMARY KEY (block, hotkey))",
    # Keys[netuid, uid] at the block before a recorded swap, written once
    # after both readers agreed: which hotkey the seat held when it moved.
    "CREATE TABLE IF NOT EXISTS coldkey_lineage_seat_read ("
    " block INTEGER NOT NULL CHECK (block >= 0),"
    " uid INTEGER NOT NULL CHECK (uid >= 0),"
    " hotkey TEXT CHECK (hotkey IS NULL OR length(hotkey) > 0),"
    " PRIMARY KEY (block, uid))",
)
TABLES = ("coldkey_swap", "coldkey_swap_scan")
#: Every table this module may create. A store holding any of them must drop
#: all of them before code without lineage support opens it.
ALL_TABLES = TABLES + (
    "coldkey_lineage_read", "coldkey_lineage_owner_read", "coldkey_lineage_seat_read"
)

#: Store tables that name a wallet, with the block that dates each row.
#: ``owner_at_deposit`` is also a wallet, dated by the same row block.
_WALLET_TABLES = (
    "attributed_pay",
    "locked_pay",
    "locked_pay_unreadable",
    "noah_deposit",
    "foreign_deposit",
    "holding_sample",
    "holding_position",
    "epoch_holding_cache",
)


class ColdkeyLineageRefused(Refusal):
    """A coldkey lineage cannot be established from agreeing chain facts."""


class ColdkeySwapEventMissing(ColdkeyLineageRefused):
    """Lineage storage names a swap that this store recorded no event for."""


class ColdkeyLineageInconsistent(ColdkeyLineageRefused):
    """Lineage storage or recorded events do not describe one ordered lineage."""


class ColdkeySwapChanged(ColdkeyLineageRefused):
    """A recorded swap event differs from what the chain reports now."""


class ColdkeyLineageReadChanged(ColdkeyLineageRefused):
    """A stored lineage read differs from what the readers report now."""


class NotAColdkeySwapEvent(ColdkeyLineageRefused):
    """A ColdkeySwapped event did not decode in its declared shape."""


@dataclass(frozen=True)
class ColdkeySwap:
    block: int
    event_ordinal: int
    old_coldkey: str
    new_coldkey: str
    block_hash: str


# ------------------------------------------------------------- decoding ----


def _address(value, what, block):
    """SS58 text, ``0x`` + 64 hex digits, or 32 raw bytes -> SS58 text."""
    if isinstance(value, str) and value.startswith("0x") and len(value) == 66:
        try:
            return address_of(bytes.fromhex(value[2:]))
        except ValueError as exc:
            raise NotAColdkeySwapEvent(f"{what} of ColdkeySwapped at block {block}: {exc}") from exc
    if isinstance(value, (bytes, bytearray)) or (
        isinstance(value, (list, tuple))
        and len(value) == 32
        and all(isinstance(b, int) and not isinstance(b, bool) and 0 <= b < 256 for b in value)
    ):
        if len(value) != 32:
            raise NotAColdkeySwapEvent(f"{what} of ColdkeySwapped at block {block} is not 32 bytes")
        return address_of(bytes(value))
    try:
        return address_of(public_key_of(value))
    except (NotAnAddress, TypeError, ValueError) as exc:
        raise NotAColdkeySwapEvent(f"{what} of ColdkeySwapped at block {block}: {exc}") from exc


def coldkey_swaps_in_block(events, *, block, block_hash):
    """Every ``SubtensorModule.ColdkeySwapped`` in one block's agreed events.

    The event declares two named fields (``old_coldkey``, ``new_coldkey``).
    A positional pair is accepted in that declared order; any other shape is a
    refusal rather than a guess. Addresses are normalised to the subnet's SS58
    text, the same form seat owners are read in."""
    swaps = []
    for record in events or ():
        if record.get("module_id") != "SubtensorModule" or record.get("event_id") != "ColdkeySwapped":
            continue
        attributes = record.get("attributes")
        if isinstance(attributes, dict):
            if set(attributes) != {"old_coldkey", "new_coldkey"}:
                raise NotAColdkeySwapEvent(
                    f"ColdkeySwapped at block {block} carried fields {sorted(attributes)}"
                )
            old, new = attributes["old_coldkey"], attributes["new_coldkey"]
        elif isinstance(attributes, (list, tuple)) and len(attributes) == 2:
            old, new = attributes
        else:
            raise NotAColdkeySwapEvent(f"ColdkeySwapped at block {block} carried {attributes!r}")
        ordinal = record.get("ordinal_in_block")
        if isinstance(ordinal, bool) or not isinstance(ordinal, int) or ordinal < 0:
            raise NotAColdkeySwapEvent(f"ColdkeySwapped at block {block} has no event position")
        swaps.append(
            ColdkeySwap(
                block=block,
                event_ordinal=ordinal,
                old_coldkey=_address(old, "old_coldkey", block),
                new_coldkey=_address(new, "new_coldkey", block),
                block_hash=block_hash,
            )
        )
    return swaps


# ---------------------------------------------------------------- store ----


def _tables_exist(conn):
    names = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN (?, ?)", TABLES
        )
    }
    return names == set(TABLES)


def _ensure_tables(conn):
    with conn:
        for statement in SCHEMA:
            conn.execute(statement)


def record_swaps(store, swaps, *, day):
    """Record swaps exactly once; a different answer for the same event refuses."""
    if not swaps:
        return
    conn = store._conn
    _ensure_tables(conn)
    with conn:
        for swap in swaps:
            row = conn.execute(
                "SELECT day, old_coldkey, new_coldkey, block_hash FROM coldkey_swap "
                "WHERE block = ? AND event_ordinal = ?",
                (swap.block, swap.event_ordinal),
            ).fetchone()
            wanted = (day, swap.old_coldkey, swap.new_coldkey, swap.block_hash)
            if row is None:
                conn.execute(
                    "INSERT INTO coldkey_swap (block, event_ordinal, day, old_coldkey, "
                    "new_coldkey, block_hash) VALUES (?, ?, ?, ?, ?, ?)",
                    (swap.block, swap.event_ordinal) + wanted,
                )
            elif tuple(row) != wanted:
                raise ColdkeySwapChanged(
                    f"the coldkey swap at block {swap.block} event {swap.event_ordinal} was "
                    f"recorded as {tuple(row)!r} and reads as {wanted!r} now"
                )


def record_scan(store, *, day, day_from_block, started_at, through_block):
    """Extend this day's contiguous swap-collection coverage.

    Coverage only grows from the day's first block without a gap, so a day
    partly collected by code that did not record swaps never reads as covered."""
    conn = store._conn
    _ensure_tables(conn)
    with conn:
        row = conn.execute(
            "SELECT from_block, to_block FROM coldkey_swap_scan WHERE day = ?", (day,)
        ).fetchone()
        if started_at == day_from_block:
            if row is None or row[0] != day_from_block or row[1] < through_block:
                conn.execute(
                    "INSERT OR REPLACE INTO coldkey_swap_scan (day, from_block, to_block) "
                    "VALUES (?, ?, ?)",
                    (day, day_from_block, through_block),
                )
        elif row is not None and row[0] == day_from_block and row[1] + 1 >= started_at:
            if through_block > row[1]:
                conn.execute(
                    "UPDATE coldkey_swap_scan SET to_block = ? WHERE day = ?",
                    (through_block, day),
                )


def stored_swaps(store, *, through_block):
    conn = store._conn
    if not _tables_exist(conn):
        return []
    rows = conn.execute(
        "SELECT block, event_ordinal, day, old_coldkey, new_coldkey FROM coldkey_swap "
        "WHERE block <= ? ORDER BY block, event_ordinal",
        (through_block,),
    ).fetchall()
    return [tuple(row) for row in rows]


def swap_scan_complete(store, day):
    """Whether this day's swap collection covers exactly its scanned range."""
    conn = store._conn
    if not _tables_exist(conn) or not store.day_was_scanned(day):
        return False
    row = conn.execute(
        "SELECT from_block, to_block FROM coldkey_swap_scan WHERE day = ?", (day,)
    ).fetchone()
    return row is not None and tuple(row) == tuple(store.scanned_range(day))


def stored_successor(store, *, block, coldkey):
    """``(True, successor)`` for a stored pre-collection read, else ``(False, None)``."""
    conn = store._conn
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='coldkey_lineage_read'"
    ).fetchone()
    if not exists:
        return False, None
    row = conn.execute(
        "SELECT successor FROM coldkey_lineage_read WHERE block = ? AND coldkey = ?",
        (block, coldkey),
    ).fetchone()
    return (False, None) if row is None else (True, row[0])


def record_successor(store, *, block, coldkey, successor):
    """Record an agreed pre-collection read once. The same answer again is a
    no-op; a different answer is refused and the stored one is kept."""
    seen, stored = stored_successor(store, block=block, coldkey=coldkey)
    if seen:
        if stored != successor:
            raise ColdkeyLineageReadChanged(
                f"ColdkeySuccessor[{coldkey}] at block {block} was stored as {stored!r} and "
                f"reads as {successor!r} now; a past block does not change, so neither is used"
            )
        return
    conn = store._conn
    _ensure_tables(conn)
    with conn:
        conn.execute(
            "INSERT INTO coldkey_lineage_read (block, coldkey, successor) VALUES (?, ?, ?)",
            (block, coldkey, successor),
        )


def stored_owner(store, *, block, hotkey):
    """``(True, owner)`` for a stored ``Owner[hotkey]`` read, else ``(False, None)``."""
    conn = store._conn
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='coldkey_lineage_owner_read'"
    ).fetchone()
    if not exists:
        return False, None
    row = conn.execute(
        "SELECT owner FROM coldkey_lineage_owner_read WHERE block = ? AND hotkey = ?",
        (block, hotkey),
    ).fetchone()
    return (False, None) if row is None else (True, row[0])


def owner_before(chain, store, *, block, hotkey):
    """``Owner[hotkey]`` at ``block - 1``, read once through both readers and kept."""
    at = block - 1
    seen, owner = stored_owner(store, block=at, hotkey=hotkey)
    if seen:
        return owner
    answer = chain.hotkey_owners([hotkey], at)
    if hotkey not in answer:
        raise ColdkeyLineageInconsistent(f"no owner answer for {hotkey} at block {at}")
    owner = answer[hotkey]
    conn = store._conn
    _ensure_tables(conn)
    with conn:
        conn.execute(
            "INSERT INTO coldkey_lineage_owner_read (block, hotkey, owner) VALUES (?, ?, ?)",
            (at, hotkey, owner),
        )
    return owner


def stored_seat_hotkey(store, *, block, uid):
    """``(True, hotkey)`` for a stored ``Keys[netuid, uid]`` read, else ``(False, None)``."""
    conn = store._conn
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='coldkey_lineage_seat_read'"
    ).fetchone()
    if not exists:
        return False, None
    row = conn.execute(
        "SELECT hotkey FROM coldkey_lineage_seat_read WHERE block = ? AND uid = ?", (block, uid)
    ).fetchone()
    return (False, None) if row is None else (True, row[0])


def seat_hotkey_before(chain, store, *, block, uid):
    """``Keys[netuid, uid]`` at ``block - 1``, agreed by both readers and kept."""
    at = block - 1
    seen, hotkey = stored_seat_hotkey(store, block=at, uid=uid)
    if seen:
        return hotkey
    hotkey = chain.seat_hotkeys(at).get(uid)
    conn = store._conn
    _ensure_tables(conn)
    with conn:
        conn.execute(
            "INSERT INTO coldkey_lineage_seat_read (block, uid, hotkey) VALUES (?, ?, ?)",
            (at, uid, hotkey),
        )
    return hotkey


def collection_start(store, from_day):
    """The first block this store collected swaps for, on or after ``from_day``."""
    row = None
    if _tables_exist(store._conn):
        row = store._conn.execute(
            "SELECT MIN(from_block) FROM coldkey_swap_scan WHERE day >= ?", (from_day,)
        ).fetchone()
    if row is not None and row[0] is not None:
        return row[0]
    if store.day_was_scanned(from_day):
        return store.scanned_range(from_day)[0]
    raise ColdkeyLineageInconsistent(
        f"this store holds no collection for activation day {from_day} or later, "
        f"so the lineage storage before the recorded swaps cannot be read"
    )


# ----------------------------------------------------------- resolution ----


@dataclass(frozen=True)
class Member:
    coldkey: str
    from_block: int  # first block whose rows count for this member (0: all earlier)
    until_block: int  # first block whose rows no longer count (_FOREVER: none)


class Lineage:
    """Accepted lineages as of one scored day, plus what was seen and not used.

    Under the one-way rule a coldkey swaps out of at most one lineage, so it is
    a member of at most one; tenures are still checked never to overlap."""

    def __init__(self, *, from_day, read_block, chains, unconfirmed, pre_activation, repeats=()):
        self.from_day = from_day
        self.read_block = read_block
        #: Coldkeys that broke the one-way rule since the activation day.
        self.repeats = tuple(sorted(set(repeats)))
        #: {current coldkey: (Member, ...)} oldest first; the last is current.
        self.chains = dict(sorted(chains.items()))
        self.unconfirmed = tuple(unconfirmed)
        self.pre_activation = tuple(pre_activation)
        self._tenures = {}
        for current, members in self.chains.items():
            for member in members:
                self._tenures.setdefault(member.coldkey, []).append((member, current))
        for coldkey, tenures in self._tenures.items():
            tenures.sort(key=lambda pair: pair[0].from_block)
            for (left, _), (right, _) in zip(tenures, tenures[1:]):
                if right.from_block < left.until_block:
                    raise ColdkeyLineageInconsistent(
                        f"{coldkey} has overlapping tenures in coldkey lineages"
                    )

    def __bool__(self):
        return bool(self.chains)

    def owner_at(self, coldkey, block):
        """The coldkey a row of ``coldkey`` at ``block`` counts for: the
        lineage's current coldkey inside one of the member's tenures, and the
        coldkey itself everywhere else (a coldkey in no lineage, or an old
        coldkey acting on its own after it swapped away)."""
        for member, current in self._tenures.get(coldkey, ()):
            if member.from_block <= block < member.until_block:
                return current
        return coldkey

    def member_at(self, current, block):
        """Which member of ``current``'s lineage owned at ``block``."""
        for member in self.chains.get(current, ()):
            if member.from_block <= block < member.until_block:
                return member.coldkey
        return current

    def members_of(self, current):
        return tuple(dict.fromkeys(member.coldkey for member in self.chains.get(current, ())))

    def evidence(self):
        return {
            "fromDay": self.from_day,
            "readBlock": self.read_block,
            "lineages": [
                {
                    "coldkey": current,
                    "members": [
                        {
                            "coldkey": m.coldkey,
                            "fromBlock": m.from_block,
                            "untilBlock": None if m.until_block == _FOREVER else m.until_block,
                        }
                        for m in members
                    ],
                }
                for current, members in self.chains.items()
            ],
            "unconfirmedSwaps": [
                {"block": b, "eventOrdinal": o, "oldColdkey": old, "newColdkey": new}
                for b, o, _day, old, new in self.unconfirmed
            ],
            "preActivationSwaps": [
                {"oldColdkey": old, "newColdkey": new} for old, new in self.pre_activation
            ],
            "repeatColdkeys": list(self.repeats),
        }

    @classmethod
    def from_evidence(cls, document):
        """Rebuild a Lineage from :meth:`evidence` (for replays and reports)."""
        chains = {}
        for entry in document.get("lineages", ()):
            chains[entry["coldkey"]] = tuple(
                Member(
                    m["coldkey"],
                    m["fromBlock"],
                    _FOREVER if m["untilBlock"] is None else m["untilBlock"],
                )
                for m in entry["members"]
            )
        return cls(
            from_day=document.get("fromDay"),
            read_block=document.get("readBlock"),
            chains=chains,
            unconfirmed=[
                (s["block"], s["eventOrdinal"], None, s["oldColdkey"], s["newColdkey"])
                for s in document.get("unconfirmedSwaps", ())
            ],
            pre_activation=[
                (s["oldColdkey"], s["newColdkey"]) for s in document.get("preActivationSwaps", ())
            ],
            repeats=document.get("repeatColdkeys", ()),
        )


def _latest(events, before):
    """The last of ``events`` (sorted by position) strictly before ``before``."""
    found = None
    for event in events or ():
        if event[:2] >= before:
            break
        found = event
    return found


def repeat_coldkeys(events):
    """Coldkeys that break the one-way rule, decided from their swaps out only.

    A coldkey is a repeat if it swaps out more than once, swaps out into
    itself, or swaps out into a coldkey that had already swapped out (a swap
    back along its own chain, ``A -> B -> A``). A swap *into* a coldkey never
    makes that coldkey a repeat: it needs no consent from the receiver."""
    away = {}
    for event in events:
        away.setdefault(event[3], []).append(event)
    repeats = set()
    for old, out in away.items():
        if len(out) > 1:
            repeats.add(old)
            continue
        (event,) = out
        new = event[4]
        if new == old or any(e[:2] < event[:2] for e in away.get(new, ())):
            repeats.add(old)
    return repeats


def _walk_back(tip, into, away, confirmed):
    """Confirmed swaps leading into ``tip``, oldest first, as ``(walk, steps)``.

    ``steps[i]`` moved ``walk[i]`` to ``walk[i + 1]``; ``walk[-1]`` is ``tip``.
    For each coldkey the walk takes the earliest swap into it, before the step
    it feeds and after the coldkey's own previous swap out, that
    ``confirmed(event)`` accepts. Any later swap into the same coldkey is
    someone else's merge and changes nothing. Each step is strictly earlier
    than the one it feeds, so the walk ends."""
    walk, steps, position = [tip], [], (_FOREVER, 0)
    while True:
        current = walk[-1]
        left = _latest(away.get(current), position)
        floor = left[:2] if left is not None else (-1, -1)
        came = next(
            (
                event
                for event in into.get(current) or ()
                if floor < event[:2] < position and confirmed(event)
            ),
            None,
        )
        if came is None:
            break
        steps.append(came)
        walk.append(came[3])
        position = came[:2]
    walk.reverse()
    steps.reverse()
    return walk, steps


def resolve(chain, store, *, seat_coldkeys, eval_day, to_block, from_day):
    """Accepted lineages for ``eval_day``, or ``None`` when lineage is inactive.

    ``chain.coldkey_lineage(coldkeys, block)`` returns ``{coldkey: (ColdkeyRoot,
    successor)}`` (``None`` for an absent entry) agreed by both readers. Only
    seat coldkeys, the coldkeys recorded swapping into their lineages and the
    coldkeys storage names as their origins are read or judged."""
    if from_day is None or eval_day < from_day:
        return None
    events = [e for e in stored_swaps(store, through_block=to_block) if e[2] >= from_day]
    into, away = {}, {}
    for event in events:  # already in (block, event ordinal) order
        into.setdefault(event[4], []).append(event)
        away.setdefault(event[3], []).append(event)
    repeats = repeat_coldkeys(events)
    recorded_pairs = {(event[3], event[4]) for event in events}
    facts = {}

    def read(keys):
        missing = sorted(set(keys) - set(facts))
        if missing:
            answer = chain.coldkey_lineage(missing, to_block)
            for key in missing:
                if key not in answer:
                    raise ColdkeyLineageInconsistent(f"no lineage answer for {key}")
                origin, successor = answer[key]
                facts[key] = (origin, successor)

    def origin_of(coldkey):
        stored = facts[coldkey][0]
        return stored if stored is not None else coldkey

    window = {}

    def successor_before_window(coldkey):
        """``ColdkeySuccessor[coldkey]`` at the block before recorded collection.

        Read through the same agreeing readers, at the last block before the
        first day this store collected swaps for (on or after the activation
        day). It tells whether a successor written before activation was
        already in place when the recorded events begin. The agreed answer
        is stored once, so later days read it from the store and never ask a
        node for that old state again."""
        if "block" not in window:
            window["block"] = max(collection_start(store, from_day) - 1, 0)
        block = window["block"]
        if coldkey not in window:
            seen, successor = stored_successor(store, block=block, coldkey=coldkey)
            if not seen:
                answer = chain.coldkey_lineage([coldkey], block)
                if coldkey not in answer:
                    raise ColdkeyLineageInconsistent(f"no lineage answer for {coldkey}")
                successor = answer[coldkey][1]
                record_successor(store, block=block, coldkey=coldkey, successor=successor)
            window[coldkey] = successor
        return window[coldkey]

    def confirmed(event):
        """Whether recorded swap ``event`` is a one-way lineage step.

        Neither coldkey may be a repeat. Storage must name ``new`` as the
        successor of ``old``, and ``old`` must have had no successor when
        collection began: ``old`` swaps out once since then, and only a swap
        out of ``old`` writes its successor, so this swap wrote it. A swap the
        runtime did not write (a merge into a used coldkey, or a swap from a
        coldkey whose successor was already in place) is not a step."""
        old, new = event[3], event[4]
        if old in repeats or new in repeats:
            return False
        read([old])
        if facts[old][1] != new:
            return False
        return successor_before_window(old) is None

    def require_root(coldkey):
        """A coldkey that is some coldkey's successor received a
        storage-writing swap, which always sets its ``ColdkeyRoot``; the
        runtime never removes one."""
        read([coldkey])
        if facts[coldkey][0] is None:
            raise ColdkeyLineageInconsistent(
                f"lineage storage at block {to_block} names {coldkey} as a successor, "
                f"but {coldkey} has no ColdkeyRoot"
            )

    def written_since_collection(old, new):
        """Whether the recorded swap ``old -> new`` wrote ``ColdkeySuccessor[old]``."""
        return (old, new) in recorded_pairs and successor_before_window(old) != new

    covered = {}

    def all_covered():
        if "value" not in covered:
            covered["value"] = all(
                swap_scan_complete(store, d) for d in range(from_day, eval_day + 1)
            )
        return covered["value"]

    def earlier_steps(first):
        """Steps storage names into ``first`` that no confirmed swap explains.

        Followed from the stored origin of ``first`` along ``ColdkeySuccessor``.
        Steps the store holds no event for happened before activation and move
        no history. Returns them, or ``()`` when storage does not lead from the
        origin to ``first`` (a later swap rewrote part of it)."""
        origin = facts[first][0]
        if origin is None or origin == first:
            return ()
        if not any(first in side for side in (into, away)):
            # Storage says swaps led into this coldkey, and no recorded swap
            # touches it. Under full collection they predate activation.
            if not all_covered():
                raise ColdkeySwapEventMissing(
                    f"lineage storage at block {to_block} says {first} descends from "
                    f"{origin}, and this store recorded no ColdkeySwapped event touching "
                    f"{first}; it has not collected swap events for every day from "
                    f"{from_day} through {eval_day}. Re-collect those days before scoring "
                    f"day {eval_day}."
                )
        elif not all_covered():
            return ()
        path = [origin]
        read(path)
        while path[-1] != first:
            successor = facts[path[-1]][1]
            if successor is None:
                return ()
            if successor in path:
                raise ColdkeyLineageInconsistent(
                    f"ColdkeySuccessor from {origin} at block {to_block} runs in a cycle "
                    f"through {successor}"
                )
            require_root(successor)
            path.append(successor)
        pairs = list(zip(path, path[1:]))
        written = [written_since_collection(a, b) for a, b in pairs]
        seen_written = unrecorded_after = False
        for pair, wrote in zip(pairs, written):
            if seen_written and pair not in recorded_pairs:
                unrecorded_after = True
            seen_written = seen_written or wrote
        if unrecorded_after:
            # A swap written after collection began clears its receiver's
            # successor, so every later successor on the path was written
            # after it too, and must have a recorded event.
            raise ColdkeySwapEventMissing(
                f"lineage storage at block {to_block} names swaps from {origin} into "
                f"{first} with no recorded ColdkeySwapped event, after a recorded swap of "
                f"the same lineage. Re-collect the days since {from_day}."
            )
        return tuple(pair for pair, w in zip(pairs, written) if not w)

    seats = sorted(set(seat_coldkeys))
    read(seats)
    used, chains, pre_activation = set(), {}, []
    for tip in seats:
        successor = facts[tip][1]
        if successor is not None:
            require_root(successor)
        walk, steps = _walk_back(tip, into, away, confirmed)
        for (old, new), step in zip(zip(walk, walk[1:]), steps):
            read([new])
            later = any(e[:2] > step[:2] for e in into.get(new, ()))
            if origin_of(new) != origin_of(old) and not later:
                # The swap wrote ColdkeyRoot[new] from old's origin, and no
                # recorded swap into new since could have rewritten it.
                raise ColdkeyLineageInconsistent(
                    f"ColdkeySuccessor[{old}] is {new} at block {to_block}, but {new} "
                    f"names origin {origin_of(new)}, not {origin_of(old)}, and no recorded "
                    f"swap into {new} since could have rewritten it"
                )
        pre_activation.extend(earlier_steps(walk[0]))
        if not steps:
            continue
        earlier = _latest(away.get(walk[0]), steps[0][:2])
        members = []
        for index, coldkey in enumerate(walk):
            low = (earlier[0] if earlier else 0) if index == 0 else steps[index - 1][0]
            high = steps[index][0] if index < len(steps) else _FOREVER
            if high <= low:
                continue  # an empty tenure: chained swaps inside one block
            members.append(Member(coldkey, low, high))
        used.update(steps)
        if len(members) > 1:
            chains[tip] = tuple(members)

    unconfirmed = [event for event in events if event not in used]
    return Lineage(
        from_day=from_day,
        read_block=to_block,
        chains=chains,
        unconfirmed=unconfirmed,
        pre_activation=sorted(set(pre_activation)),
        repeats=repeats,
    )


def hotkey_holders(chain, store, lineage, *, coldkey, uid, since_block, registered_block):
    """Coldkeys that held seat ``uid`` since its registration, ending at ``coldkey``.

    The walk is keyed by the seat, not by a hotkey string, so a hotkey swap
    (which keeps the uid) cannot hide an earlier holder. Two chain facts,
    never who swapped into whom:

    * attributed pay on ``uid`` since ``since_block`` and the uid's current
      registration, recorded against the coldkey that owned the seat's
      hotkey at that block; and
    * the seat's own path through the recorded swaps. Walking back from
      ``coldkey``, a recorded swap ``old -> holder`` moved the seat only if,
      just before that swap's block, the seat's hotkey (``Keys[netuid, uid]``)
      was owned by ``old`` (or a chain of earlier swaps in the same block led
      from that owner to ``old``). A holder never paid on the seat is still
      found this way.

    The walk stops at ``registered_block`` (``BlockAtRegistration`` of the
    uid now): a new registration of the uid starts fresh. A coldkey that
    never owned the seat's hotkey (a stranger swapping into a holder) is
    never on the path. ``Keys`` and ``Owner`` answers are stored once
    (:func:`seat_hotkey_before`, :func:`owner_before`)."""
    conn = store._conn
    holders = {coldkey}
    holders.update(
        row[0]
        for row in conn.execute(
            "SELECT DISTINCT coldkey FROM attributed_pay WHERE uid = ? AND block >= ? AND block > ?",
            (uid, since_block, registered_block),
        )
    )
    swaps = [
        s for s in stored_swaps(store, through_block=lineage.read_block)
        if s[2] >= lineage.from_day and s[0] > registered_block
    ]
    into = {}
    for swap in swaps:
        into.setdefault(swap[4], []).append(swap)

    def reaches(owner, swap):
        # Follow earlier swaps in the same block back from the sender.
        sender, ordinal = swap[3], swap[1]
        while sender != owner:
            prior = [
                s for s in into.get(sender, ()) if s[0] == swap[0] and s[1] < ordinal
            ]
            if not prior:
                return False
            sender, ordinal = prior[-1][3], prior[-1][1]
        return True

    holder, position = coldkey, (_FOREVER, 0)
    while True:
        moved = None
        for swap in reversed([s for s in into.get(holder, ()) if s[:2] < position]):
            hotkey = seat_hotkey_before(chain, store, block=swap[0], uid=uid)
            if hotkey is None:
                break  # the seat was empty: nothing to move
            owner = owner_before(chain, store, block=swap[0], hotkey=hotkey)
            if owner == holder:
                continue  # the seat was already here; this swap did not bring it
            if reaches(owner, swap):
                moved = swap
            break
        if moved is None:
            return holders
        holders.add(moved[3])
        holder, position = moved[3], moved[:2]


def zero_pay_seats(chain, store, lineage, seats):
    """Seats that get zero pay because a holder of the seat is a repeat.

    ``seats`` is ``{coldkey: {hotkey: uid}}``. A seat is zeroed when any
    coldkey that held it (by uid, across hotkey swaps) since the activation
    day and since the uid's current registration broke the one-way rule by
    its own swaps out, whether or not it was ever paid. Returns
    ``{uid: (coldkey, hotkey, repeats)}``; the day is never refused.

    Every seat's path is walked on every active day, not only once a repeat
    exists, so each ``Keys`` and ``Owner`` read happens while its block is
    recent and is stored for later days. ``BlockAtRegistration`` is read
    once, agreed, at the scored block."""
    if lineage is None:
        return {}
    repeats = set(lineage.repeats)
    since = collection_start(store, lineage.from_day)
    registered = chain.registration_blocks(lineage.read_block)
    zeroed = {}
    for coldkey, hotkeys in sorted(seats.items()):
        for hotkey, uid in sorted(hotkeys.items()):
            if uid not in registered:
                raise ColdkeyLineageInconsistent(f"no registration block for seat {uid}")
            held = hotkey_holders(
                chain, store, lineage, coldkey=coldkey, uid=uid, since_block=since,
                registered_block=registered[uid],
            )
            if held & repeats:
                zeroed[uid] = (coldkey, hotkey, tuple(sorted(held & repeats)))
    return zeroed


def zero_pay_evidence(chain, store, lineage, seats, unexplained_pairs=()):
    """``{uid: evidence}`` for every seat paid zero today, never a refused day.

    A seat whose hotkey a repeat held (:func:`zero_pay_seats`), and a
    pre-cutoff seat whose (coldkey, hotkey) pair neither the frozen entries nor
    a lineage explain (``unexplained_pairs`` from the entry policy)."""
    zero_pay = {
        uid: {"reason": "repeat-swap-holder", "coldkey": cold, "hotkey": hot,
              "repeatColdkeys": list(repeats)}
        for uid, (cold, hot, repeats) in zero_pay_seats(chain, store, lineage, seats).items()
    }
    for cold, hot in unexplained_pairs:
        uid = seats.get(cold, {}).get(hot)
        if uid is not None:
            zero_pay.setdefault(
                uid, {"reason": "unexplained-pre-cutoff-pair", "coldkey": cold, "hotkey": hot}
            )
    return zero_pay


def apply_zero_pay(fixture, zero_pay):
    """Name the seated zero-pay uids in ``fixture``; absent when there are none."""
    from ..scoring.fixture_io import ZERO_PAY_FIELD

    seated = {m["uid"] for m in fixture["miners"] if m["uid"] is not None}
    uids = sorted(set(zero_pay) & seated)
    if uids:
        fixture[ZERO_PAY_FIELD] = uids
    return fixture


class ColdkeyLineageActivationUncovered(ColdkeyLineageRefused):
    """The activation day names a day collected without recording swap events."""


def require_activation_coverage(store, from_day):
    """Refuse when the activation day was collected, completely or in part,
    without recording its coldkey swaps.

    Such a day can never prove which swaps it held, and every later day's
    lineage depends on it. Every day collected after it is collected with
    swaps recorded; a later day that could not be (an unreadable swap event)
    refuses by name only when a seat lineage needs it."""
    if from_day is None:
        return
    conn = store._conn
    gap = store.day_was_scanned(from_day) and not swap_scan_complete(store, from_day)
    if not gap and conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='epoch_collection'"
    ).fetchone():
        import json

        row = conn.execute(
            "SELECT body FROM epoch_collection WHERE day = ?", (from_day,)
        ).fetchone()
        progress = json.loads(row[0]) if row else None
        if progress is not None and progress["last"] >= progress["first"]:
            scan = (
                conn.execute(
                    "SELECT from_block, to_block FROM coldkey_swap_scan WHERE day = ?",
                    (from_day,),
                ).fetchone()
                if _tables_exist(conn)
                else None
            )
            gap = scan is None or scan[0] != progress["first"] or scan[1] < progress["last"]
    if gap:
        raise ColdkeyLineageActivationUncovered(
            f"NOAH_COLDKEY_LINEAGE_FROM_DAY is {from_day}, but this store already collected "
            f"day {from_day} without recording its coldkey swaps, so it cannot prove which "
            f"swaps that day held. Set the activation day to a day this store has not "
            f"collected yet, or re-collect day {from_day} with lineage configured."
        )


def seat_lineage_coldkeys(conn):
    """Recorded swappers connected (through recorded swaps) to a coldkey that
    held a paid seat in this store: the retention set for maintenance tools.

    Offline approximation of the seat lineages :func:`resolve` walks; it errs
    toward keeping more. Swaps that never touch a seat coldkey are excluded."""
    if not _tables_exist(conn):
        return set()
    links = {}
    for old, new in conn.execute("SELECT old_coldkey, new_coldkey FROM coldkey_swap"):
        links.setdefault(old, set()).add(new)
        links.setdefault(new, set()).add(old)
    if not links:
        return set()
    marks = ",".join("?" * len(links))
    seated = {
        row[0]
        for row in conn.execute(
            f"SELECT DISTINCT coldkey FROM attributed_pay WHERE coldkey IN ({marks})",
            tuple(sorted(links)),
        )
    }
    keep, frontier = set(), list(seated)
    while frontier:
        coldkey = frontier.pop()
        if coldkey in keep:
            continue
        keep.add(coldkey)
        frontier.extend(links.get(coldkey, ()))
    return keep


# ------------------------------------------------------------ store view ----


def _view_connection(store):
    source = store._conn
    main_file = next(
        (row[2] for row in source.execute("PRAGMA database_list") if row[1] == "main"), ""
    )
    if source.in_transaction:
        raise ColdkeyLineageRefused("the store has an uncommitted write; lineage reads committed history")
    if main_file:
        return sqlite3.connect(Path(main_file).resolve().as_uri() + "?mode=ro", uri=True)
    copy = sqlite3.connect(":memory:")
    source.backup(copy)
    return copy


class LineageStore:
    """Read-only store view with lineage history folded into current coldkeys.

    Every wallet-keyed table is shadowed by a TEMP view on a separate
    connection: a lineage member's rows inside its tenure read as the
    lineage's current coldkey, and its rows outside every tenure stay its own
    (an old coldkey that registers again is scored as itself). A member whose
    rows all lie inside its tenures never appears as a wallet (no vacated row),
    and every existing store reader runs unchanged over the folded data.
    """

    def __init__(self, store, lineage):
        from .store import Store

        self._raw = store
        self.lineage = lineage
        conn = _view_connection(store)
        try:
            conn.execute(
                "CREATE TEMP TABLE coldkey_lineage_member (member TEXT NOT NULL, "
                "current TEXT NOT NULL, from_block INTEGER NOT NULL, until_block INTEGER NOT NULL, "
                "PRIMARY KEY (member, from_block))"
            )
            conn.executemany(
                "INSERT INTO temp.coldkey_lineage_member VALUES (?, ?, ?, ?)",
                [
                    (m.coldkey, current, m.from_block, m.until_block)
                    for current, members in lineage.chains.items()
                    for m in members
                ],
            )
            present = {
                row[0] for row in conn.execute("SELECT name FROM main.sqlite_master WHERE type='table'")
            }
            for table in _WALLET_TABLES:
                if table in present:
                    conn.execute(_view_sql(conn, table))
            # TEMP setup starts an implicit transaction. Once main history is
            # read, leaving it open pins a shared lock and blocks the raw
            # store's next committed write, even in this same process.
            conn.commit()
            self._view = Store(conn, store.day_anchor_ts)
        except BaseException:
            conn.close()
            raise

    @property
    def raw_store(self):
        return self._raw

    def close(self):
        self._view.close()

    def __getattr__(self, name):
        return getattr(self._view, name)


def _view_sql(conn, table):
    columns = [row[1] for row in conn.execute(f'PRAGMA main.table_info("{table}")')]

    def owner(alias):
        return (
            "COALESCE((SELECT o.current FROM temp.coldkey_lineage_member o "
            f"WHERE o.member = {alias}.owner_at_deposit AND {alias}.block >= o.from_block "
            f"AND {alias}.block < o.until_block), {alias}.owner_at_deposit)"
        )

    def select(alias, coldkey):
        parts = []
        for column in columns:
            if column == "coldkey":
                parts.append(f"{coldkey} AS coldkey")
            elif column == "owner_at_deposit":
                parts.append(f"{owner(alias)} AS owner_at_deposit")
            else:
                parts.append(f'{alias}."{column}"')
        return ", ".join(parts)

    return (
        f'CREATE TEMP VIEW "{table}" AS '
        f"SELECT {select('r', 'r.coldkey')} FROM main.\"{table}\" r "
        "WHERE NOT EXISTS (SELECT 1 FROM temp.coldkey_lineage_member m "
        "WHERE m.member = r.coldkey AND r.block >= m.from_block AND r.block < m.until_block) "
        "UNION ALL "
        f"SELECT {select('r', 'l.current')} FROM temp.coldkey_lineage_member l "
        f'JOIN main."{table}" r ON r.coldkey = l.member '
        "AND r.block >= l.from_block AND r.block < l.until_block"
    )
