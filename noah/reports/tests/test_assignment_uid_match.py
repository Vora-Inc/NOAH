"""Report assignments are matched by UID, on the miner and on the validator.

A coldkey swap keeps the UID, so a miner on its new coldkey still finds the
row written under its old one, and the daily files carry no lineage. A UID
dealt again in a later daily file uses that later row. Synthetic chains and
keys only."""

from types import SimpleNamespace

import pytest

from noah.reports.adjudication import _assigned_targets
from noah.reports.assignments import (
    SUPPLEMENT_KEYS, assignment_for, assignment_for_day, build_week, earns_reporting_bonus,
    latest_row_for_uid, merged_assignments, publish_supplement_sequence, sign_week,
    verify_supplement,
)
from noah.reports.common import ReportError, digest
from noah.reports.tests.test_late_joiner_activation import MONDAY, TARGETS, WEEK, member, signer
from noah.reports.tests.test_schedule import ANCHOR

TUESDAY = '2026-11-17'
HOT = '44' * 32
OLD_HEX, NEW_HEX, OTHER_HEX = ('01' * 32, '03' * 32, '04' * 32)
STEPS = [{'day': WEEK, 'roster_block_number': 110, 'roster_block_hash': 'cd' * 32},
         {'day': MONDAY, 'roster_block_number': 200, 'roster_block_hash': 'ef' * 32},
         {'day': TUESDAY, 'roster_block_number': 300, 'roster_block_hash': 'fa' * 32}]
HEAD = '0x' + '99' * 32


def publish(tmp_path, rosters, *, sunday_roster, steps=STEPS, directory='files', body_pair=None):
    body, pair = body_pair or signer()
    key = body['assignment_signer_public_key']
    week = sign_week(build_week(body, sunday_roster, TARGETS, week_start=WEEK, roster_block_number=100,
                                roster_block_hash='ab' * 32), pair, trusted_public_key=key)
    produced = publish_supplement_sequence(
        tmp_path / directory, week, steps, lambda step: rosters[step['day']], keypair=pair,
        trusted_public_key=key)
    return week, produced, key


def swapped_week(tmp_path):
    """UID 1 holds HOT under OLD on Sunday and swaps to NEW on Monday."""
    sunday = member(1, 10, hotkey=HOT, coldkey=OLD_HEX)
    after = dict(sunday, coldkey=NEW_HEX)
    return publish(tmp_path, {WEEK: [sunday], MONDAY: [after], TUESDAY: [after]}, sunday_roster=[sunday])


# ------------------------------------------------------------------ miner ----

def test_a_coldkey_swap_finds_the_same_uids_row_without_lineage(tmp_path):
    week, produced, key = swapped_week(tmp_path)
    # The daily files keep exactly today's fields: no coldkey lineage.
    assert all(set(document) == SUPPLEMENT_KEYS for document in produced)
    # The swap keeps the registration, so no daily file deals UID 1 again.
    assert all(document['assignments'] == [] for document in produced)
    sunday_row = week['assignments'][0]
    assert sunday_row['coldkey'] == OLD_HEX and sunday_row['targets']
    assert assignment_for(week, uid=1, trusted_public_key=key) == sunday_row
    for day in (WEEK, MONDAY, TUESDAY):
        assert assignment_for_day(week, produced, day=day, uid=1, trusted_public_key=key) == sunday_row


def test_a_coldkey_swap_after_a_daily_row_finds_that_row(tmp_path):
    sunday = member(1, 10)
    joiner = member(4, 150, hotkey=HOT, coldkey=OLD_HEX)              # registers Monday under OLD
    rosters = {WEEK: [sunday], MONDAY: [sunday, joiner],
               TUESDAY: [sunday, dict(joiner, coldkey=NEW_HEX)]}      # swapped on Monday
    week, produced, key = publish(tmp_path, rosters, sunday_roster=[sunday])
    assert produced[2]['assignments'] == []
    row = assignment_for_day(week, produced, day=TUESDAY, uid=4, trusted_public_key=key)
    assert row == produced[1]['assignments'][0] and row['coldkey'] == OLD_HEX
    assert assignment_for_day(week, produced, day=WEEK, uid=4, trusted_public_key=key) is None


