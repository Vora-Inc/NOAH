"""bonus-110-split-v1 at the allocation boundary; default gate stays byte-identical."""

import copy
import hashlib
import json
from pathlib import Path

import pytest

from noah.core.calculation_record import artifact, encoded, retain, verify
from noah.core.report_publication import (
    FORECAST_REWARD, ReportPublicationRefused, derive_vector, retain_report, semantic_digest,
    verify_report, verify_starter_input,
)
from noah.core.tests.forecast_bonus_cases import CASES, scored, snapshot, vector
from noah.scoring.pay import weights_u16

P = 10**9
FROZEN = json.loads((Path(__file__).parent / "fixtures/forecast_bonus_frozen_main.json").read_text())
SPLIT = dict(reward=FORECAST_REWARD)


def derive(parts, **kwargs):
    request, result, score, submission = parts
    return derive_vector(score, request, result, result["manifest_sha256"], submission, **kwargs)


def pays(score):
    return {row["uid"]: int(row["payWeightFp"]) for row in score["miners"]}


# ------------------------------------------------------------ default OFF ----

def test_default_setting_is_gate_and_the_new_value_must_be_spelled_exactly():
    from noah.core.settings import Settings, SettingsError
    from noah.core.tests.test_settings import COMPLETE

    assert Settings.from_mapping(dict(COMPLETE)).report_reward == "gate"
    assert Settings.from_mapping(dict(COMPLETE, NOAH_REPORT_REWARD="")).report_reward == "gate"
    assert Settings.from_mapping(dict(COMPLETE, NOAH_REPORT_REWARD="bonus-20")).report_reward == "bonus-20"
    assert Settings.from_mapping(
        dict(COMPLETE, NOAH_REPORT_REWARD="bonus-110-split-v1")).report_reward == FORECAST_REWARD
    for typo in ("bonus-110", "bonus-110-split", "bonus-110-split-v2", "bonus-210"):
        with pytest.raises(SettingsError):
            Settings.from_mapping(dict(COMPLETE, NOAH_REPORT_REWARD=typo))


def test_frozen_main_file_covers_every_case():
    assert set(FROZEN) == set(CASES)


@pytest.mark.parametrize("name", sorted(CASES))
def test_default_gate_and_bonus_20_vectors_are_byte_identical_to_origin_main(name):
    """Real V2 engine output, then the vector exactly as origin/main derived it."""
    frozen = FROZEN[name]
    _, _, score, _ = scored(name)
    assert hashlib.sha256(encoded(score)).hexdigest() == frozen["score_sha256"]
    default = vector(name)
    assert default == vector(name, reward="gate")
    for label, got in (("default", default), ("gate", vector(name, reward="gate")),
                       ("bonus20", vector(name, reward="bonus-20"))):
        assert encoded({str(k): v for k, v in got.items()}) == encoded(frozen[label]), label


def test_whole_snapshot_reproduces_the_frozen_file_bytes():
    assert encoded(snapshot()) == encoded(FROZEN)


def test_gate_and_bonus_20_never_accept_or_use_forecast_points():
    parts = scored("mature-mixed")
    for reward in ("gate", "bonus-20"):
        for points in ({}, {0: 100_000}):
            with pytest.raises(ReportPublicationRefused, match="require bonus-110-split-v1"):
                derive(parts, reward=reward, forecast_points_milli=points)
    with pytest.raises(ReportPublicationRefused, match="require bonus-110-split-v1"):
        derive(parts, forecast_points_milli={0: 1})
    with pytest.raises(ReportPublicationRefused, match="unsupported report reward"):
        derive(parts, reward="bonus-110")


def test_gate_retention_writes_no_new_proof_field(tmp_path):
    request, result, score, submission, source, package = stored(tmp_path, "young")
    ref, kept = retain_report(tmp_path, source, request, package, submission, replay=lambda *_: result)
    proof = artifact(tmp_path, verify(tmp_path, ref), "context")["report_gate"]
    assert set(proof) == {"schema", "source", "request", "package", "result_sha256", "submission"}
    assert kept == {int(k): v for k, v in FROZEN["young"]["gate"].items()}


# ------------------------------------------------------------ report part ----

