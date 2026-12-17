"""Malformed parent links must not hang report receipt reconciliation."""
import pytest
from noah.reports.backing.finality import prove_ancestry, prove_ancestries


@pytest.mark.parametrize('next_number', [10, 8, 11])
def test_nonconsecutive_parent_stops_without_matching(next_number):
    calls = []
    def header(key):
        calls.append(key)
        assert len(calls) <= 2
        return (10, 'parent') if key == 'head' else (next_number, 'head')
    proof = prove_ancestry(head_hash='head', head_number=10, inclusion_hash='target',
                          inclusion_number=7, header_of=header)
    assert proof['matches'] is False
    assert calls == ['head', 'parent']


def test_actual_consecutive_ancestor_matches():
    headers = {'head': (10, 'parent'), 'parent': (9, 'target'), 'target': (8, 'older')}
    proof = prove_ancestry(head_hash='head', head_number=10, inclusion_hash='target',
                          inclusion_number=8, header_of=headers.__getitem__)
    assert proof['matches'] is True


@pytest.mark.parametrize('malformed', [None, 'same', 'skip', 'increase', 'head', 'cycle'])
def test_batch_exactly_matches_individual_proofs_including_malformed_links(malformed):
    headers = {f'b{n}': (n, f'b{n-1}') for n in range(11)}
    if malformed == 'head':
        headers['b10'] = (9, 'b9')
    elif malformed is not None:
        headers['b6'] = ({'same': 7, 'skip': 5, 'increase': 8, 'cycle': 6}[malformed],
                         'b7' if malformed == 'cycle' else 'b5')
    inclusions = [(f'b{n}', n) for n in range(11)] + [('B8', 8), ('fork', 8), ('future', 11)]
    expected = [prove_ancestry(head_hash='b10', head_number=10, inclusion_hash=h,
                inclusion_number=n, header_of=headers.__getitem__) for h, n in inclusions]
    assert prove_ancestries(head_hash='b10', head_number=10, inclusions=inclusions,
                           header_of=headers.__getitem__) == expected


def test_batch_full_window_checks_every_link_once_without_quadratic_rewalking():
    count = 14401
    calls = []
    def header(key):
        number = int(key[1:])
        calls.append(number)
        return number, f'b{number-1}'
    inclusions = [(f'b{n}', n) for n in range(1, count + 1)]
    proofs = prove_ancestries(head_hash=f'b{count}', head_number=count,
                             inclusions=inclusions, header_of=header)
    assert calls == list(range(count, 0, -1))
    assert len(proofs) == count and all(p['matches'] for p in proofs)
    for i in (0, count // 2, count - 1):
        h, n = inclusions[i]
        assert proofs[i] == prove_ancestry(head_hash=f'b{count}', head_number=count,
            inclusion_hash=h, inclusion_number=n, header_of=header)


def test_batch_empty_and_future_inclusions_do_not_read_headers():
    def forbidden(_):
        raise AssertionError('no ancestry read required')
    assert prove_ancestries(head_hash='head', head_number=1, inclusions=[], header_of=forbidden) == []
    result = prove_ancestries(head_hash='head', head_number=1,
        inclusions=[('future', 2)], header_of=forbidden)
    assert result[0]['matches'] is False and result[0]['canonical_hash'] is None
