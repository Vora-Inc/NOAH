"""Exact v601 off-stake lock normalization, perpetual and rolled; all other refusals stay."""
from types import SimpleNamespace
import pytest
from noah.reports.backing.engine import _cross_check
from noah.reports.backing.keys import (
    blake2_128_concat,
    buy_long_locked_collateral_key,
    decaying_lock_key,
    last_owner_hotkey_lost_block_key,
    maturity_rate_key,
    netuid_le,
    storage_prefix,
    subnet_owner_hotkey_key,
    unlock_rate_key,
)
from noah.reports.backing.reads import Reader
from noah.reports.backing.rpc import RunFailure
from noah.reports.backing.scale import Availability

BLOCK = '0x' + 'ab' * 32
COLD = bytes([17]) * 32
HOT = bytes([18]) * 32
NET = 56

def case(*, spec=601, side=150, mode=b'\x00', total_lock=250, row=None, collateral=0, raw=None,
         conviction=1000 << 64, now=10, extra=None):
    side_raw = HOT + side.to_bytes(8,'little') + conviction.to_bytes(16,'little') + (10).to_bytes(8,'little')
    storage = {buy_long_locked_collateral_key(NET,COLD): side_raw if raw is None else raw,
               decaying_lock_key(NET,COLD): mode, **(extra or {})}
    calls=[]
    def call(method,params):
        if method == 'chain_getHeader':
            assert params == [BLOCK]
            calls.append(params)
            return {'number': hex(now)}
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
def test_decaying_or_unspecified_mode_is_rolled_to_the_pinned_block(mode):
    # 1_000_000 at block 10 rolls to exactly 585_765 at block 500_010.
    reader,rows,_=case(mode=mode,side=1_000_000,now=500_010,total_lock=585_865)
    _cross_check(reader,NET,rows)


@pytest.mark.parametrize('mode',[None,b'\x01'])
@pytest.mark.parametrize('total_lock',[585_864,585_866,1_000_100])
def test_decaying_mode_refuses_any_other_mass(mode,total_lock):
    reader,rows,_=case(mode=mode,side=1_000_000,now=500_010,total_lock=total_lock)
    with pytest.raises(RunFailure,match='lock_cross_check_failed'):_cross_check(reader,NET,rows)


@pytest.mark.parametrize('mode',[None,b'\x01'])
def test_decaying_mode_at_its_last_update_is_unchanged(mode):
    reader,rows,_=case(mode=mode)
    _cross_check(reader,NET,rows)


def test_perpetual_mass_does_not_decay():
    reader,rows,calls=case(now=100_000_010)
    _cross_check(reader,NET,rows)
    assert len(calls)==2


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


@pytest.mark.parametrize('conviction',[100 << 64,1000 << 64])
def test_perpetual_dust_with_conviction_is_kept(conviction):
    reader,rows,_=case(side=99,total_lock=199,conviction=conviction)
    assert reader.on_stake_lock_mass(COLD,NET,199)==100
    _cross_check(reader,NET,rows)


@pytest.mark.parametrize('conviction',[0,(100 << 64)-1])
def test_perpetual_dust_without_conviction_is_zeroed_and_still_refuses(conviction):
    reader,rows,_=case(side=99,total_lock=199,conviction=conviction)
    assert reader.on_stake_lock_mass(COLD,NET,199)==199
    with pytest.raises(RunFailure,match='lock_cross_check_failed'):_cross_check(reader,NET,rows)


def test_perpetual_threshold_mass_needs_no_conviction():
    reader,rows,calls=case(side=100,total_lock=200,conviction=0)
    _cross_check(reader,NET,rows)
    assert len(calls)==2


@pytest.mark.parametrize('mode',[None,b'\x01'])
@pytest.mark.parametrize('conviction,rolled',[(1000 << 64,87),(0,0)])
def test_decaying_below_the_dust_threshold_depends_on_conviction(mode,conviction,rolled):
    reader,_,_=case(mode=mode,side=120,now=300_010,conviction=conviction)
    assert reader.on_stake_lock_mass(COLD,NET,250)==250-rolled


def test_owner_hotkey_conviction_is_replaced_by_its_mass():
    # Stored conviction would keep 99 rao; the owner override sets it to 99, so it is dust.
    reader,_,calls=case(side=99,extra={subnet_owner_hotkey_key(NET): HOT})
    assert reader.on_stake_lock_mass(COLD,NET,250)==250
    lost='0x'+last_owner_hotkey_lost_block_key(NET,HOT).hex()
    assert all(params[0]!=lost for params in calls)


def test_absent_owner_is_the_runtime_default_zero_account():
    raw=bytes(32)+(99).to_bytes(8,'little')+(1000 << 64).to_bytes(16,'little')+(10).to_bytes(8,'little')
    reader,_,_=case(raw=raw)
    assert reader.subnet_owner_hotkey(NET) is None
    assert reader.on_stake_lock_mass(COLD,NET,250)==250


