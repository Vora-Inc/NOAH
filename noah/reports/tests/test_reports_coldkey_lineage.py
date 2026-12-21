"""Coldkey-swap lineage in report adjudication, on explicitly synthetic inputs.

A coldkey swap keeps the UID, hotkey and registration block; only the owner
coldkey changes. With an explicit ``coldkey_lineage`` naming OLD -> NEW, an
incarnation recorded under OLD (round roster/verdicts or weekly assignment)
is the same incarnation as a seat or decision under NEW. Without the lineage,
or for an unrelated coldkey, the old owner-change refusal still holds.
"""
import copy
import unittest

import pytest

from noah.reports.adjudication import _assigned_targets, resolve_round, resolve_seats
from noah.reports.adjudication_contract import canonical_identity, lineage_map, validate_request
from noah.reports.assignments import earns_reporting_bonus
from noah.reports.common import ReportError, digest
from noah.reports.tests.test_adjudication import paired
from noah.reports.tests.test_adjudication_contract import request as base_request
from noah.reports.tests import test_public_export as public_export_fixture

OLD = '33' * 32       # the scored seat's coldkey in the contract fixture
MIDDLE = '44' * 32
NEW = 'cd' * 32
UNRELATED = 'ef' * 32


def lineage(*members):
    return {'coldkey': members[-1], 'members': list(members)}


# --- 1. request validation -------------------------------------------------

def _with_assignments(request):
    contract = request['policy']['required_rounds'][0]
    seat = request['scored_seats'][0]
    request['assignments'] = [{**{k: seat[k] for k in ('uid', 'hotkey', 'registration_block')},
                               'coldkey': OLD, 'targets': [contract['reported_netuid']]}]
    return request


@pytest.mark.parametrize('assigned', [False, True])
def test_well_formed_lineage_is_accepted_and_hash_bound(assigned):
    request = base_request()
    if assigned:
        _with_assignments(request)
    before = validate_request(request)
    request['coldkey_lineage'] = [lineage(OLD, NEW)]
    with_one = validate_request(request)
    assert with_one != before
    # Several lineages sorted by current coldkey, multi-step chain.
    request['coldkey_lineage'] = [lineage('11' * 32, MIDDLE, NEW), lineage(OLD, UNRELATED)]
    assert validate_request(request) not in (before, with_one)
    assert lineage_map(request) == {'11' * 32: NEW, MIDDLE: NEW, NEW: NEW,
                                    OLD: UNRELATED, UNRELATED: UNRELATED}


def test_absent_lineage_is_identity_and_unknown_optional_key_refused():
    request = base_request()
    assert lineage_map(request) == {}
    assert canonical_identity(request, 'h', OLD, 5) == ('h', OLD, 5)
    request['coldkey_lineages'] = [lineage(OLD, NEW)]
    with pytest.raises(ReportError, match='request fields'):
        validate_request(request)


@pytest.mark.parametrize('bad', [
    pytest.param({'coldkey': NEW, 'members': [OLD, NEW]}, id='not-list'),
    pytest.param('[]', id='string'),
    pytest.param([], id='empty'),
    pytest.param([lineage(OLD, UNRELATED), lineage(MIDDLE, NEW)], id='unsorted'),
    pytest.param([lineage(OLD, NEW), lineage(MIDDLE, NEW)], id='duplicate-current'),
    pytest.param([{'coldkey': NEW, 'members': [NEW]}], id='one-member'),
    pytest.param([{'coldkey': NEW, 'members': NEW}], id='members-not-list'),
    pytest.param([{'coldkey': NEW, 'members': [NEW, OLD]}], id='last-not-current'),
    pytest.param([{'coldkey': NEW, 'members': [OLD, OLD, NEW]}], id='repeated-member'),
    pytest.param([{'coldkey': NEW, 'members': [NEW, OLD, NEW]}], id='repeated-current'),
    pytest.param([lineage(OLD, NEW), lineage(OLD, UNRELATED)], id='member-in-two-lineages'),
    pytest.param([lineage('zz' * 32, NEW)], id='non-hex-member'),
    pytest.param([lineage('AB' * 32, NEW)], id='uppercase-member'),
    pytest.param([lineage('0x' + OLD, NEW)], id='prefixed-member'),
    pytest.param([lineage(OLD[:-2], NEW)], id='short-member'),
    pytest.param([{'coldkey': 'CD' * 32, 'members': [OLD, 'CD' * 32]}], id='non-hex-current'),
    pytest.param([{'coldkey': NEW, 'members': [OLD, NEW], 'extra': 1}], id='extra-field'),
    pytest.param([{'coldkey': NEW}], id='missing-members'),
    pytest.param([[OLD, NEW]], id='entry-not-dict'),
])
def test_malformed_lineage_is_refused(bad):
    for request in (base_request(), _with_assignments(base_request())):
        request['coldkey_lineage'] = bad
        with pytest.raises(ReportError, match='coldkey lineage'):
            validate_request(request)