def test_report_part_is_ten_times_maturity_with_the_debt_rule_and_no_forecast_scores():
    parts = scored("mature-mixed")
    score = parts[2]
    expected = pays(score)
    # uid0 full maturity, verified -> +10; uid1 first uncovered day -> +5;
    # uid2 second uncovered day -> 0; uid3 unresolved and uid4 failed -> no report part.
    assert [(m["state"]["maturity"], m["state"]["missed"]) for m in score["miners"]] == [
        ("1000000", "0"), ("1000000", "1"), ("1000000", "2"), ("10000", "0"), ("1000000", "0")]
    expected[0] += 10 * P
    expected[1] += 5 * P
    before = copy.deepcopy(score)
    for points in (None, {}, {uid: 0 for uid in range(5)}):
        assert derive(parts, **SPLIT, forecast_points_milli=points) == weights_u16(expected)
    assert score == before  # raw financial accounting is never modified


def test_report_part_scales_with_young_maturity():
    parts = scored("young")
    score = parts[2]
    expected = pays(score)
    assert score["miners"][0]["state"]["maturity"] == score["miners"][2]["state"]["maturity"] == "10124"
    expected[0] += 10 * 10124 * 1000
    expected[2] += 10 * 10124 * 1000  # uid1 was not_required: no report part
    assert derive(parts, **SPLIT) == weights_u16(expected)


def test_failed_report_is_not_zeroed_under_the_split_bonus():
    parts = scored("mature-mixed")
    assert derive(parts, reward="gate")[4] == 0  # gate zeroes a confirmed failure
    assert derive(parts, **SPLIT)[4] > 0         # a bonus policy only withholds the bonus


# ---------------------------------------------------------- forecast part ----

def test_forecast_part_is_unscaled_by_maturity_and_follows_the_debt_rule():
    parts = scored("mature-mixed")
    expected = pays(parts[2])
    points = {0: 100_000, 1: 100_000, 2: 100_000, 3: 12_345, 4: 1}
    expected[0] += 10 * P + 100 * P           # report + full forecast
    expected[1] += 5 * P + 50 * P             # both halved on the first uncovered day
    expected[2] += 0                          # zero after
    expected[3] += 12_345 * 10**6             # 1% maturity, no report: forecast in full
    expected[4] += 10**6                      # failed report, forecast still paid
    assert derive(parts, **SPLIT, forecast_points_milli=points) == weights_u16(expected)


def test_maximum_miner_amount_is_exactly_210_points():
    request, result, score, submission = scored("mature-mixed")
    result["scored_decisions"][4].update(effect="preserve", outcome="verified")
    result["scored_decisions"][4]["rounds"][0].update(
        effect="preserve", outcome="verified", status="VERIFIED", reason="exact_match")
    assert score["miners"][4]["payWeightFp"] == str(100 * P)
    expected = pays(score)
    expected[0] += 10 * P
    expected[1] += 5 * P
    expected[4] += 110 * P
    assert expected[4] == 210 * P < 2**64 - 1
    got = derive((request, result, score, submission), **SPLIT, forecast_points_milli={4: 100_000})
    assert got == weights_u16(expected)


def test_forecast_scores_change_only_the_scored_miner_raw_amount():
    parts = scored("young")
    base = pays(parts[2])
    base[0] += 10 * 10124 * 1000
    base[2] += 10 * 10124 * 1000
    with_points = dict(base)
    with_points[1] += 40_000 * 10**6 // 2  # uid1 is on its first uncovered day
    assert derive(parts, **SPLIT, forecast_points_milli={1: 40_000}) == weights_u16(with_points)


# ------------------------------------------- owner / unseated / closed door ----

def test_owner_uid_never_receives_or_influences_either_part():
    parts = scored("ties-and-owner")
    request, result, score, submission = parts
    assert submission["owner_uids"] == [2] and score["miners"][2]["payWeightFp"] == "0"
    without = derive(parts, **SPLIT, forecast_points_milli={0: 5_000})
    owner_max = derive(parts, **SPLIT, forecast_points_milli={0: 5_000, 2: 100_000})
    assert owner_max == without and owner_max[2] == 0


