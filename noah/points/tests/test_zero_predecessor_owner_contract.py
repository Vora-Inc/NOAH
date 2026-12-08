"""Keep zero-disposition attribution aligned with the real chain adapter."""
import pytest

from noah.chain.agreeing import AgreeingChain
from noah.chain.live import LiveRunnerChain
from noah.chain.sources import Refusal
from noah.chain.ss58 import address_of
from noah.points.zero_predecessor import _owner_uids

COLD, HOT, OTHER = [address_of(bytes([n]) * 32) for n in (1, 2, 3)]


class Storage:
    def __init__(self, cold=COLD, hot=HOT):
        self.values = {'SubnetOwner': cold, 'SubnetOwnerHotkey': hot}

    def get_block_hash(self, block):
        assert block == 29
        return '0x' + 'a' * 64

    def query(self, pallet, item, params, block_hash):
        assert pallet == 'SubtensorModule' and params == [2]
        assert block_hash == '0x' + 'a' * 64
        return self.values[item]


def paired(second):
    return AgreeingChain({name: LiveRunnerChain(storage, netuid=2, endpoint=name)
        for name, storage in [('a', Storage()), ('b', second)]}, {'a': 'a', 'b': 'b'})


def test_real_paired_adapter_owner_pair_matches_coldkey_or_hotkey():
    owner = paired(Storage()).subnet_owner(29)
    assert type(owner) is tuple and owner == (COLD, HOT)
    assert _owner_uids({0: HOT, 1: OTHER}, {HOT: OTHER, OTHER: COLD}, owner) == {0, 1}


@pytest.mark.parametrize('second', [Storage(cold=OTHER), Storage(hot=OTHER), Storage(hot=None)])
def test_real_paired_adapter_disagreement_or_missing_owner_refuses(second):
    with pytest.raises(Refusal):
        paired(second).subnet_owner(29)


@pytest.mark.parametrize('owner', ['cold', ['cold', 'hot'], ('cold',), (None, 'hot'), ('cold', '')])
def test_wrong_owner_shape_has_no_compatibility_fallback(owner):
    with pytest.raises(ValueError, match='coldkey/hotkey pair'):
        _owner_uids({0: HOT}, {HOT: COLD}, owner)