def test_a_replaced_uid_uses_the_later_daily_row(tmp_path):
    sunday = member(1, 10)
    replaced = member(1, 150, hotkey='70' * 32, coldkey='71' * 32)    # UID 1 taken by a new hotkey
    rosters = {WEEK: [sunday], MONDAY: [replaced], TUESDAY: [replaced]}
    week, produced, key = publish(tmp_path, rosters, sunday_roster=[sunday])
    later = produced[1]['assignments'][0]
    assert later['uid'] == 1 and later['hotkey'] == replaced['hotkey']
    merged = merged_assignments(week, produced, TUESDAY, trusted_public_key=key)
    assert [row['uid'] for row in merged] == [1, 1]                   # both rows are kept
    assert assignment_for_day(week, produced, day=TUESDAY, uid=1, trusted_public_key=key) == later
    assert assignment_for_day(week, produced, day=MONDAY, uid=1, trusted_public_key=key) == later
    # Before the daily file's own day, the Sunday row still applies.
    assert assignment_for_day(week, produced, day=WEEK, uid=1, trusted_public_key=key) == week['assignments'][0]


def test_an_unchanged_miner_still_finds_its_sunday_row(tmp_path):
    sunday = [member(i, 10) for i in range(3)]
    week, produced, key = publish(tmp_path, {WEEK: sunday, MONDAY: sunday, TUESDAY: sunday},
                                  sunday_roster=sunday)
    for row in week['assignments']:
        assert assignment_for(week, uid=row['uid'], trusted_public_key=key) == row
        assert assignment_for_day(week, produced, day=TUESDAY, uid=row['uid'], trusted_public_key=key) == row
    assert assignment_for(week, uid=9, trusted_public_key=key) is None
    assert assignment_for_day(week, produced, day=TUESDAY, uid=None, trusted_public_key=key) is None


def test_a_daily_file_carrying_a_lineage_is_refused(tmp_path):
    week, produced, key = swapped_week(tmp_path)
    added = {**produced[1], 'coldkey_lineage': [{'coldkey': NEW_HEX, 'members': [OLD_HEX, NEW_HEX]}]}
    with pytest.raises(ReportError, match='supplement fields'):
        verify_supplement(added, week, produced[:1], trusted_public_key=key)


def _miner(tmp_path, body, key, *, coldkey, late_joiners, head_uid):
    from noah.reports.backing.keys import ss58_encode
    config = SimpleNamespace(
        genesis_hash='0x' + body['genesis_hash'], netuid=2,
        ark_coldkey=ss58_encode(bytes.fromhex(body['ark_coldkey'])),
        validator_hotkey=ss58_encode(bytes.fromhex(body['ark_validator_hotkey'])),
        miner_hotkey=ss58_encode(bytes.fromhex(HOT)), coldkey=ss58_encode(bytes.fromhex(coldkey)),
        assignment_signer_public_key=key, state_dir=str(tmp_path), late_joiner_assignments=late_joiners)
    asked = []
    def query(module, storage, params, block_hash=None):
        asked.append((storage, block_hash))
        assert storage == 'Uids'
        return SimpleNamespace(value=head_uid)
    monday = (ANCHOR + 86400 + 100) * 1000
    chain = SimpleNamespace(genesis=lambda: '0x' + body['genesis_hash'], finalized_time_ms=lambda: monday,
                            substrate=SimpleNamespace(close=lambda: None, query=query,
                                                      rpc_request=lambda *a: {'result': HEAD}))
    return config, chain, asked


