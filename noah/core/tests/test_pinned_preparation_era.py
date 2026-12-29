"""Offline pinned-era regression: provider head selection never reaches signing."""

import asyncio
from types import SimpleNamespace

import pytest

from noah.chain.runtime_compatibility import RuntimeApprovalRequired
from noah.core.prepared_transaction import SDKPreparedTransport
from noah.core.publish_intent import PublishIntent
from noah.core.reader import ChainUnreadable
from .test_prepared_transaction import Chain, Client, Wallet


@pytest.mark.parametrize("submit_head", [99, 100, 101])
def test_submit_node_head_does_not_select_the_prepared_era(submit_head):
    paired, submit, wallet = Chain(), Chain(), Wallet()
    submit.head = submit_head
    client = Client(submit)
    client.prepare_call = lambda *a, **kw: pytest.fail("period-only SDK helper used")
    policy = []
    client._client._executor._enforce_raw_call = lambda value: policy.append(value)
    prepared = SDKPreparedTransport(client, wallet).prepare(b"call", paired)
    assert client.prepare_requests == [dict(address=wallet.ss58_address, crypto_type=1,
                                          era=dict(period=128, current=100))]
    assert prepared.evidence["birth"] == 100
    assert prepared.evidence["birth_hash"] == paired.block_hash(100)
    assert prepared.evidence["death"] == 228
    assert client.cached_nonce == 214 and client.prepared == [215]
    assert policy == [None] and wallet.signatures == 1 and client.sent == []


@pytest.mark.parametrize("field,value", [
    ("nonce",216), ("nonce",True), ("address","wrong"),
    ("genesis_hash","wrong"), ("spec_version",487), ("transaction_version",2),
    ("call_data",b"changed"), ("era_block_hash","0x"+"f"*64),
    ("era",dict(period=128,current=99)),
    ("era",dict(period=128,current=101)),
])
def test_unsigned_corruption_refuses_without_sign_persist_or_send(tmp_path, field, value):
    paired, wallet = Chain(), Wallet()
    client = Client(paired)
    original = client.prepare_unsigned
    async def changed(*args, **kwargs):
        unsigned = await original(*args, **kwargs)
        setattr(unsigned,field,value)
        return unsigned
    client.prepare_unsigned = changed
    # Even a different SDK head inside a subsequently advanced finalized range
    # cannot replace the exact requested head.
    heads = iter([100,101])
    paired.head_block = lambda: next(heads)
    intent = PublishIntent(tmp_path / "intent.json")
    intent.open(day=1,height=99,hotkey="validator",netuid=82,
                intent_id="00000000-0000-0000-0000-000000000001")
    before = intent.path.read_bytes()
    with pytest.raises(ChainUnreadable):
        SDKPreparedTransport(client,wallet).prepare(b"call",paired)
    assert wallet.signatures == 0 and client.sent == []
    assert intent.path.read_bytes() == before
    assert not (tmp_path / "signed-transactions").exists()


def test_raw_call_policy_refusal_happens_before_any_unsigned_work():
    paired, wallet = Chain(), Wallet()
    client = Client(paired)
    def denied(_):
        raise ValueError("policy denies raw calls")
    client._client._executor._enforce_raw_call = denied
    with pytest.raises(ValueError,match="policy denies"):
        SDKPreparedTransport(client,wallet).prepare(b"call",paired)
    assert not client.prepare_requests and wallet.signatures == 0 and not client.sent


def test_pinned_sdk_normalizes_explicit_era_without_fetching_another_head():
    from bittensor._transport.interface import SubstrateConnection
    asked=[]
    class Codec:
        def era_birth(self,era,current):
            assert era == dict(period=128,current=100) and current == 100
            return current
    async def codec_at(block):
        return Codec()
    async def block_hash(block):
        asked.append(block)
        return f"0x{block:064x}"
    async def forbidden(*args):
        pytest.fail("explicit era consulted submission node head")
    facade=SimpleNamespace(_runtimes=SimpleNamespace(codec_at=codec_at),
                           get_block_hash=block_hash,get_chain_finalised_head=forbidden,
                           get_block_number=forbidden)
    era,birth=asyncio.run(SubstrateConnection._normalize_era(facade,dict(period=128,current=100)))
    assert era == dict(period=128,current=100)
    assert birth == f"0x{100:064x}" and asked == [100]


@pytest.mark.parametrize("approval_required", [False, True])
def test_uncached_runtime_disagreement_refuses_before_signing(approval_required):
    paired, wallet = Chain(), Wallet()
    paired.require_weight_runtime = approval_required
    client = Client(paired)
    asked=[]
    async def changed_runtime(method, params):
        asked.append((method,params))
        assert method == "state_getRuntimeVersion" and params == [None]
        return dict(specVersion=487, transactionVersion=1)
    client.rpc_request = changed_runtime
    expected = RuntimeApprovalRequired if approval_required else ChainUnreadable
    with pytest.raises(expected):
        SDKPreparedTransport(client,wallet).prepare(b"call",paired)
    assert asked == [("state_getRuntimeVersion",[None])]
    assert wallet.signatures == 0 and not client.sent


def test_regressed_paired_head_still_refuses_before_signing():
    paired, wallet = Chain(), Wallet()
    client = Client(paired)
    heads=iter([100,99])
    paired.head_block=lambda:next(heads)
    with pytest.raises(ChainUnreadable,match="regressed"):
        SDKPreparedTransport(client,wallet).prepare(b"call",paired)
    assert wallet.signatures == 0 and not client.sent