@pytest.mark.parametrize('lost_at,rolled',[(None,0),(10,0),(11,97),(186_984,0)])
def test_lost_owner_hotkey_settles_in_two_steps(lost_at,rolled):
    # Settling as owner up to block 11 gives conviction that survives the dust cleanup
    # (and floors the mass twice: 120 to 119 to 97).
    # A handover at the last update, or after the pinned block, does not apply.
    extra={subnet_owner_hotkey_key(NET): bytes(range(32))}
    if lost_at is not None:
        extra[last_owner_hotkey_lost_block_key(NET,HOT)]=lost_at.to_bytes(8,'little')
    reader,_,_=case(mode=None,side=120,conviction=0,now=186_983,extra=extra)
    assert reader.on_stake_lock_mass(COLD,NET,250)==250-rolled


def test_stored_unlock_rate_is_used():
    reader,rows,_=case(mode=None,side=1_000_000,now=500_010,total_lock=201_088,
                       extra={unlock_rate_key(): (311_622).to_bytes(8,'little')})
    _cross_check(reader,NET,rows)


def test_rolling_reads_are_cached_per_reader():
    reader,_,calls=case(mode=None)
    reader.on_stake_lock_mass(COLD,NET,250)
    assert len(calls)==7  # Side lock, mode, header, two rates, owner, lost block.
    reader.on_stake_lock_mass(COLD,NET,250)
    assert len(calls)==9  # Only the coldkey's own two records again.


@pytest.mark.parametrize('key,value',[
    (unlock_rate_key(),bytes(7)),
    (unlock_rate_key(),bytes(9)),
    (maturity_rate_key(),b''),
    (maturity_rate_key(),bytes(9)),
    (subnet_owner_hotkey_key(NET),b''),
    (subnet_owner_hotkey_key(NET),bytes(31)),
    (subnet_owner_hotkey_key(NET),bytes(33)),
    (last_owner_hotkey_lost_block_key(NET,HOT),b''),
    (last_owner_hotkey_lost_block_key(NET,HOT),bytes(9)),
])
def test_malformed_rolling_state_is_not_accepted(key,value):
    reader,rows,_=case(mode=None,extra={key: value})
    with pytest.raises(RunFailure,match='decode_error'):_cross_check(reader,NET,rows)


@pytest.mark.parametrize('header',[None,{},{'number': None},{'number': 'zz'}])
def test_malformed_header_is_not_accepted(header):
    reader,_,_=case()
    reader.source=SimpleNamespace(call=lambda method,params: header)
    with pytest.raises(RunFailure,match='decode_error'):reader.current_block_number()


def test_ensure_block_supplies_the_block_number():
    from noah.reports.backing.keys import timestamp_now_key
    calls=[]
    def call(method,params):
        calls.append(method)
        if method=='chain_getHeader':return {'number': '0x4d2'}
        if method=='state_getStorage':
            assert params==['0x'+timestamp_now_key().hex(),BLOCK]
            return '0x'+(5).to_bytes(8,'little').hex()
        return BLOCK
    reader=Reader(SimpleNamespace(call=call),BLOCK)
    assert reader.block_number is None
    assert reader.ensure_block(1234)==(1234,5)
    count=len(calls)
    assert reader.current_block_number()==1234
    assert len(calls)==count


def test_rolling_storage_keys():
    assert unlock_rate_key()==storage_prefix('SubtensorModule','UnlockRate')
    assert maturity_rate_key()==storage_prefix('SubtensorModule','MaturityRate')
    assert subnet_owner_hotkey_key(NET)==storage_prefix('SubtensorModule','SubnetOwnerHotkey')+netuid_le(NET)
    assert last_owner_hotkey_lost_block_key(NET,HOT)==(
        storage_prefix('SubtensorModule','LastOwnerHotkeyLostBlock')+netuid_le(NET)+blake2_128_concat(HOT))


# Runtime-derived numeric regression, with the existing synthetic account identity.
SN1_COLD=COLD
SN1_HOT=COLD
SN1_RAW=SN1_HOT+bytes.fromhex(
    'f26b01190e000000b466a74fe5799d26ebcc640000000000b036950000000000')


@pytest.mark.parametrize('now,rolled',[(9_779_476,60_509_440_888),(9_779_478,60_509_311_438)])
def test_runtime601_decaying_lock_regression(now,rolled):
    assert SN1_RAW[:32]==SN1_HOT
    assert int.from_bytes(SN1_RAW[32:40],'little')==60_549_065_714
    assert int.from_bytes(SN1_RAW[40:56],'little')==121_860_282_491_339_817_414_518_452
    assert int.from_bytes(SN1_RAW[56:],'little')==9_778_864
    storage={buy_long_locked_collateral_key(1,SN1_COLD): SN1_RAW,
             maturity_rate_key(): (311_622).to_bytes(8,'little'),
             subnet_owner_hotkey_key(1): HOT}
    def call(method,params):
        assert params[-1]==BLOCK
        if method=='chain_getHeader':return {'number': hex(now)}
        value=storage.get(bytes.fromhex(params[0][2:]))
        return None if value is None else '0x'+value.hex()
    reader=Reader(SimpleNamespace(call=call),BLOCK)
    reader._compatible_buy_long_locks=True
    reader.lock_mass=lambda *_: rolled+7
    reader.collateral=lambda *_: 0
    assert reader.on_stake_lock_mass(SN1_COLD,1,rolled)==0
    _cross_check(reader,1,{SN1_COLD: Availability(1000,7,993)})
    with pytest.raises(RunFailure,match='lock_cross_check_failed'):
        reader.on_stake_lock_mass(SN1_COLD,1,rolled-1)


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