def test_scores_for_unseated_uids_are_ignored_and_change_nothing():
    parts = scored("young")
    baseline = derive(parts, **SPLIT, forecast_points_milli={0: 10_000})
    assert derive(parts, **SPLIT, forecast_points_milli={0: 10_000, 3: 100_000, 65_535: 100_000}) == baseline
    assert set(baseline) == {0, 1, 2}


def test_unseated_score_row_is_skipped_and_cannot_be_paid():
    request, result, score, submission = scored("young")
    ghost = copy.deepcopy(score["miners"][0])
    ghost["uid"] = None
    score["miners"].append(ghost)
    assert derive((request, result, score, submission), **SPLIT, forecast_points_milli={0: 1}) == \
        derive(scored("young"), **SPLIT, forecast_points_milli={0: 1})


def test_replaced_incarnation_is_refused_before_any_bonus():
    request, result, score, submission = scored("young")
    result["scored_decisions"][0]["registration_block"] += 1
    with pytest.raises(ReportPublicationRefused, match="another miner incarnation"):
        derive((request, result, score, submission), **SPLIT, forecast_points_milli={0: 100_000})


def test_closed_door_receives_neither_part():
    request, result, score, submission = scored("young")
    score["miners"][0]["doorOpen"] = False
    expected = pays(score)
    expected[2] += 10 * 10124 * 1000
    got = derive((request, result, score, submission), **SPLIT, forecast_points_milli={0: 100_000})
    assert got == weights_u16(expected)


def test_legacy_rows_without_points_state_are_refused():
    request, result, score, submission = scored("young")
    for row in score["miners"]:
        row.pop("state")
    with pytest.raises(ReportPublicationRefused, match="requires points"):
        derive((request, result, score, submission), **SPLIT)


@pytest.mark.parametrize("points", [{0: -1}, {0: 100_001}, {0: True}, {0: 1.5}, {"0": 1}, {-1: 1}, [(0, 1)]])
def test_malformed_forecast_points_refuse_the_whole_vector(points):
    with pytest.raises(ReportPublicationRefused):
        derive(scored("young"), **SPLIT, forecast_points_milli=points)


def test_earns_forecast_bonus_is_seat_identity_only_and_leaves_report_rule_alone():
    from noah.reports.assignments import earns_forecast_bonus, earns_reporting_bonus
    request, result, _, _ = scored("mature-mixed")
    decisions = result["scored_decisions"]
    assert [earns_forecast_bonus(d, request) for d in decisions] == [True] * 5
    assert [earns_reporting_bonus(d, request) for d in decisions] == [True, True, True, False, False]
    for field, value in (("uid", 99), ("hotkey", "00" * 32), ("coldkey", "00" * 32),
                         ("registration_block", 51), ("uid", True), ("registration_block", None)):
        changed = {**decisions[0], field: value}
        assert earns_forecast_bonus(changed, request) is False
    assert earns_forecast_bonus(decisions[0], {}) is False
    duplicate = copy.deepcopy(request)
    duplicate["scored_seats"].append(copy.deepcopy(duplicate["scored_seats"][0]))
    assert earns_forecast_bonus(decisions[0], duplicate) is False


# ------------------------------------------------------ retention / replay ----

def stored(tmp_path, name):
    """Retain the case as report day zero, the day its synthetic round closes."""
    from noah.chain.ss58 import address_of
    request, result, score, submission = scored(name)
    score["evalDay"] = 0  # the miner rows are untouched; only the retained day label
    fixture = dict(schema="noah-fixture/6", evalDay="0", miners=[])
    source = retain(tmp_path, fixture=fixture, agreed_text=encoded(score).decode(),
                    vector={int(k): v for k, v in score["weightsU16"].items()},
                    context=dict(day=0, height=100, genesis_hash=request["genesis_hash"],
                                 netuid=82, ark_address=address_of(bytes.fromhex("55" * 32)),
                                 designated_validator_hotkey=address_of(bytes.fromhex("66" * 32)),
                                 day_start_utc_unix=request["day_anchor_ts"]))
    request["calculation"] = dict(reference=source,
                                  fixture_sha256=verify(tmp_path, source)["artifacts"]["fixture"]["sha256"])
    result["request_sha256"] = semantic_digest(request)
    package = dict(path=f"reports/{result['manifest_sha256']}/manifest.json", sha256=result["manifest_sha256"])
    return request, result, score, submission, source, package


