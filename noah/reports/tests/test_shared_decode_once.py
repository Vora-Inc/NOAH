"""Shared raw replay decodes bodies once, without provisional finality authority."""
from collections import Counter
from unittest.mock import patch

from substrateinterface import SubstrateInterface

from noah.reports.backing import collector
from noah.reports.adjudication import verify_adjudication
from noah.reports.tests.test_shared_window import MultiRawChain, produce
from noah.reports.tests.raw_export_fixture import block_hash


def test_each_reader_and_raw_replay_decodes_each_body_once(tmp_path):
    readers = {label: MultiRawChain() for label in ('reader_a', 'reader_b')}
    counts = Counter()
    instances = []  # Keep object identities distinct across independent replays.
    original = SubstrateInterface.get_block
    def counted(sdk, *args, **kwargs):
        instances.append(sdk)
        counts[(id(sdk), kwargs.get('block_hash'))] += 1
        return original(sdk, *args, **kwargs)
    with patch.object(SubstrateInterface, 'get_block', counted):
        request, result = produce(tmp_path / 'package', readers)
        replay = verify_adjudication(tmp_path / 'package', request, result['manifest_sha256'])
    assert result == replay and result['status'] == 'COMPLETE'
    assert result['scored_decisions'][0]['outcome'] == 'verified'
    assert counts and max(counts.values()) == 1
    assert all(pin in {block_hash(n) for n in range(2, 7)} for _, pin in counts)


def test_only_authenticated_walk_finality_reaches_selection(tmp_path):
    readers = {label: MultiRawChain() for label in ('reader_a', 'reader_b')}
    original = collector.select_for_miner
    observed = []
    def checked(calls, **kwargs):
        assert calls
        for call in calls:
            assert call['finalized'] is True
            assert call['finality']['matches'] is True
            assert call['finality']['inclusion_hash'] == '0x' + call['block_hash']
        observed.append(len(calls))
        return original(calls, **kwargs)
    with patch.object(collector, 'select_for_miner', checked):
        _, result = produce(tmp_path / 'package', readers)
    assert observed and result['status'] == 'COMPLETE'


def test_failed_early_call_decode_is_not_retried_into_a_verified_report(tmp_path):
    readers = {label: MultiRawChain() for label in ('reader_a', 'reader_b')}
    original = collector._calls_in_block
    failures = []
    def refuse(sdk, row, block, **kwargs):
        if row['number'] == 3:
            failures.append(id(sdk))
            raise ValueError('synthetic event decoding failure')
        return original(sdk, row, block, **kwargs)
    with patch.object(collector, '_calls_in_block', refuse):
        _, result = produce(tmp_path / 'package', readers)
    assert failures and result['status'] == 'UNRESOLVED'
    assert result['scored_decisions'][0]['outcome'] == 'unresolved'
    assert result['scored_decisions'][0]['effect'] == 'preserve'
