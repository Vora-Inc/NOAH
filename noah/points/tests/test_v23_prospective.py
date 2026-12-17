"""Prospective policy selection keeps the prior close gate at actual scoring."""
from types import SimpleNamespace
import pytest
from noah.points import onboarding
from noah.points.runtime import RuntimePolicy
from noah.chain.sources import Refusal


def adapter(closed):
    return SimpleNamespace(day_anchor_ts=0,runner_chain=SimpleNamespace(
        head_block=lambda:1,block_timestamp=lambda _:(closed+1)*86400))


def test_future_selection_does_not_require_an_unclosed_day(tmp_path,monkeypatch):
    calls=[]
    monkeypatch.setattr(onboarding,'require_v2_2_daily_confirmation',lambda *a:calls.append(a))
    onboarding.require_v2_2_cutover_day(adapter(1366),{'switch_day':1368},tmp_path)
    assert calls==[]

@pytest.mark.parametrize('closed',[1367,1368])
def test_selection_after_prior_close_requires_its_confirmation(tmp_path,monkeypatch,closed):
    def refused(*_):raise ValueError('missing or conflicting prior daily')
    monkeypatch.setattr(onboarding,'require_v2_2_daily_confirmation',refused)
    with pytest.raises(ValueError,match='prior daily'):
        onboarding.require_v2_2_cutover_day(adapter(closed),{'switch_day':1368},tmp_path)


def test_late_initial_selection_still_refuses(tmp_path):
    with pytest.raises(ValueError,match='planned last V2.2 closed day'):
        onboarding.require_v2_2_cutover_day(adapter(1369),{'switch_day':1368},tmp_path)

@pytest.mark.parametrize('day',[1367,1368,1369])
def test_snapshot_checks_exact_predecessor_from_first_v23_day(tmp_path,monkeypatch,day):
    policy=RuntimePolicy.__new__(RuntimePolicy)
    policy.v2_3=True;policy.maintenance_day=1368
    policy.document_bytes=b'{"switch_day":1368}'
    policy.scores_root=tmp_path;policy.migration={'cutoff_day':1};policy.baselines={}
    calls=[]
    def confirmed(a,document,root):calls.append((a,document,root))
    monkeypatch.setattr(onboarding,'require_v2_2_daily_confirmation',confirmed)
    a=adapter(day)
    assert policy.check_snapshot(a,{'evalDay':str(day),'miners':[]},{}) is True
    assert len(calls)==(day>=1368)
    if calls:assert calls[0]==(a,{'switch_day':1368},tmp_path)


def test_restart_cannot_score_v23_without_confirmed_v22_close(tmp_path,monkeypatch):
    policy=RuntimePolicy.__new__(RuntimePolicy)
    policy.v2_3=True;policy.maintenance_day=1368;policy.scores_root=tmp_path
    policy.document_bytes=b'{"switch_day":1368}';policy.migration={'cutoff_day':1};policy.baselines={}
    def unconfirmed(*_):raise ValueError('prior close not finalized on both readers')
    monkeypatch.setattr(onboarding,'require_v2_2_daily_confirmation',unconfirmed)
    with pytest.raises(Refusal,match='confirmed last V2.2 daily'):
        policy.check_snapshot(adapter(1368),{'evalDay':'1368','miners':[]},{})