def test_retained_split_bonus_freezes_forecast_points_and_replays_offline(tmp_path):
    request, result, score, submission, source, package = stored(tmp_path, "mature-mixed")
    points = {10: 7, 4: 1, 0: 100_000, 1: 100_000}
    ref, kept = retain_report(tmp_path, source, request, package, submission, replay=lambda *_: result,
                              reward=FORECAST_REWARD, forecast_points_milli=points)
    assert kept == derive((request, result, score, submission), **SPLIT, forecast_points_milli=points)
    proof = verify_report(tmp_path, ref, replay=lambda *_: result)
    assert proof["reward"] == FORECAST_REWARD
    assert proof["forecast_points_milli"] == {"0": 100_000, "1": 100_000, "4": 1, "10": 7}
    assert artifact(tmp_path, verify(tmp_path, ref), "agreed_score") == score
    changed = copy.deepcopy(result)
    changed["scored_decisions"][0].update(outcome="unresolved")
    changed["scored_decisions"][0]["rounds"][0].update(outcome="unresolved")
    with pytest.raises(ReportPublicationRefused):
        verify_report(tmp_path, ref, replay=lambda *_: changed)


def test_retained_split_bonus_without_scores_has_no_points_field(tmp_path):
    request, result, score, submission, source, package = stored(tmp_path, "young")
    for points in (None, {}):
        ref, kept = retain_report(tmp_path, source, request, package, submission, replay=lambda *_: result,
                                  reward=FORECAST_REWARD, forecast_points_milli=points)
        proof = verify_report(tmp_path, ref, replay=lambda *_: result)
        assert proof["reward"] == FORECAST_REWARD and "forecast_points_milli" not in proof
        assert kept == derive((request, result, score, submission), **SPLIT)


def _rewrite_proof(root, ref, change):
    """Re-retain a calculation whose proof was altered after the fact."""
    manifest = verify(root, ref)
    context = artifact(root, manifest, "context")
    change(context["report_gate"])
    return retain(root, fixture=artifact(root, manifest, "fixture"),
                  agreed_text=encoded(artifact(root, manifest, "agreed_score")).decode(),
                  vector={int(k): v for k, v in manifest["publishable_weights_u16"].items()},
                  context=context, canonical_day=False)


@pytest.mark.parametrize("change", [
    lambda proof: proof["forecast_points_milli"].update({"0": 40_000}),   # different score
    lambda proof: proof.pop("forecast_points_milli"),                    # scores removed
    lambda proof: proof.update(forecast_points_milli={}),                # empty map is not canonical
    lambda proof: proof["forecast_points_milli"].update({"00": 1}),      # alias uid
    lambda proof: proof["forecast_points_milli"].update({"7": 100_001}),  # out of range
    lambda proof: proof.update(reward="bonus-20"),                       # relabelled policy
    lambda proof: proof.pop("reward"),
])
def test_altered_frozen_forecast_points_or_reward_do_not_replay(tmp_path, change):
    request, result, score, submission, source, package = stored(tmp_path, "mature-mixed")
    ref, _ = retain_report(tmp_path, source, request, package, submission, replay=lambda *_: result,
                           reward=FORECAST_REWARD, forecast_points_milli={0: 100_000, 1: 50_000})
    forged = _rewrite_proof(tmp_path, ref, change)
    with pytest.raises(ReportPublicationRefused):
        verify_report(tmp_path, forged, replay=lambda *_: result)


def test_starter_pool_refuses_a_split_bonus_proof_instead_of_reading_it_as_a_gate(tmp_path):
    request, result, score, submission, source, package = stored(tmp_path, "young")
    ref, _ = retain_report(tmp_path, source, request, package, submission, replay=lambda *_: result,
                           reward=FORECAST_REWARD)
    raw = dict(schema="noah-starter-epoch-preview/5", reportGate={})
    with pytest.raises(ReportPublicationRefused, match="does not support this report reward"):
        verify_starter_input(tmp_path, ref, raw, replay=lambda *_: result)


