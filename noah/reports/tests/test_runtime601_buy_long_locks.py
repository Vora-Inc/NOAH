"""Exact v601 non-decaying off-stake lock normalization; all other refusals stay."""
from types import SimpleNamespace
import pytest
from noah.reports.backing.engine import _cross_check
from noah.reports.backing.keys import buy_long_locked_collateral_key, decaying_lock_key
from noah.reports.backing.reads import Reader
from noah.reports.backing.rpc import RunFailure
from noah.reports.backing.scale import Availability

BLOCK = '0x' + 'ab' * 32
COLD = bytes([17]) * 32
HOT = bytes([18]) * 32
NET = 56

def case(*, spec=601, side=150, mode=b'\x00', total_lock=250, row=None, collateral=0, raw=None):
    side_raw = HOT + side.to_bytes(8,'little') + (1000 << 64).to_bytes(16,'little') + (10).to_bytes(8,'little')
    storage = {buy_long_locked_collateral_key(NET,COLD): side_raw if raw is None else raw,
               decaying_lock_key(NET,COLD): mode}
    calls=[]
    def call(method,params):
        assert method == 'state_getStorage' and params[-1] == BLOCK
        calls.append(params)
        value=storage.get(bytes.fromhex(params[0][2:]))
        return None if value is None else '0x'+value.hex()
    reader=Reader(SimpleNamespace(call=call),BLOCK);reader.runtime_spec=spec
    reader._compatible_buy_long_locks = spec >= 601  # Explicitly approved test fixture.
    reader.lock_mass=lambda *_: total_lock
    reader.collateral=lambda *_: collateral
    return reader, {COLD: row or Availability(1000,100,900)}, calls


def test_perpetual_side_mass_is_excluded_and_all_state_reads_are_pinned():
    reader,rows,calls=case()
    _cross_check(reader,NET,rows)
    assert len(calls)==2
    assert reader.lock_mass(COLD,NET)==250  # Original runtime API stays unchanged.


@pytest.mark.parametrize('mode',[None,b'\x01'])
def test_decaying_or_unspecified_mode_keeps_original_refusal(mode):
    reader,rows,_=case(mode=mode)
    with pytest.raises(RunFailure,match='lock_cross_check_failed'):_cross_check(reader,NET,rows)


def test_old_runtime_keeps_original_refusal_without_new_reads():
    reader,rows,calls=case(spec=600)
    with pytest.raises(RunFailure,match='lock_cross_check_failed'):_cross_check(reader,NET,rows)
    assert calls==[]


def test_matching_runtime601_lock_does_not_add_reads_or_change_replay():
    reader,rows,calls=case(total_lock=100)
    _cross_check(reader,NET,rows)
    assert calls==[]


@pytest.mark.parametrize('raw',[b'',bytes(63),bytes(65)])
def test_malformed_side_record_is_not_accepted(raw):
    reader,rows,_=case(raw=raw)
    with pytest.raises(RunFailure,match='decode_error'):_cross_check(reader,NET,rows)


@pytest.mark.parametrize('mode',[b'\x02',b'\x00\x00'])
def test_malformed_lock_policy_is_not_accepted(mode):
    reader,rows,_=case(mode=mode)
    with pytest.raises(RunFailure,match='decode_error'):_cross_check(reader,NET,rows)


def test_dust_requires_rolled_conviction_support_and_still_refuses():
    reader,rows,_=case(side=99,total_lock=199)
    with pytest.raises(RunFailure,match='lock_cross_check_failed'):_cross_check(reader,NET,rows)


def test_wrong_normalized_mass_still_refuses():
    reader,rows,_=case(total_lock=251)
    with pytest.raises(RunFailure,match='lock_cross_check_failed'):_cross_check(reader,NET,rows)


def test_impossible_side_mass_still_refuses():
    reader,rows,_=case(side=500)
    with pytest.raises(RunFailure,match='lock_cross_check_failed'):_cross_check(reader,NET,rows)


def test_collateral_available_cross_check_still_refuses():
    reader,rows,_=case(collateral=1)
    with pytest.raises(RunFailure,match='lock_cross_check_failed'):_cross_check(reader,NET,rows)


def test_correct_collateral_available_cross_check_passes():
    reader,rows,_=case(collateral=20,row=Availability(1000,100,880))
    _cross_check(reader,NET,rows)


def test_future_approved_compatible_runtime_uses_the_same_exact_model():
    reader,rows,_=case(spec=602)
    _cross_check(reader,NET,rows)


def test_future_unapproved_runtime_cannot_enable_the_adjustment():
    reader,rows,calls=case(spec=602)
    reader._compatible_buy_long_locks=False
    with pytest.raises(RunFailure,match='lock_cross_check_failed'):_cross_check(reader,NET,rows)
    assert calls==[]


@pytest.mark.parametrize('approved',[True,False])
def test_runtime_qualification_controls_forward_compatibility(approved):
    reader,_,_=case(spec=602)
    reader._runtime_qualification=lambda spec: approved
    assert reader.qualified_runtime(602) is approved
    assert reader._compatible_buy_long_locks is approved


def test_new_runtime_without_an_approval_is_rejected_before_calculation(monkeypatch):
    from noah.reports.backing import reads
    from noah.reports.tests.test_failures import _ready,_reason
    monkeypatch.setattr(reads,'configured',lambda:False)
    chain=_ready();chain.spec=602
    assert _reason(chain)[:2]==('UNSUPPORTED','runtime_spec_not_pinned')