# --- 2. resolve_seats: scored seat under NEW, round verdicts under OLD ------

def _swapped(*, with_lineage, seat_coldkey=NEW):
    request, contract, readers = paired()
    assert request['scored_seats'][0]['coldkey'] == OLD
    _, artifact = resolve_round(request, contract, readers)
    request['scored_seats'][0]['coldkey'] = seat_coldkey
    if with_lineage:
        request['coldkey_lineage'] = [lineage(OLD, NEW)]
    validate_request(request)
    return request, contract, artifact


def test_swapped_seat_inherits_its_own_round_verdict_with_lineage():
    request, _, artifact = _swapped(with_lineage=True)
    decision = resolve_seats(request, [artifact])[0]
    assert decision['outcome'] == 'verified' and decision['effect'] == 'preserve'
    # The decision reports the seat's current owner, not the stale one.
    assert decision['coldkey'] == NEW
    assert decision['rounds'][0]['status'] == 'VERIFIED'


def test_swapped_seat_inherits_confirmed_failure_too():
    request, contract, readers = paired()
    hotkey = request['scored_seats'][0]['hotkey']
    for reader in readers.values():
        reader['report']['verdicts'][hotkey] = {'status': 'MISSING', 'reason': 'commit'}
    _, artifact = resolve_round(request, contract, readers)
    request['scored_seats'][0]['coldkey'] = NEW
    request['coldkey_lineage'] = [lineage(OLD, NEW)]
    decision = resolve_seats(request, [artifact])[0]
    assert decision['outcome'] == 'confirmed_failure' and decision['effect'] == 'zero'


def test_swapped_seat_without_lineage_keeps_its_verdict():
    # A swap keeps the UID, hotkey and registration; the coldkey is not compared.
    request, _, artifact = _swapped(with_lineage=False)
    decision = resolve_seats(request, [artifact])[0]
    assert decision['outcome'] == 'verified' and decision['coldkey'] == NEW


def test_the_verdict_follows_the_registration_not_the_coldkey():
    # Only a swap changes a registered hotkey's owner, so any owner on the same
    # UID, hotkey and registration is that seat.
    request, _, artifact = _swapped(with_lineage=True, seat_coldkey=UNRELATED)
    assert resolve_seats(request, [artifact])[0]['outcome'] == 'verified'


@pytest.mark.parametrize('field,value', [('hotkey', '99' * 32), ('registration_block', 51)])
def test_lineage_does_not_bridge_other_identity_fields(field, value):
    request, _, artifact = _swapped(with_lineage=True)
    request['scored_seats'][0][field] = value
    with pytest.raises(ReportError, match='incarnation'):
        resolve_seats(request, [artifact])


def test_reverse_direction_old_seat_new_roster_also_matches():
    """A stale seat matches a newer roster row, with or without the lineage."""
    request, contract, readers = paired()
    for reader in readers.values():
        reader['roster']['members'][0]['coldkey'] = NEW
    _, artifact = resolve_round(request, contract, readers)
    assert resolve_seats(request, [artifact])[0]['outcome'] == 'verified'
    request['coldkey_lineage'] = [lineage(OLD, NEW)]
    assert resolve_seats(request, [artifact])[0]['outcome'] == 'verified'