# ------------------------------------------------------------ runtime wiring ----

def test_runtime_requires_v2_points_scoring_for_the_split_bonus(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from noah.core import report_runtime as runtime

    request, *_ = scored("young")
    policy = request["policy"]
    policy["eligibility_policy_version"] = runtime.ELIGIBILITY
    monkeypatch.setattr(runtime, "load_policy", lambda _: policy)

    def adapter():
        return SimpleNamespace(netuid=82, _submitted_record_dir=tmp_path, _publish_intent=object(),
                               runner_chain=SimpleNamespace(genesis_hash=lambda: policy["genesis_hash"]))

    def settings(mode):
        return SimpleNamespace(report_gate_enabled=True, publish_mode="direct", report_gate_policy="p",
                               report_reward=FORECAST_REWARD, scoring_mode=mode)

    for mode in ("legacy", "points-402040-v4"):
        with pytest.raises(ReportPublicationRefused, match="requires V2 points scoring"):
            runtime.configure(adapter(), settings(mode))
    # V2.2 (points-204040-v2-2) keeps V2 maturity/debt state, so the split bonus is allowed.
    for mode in ("points-204040-v5", "points-204040-v6", "points-204040-v2-2"):
        a = adapter()
        runtime.configure(a, settings(mode))
        assert a.report_gate_enabled and a.report_reward == FORECAST_REWARD
        assert runtime.selected_reward(a, policy["effective_day"]) == FORECAST_REWARD


def test_weekly_assignment_gate_accepts_v2_2_with_bonus_20_and_the_split_bonus(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from noah.core import report_runtime as runtime
    from noah.core import weekly_runtime

    request, *_ = scored("young")
    policy = dict(request["policy"], schema="noah.weekly-assignment-template/2")
    policy["eligibility_policy_version"] = runtime.ELIGIBILITY
    monkeypatch.setattr(runtime, "load_policy", lambda _: policy)
    bound = []
    monkeypatch.setattr(weekly_runtime, "bind_template", lambda root, template: bound.append(root))

    def adapter(root):
        root.mkdir()
        return SimpleNamespace(netuid=82, _submitted_record_dir=root, _publish_intent=object(),
                               runner_chain=SimpleNamespace(genesis_hash=lambda: policy["genesis_hash"]))

    def settings(mode, reward):
        return SimpleNamespace(report_gate_enabled=True, publish_mode="direct", report_gate_policy="p",
                               report_reward=reward, scoring_mode=mode, weekly_assignments=True)

    for reward in ("bonus-20", FORECAST_REWARD):
        root = tmp_path / reward
        a = adapter(root)
        runtime.configure(a, settings("points-204040-v2-2", reward))
        assert a.report_gate_enabled and a.weekly_assignments and a.report_reward == reward
        assert bound[-1] == root
    # An unsupported mode or reward still stops at the weekly gate before the template is bound.
    for index, (mode, reward) in enumerate((("points-402040-v4", "bonus-20"), ("legacy", "bonus-20"),
                                            ("points-204040-v2-2", "gate"))):
        before = len(bound)
        with pytest.raises(ReportPublicationRefused, match="weekly assignments require V2 bonus-20"):
            runtime.configure(adapter(tmp_path / f"refused-{index}"), settings(mode, reward))
        assert len(bound) == before


def test_forecast_points_boundary_is_empty_until_a_source_is_attached():
    from types import SimpleNamespace
    from noah.core import report_runtime as runtime

    activation = dict(schema="noah-report-activation/1", genesis_hash="11" * 32, mining_netuid=82, effective_day=0)
    asked = []
    for reward, expect_call in (("gate", False), ("bonus-20", False), (FORECAST_REWARD, True)):
        a = SimpleNamespace(_report_activation={**activation, **({} if reward == "gate" else {"reward": reward})},
                            _report_reward_transition=None, forecast_lane_enabled=True)
        assert runtime.forecast_points_for(a, 3) is None  # no provider: no forecast scores
        a.forecast_points_provider = lambda day: asked.append((reward, day)) or {1: 5}
        assert runtime.forecast_points_for(a, 3) == ({1: 5} if expect_call else None)
    assert asked == [(FORECAST_REWARD, 3)]
