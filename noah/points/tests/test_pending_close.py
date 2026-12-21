"""Real retained graph/request binding; provider replay is tested separately."""
import copy
from types import SimpleNamespace as N

import pytest

from noah.core.calculation_record import encoded, retain, verify
from noah.core.publish_intent import PublicationStatusUnknown
from noah.points import pending_close as close
from noah.reports.tests.test_adjudication_contract import request as base_request


@pytest.fixture
def pending(tmp_path, monkeypatch):
    request = base_request()
    anchor = request['day_anchor_ts']
    request['evaluation']['timestamp_ms'] = (anchor + 86400 + 3600) * 1000
    candidate = {'source_sha256': 'ab' * 32}
    policy = {'policy': 'synthetic-pinned-policy', 'sha256': 'cd' * 32}
    context = dict(day=0, height=100, genesis_hash='0x' + request['genesis_hash'],
                   netuid=82, candidate=candidate, points_policy=policy,
                   validator_hotkey='validator', publisher_uid=1,
                   ark_address='ark', designated_validator_hotkey='designated')
    ref = retain(tmp_path, fixture={'evalDay': '0'},
                 agreed_text=encoded({'evalDay': '0', 'weightsU16': {'5': 65535}}).decode(),
                 vector={5: 65535}, context=context)
    request['calculation'] = dict(reference=ref,
        fixture_sha256=verify(tmp_path, ref)['artifacts']['fixture']['sha256'])
    path = tmp_path / 'report-state/day-0.request.json'
    path.parent.mkdir()
    path.write_bytes(encoded(request))
    due, expiry = anchor + 2 * 86400, anchor + 3 * 86400
    authorization = dict(schema=close.SCHEMA, day=0, netuid=82,
        genesis_hash='0x' + request['genesis_hash'], request_sha256=close.digest(path.read_bytes()),
        source=ref, executable_sha256=candidate['source_sha256'], expires_at=expiry,
        approval='synthetic explicit operator approval')
    import noah.core.report_source_handoff as handoff
    original_read = handoff.read_bytes
    def read(path, *, protected=False):
        if path == close.AUTHORIZATION:
            assert protected
            return encoded(authorization)
        return original_read(path, protected=protected)
    monkeypatch.setattr(handoff, 'read_bytes', read)
    monkeypatch.setattr(close, 'source_identity', lambda: candidate)
    adapter = N(_submitted_record_dir=tmp_path, day_anchor_ts=anchor,
        publish_mode='direct', scoring_mode='points-204040-v2-3', netuid=82,
        points_policy=N(manifest=policy), ark_coldkey='ark',
        designated_validator_hotkey='designated', wallet_hotkey=N(ss58_address='validator'), uid=1,
        runner_chain=N(head_block=lambda: 110, block_timestamp=lambda _: due),
        _publish_intent=N(load=lambda: None), _publish_hold=None)
    return N(a=adapter, request=request, path=path, ref=ref, auth=authorization,
             due=due, expiry=expiry, root=tmp_path)


def test_exact_frozen_pending_close_has_fixed_one_day_grace(pending):
    p = pending
    assert not close.may_complete(p.a, p.ref, p.due - 1)
    assert close.may_complete(p.a, p.ref, p.due)
    assert close.may_complete(p.a, p.ref, p.expiry - 1)
    assert not close.may_complete(p.a, p.ref, p.expiry)
    assert not close.may_complete(p.a, p.ref, p.expiry + 86400)


@pytest.mark.parametrize('field,value', [
    ('expires_at', 1), ('executable_sha256', 'ee' * 32), ('request_sha256', 'ff' * 32),
    ('netuid', 83), ('genesis_hash', '0x' + '12' * 32), ('approval', ''),
    ('expires_at', True), ('ignored', 'unknown field')])
def test_changed_or_ambiguous_operator_authorization_refuses(pending, field, value):
    pending.auth[field] = value
    with pytest.raises(PublicationStatusUnknown):
        close.may_complete(pending.a, pending.ref, pending.due)


@pytest.mark.parametrize('field,value', [
    ('ark_coldkey', 'changed'), ('designated_validator_hotkey', 'changed'), ('uid', 2),
    ('netuid', 83), ('publish_mode', 'sealed'), ('scoring_mode', 'legacy')])
def test_publisher_destination_and_mode_cannot_change(pending, field, value):
    setattr(pending.a, field, value)
    with pytest.raises(PublicationStatusUnknown):
        close.may_complete(pending.a, pending.ref, pending.due)


@pytest.mark.parametrize('day,kind', [(0, 'submitted'), (0, 'confirmed'), (0, 'accounted'),
                                      (1, 'submitted'), (1, 'confirmed'), (1, 'accounted')])