@pytest.mark.parametrize('late_joiners', [True, False])
def test_the_miner_tick_on_the_new_coldkey_is_assigned_by_its_head_uid(tmp_path, late_joiners):
    from noah.reports.schedule_runner import assignments_tick
    body, pair = signer()
    body['mining_netuid'] = 2
    key = body['assignment_signer_public_key']
    sunday = dict(uid=1, hotkey=HOT, coldkey=OLD_HEX, registration_block=10)
    after = dict(sunday, coldkey=NEW_HEX)
    week = sign_week(build_week(body, [sunday], [3, 4, 5], week_start=WEEK, roster_block_number=20,
                                roster_block_hash='ef' * 32), pair, trusted_public_key=key)
    publish_supplement_sequence(
        tmp_path / 'weekly-assignments', week, STEPS[:2], lambda step: [sunday] if step['day'] == WEEK else [after],
        keypair=pair, trusted_public_key=key)
    config, chain, asked = _miner(tmp_path, body, key, coldkey=NEW_HEX, late_joiners=late_joiners, head_uid=1)
    forbid = lambda *a, **k: pytest.fail('unexpected resolve or send')
    result = assignments_tick(config, week, chain=chain, resolver=forbid, submit_fn=forbid)
    assert result['action'] == 'waiting' and result['targets'] == week['assignments'][0]['targets']
    assert asked == [('Uids', HEAD)]                                  # read at the finalized head
    # Not registered at the head: nothing is assigned.
    config, chain, _ = _miner(tmp_path, body, key, coldkey=NEW_HEX, late_joiners=late_joiners, head_uid=None)
    result = assignments_tick(config, week, chain=chain, resolver=forbid, submit_fn=forbid)
    assert result['targets'] == [] and result['action'] in ('not_assigned', 'waiting')


# -------------------------------------------------------------- validator ----

def _seat(row, **changes):
    return {**{k: row[k] for k in ('uid', 'hotkey', 'coldkey', 'registration_block')}, **changes}


def _decision(seat, targets):
    contracts = [{'reported_netuid': netuid} for netuid in targets]
    decision = {**seat, 'outcome': 'verified',
                'rounds': [{'round_sha256': digest(contract), 'outcome': 'verified', 'reason': 'exact_match'}
                           for contract in contracts]}
    return decision, contracts


def test_the_validator_follows_the_uid_after_a_coldkey_swap(tmp_path):
    week, produced, key = swapped_week(tmp_path)
    rows = merged_assignments(week, produced, TUESDAY, trusted_public_key=key)
    sunday_row = week['assignments'][0]
    seat = _seat(sunday_row, coldkey=NEW_HEX)
    request = {'assignment_match_version': 'uid-hotkey-registration-v2', 'assignments': rows}
    assert _assigned_targets(request, seat) == set(sunday_row['targets'])
    decision, contracts = _decision(seat, sunday_row['targets'])
    request['policy'] = {'required_rounds': contracts}
    assert earns_reporting_bonus(decision, request) is True
    # Another UID gets nothing, whatever its coldkey.
    assert _assigned_targets(request, dict(seat, uid=2)) == set()
    assert earns_reporting_bonus(dict(decision, uid=2), request) is False


def test_the_validator_uses_the_later_daily_row_for_a_replaced_uid(tmp_path):
    sunday = member(1, 10)
    replaced = member(1, 150, hotkey='70' * 32, coldkey='71' * 32)
    week, produced, key = publish(tmp_path, {WEEK: [sunday], MONDAY: [replaced], TUESDAY: [replaced]},
                                  sunday_roster=[sunday])
    rows = merged_assignments(week, produced, TUESDAY, trusted_public_key=key)
    later = produced[1]['assignments'][0]
    assert latest_row_for_uid(rows, 1) == later
    request = {'assignment_match_version': 'uid-hotkey-registration-v2', 'assignments': rows}
    assert _assigned_targets(request, _seat(later)) == set(later['targets'])
    decision, contracts = _decision(_seat(later), later['targets'])
    request['policy'] = {'required_rounds': contracts}
    assert earns_reporting_bonus(decision, request) is True
    # The Sunday row for UID 1 is no longer the one used.
    assert latest_row_for_uid(rows, 1) is not rows[0] and rows[0] == week['assignments'][0]


def test_latest_row_for_uid_refuses_non_integer_uids():
    rows = [{'uid': 1, 'targets': [3]}]
    assert latest_row_for_uid(rows, 1) == rows[0]
    for value in (None, '1', 1.0, True):
        assert latest_row_for_uid(rows, value) is None
