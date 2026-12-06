"""An in-memory chain for forecast tests. No socket, no key, no clock."""

import hashlib
from datetime import date, timedelta

from noah.reports.backing.protocol.forecast_preimage import (
    COMMIT_DOMAIN, COMMIT_HEADER, build_commitment, encode_forecast,
)
from noah.reports.forecast_archive import ArchiveUnavailable
from noah.reports.forecast_round import HORIZON_BLOCKS, REVEAL_WINDOW_BLOCKS, round_id
from noah.reports.forecast_round_doc import build_round

GENESIS = "2f0555cc76fc2840a25a6ea3b9637146806f1f44b090c175ffde2a7e5ab36c03"
MINING = 82
DAY_BLOCKS = 7_200
FIRST_BLOCK = 100_000
FIRST_DAY = date(2027, 1, 3)
FIRST_DAY_MS = 1_798_934_400_000  # 2027-01-03T00:00:00Z
# Emission weights that sum to 1,000,000: 5 large, 3 mid, 2 near, 2 tail.
WEIGHTS = {1: 400_000, 2: 300_000, 3: 200_000, 4: 60_000, 5: 30_000, 6: 5_000, 7: 3_000, 8: 1_500,
           9: 300, 10: 150, 11: 40, 12: 10}
ELIGIBLE = sorted(WEIGHTS)


def hotkey(index):
    return hashlib.sha256(f"hotkey-{index}".encode()).hexdigest()


def block_hash(number):
    return hashlib.sha256(f"block-{number}".encode()).hexdigest()


def block_ms(number):
    return FIRST_DAY_MS + (number - FIRST_BLOCK) * 12_000


def snapshot_block(day):
    return FIRST_BLOCK + day * DAY_BLOCKS


def round_date(day):
    return (FIRST_DAY + timedelta(days=day)).isoformat()


def document(day, *, subnets=None):
    number = snapshot_block(day)
    return build_round(genesis_hash=GENESIS, mining_netuid=MINING, round_date=round_date(day),
                       block_number=number, block_hash=block_hash(number), block_timestamp_ms=block_ms(number),
                       subnet_netuids=[0, MINING, *ELIGIBLE] if subnets is None else subnets)


def call(signer, payload, block, index=1, **changes):
    row = {"block_hash": block_hash(block), "block_number": block, "call": "Commitments.set_commitment",
           "data_hex": payload.hex(), "extrinsic_index": index, "finality": {"matches": True},
           "finalized": True, "genesis_hash": GENESIS, "signer": signer, "structurally_valid": True,
           "successful": True, "target_netuid": MINING, "timestamp_ms": block_ms(block)}
    row.update(changes)
    return row


def salt(day, signer):
    return hashlib.sha256(f"salt-{day}-{signer}".encode()).digest()[:16]


def forecast(doc, ppm=None, *, signer="", day=0):
    """Reveal bytes for a round. Default prediction: the true weights."""
    netuids = doc["eligible_netuids"]
    values = [WEIGHTS[n] for n in netuids] if ppm is None else list(ppm)
    return encode_forecast(netuids, values, salt(day, signer))


def commit_for(doc, preimage):
    """The 79-byte envelope over any bytes, as a miner could craft it by hand.

    ``build_commitment`` refuses a malformed forecast; a hostile miner is not
    bound by that helper, so tests build the same bytes directly.
    """
    header = COMMIT_HEADER.pack(COMMIT_DOMAIN, doc["mining_netuid"], 0, round_id(doc))
    raw = header + hashlib.sha256(header + preimage).digest()
    try:
        assert raw == build_commitment(doc["mining_netuid"], round_id(doc), preimage)
    except ValueError:
        pass
    return raw


def pair(signer, doc, *, day, ppm=None, commit_offset=10, reveal_offset=10, index=1):
    """One timely commit and one timely reveal for a round."""
    preimage = forecast(doc, ppm, signer=signer, day=day)
    return (call(signer, commit_for(doc, preimage), doc["block_number"] + commit_offset, index),
            call(signer, preimage, doc["target_block"] + reveal_offset, index))