# --- 3. _assigned_targets ----------------------------------------------------

def test_assignment_under_old_gives_targets_to_seat_under_new():
    request, contract, artifact = _swapped(with_lineage=True)
    _with_assignments(request)
    validate_request(request)
    seat = request['scored_seats'][0]
    assert _assigned_targets(request, seat) == {contract['reported_netuid']}
    decision = resolve_seats(request, [artifact])[0]
    assert decision['outcome'] == 'verified'
    assert decision['rounds'][0]['reason'] == 'exact_match'

    # Without the lineage, the assignment (by UID) and the round verdict (by
    # UID, hotkey and registration) still reach the swapped seat.
    del request['coldkey_lineage']
    validate_request(request)
    assert _assigned_targets(request, seat) == {contract['reported_netuid']}
    decision = resolve_seats(request, [artifact])[0]
    assert decision['outcome'] == 'verified'
    assert decision['rounds'][0]['reason'] == 'exact_match'


def test_assignment_follows_the_uid_not_the_coldkey():
    request, contract, _ = _swapped(with_lineage=True, seat_coldkey=UNRELATED)
    _with_assignments(request)
    seat = request['scored_seats'][0]
    assert _assigned_targets(request, seat) == {contract['reported_netuid']}
    assert _assigned_targets(request, {**seat, 'uid': seat['uid'] + 1}) == set()


# --- 4. earns_reporting_bonus -----------------------------------------------

def _bonus_request(targets, outcomes):
    # Mirrors test_assignments._bonus_request; that module needs substrateinterface.
    contracts = [{'reported_netuid': netuid} for netuid in targets]
    decision = {'uid': 4, 'hotkey': 'aa' * 32, 'coldkey': 'bb' * 32, 'registration_block': 3,
                'outcome': 'verified',
                'rounds': [{'round_sha256': digest(contract), 'outcome': outcome, 'reason': 'exact_match'}
                           for contract, outcome in zip(contracts, outcomes)]}
    request = {'assignment_match_version': 'uid-hotkey-registration-v2', 'assignments': [{'uid': 4, 'hotkey': 'aa' * 32, 'coldkey': 'bb' * 32, 'registration_block': 3,
                                'targets': list(targets)}],
               'policy': {'required_rounds': contracts}}
    return decision, request


def test_bonus_follows_the_uid_after_a_coldkey_swap():
    decision, request = _bonus_request([1, 2, 3], ['verified'] * 3)
    old = decision['coldkey']
    assert request['assignments'][0]['coldkey'] == old
    decision['coldkey'] = NEW
    assert earns_reporting_bonus(decision, request) is True          # no lineage needed
    request['coldkey_lineage'] = [lineage(old, NEW)]
    assert earns_reporting_bonus(decision, request) is True
    # Still requires all three assigned rounds to verify.
    decision['rounds'][1]['outcome'] = 'confirmed_failure'
    assert earns_reporting_bonus(decision, request) is False


def test_bonus_needs_the_assigned_uid():
    decision, request = _bonus_request([1, 2, 3], ['verified'] * 3)
    decision['uid'] = 5
    assert earns_reporting_bonus(decision, request) is False
    del decision['uid']
    assert earns_reporting_bonus(decision, request) is False


# --- 5. public export ---------------------------------------------------------

