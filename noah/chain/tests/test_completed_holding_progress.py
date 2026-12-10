"""Completed-day repair reuses only the exact retained wallet/cohort proofs."""
import pytest
from noah.chain.collection import CollectionRefused
from noah.chain.runner import RunRefused
from .test_epoch_collection import FIRST, LAST, FinalizedChain, collect, facts
from .test_runner import ARK, GIVER, HOTKEY, a_store

GRID = list(range(FIRST, LAST + 1, 2))


class RegisteredChain(FinalizedChain):
    def __init__(self):
        super().__init__()
        self.cohort = {HOTKEY: GIVER}
        self.holding_reads = []
        self.cohort_reads = []
        self.fail_sample = None

    def seat_hotkeys(self, block):
        self.cohort_reads.append(block)
        return dict(enumerate(self.cohort))

    def hotkey_owners(self, hotkeys, block):
        return {h: self.cohort[h] for h in hotkeys}

    def staking_hotkeys(self, coldkey, block):
        self.holding_reads.append((coldkey, block))
        if block == self.fail_sample:
            raise ConnectionError('synthetic read outage')
        return []


def completed(tmp_path):
    store = a_store(tmp_path)
    chain = RegisteredChain()
    collect(store, chain, finalize=True, sample_registered=True)
    chain.holding_reads.clear()
    chain.cohort_reads.clear()
    chain.asked.clear()
    return store, chain


def test_completed_proofs_skip_positions_but_recheck_cohort_time_hash(tmp_path):
    store, chain = completed(tmp_path)
    before = facts(store)
    collect(store, chain, finalize=True, sample_registered=True)
    assert chain.holding_reads == []
    assert chain.cohort_reads == GRID
    assert not [x for x in chain.asked if x[0] == 'events']
    for block in GRID:
        assert ('time', block) in chain.asked
        assert chain.asked.count(('hash', block)) >= 2
    assert facts(store) == before


@pytest.mark.parametrize('cohort,expected', [
    ({HOTKEY: GIVER, ARK: GIVER}, GIVER),
    ({HOTKEY: GIVER, ARK: ARK}, ARK),
])
def test_changed_registered_cohort_rechecks_only_affected_wallet(tmp_path, cohort, expected):
    store, chain = completed(tmp_path)
    chain.cohort = cohort
    collect(store, chain, finalize=True, sample_registered=True)
    assert chain.holding_reads == [(expected, block) for block in GRID]


def test_missing_proof_rereads_only_missing_wallet_sample(tmp_path):
    store, chain = completed(tmp_path)
    with store._conn:
        store._conn.execute('DELETE FROM epoch_holding_cache WHERE block=?', (GRID[2],))
    collect(store, chain, finalize=True, sample_registered=True)
    assert chain.holding_reads == [(GIVER, GRID[2])]


@pytest.mark.parametrize('kind', ['settings', 'hash', 'range'])
def test_completed_identity_mismatch_refuses_before_position_reads(tmp_path, kind):
    store, chain = completed(tmp_path)
    kwargs = {}
    if kind == 'settings':
        chain.genesis_hash = lambda: 'different genesis'
    elif kind == 'hash':
        original = chain.block_hash
        chain.block_hash = lambda block: 'changed' if block == LAST else original(block)
    else:
        kwargs['last'] = LAST - 1
    with pytest.raises((CollectionRefused, RunRefused)):
        collect(store, chain, finalize=True, sample_registered=True, **kwargs)
    assert not chain.holding_reads


def test_interrupted_completed_repair_retains_each_verified_sample(tmp_path):
    store, chain = completed(tmp_path)
    with store._conn:
        store._conn.execute('DELETE FROM epoch_holding_cache')
    chain.fail_sample = GRID[2]
    with pytest.raises(RunRefused):
        collect(store, chain, finalize=True, sample_registered=True)
    chain.fail_sample = None
    chain.holding_reads.clear()
    collect(store, chain, finalize=True, sample_registered=True)
    assert chain.holding_reads == [(GIVER, block) for block in GRID[2:]]


def test_forced_replay_ignores_completed_holding_proofs(tmp_path):
    store, chain = completed(tmp_path)
    collect(store, chain, finalize=True, sample_registered=True, may_resume=False)
    assert chain.holding_reads == [(GIVER, block) for block in GRID]
    assert [x[1] for x in chain.asked if x[0] == 'events'] == list(range(FIRST, LAST + 1))


def test_legacy_completed_day_without_progress_rebuilds_proofs(tmp_path):
    store, chain = completed(tmp_path)
    with store._conn:
        store._conn.execute('DROP TABLE epoch_holding_cache')
        store._conn.execute('DROP TABLE epoch_collection')
    collect(store, chain, finalize=True, sample_registered=True)
    assert chain.holding_reads == [(GIVER, block) for block in GRID]
    chain.holding_reads.clear()
    collect(store, chain, finalize=True, sample_registered=True)
    assert chain.holding_reads == []


def test_cached_positions_do_not_bypass_post_read_block_hash_check(tmp_path):
    from noah.chain.runner import HoldingSampleReorged
    store, chain = completed(tmp_path)
    before = facts(store)
    original = chain.block_hash
    calls = []
    def moving_hash(block):
        if block == GRID[2]:
            calls.append(block)
            if len(calls) > 1:
                return 'changed after cohort read'
        return original(block)
    chain.block_hash = moving_hash
    with pytest.raises(HoldingSampleReorged):
        collect(store, chain, finalize=True, sample_registered=True)
    assert chain.holding_reads == []
    assert facts(store) == before
