"""Synthetic full execution attempts: unsupported native scoring never signs."""
from dataclasses import replace
from types import SimpleNamespace
import pytest
from noah.core.chain import MAINNET, TESTNET
from noah.core.mainnet import ARK_VALIDATOR_HOTKEY
from noah.deposits.assistant import session as S, ledger as L
from noah.deposits.assistant.amounts import DepositRefused
from noah.deposits.assistant.signer import Signer
from .fakes import FakeChain, PRIVATE_GENESIS, MINER, N
from .test_session import Rig


class IdentityChain(FakeChain):
    def __init__(self, genesis):
        super().__init__(); self.genesis=genesis
    def get_block_hash(self,n):
        return self.genesis if n==0 else super().get_block_hash(n)
    def get_block_number(self,h):
        return 0 if h==self.genesis else super().get_block_number(h)


@pytest.mark.parametrize('genesis',[MAINNET,TESTNET])
@pytest.mark.parametrize('bp',[1000,5000])
@pytest.mark.parametrize('mode',['percent','maintenance','custom','fixed'])
def test_public_chain_refuses_even_explicit_private_policy_and_confirmation(tmp_path,genesis,bp,mode):
    r=Rig(tmp_path,chain=IdentityChain(genesis),genesis_hash=genesis,
          network='private-test',netuid=82,validator_hotkey=ARK_VALIDATOR_HOTKEY,
          obligation_bp=bp,mode=mode,amount_rao=5*N,percent_bp=None)
    assert S.preview(r.config,r.services())['code']=='unsupported_scoring_route'
    assert r.run(phrase='SEND 5 NOAH')['code']=='unsupported_scoring_route'
    assert r.signer_calls==r.keypair.signed==0 and r.chain.submitted==[]
    assert r.ledger.for_miner(MINER)==[]


@pytest.mark.parametrize('policy,bp',[(None,5000),(None,1000),('private-legacy-50',1000)])
def test_private_chain_defaults_and_v22_refuse_without_intent(tmp_path,policy,bp):
    r=Rig(tmp_path,native_scoring_policy=policy,obligation_bp=bp)
    assert r.run()['code']=='unsupported_scoring_route'
    assert r.signer_calls==0 and r.chain.submitted==[] and r.ledger.for_miner(MINER)==[]


def test_explicit_private_legacy_test_still_executes_and_discloses_limit(tmp_path):
    r=Rig(tmp_path)
    assert r.run()['status']==L.FINALIZED
    assert len(r.chain.submitted)==1 and r.signer_calls==1
    assert 'no current validator policy or public scoring credit is proved' in r.text()


@pytest.mark.parametrize('genesis,bp',[(MAINNET,5000),(TESTNET,5000),(PRIVATE_GENESIS,1000)])
def test_independent_proxy_call_refuses_before_other_checks_or_key_access(tmp_path,genesis,bp):
    r=Rig(tmp_path,chain=IdentityChain(genesis),genesis_hash=genesis,obligation_bp=bp)
    # Invoke the real independent composition boundary, with no policy/key/journal
    # attributes available: any access past the guard is a test failure.
    signer=SimpleNamespace(config=r.config,services=r.services())
    with pytest.raises(DepositRefused,match='standard deposit transfers native NOAH'):
        Signer.call(signer,{'action':'deposit'})
    assert r.chain.submitted==[] and r.signer_calls==0


def test_later_public_policy_keeps_native_finality_without_new_credit_claim(tmp_path):
    r=Rig(tmp_path)
    result=r.run(); ident=result['intent_id']
    assert result['status']==L.FINALIZED
    # Same retained receipt, but no currently supported legacy scoring contract.
    r.config=replace(r.config,native_scoring_policy=None)
    r.evid.credited=1000*N  # unrelated foreign increase must not credit native receipt
    S.reconcile_open(r.config,r.services())
    assert r.ledger.get(ident)['state']==L.FINALIZED
    assert len(r.chain.submitted)==1
