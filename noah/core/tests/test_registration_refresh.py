"""Registration churn never transfers old pay or changes surviving chain weights."""
import copy
import json
from types import SimpleNamespace

import pytest

from noah.chain.ss58 import address_of
from noah.core import registration_refresh as recovery
from noah.core.calculation_record import artifact, encoded, retain, verify
from noah.core.epoch_work import republish, confirmed_refresh_block
from noah.core.publish_intent import PublicationStatusUnknown
from noah.core.publish import NotOnChain
from noah.core.tests.test_direct_runtime475 import adapter, prepared_boundary
from noah.core.tests.test_epoch_work import EpochClient
from noah.points import onboarding
from noah.points.run import agreed
from noah.points.tests.test_engine import fixture


@pytest.fixture
def published(tmp_path):
    a, c = adapter(tmp_path, EpochClient())
    raw = fixture([[(100*10**9, 0, 0), (0, 75*10**9, 0)],
                   [(100*10**9, 0, 0), (0, 75*10**9, 0)]])
    hot = {uid: address_of(bytes([uid+4])*32) for uid in (3, 4)}
    for row, uid in zip(raw['miners'], (3, 4)):
        row['uid'] = uid; row['coldkey'] = hot[uid]
    raw.update(schema='noah-points-fixture/3', pointsRules=onboarding.RULES,
               pointsExcludedUids=[0], pointsReceipts=[], pointsPricing={},
               pointsHotkeys={str(k):v for k,v in hot.items()},
               pointsOwners={str(k):v for k,v in hot.items()},
               pointsPricingBoundary=dict(anchor={'block':1,'hash':'0x'+'1'*64}, effectiveBlock=2,
                   policySha256='a'*64, predecessorPolicySha256='b'*64,
                   emaSource='SubnetMovingPrice',genesis='0x'+'a'*64,nativeNetuid=82))
    score = agreed(raw); vector={int(k):v for k,v in score['weightsU16'].items()}; day=int(raw['evalDay'])
    a.scoring_mode=onboarding.MODE; a.starter_entry_policy=None; a.epoch_republication=True
    a.burn_allocation_bps=0
    a.points_policy=SimpleNamespace(manifest={'policy':onboarding.POLICY,'sha256':'a'*64,'cutoff_day':0})
    a.day_anchor_ts=int(raw['dayEpochTs']); a._day_window=lambda h:(day,1,99)
    a.runner_chain.genesis_hash=lambda:'genesis'
    a.runner_chain.block_timestamp=lambda h:a.day_anchor_ts+(day+1)*86400+100
    a.runner_chain.seat_hotkeys=lambda h:dict(hot)
    a.runner_chain.hotkey_owners=lambda keys,h:{key:key for key in keys}
    a.owner_uids=lambda:{0}
    ref=retain(a._submitted_record_dir,fixture=raw,agreed_text=encoded(score).decode(),vector=vector,
        context=dict(day=day,height=99,to_block=99,to_block_hash=f'0x{99:064x}',genesis_hash='genesis',
            netuid=82,ark_address=a.ark_coldkey,designated_validator_hotkey=a.designated_validator_hotkey,
            scoring_dials=a.dials,scoring_mode=onboarding.MODE,points_policy=a.points_policy.manifest,
            scored_hotkeys={str(k):v for k,v in hot.items()},scored_coldkeys={str(k):v for k,v in hot.items()},
            day_start_utc_unix=a.day_anchor_ts+day*86400))
    a._calculation_reference=ref; a.publish_direct(vector,99)
    c.block=c.finalized_head=201
    original=dict(c.stored)
    assert original[3]==65535 and original[4]<65535
    c.stored=[[uid,0 if uid==4 else value] for uid,value in c.stored]
    replacement=address_of(bytes([42])*32)
    a.runner_chain.seat_hotkeys=lambda h:dict(hot) if h<=110 else {**hot,4:replacement}
    def state(netuid,uid,block,mecid=0):
        stored=c.blocks[block]['stored'] if block in c.blocks else c.stored
        return dict(weights=sorted([list(p) for p in stored]),last_update=c.last)
    a.runner_chain.publication_state=state
    root=tmp_path/'scores'; daily=root/f'day-{day}.submitted.json'
    return SimpleNamespace(a=a,c=c,root=root,ref=ref,vector=vector,day=day,hot=hot,
                           daily=daily,original_daily=daily.read_bytes(),original=original)