def test_prior_disposition_or_successor_prevents_late_first_publication(pending, day, kind):
    (pending.root / f'day-{day}.{kind}.json').write_text('{}')
    with pytest.raises(PublicationStatusUnknown):
        close.may_complete(pending.a, pending.ref, pending.due)


def test_unknown_send_cannot_enter_completion_collection(pending):
    pending.a._publish_intent.load = lambda: {'unknown': 'send'}
    with pytest.raises(PublicationStatusUnknown, match='unresolved'):
        close.may_complete(pending.a, pending.ref, pending.due)


def test_frozen_request_cannot_be_retimed_even_with_same_day(pending):
    pending.request['evaluation']['timestamp_ms'] += 1
    pending.path.write_bytes(encoded(pending.request))
    with pytest.raises(PublicationStatusUnknown, match='frozen request changed'):
        close.may_complete(pending.a, pending.ref, pending.due)


def test_after_deadline_evaluation_cannot_receive_grace(pending):
    pending.request['evaluation']['timestamp_ms'] = pending.due * 1000
    pending.path.write_bytes(encoded(pending.request))
    pending.auth['request_sha256'] = close.digest(pending.path.read_bytes())
    with pytest.raises(PublicationStatusUnknown, match='original publication window'):
        close.may_complete(pending.a, pending.ref, pending.due)


@pytest.fixture
def historical_pending(pending):
    p = pending
    # The request is newly created after expiry of the original window, using
    # an explicitly historical anchor, not a purported earlier frozen request.
    p.request['evaluation']['timestamp_ms'] = (p.due - 12) * 1000
    p.path.write_bytes(encoded(p.request))
    p.auth.update(schema=close.HISTORICAL_SCHEMA,
                  request_sha256=close.digest(p.path.read_bytes()),
                  historical_evaluation=copy.deepcopy(p.request['evaluation']),
                  authorized_at=dict(block_number=112, block_hash='ab' * 32,
                                     timestamp_ms=(p.due + 60) * 1000))
    hashes = {109: '55' * 32, 110: '77' * 32, 111: '66' * 32,
              112: 'ab' * 32, 113: 'cc' * 32}
    stamps = {109: p.due - 24, 110: p.due - 12, 111: p.due,
              112: p.due + 60, 113: p.due + 72}
    p.a.runner_chain = N(head_block=lambda: 113,
        block_hash=lambda number: '0x' + hashes[number],
        block_timestamp=lambda number: stamps[number],
        block_timestamp_ms=lambda number: stamps[number] * 1000)
    p.now = p.due + 72
    return p


def test_reviewed_late_request_uses_fixed_historical_anchor_not_false_creation_time(historical_pending):
    p = historical_pending
    assert p.auth['authorized_at']['timestamp_ms'] > p.due * 1000
    assert close.may_complete(p.a, p.ref, p.now)
    assert close.authorize_report(p.a, p.ref, p.now) is None  # R0 cannot send.
    assert not close.may_complete(p.a, p.ref, p.expiry)


def test_historical_send_still_requires_complete_native_report(historical_pending, monkeypatch):
    import noah.core.report_publication as reports
    p = historical_pending
    calls = []
    def replay(root, reference):
        calls.append((root, reference))
        return dict(source=p.ref, request=copy.deepcopy(p.request))
    monkeypatch.setattr(reports, 'verify_report', replay)
    assert close.authorize_report(p.a, p.ref, p.now) == p.expiry
    assert calls == [(p.root, p.ref)]
    def reject(*_):
        raise reports.ReportPublicationRefused('synthetic retained package failed replay')
    monkeypatch.setattr(reports, 'verify_report', reject)
    with pytest.raises(PublicationStatusUnknown, match='failed replay'):
        close.authorize_report(p.a, p.ref, p.now)


@pytest.mark.parametrize('damage', ['early_grant', 'future_grant', 'expired_grant',
    'unfinalized_grant', 'wrong_grant_hash', 'wrong_grant_timestamp',
    'changed_selection', 'bad_boundary_shape', 'boolean_boundary'])
def test_historical_authority_rejects_fabricated_or_unfinalized_boundaries(historical_pending, damage):
    p = historical_pending
    if damage == 'early_grant':
        p.auth['authorized_at']['timestamp_ms'] = (p.due - 1) * 1000
    elif damage == 'future_grant':
        p.auth['authorized_at']['timestamp_ms'] = (p.now + 1) * 1000
    elif damage == 'expired_grant':
        p.auth['authorized_at']['timestamp_ms'] = p.expiry * 1000
    elif damage == 'unfinalized_grant':
        p.auth['authorized_at']['block_number'] = 114
    elif damage == 'wrong_grant_hash':
        p.auth['authorized_at']['block_hash'] = 'ee' * 32
    elif damage == 'wrong_grant_timestamp':
        p.auth['authorized_at']['timestamp_ms'] -= 1000
    elif damage == 'changed_selection':
        p.auth['historical_evaluation']['block_hash'] = 'ee' * 32
    elif damage == 'bad_boundary_shape':
        p.auth['authorized_at']['ignored'] = 1
    else:
        p.auth['authorized_at']['block_number'] = True
    with pytest.raises(PublicationStatusUnknown):
        close.may_complete(p.a, p.ref, p.now)