class LineagePublicExportTests(unittest.TestCase):
    """Reuses PublicExportTests' synthetic fixture without re-running its tests."""

    def setUp(self):
        self.fx = public_export_fixture.PublicExportTests('test_projection_allowlist_and_exact_hash_domains')
        self.fx.setUp()
        self.fx.request['assignment_match_version'] = 'uid-hotkey-registration-v2'
        self.addCleanup(self.fx.doCleanups)
        self.fx.assign_first()
        self.original = copy.deepcopy(self.fx.request['assignments'][0])
        self.old = self.original['coldkey']
        self.new = 'f' * 64
        self.lineage = [{'coldkey': self.new, 'members': [self.old, self.new]}]

    def required(self):
        report = self.fx.export(out_dir=None)['report']
        return report['verification']['required_submissions'], report['verification']['status']

    def test_member_under_old_counted_via_assignment_under_new(self):
        fx = self.fx
        # Assignments follow the UID: a changed assignment coldkey still counts
        # the member, with or without the lineage.
        fx.request['assignments'] = [{**self.original, 'coldkey': self.new}]
        fx.refresh_bindings()
        self.assertEqual(self.required(), (1, 'verified'))
        fx.request['coldkey_lineage'] = self.lineage
        fx.refresh_bindings()
        self.assertEqual(self.required(), (1, 'verified'))

    def test_member_under_new_counted_via_assignment_under_old(self):
        fx = self.fx
        member = {**fx.members[0], 'coldkey': self.new}
        fx.required['snapshot']['members'][0] = dict(member)
        fx.required['required_members'][0] = dict(member)
        fx.verdicts['rows'][0].update(coldkey=self.new)
        fx.request['assignments'] = [self.original]
        fx.refresh_bindings()
        self.assertEqual(self.required(), (1, 'verified'))
        fx.request['coldkey_lineage'] = self.lineage
        fx.refresh_bindings()
        self.assertEqual(self.required(), (1, 'verified'))

    def test_assignment_on_another_uid_is_not_counted(self):
        fx = self.fx
        fx.request['assignments'] = [{**self.original, 'uid': self.original['uid'] + 50}]
        fx.request['coldkey_lineage'] = self.lineage
        fx.refresh_bindings()
        self.assertEqual(self.required(), (0, 'no_submissions'))

    def test_malformed_lineage_refuses_export(self):
        fx = self.fx
        fx.request['coldkey_lineage'] = [{'coldkey': self.new, 'members': [self.new]}]
        fx.refresh_bindings()
        with self.assertRaises(Exception):
            fx.export(out_dir=None)


def test_explicit_null_lineage_is_refused():
    request = base_request()
    request['coldkey_lineage'] = None
    with pytest.raises(ReportError, match='coldkey lineage'):
        validate_request(request)


# --- report_runtime.report_lineage: request lineage from calculation evidence ---


def _member(coldkey, low, high):
    return {"coldkey": coldkey, "fromBlock": low, "untilBlock": high}


def test_report_lineage_lists_each_member_once_and_validates():
    from noah.chain.ss58 import address_of, public_key_of
    from noah.core.report_runtime import report_lineage

    a, b, c, d = (address_of(bytes([n]) * 32) for n in (11, 12, 13, 14))
    hexed = lambda key: public_key_of(key).hex()  # noqa: E731
    reverse = {"coldkey": a, "members": [_member(a, 0, 10), _member(b, 10, 20), _member(a, 20, None)]}
    plain = {"coldkey": d, "members": [_member(c, 0, 30), _member(d, 30, None)]}
    entries = report_lineage([reverse, plain])
    assert {e["coldkey"]: e["members"] for e in entries} == {
        hexed(a): [hexed(b), hexed(a)],
        hexed(d): [hexed(c), hexed(d)],
    }
    request = base_request()
    request["coldkey_lineage"] = entries
    validate_request(request)


def test_report_lineage_leaves_a_coldkey_with_two_lineages_unmapped():
    from noah.chain.ss58 import address_of
    from noah.core.report_runtime import report_lineage

    a, b, e = (address_of(bytes([n]) * 32) for n in (11, 12, 15))
    first = {"coldkey": b, "members": [_member(a, 0, 10), _member(b, 10, None)]}
    second = {"coldkey": e, "members": [_member(a, 20, 30), _member(e, 30, None)]}
    assert report_lineage([first, second]) == []
    assert report_lineage(None) == []