def test_churn_refresh_uses_existing_chain_row_and_keeps_original_evidence(published):
    x=published; before={p:p.read_bytes() for p in x.root.rglob('*.json')}; calls=len(x.c.calls)
    assert republish(x.a,200,201)=='republished'
    assert len(x.c.calls)==calls+1
    assert dict(x.c.stored)=={3:65535,4:0}
    assert all(p.read_bytes()==data for p,data in before.items())
    record=json.loads((x.root/f'epoch-publications/200/day-{x.day}.submitted.json').read_text())
    child=record['calculation_evidence']; proof=recovery.verify(x.root,child)
    assert proof['source']==x.ref and proof['proof']['removed_uids']==[4]
    assert proof['vector']=={3:65535,4:0}
    assert x.a._publish_intent.load() is None
    assert confirmed_refresh_block(x.a,record['block'],x.day+1)


@pytest.mark.parametrize('damage',['uncleared','survivor','extra_recipient','maximum_removed','owner',
    'unknown_last_update','unknown_intent','burn','configuration','historical_hash','observation_disagreement'])
def test_invalid_or_payout_changing_recovery_never_sends(published,damage):
    x=published; a=x.a;c=x.c;calls=len(c.calls)
    if damage=='uncleared':c.stored=[[k,v] for k,v in x.original.items()]
    elif damage=='survivor':c.stored[0][1]-=1
    elif damage=='extra_recipient':c.stored.append([9,1])
    elif damage=='maximum_removed':
        a.runner_chain.seat_hotkeys=lambda h:dict(x.hot) if h<=110 else {**x.hot,3:'new'}
        c.stored=[[k,0 if k==3 else v] for k,v in x.original.items()]
    elif damage=='owner':a.owner_uids=lambda:{0,3}
    elif damage=='unknown_last_update':c.last=150
    elif damage=='unknown_intent':
        a._publish_intent.load=lambda:{'unattributed':True}
    elif damage=='burn':a.burn_allocation_bps=9800
    elif damage=='configuration':a.dials={'changed':1}
    elif damage=='historical_hash':a.runner_chain.block_hash=lambda h:'wrong'
    else:
        original=a.runner_chain.publication_state
        a.runner_chain.publication_state=lambda n,u,h,m=0:{**original(n,u,h,m),'last_update':1 if h==201 else 2}
    with pytest.raises(Exception):republish(a,200,201)
    assert len(c.calls)==calls and x.daily.read_bytes()==x.original_daily


@pytest.mark.parametrize('damage',['vector','removed','source','daily','state','nested','changed_context'])
def test_immutable_projection_cannot_mint_or_reassign_weight(published,damage):
    x=published;ref,vector=recovery.create(x.a,x.ref,[4],epoch=200,head=201)
    manifest=verify(x.root,ref);context=artifact(x.root,manifest,'context');context=copy.deepcopy(context)
    if damage=='vector':vector[3]-=1
    elif damage=='removed':context[recovery.FIELD]['removed_uids']=[3]
    elif damage=='source':context[recovery.FIELD]['source']=ref
    elif damage=='daily':context[recovery.FIELD]['daily_sha256']='0'*64
    elif damage=='state':context[recovery.FIELD]['publication_state']['weights']=[[3,1],[4,0]]
    elif damage=='nested':context[recovery.FIELD]['source']=ref
    else:context['ark_address']='changed'
    forged=retain(x.root,fixture=artifact(x.root,manifest,'fixture'),
        agreed_text=(x.root/manifest['artifacts']['agreed_score']['path']).read_text(),
        vector=vector,context=context,canonical_day=False)
    with pytest.raises(Exception):recovery.verify(x.root,forged,vector)
    assert x.daily.read_bytes()==x.original_daily


def test_further_churn_after_preview_refuses(published):
    x=published;ref,vector=recovery.create(x.a,x.ref,[4],epoch=200,head=201)
    old=x.a.runner_chain.seat_hotkeys
    x.a.runner_chain.head_block=lambda:202
    x.a.runner_chain.seat_hotkeys=lambda h:{**old(h),3:'later'} if h==202 else old(h)
    with pytest.raises(PublicationStatusUnknown):
        recovery.check_live(x.a,ref,vector,refresh={'day':x.day,'height':99,'epoch':200})