def test_historical_operator_cannot_choose_an_earlier_favorable_anchor(historical_pending):
    p = historical_pending
    p.request['evaluation'] = dict(block_number=109, block_hash='55' * 32,
                                  timestamp_ms=(p.due - 24) * 1000)
    p.path.write_bytes(encoded(p.request))
    p.auth['historical_evaluation'] = copy.deepcopy(p.request['evaluation'])
    p.auth['request_sha256'] = close.digest(p.path.read_bytes())
    with pytest.raises(PublicationStatusUnknown, match='final original-window block'):
        close.may_complete(p.a, p.ref, p.now)


@pytest.mark.parametrize('day,kind', [(0, 'accounted'), (0, 'submitted'),
                                    (1, 'accounted'), (1, 'submitted')])
def test_historical_grant_never_overrides_disposition_or_successor(historical_pending, day, kind):
    p = historical_pending
    (p.root / f'day-{day}.{kind}.json').write_text('{}')
    with pytest.raises(PublicationStatusUnknown, match='disposition or successor'):
        close.may_complete(p.a, p.ref, p.now)


def test_historical_grant_never_clears_an_unknown_send(historical_pending):
    p = historical_pending
    p.a._publish_intent.load = lambda: {'phase': 'unknown'}
    with pytest.raises(PublicationStatusUnknown, match='unresolved'):
        close.may_complete(p.a, p.ref, p.now)


def test_existing_authority_schema_does_not_silently_acquire_historical_semantics(historical_pending):
    p = historical_pending
    p.auth['schema'] = close.SCHEMA
    with pytest.raises(PublicationStatusUnknown, match='fields differ'):
        close.may_complete(p.a, p.ref, p.now)


def test_raw_scoring_is_not_send_authority(pending):
    assert close.may_complete(pending.a, pending.ref, pending.due)
    assert close.authorize_report(pending.a, pending.ref, pending.due) is None


def test_missing_opt_in_preserves_existing_behavior(pending, monkeypatch):
    monkeypatch.setattr(close, '_authorization', lambda: None)
    assert not close.may_complete(pending.a, pending.ref, pending.due)
    assert close.authorize_report(pending.a, pending.ref, pending.due) is None


def test_send_requires_full_native_report_replay_for_exact_request(pending, monkeypatch):
    import noah.core.report_publication as reports
    calls = []
    def replay(root, ref):
        calls.append((root, ref))
        return dict(source=pending.ref, request=copy.deepcopy(pending.request))
    monkeypatch.setattr(reports, 'verify_report', replay)
    assert close.authorize_report(pending.a, pending.ref, pending.due) == pending.expiry
    assert calls == [(pending.root, pending.ref)]
    def refused(*_):
        raise reports.ReportPublicationRefused('synthetic failed independent replay')
    monkeypatch.setattr(reports, 'verify_report', refused)
    with pytest.raises(PublicationStatusUnknown, match='independent replay'):
        close.authorize_report(pending.a, pending.ref, pending.due)


def test_expiry_during_reconstruction_cannot_fall_back_to_old_clock(pending, monkeypatch):
    import noah.core.report_publication as reports
    def replay(*_):
        pending.a.runner_chain.block_timestamp = lambda _: pending.expiry
        return dict(source=pending.ref, request=copy.deepcopy(pending.request))
    monkeypatch.setattr(reports, 'verify_report', replay)
    with pytest.raises(PublicationStatusUnknown, match='expired during report replay'):
        close.authorize_report(pending.a, pending.ref, pending.expiry - 1)


def test_authorization_cannot_be_changed_during_reconstruction(pending, monkeypatch):
    import noah.core.report_publication as reports
    def replay(*_):
        pending.auth['approval'] = 'different authority'
        return dict(source=pending.ref, request=copy.deepcopy(pending.request))
    monkeypatch.setattr(reports, 'verify_report', replay)
    with pytest.raises(PublicationStatusUnknown, match='authorization changed'):
        close.authorize_report(pending.a, pending.ref, pending.due)


def test_backward_finalized_clock_refuses_late_authority(pending, monkeypatch):
    import noah.core.report_publication as reports
    monkeypatch.setattr(reports, 'verify_report',
                        lambda *_: dict(source=pending.ref, request=pending.request))
    pending.a.runner_chain.block_timestamp = lambda _: pending.due - 1
    with pytest.raises(PublicationStatusUnknown, match='finalized clock changed'):
        close.authorize_report(pending.a, pending.ref, pending.due)
