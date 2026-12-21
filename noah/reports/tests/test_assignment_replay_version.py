"""New UID matching cannot reinterpret a retained unversioned report request."""
import copy

import pytest

from noah.reports.adjudication import _assigned_targets, resolve_round, resolve_seats
from noah.reports.adjudication_contract import validate_request
from noah.reports.assignments import assignment_row_for_request, earns_reporting_bonus
from noah.reports.common import ReportError
from noah.reports.tests.test_adjudication import paired
from noah.reports.tests.test_adjudication_contract import request as request_fixture

FIELD = 'assignment_match_version'
VERSION = 'uid-hotkey-registration-v2'


def test_legacy_assignment_matching_and_bonus_remain_frozen():
    seat = {'uid': 4, 'hotkey': 'aa'*32, 'coldkey': 'bb'*32, 'registration_block': 3}
    old_row = dict(seat, targets=[1, 2, 3])
    new_row = dict(seat, coldkey='cc'*32, targets=[4, 5, 6])
    contracts = [{'reported_netuid': n} for n in [1, 2, 3]]
    from noah.reports.common import digest
    decision = dict(seat, outcome='verified', rounds=[
        {'round_sha256': digest(c), 'outcome': 'verified', 'reason': 'exact_match'} for c in contracts])
    request = {'assignments': [old_row, new_row], 'policy': {'required_rounds': contracts}}
    frozen = copy.deepcopy(request)
    assert assignment_row_for_request(request, seat) == old_row
    assert _assigned_targets(request, seat) == {1, 2, 3}
    assert earns_reporting_bonus(decision, request) is True
    current = dict(request, **{FIELD: VERSION})
    assert assignment_row_for_request(current, seat) == new_row
    assert _assigned_targets(current, seat) == {4, 5, 6}
    assert earns_reporting_bonus(decision, current) is False
    assert request == frozen


def test_legacy_verdict_matches_original_incarnation_without_new_uid_rule():
    request, contract, readers = paired()
    request.pop(FIELD)
    _, artifact = resolve_round(request, contract, readers)
    frozen = copy.deepcopy(artifact)
    # Old matching used the immutable incarnation even if its UID differs.
    artifact['verdicts']['rows'][0]['uid'] += 100
    assert resolve_seats(request, [artifact])[0]['outcome'] == 'verified'
    request[FIELD] = VERSION
    with pytest.raises(ReportError, match='incarnation'):
        resolve_seats(request, [artifact])
    assert frozen['contract'] == artifact['contract']


def test_legacy_coldkey_refusal_is_preserved_but_new_request_accepts_swap():
    request, contract, readers = paired()
    request.pop(FIELD)
    _, artifact = resolve_round(request, contract, readers)
    request['scored_seats'][0]['coldkey'] = 'cd'*32
    with pytest.raises(ReportError, match='incarnation'):
        resolve_seats(request, [artifact])
    request[FIELD] = VERSION
    assert resolve_seats(request, [artifact])[0]['outcome'] == 'verified'


def test_matching_version_is_request_hash_bound_and_unknown_versions_refuse():
    request = request_fixture()
    current = validate_request(request)
    request.pop(FIELD)
    assert validate_request(request) != current
    for bad in [None, '', 'uid-v3', True, 2]:
        request[FIELD] = bad
        with pytest.raises(ReportError, match='assignment match version'):
            validate_request(request)