def test_lost_reply_keeps_exact_intent_and_does_not_send_twice(published):
    x=published;x.c.lost_reply=True
    with pytest.raises(NotOnChain):republish(x.a,200,201)
    assert x.a._publish_intent.load() is not None
    calls=len(x.c.calls);x.c.lost_reply=False
    # A restart reconciles the same marker before considering a new projection.
    assert republish(x.a,200,203)=='already_published_this_epoch'
    assert len(x.c.calls)==calls and x.a._publish_intent.load() is None


def test_known_projection_receipt_can_refresh_next_epoch_without_rewriting_daily(published):
    x=published
    assert republish(x.a,200,201)=='republished'
    x.c.epoch=300;x.c.block=x.c.finalized_head=301
    assert republish(x.a,300,301)=='republished'
    assert x.daily.read_bytes()==x.original_daily
    assert dict(x.c.stored)=={3:65535,4:0}
    receipt=json.loads((x.root/f'epoch-publications/300/day-{x.day}.submitted.json').read_text())
    assert confirmed_refresh_block(x.a,receipt['block'],x.day+1)


def test_row_changes_after_first_guard_refuse_before_transport(published,monkeypatch):
    from noah.core.publish import PublicationRefused
    x=published;before=len(x.c.calls);original=x.a.publisher.send_context
    def changed(*args):
        x.c.stored[0][1]-=1
        return original(*args)
    monkeypatch.setattr(x.a.publisher,'send_context',changed)
    with pytest.raises(PublicationRefused):republish(x.a,200,201)
    assert len(x.c.calls)==before and x.a._publish_intent.load() is None


def test_projection_expires_at_real_day_boundary(published):
    x=published;ref,vector=recovery.create(x.a,x.ref,[4],epoch=200,head=201)
    x.a.runner_chain.block_timestamp=lambda h:x.a.day_anchor_ts+(x.day+2)*86400
    with pytest.raises(PublicationStatusUnknown):
        recovery.check_live(x.a,ref,vector,refresh={'day':x.day,'height':99,'epoch':200})


# These fixtures use the actual report/handoff and ordinary publication guards,
# with only chain transport/report adjudication replaced by explicit test fakes.
from noah.core.tests.test_weekly_runtime import prepared
from noah.core.tests.test_report_source_handoff import handoff
from noah.core.tests.test_report_confirmed_refresh import published as report_published


def report_churn(x):
    a=x.p.a;c=x.p.client;old=a.runner_chain.seat_hotkeys
    a.runner_chain.seat_hotkeys=lambda h:{**old(h),4:'old-zero-seat' if h<=111 else 'new-zero-seat'}
    a.burn_allocation_bps=0
    a.runner_chain.publication_state=lambda n,u,h,m=0:dict(
        weights=sorted([list(p) for p in c.blocks.get(h,{}).get('stored',c.stored)]),last_update=c.last)


def test_projection_preserves_real_frozen_report_and_executor_handoff(report_published):
    x=report_published;report_churn(x);before={p:p.read_bytes() for p in x.p.root.rglob('*.json')}
    assert republish(x.p.a,200,x.p.a.runner_chain.head_block())=='republished'
    assert all(p.read_bytes()==raw for p,raw in before.items())
    child=x.p.a._calculation_reference
    from noah.core.report_publication import verify_report
    assert verify_report(x.p.root,child)==x.proof
    value=recovery.verify(x.p.root,child)
    assert value['source']==x.reference and value['proof']['removed_uids']==[4]
    record=json.loads((x.p.root/f'epoch-publications/200/day-{x.p.day}.submitted.json').read_text())
    assert confirmed_refresh_block(x.p.a,record['block'],x.p.day+1)


def test_normalized_resend_can_exceed_total65535_without_changing_runtime_row():
    from noah.core.rescale import predict_stored
    original, vector=recovery._projection({3:21845,4:21845,5:21845},{4},'Yuma')
    assert original=={3:65535,4:65535,5:65535}
    assert vector=={3:65535,4:0,5:65535} and sum(vector.values())>65535
    assert predict_stored(vector.values()).stored==tuple(vector.values())


@pytest.mark.parametrize('field,value',[('day',99),('genesis_hash','other'),('candidate_sha256','f'*64)])
def test_reference_metadata_cannot_lie_about_the_derived_record(published,field,value):
    x=published;ref,vector=recovery.create(x.a,x.ref,[4],epoch=200,head=201)
    forged={**ref,field:value}
    with pytest.raises(PublicationStatusUnknown):recovery.verify(x.root,forged,vector)