class MemoryChain:
    """A read-only source with scripted calls, failures and a request log."""

    def __init__(self, head):
        self.head = head
        self.calls = {}
        self.fail = {}          # (method, block) -> remaining transient failures, or "always"
        self.missing = set()    # (method, block) -> malformed/absent read
        self.log = []
        self.drift = 0          # per-360-block change in subnet 1's emission
        self.rank, self.exponent = 3, 2

    def add(self, *calls):
        for row in calls:
            self.calls.setdefault(row["block_number"], []).append(row)
        return self

    def _touch(self, method, number):
        self.log.append((method, number))
        key = (method, number)
        left = self.fail.get(key)
        if left == "always":
            raise ArchiveUnavailable(method)
        if left:
            self.fail[key] = left - 1
            raise ArchiveUnavailable(method)
        if key in self.missing:
            raise KeyError(method)

    def genesis_hash(self):
        self._touch("genesis_hash", None)
        return GENESIS

    def finalized_head(self):
        self._touch("finalized_head", None)
        return self.head

    def block_ref(self, number):
        self._touch("block_ref", number)
        return {"hash": block_hash(number), "timestamp_ms": block_ms(number)}

    def block_calls(self, number):
        self._touch("block_calls", number)
        return [dict(row) for row in self.calls.get(number, [])]

    def emission_sample(self, number):
        self._touch("emission_sample", number)
        sample = {netuid: [weight, 0] for netuid, weight in WEIGHTS.items()}
        sample[1] = [WEIGHTS[1] + self.drift * (number // 360 - FIRST_BLOCK // 360), 0]
        sample[0] = [5, 5]
        sample[MINING] = [7, 0]
        return sample

    def baseline_snapshot(self, number):
        self._touch("baseline_snapshot", number)
        subnets = {netuid: {"spot": weight * 1_000, "burn": 0, "enabled": True}
                   for netuid, weight in WEIGHTS.items()}
        subnets[0] = {"spot": 10**9, "burn": 0, "enabled": True}
        return {"subnets": subnets, "rank": self.rank, "exponent": self.exponent}


def closed_head(day):
    """A finalized head just past the reveal window of the round opened on ``day``."""
    return snapshot_block(day) + HORIZON_BLOCKS + REVEAL_WINDOW_BLOCKS


def build_state(directory, days, miners, *, void_days=(), drift=400):
    """Resolve and retain rounds ``0..days-1``.

    ``miners`` maps hotkey -> function(day) -> ``None`` (no commit), ``"skip"``
    (commit, no reveal), ``"late"`` (reveal at the close block), or an integer
    ``n``: reveal on time a forecast that is the round's truth with ``n`` ppm
    moved from subnet 1 to subnet 2 (0 is a perfect forecast).
    A day in ``void_days`` has one unreadable truth sample.
    """
    from noah.reports.forecast_archive import ArchiveReader
    from noah.reports.forecast_collector import resolve_round, retain_round
    records = []
    for day in range(days):
        doc = document(day)
        quiet = MemoryChain(closed_head(day))
        quiet.drift = drift
        truth = resolve_round(ArchiveReader(quiet), doc)["truth_ppm"]
        chain = MemoryChain(closed_head(day))
        chain.drift = drift
        for index, (signer, plan) in enumerate(sorted(miners.items()), 1):
            action = plan(day)
            if action is None:
                continue
            values = [truth[str(n)] for n in ELIGIBLE]
            if type(action) is int:
                values[0], values[1] = values[0] - action, values[1] + action
            commit, reveal = pair(signer, doc, day=day, ppm=values, index=index,
                                  reveal_offset=REVEAL_WINDOW_BLOCKS if action == "late" else 10)
            chain.add(commit)
            if action != "skip":
                chain.add(reveal)
        if day in void_days:
            chain.fail[("emission_sample", doc["target_block"])] = "always"
        record = resolve_round(ArchiveReader(chain), doc)
        retain_round(directory, record)
        records.append(record)
    return records
