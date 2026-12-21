"""Late-joiner activation stays off until each flag is set. Synthetic fixtures only."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from substrateinterface import Keypair

from noah.reports.assignments import (
    TEMPLATE, assignment_for, assignment_for_day, build_week, earns_reporting_bonus, post_supplement,
    publish_supplement_sequence, sign_week, supplement_dates,
)
from noah.reports.backing.protocol.preimage import REPORT_POLICY
from noah.reports.common import digest
from noah.reports.tests.test_schedule import ANCHOR
from noah.reports.verification import CALCULATION

WEEK = '2026-11-15'
MONDAY = '2026-11-16'
TARGETS = [1, 7, 18, 64]


def body_for(pair):
    return dict(schema=TEMPLATE, genesis_hash='11' * 32, mining_netuid=82,
                day_anchor_ts=ANCHOR, effective_day=0, snapshot_offset_seconds=600,
                prepare_lead_seconds=600, commit_seconds=7200, reveal_seconds=7200,
                eligibility_policy_version=REPORT_POLICY, calculation_version=CALCULATION,
                assignment_signer_public_key=pair.public_key.hex(), commitment_format='context-v1',
                scoring_release='late-joiner-test', ark_coldkey='22' * 32, ark_validator_hotkey='33' * 32)


def member(uid, registration, hotkey=None, coldkey=None):
    return {'uid': uid, 'hotkey': hotkey or format(uid + 1, '064x'),
            'coldkey': coldkey or format(uid + 9, '064x'), 'registration_block': registration}


def signer():
    pair = Keypair.create_from_mnemonic(Keypair.generate_mnemonic(), crypto_type=1, ss58_format=42)
    return body_for(pair), pair


def test_dates_stop_at_the_latest_finalized_snapshot():
    sunday_ms = int(datetime(2026, 11, 15, 0, 10, tzinfo=timezone.utc).timestamp()) * 1000
    assert supplement_dates(WEEK, sunday_ms - 1, 600) == []
    assert supplement_dates(WEEK, sunday_ms, 600) == [WEEK]
    monday_ms = int(datetime(2026, 11, 16, 0, 10, tzinfo=timezone.utc).timestamp()) * 1000
    assert supplement_dates(WEEK, monday_ms, 600) == [WEEK, MONDAY]


def test_fixture_week_then_midweek_registration_then_bonus(tmp_path):
    body, pair = signer()
    key = body['assignment_signer_public_key']
    original = [member(1, 10)]
    week = sign_week(build_week(body, original, TARGETS, week_start=WEEK, roster_block_number=100,
                                roster_block_hash='ab' * 32), pair, trusted_public_key=key)
    late = member(9, 150)
    rosters = {
        WEEK: original,
        MONDAY: original + [late],
    }
    steps = [
        {'day': WEEK, 'roster_block_number': 110, 'roster_block_hash': 'cd' * 32},
        {'day': MONDAY, 'roster_block_number': 200, 'roster_block_hash': 'ef' * 32},
    ]
    posted = []
    produced = publish_supplement_sequence(
        tmp_path, week, steps, lambda step: rosters[step['day']], keypair=pair,
        trusted_public_key=key, post=posted.append)
    assert produced[0]['assignments'] == []
    assert produced[1]['assignments'][0]['hotkey'] == late['hotkey']
    assert len(produced[1]['assignments'][0]['targets']) == 3
    assert week['assignments'][0]['targets']
    again = publish_supplement_sequence(
        tmp_path, week, steps, lambda step: (_ for _ in ()).throw(AssertionError('rebuild')),
        keypair=pair, trusted_public_key=key)
    assert [item['day'] for item in again] == [WEEK, MONDAY]
    row = assignment_for_day(week, produced, day=MONDAY, uid=late['uid'], trusted_public_key=key)
    assert row['targets'] == produced[1]['assignments'][0]['targets']
    contracts = [{'reported_netuid': netuid} for netuid in row['targets']]
    decision = {'uid': late['uid'], 'hotkey': late['hotkey'], 'coldkey': late['coldkey'], 'registration_block': 150,
                'rounds': [{'round_sha256': digest(contract), 'outcome': 'verified', 'reason': 'exact_match'}
                           for contract in contracts]}
    merged = [week['assignments'][0], produced[1]['assignments'][0]]
    assert earns_reporting_bonus(decision, {'assignments': merged, 'policy': {'required_rounds': contracts}}) is True
    assert earns_reporting_bonus(decision, {'assignments': week['assignments'], 'policy': {'required_rounds': contracts}}) is False
    raw = ( __import__('json').dumps(produced[1], indent=2, sort_keys=True) + '\n').encode()
    digest_hex = __import__('hashlib').sha256(raw).hexdigest()
    seen = {}
    def transport(method, url, payload=None, headers=None):
        seen.update(method=method, url=url, headers=headers, payload=payload)
        return 201, __import__('json').dumps({'day': MONDAY, 'sha256': digest_hex}).encode()
    assert post_supplement('https://example.test', 't' * 32, produced[1], transport=transport) == digest_hex
    assert seen['headers']['X-Noah-Assignment-Day'] == MONDAY
    assert seen['payload'] == raw


@pytest.mark.parametrize('flag, frozen', [(True, 'sunday'), (False, 'merged'), (True, None)])
def test_scoring_retry_keeps_the_frozen_assignment_roster(tmp_path, flag, frozen):
    from noah.core.report_runtime import _weekly_evaluation_assignments

    body, pair = signer()
    key = body['assignment_signer_public_key']
    original = member(1, 10)
    late = member(9, 150)
    week = sign_week(build_week(body, [original], TARGETS, week_start=WEEK,
                                roster_block_number=100, roster_block_hash='ab' * 32),
                     pair, trusted_public_key=key)
    days = [
        {'day': WEEK, 'roster_block_number': 110, 'roster_block_hash': 'cd' * 32},
        {'day': MONDAY, 'roster_block_number': 200, 'roster_block_hash': 'ef' * 32},
    ]
    directory = tmp_path / 'report-state' / 'weekly-assignments'
    prefix = publish_supplement_sequence(
        directory, week, days, lambda step: [original, late] if step['day'] == MONDAY else [original],
        keypair=pair, trusted_public_key=key)
    sunday = week['assignments']
    merged = sunday + prefix[1]['assignments']
    request = {'assignments': sunday if frozen == 'sunday' else merged} if frozen else None
    monday = int(datetime(2026, 11, 16, tzinfo=timezone.utc).timestamp())
    rows, proofs = _weekly_evaluation_assignments(
        tmp_path, week, body, (monday - ANCHOR) // 86400, ANCHOR, flag, request)
    assert rows == (sunday if frozen == 'sunday' else merged)
    assert proofs == (None if frozen == 'sunday' else prefix)


def test_publish_flag_off_does_nothing_and_on_uses_the_injected_roster(tmp_path):
    from noah.core.report_runtime import publish_daily_supplements
    assert publish_daily_supplements(SimpleNamespace(late_joiner_publish=False, report_gate_enabled=True,
                                                     weekly_assignments=True)) is None
    body, pair = signer()
    key = body['assignment_signer_public_key']
    original = [member(1, 10)]
    week = sign_week(build_week(body, original, TARGETS, week_start=WEEK, roster_block_number=100,
                                roster_block_hash='ab' * 32), pair, trusted_public_key=key)
    root = tmp_path / 'report-state' / 'weekly-assignments'
    root.mkdir(parents=True)
    (root / f'{WEEK}.json').write_text(__import__('json').dumps(week))
    policy = tmp_path / 'template.json'
    policy.write_text(__import__('json').dumps({key: body[key] for key in body}))
    late = member(9, 180)
    calls = []
    def build(day):
        calls.append(day)
        if day == WEEK:
            return 110, 'cd' * 32, original
        return 200, 'ef' * 32, original + [late]
    posts = []
    monday_ms = int(datetime(2026, 11, 16, 0, 10, tzinfo=timezone.utc).timestamp()) * 1000
    adapter = SimpleNamespace(
        late_joiner_publish=True, report_gate_enabled=True, weekly_assignments=True,
        report_gate_policy_path=str(policy), _submitted_record_dir=str(tmp_path))
    result = publish_daily_supplements(adapter, now_ms=monday_ms, build_fn=build, post_fn=posts.append, keypair=pair)
    assert [item['day'] for item in result] == [WEEK, MONDAY]
    assert result[0]['assignments'] == []
    assert result[1]['assignments'][0]['registration_block'] == 180
    assert calls == [WEEK, MONDAY]
    assert len(posts) == 2
    assert publish_daily_supplements(adapter, now_ms=monday_ms, build_fn=build, post_fn=posts.append, keypair=pair)[1]['assignments'] == result[1]['assignments']


def test_miner_follow_waits_for_the_daily_file_until_commit_closes(tmp_path):
    from noah.reports.backing.keys import ss58_encode
    from noah.reports.schedule_runner import assignments_tick
    body, pair = signer()
    body['mining_netuid'] = 2
    key = body['assignment_signer_public_key']
    owner = dict(uid=1, hotkey='44' * 32, coldkey='55' * 32, registration_block=10)
    week = sign_week(build_week(body, [owner], [3, 4, 5], week_start=WEEK, roster_block_number=20,
                                roster_block_hash='ef' * 32), pair, trusted_public_key=key)
    config = SimpleNamespace(
        genesis_hash='0x' + body['genesis_hash'], netuid=2,
        ark_coldkey=ss58_encode(bytes.fromhex(body['ark_coldkey'])),
        validator_hotkey=ss58_encode(bytes.fromhex(body['ark_validator_hotkey'])),
        miner_hotkey=ss58_encode(bytes.fromhex('44' * 32)),
        coldkey=ss58_encode(bytes.fromhex('55' * 32)),
        assignment_signer_public_key=key, state_dir=str(tmp_path),
        late_joiner_assignments=False)
    during = (ANCHOR + 86400 + 700) * 1000
    before = (ANCHOR + 86400 + 100) * 1000
    chain = SimpleNamespace(genesis=lambda: '0x' + body['genesis_hash'], finalized_time_ms=lambda: during,
                            substrate=SimpleNamespace(close=lambda: None))
    closed = assignments_tick(config, week, chain=chain, uid=4,
                              resolver=lambda *a, **k: pytest.fail('resolve'), submit_fn=lambda *a, **k: pytest.fail('send'))
    assert closed['action'] == 'not_assigned'
    config.late_joiner_assignments = True
    waiting = assignments_tick(config, week, chain=chain, uid=4,
                               resolver=lambda *a, **k: pytest.fail('resolve'), submit_fn=lambda *a, **k: pytest.fail('send'))
    assert waiting['action'] == 'waiting' and waiting['targets'] == []
    late = dict(uid=4, hotkey='44' * 32, coldkey='55' * 32, registration_block=50)
    publish_supplement_sequence(
        tmp_path / 'weekly-assignments', week,
        [{'day': WEEK, 'roster_block_number': 30, 'roster_block_hash': '11' * 32},
         {'day': MONDAY, 'roster_block_number': 80, 'roster_block_hash': '22' * 32}],
        lambda step: [owner] if step['day'] == WEEK else [owner, late],
        keypair=pair, trusted_public_key=key)
    chain.finalized_time_ms = lambda: before
    assigned = assignments_tick(config, week, chain=chain, uid=4,
                                resolver=lambda *a, **k: pytest.fail('resolve'), submit_fn=lambda *a, **k: pytest.fail('send'))
    assert assigned['action'] == 'waiting'
    assert len(assigned['targets']) == 3


@pytest.mark.parametrize('late_joiners', [True, False])
def test_hotkey_registered_again_midweek_matches_its_daily_row(tmp_path, late_joiners):
    from noah.reports import schedule_runner as runner
    body, pair = signer()
    key = body['assignment_signer_public_key']
    sunday = member(1, 10)
    week = sign_week(build_week(body, [sunday], TARGETS, week_start=WEEK, roster_block_number=100,
                                roster_block_hash='ab' * 32), pair, trusted_public_key=key)
    again = member(4, 150, hotkey=sunday['hotkey'], coldkey=sunday['coldkey'])   # deregistered, then registered again
    rosters = {WEEK: [sunday], MONDAY: [again]}
    steps = [{'day': WEEK, 'roster_block_number': 110, 'roster_block_hash': 'cd' * 32},
             {'day': MONDAY, 'roster_block_number': 200, 'roster_block_hash': 'ef' * 32}]
    produced = publish_supplement_sequence(tmp_path, week, steps, lambda step: rosters[step['day']], keypair=pair,
                                           trusted_public_key=key)
    assert [row['registration_block'] for row in produced[1]['assignments']] == [150]

    blocks = {'0x' + 'ab' * 32: 1, '0x' + '99' * 32: 4}
    def query(module, storage, params, block_hash=None):
        assert storage == 'Uids'
        return SimpleNamespace(value=blocks[block_hash])
    chain = SimpleNamespace(substrate=SimpleNamespace(query=query,
                                                      rpc_request=lambda *a: {'result': '0x' + '99' * 32}))
    uid = runner._current_uid(chain, week, sunday['hotkey'])
    assert uid == 4                                   # the current UID, not the week-open UID 1
    if late_joiners:
        row = assignment_for_day(week, produced, day=MONDAY, uid=uid, trusted_public_key=key)
        assert row == produced[1]['assignments'][0] and row['targets']
    else:
        assert assignment_for(week, uid=uid, trusted_public_key=key) is None
