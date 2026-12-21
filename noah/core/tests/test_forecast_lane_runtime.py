"""Forecast lane wiring: default OFF, the points provider, and weekly days without reports."""

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from noah.chain.ss58 import address_of
from noah.core import forecast_runtime, report_reward_transition as t, report_runtime as runtime
from noah.core.calculation_record import artifact, encoded, verify
from noah.core.report_publication import (
    FORECAST_REWARD, ReportPublicationRefused, derive_forecast_only_vector,
)
from noah.core.tests.forecast_bonus_cases import CASES, scored, snapshot
from noah.core.tests.test_weekly_runtime import prepared  # noqa: F401  (pytest fixture)
from noah.core.weekly_runtime import marker_path, retain_no_bonus, validate_no_bonus_marker, verify_no_bonus
from noah.reports.tests import forecast_chain_fixture as f

FROZEN = json.loads((Path(__file__).parent / "fixtures/forecast_bonus_frozen_main.json").read_text())
ANCHOR = f.FIRST_DAY_MS // 1000          # scoring day 0 is the date of forecast round 0
A, B, OWNER = f.hotkey(1), f.hotkey(2), f.hotkey(3)
ROSTER = [(4, A, True), (9, B, True), (0, OWNER, False)]


# ------------------------------------------------------------ default OFF ----

def test_shipping_defaults_are_gate_and_lane_off():
    from noah.core.settings import Settings
    from noah.core.tests.test_settings import COMPLETE
    from noah.reports import forecast_round

    settings = Settings.from_mapping(dict(COMPLETE))
    assert (settings.report_reward, settings.forecast_lane_enabled) == ("gate", False)
    assert Settings.from_mapping(dict(COMPLETE, NOAH_FORECAST_LANE_ENABLED="false")).forecast_lane_enabled is False
    assert forecast_round.FORECAST_LANE_ENABLED is False
    assert Settings.__dataclass_fields__["forecast_lane_enabled"].default is False
    assert Settings.__dataclass_fields__["report_reward"].default == "gate"


def test_lane_flag_is_explicit_and_needs_the_split_bonus_reward():
    from noah.core.settings import Settings, SettingsError
    from noah.core.tests.test_settings import COMPLETE

    on = dict(COMPLETE, NOAH_FORECAST_LANE_ENABLED="true")
    for reward in ({}, {"NOAH_REPORT_REWARD": "gate"}, {"NOAH_REPORT_REWARD": "bonus-20"}):
        with pytest.raises(SettingsError, match="NOAH_REPORT_REWARD=bonus-110-split-v1"):
            Settings.from_mapping({**on, **reward})
    settings = Settings.from_mapping({**on, "NOAH_REPORT_REWARD": "bonus-110-split-v1"})
    assert settings.forecast_lane_enabled is True and settings.report_reward == FORECAST_REWARD
    # The reward alone does not switch the lane on.
    assert Settings.from_mapping(
        dict(COMPLETE, NOAH_REPORT_REWARD="bonus-110-split-v1")).forecast_lane_enabled is False
    for unclear in ("yes", "1", "on", "enabled", ""):
        with pytest.raises(SettingsError):
            Settings.from_mapping(dict(COMPLETE, NOAH_FORECAST_LANE_ENABLED=unclear,
                                       NOAH_REPORT_REWARD="bonus-110-split-v1"))


def test_default_off_leaves_every_frozen_v21_vector_unchanged():
    """Gate and bonus-20 vectors, frozen from untouched main, with all Slice 3 code present."""
    assert encoded(snapshot()) == encoded(FROZEN)
    assert set(FROZEN) == set(CASES)


def test_lane_off_never_asks_a_forecast_source_even_under_the_split_bonus():
    activation = dict(schema="noah-report-activation/1", genesis_hash="11" * 32, mining_netuid=82,
                      effective_day=0, reward=FORECAST_REWARD)
    asked = []
    a = SimpleNamespace(_report_activation=activation, _report_reward_transition=None,
                        forecast_points_provider=lambda day: asked.append(day) or {1: 5})
    assert runtime.forecast_points_for(a, 3) is None and asked == []      # attribute absent: off
    for off in (False, None, "true", 1):
        a.forecast_lane_enabled = off
        assert runtime.forecast_points_for(a, 3) is None and asked == []
    a.forecast_lane_enabled = True
    assert runtime.forecast_points_for(a, 3) == {1: 5} and asked == [3]


def test_configure_attaches_the_provider_only_when_the_lane_is_on():
    a = SimpleNamespace()
    forecast_runtime.configure(a, SimpleNamespace())
    assert a.forecast_lane_enabled is False and not hasattr(a, "forecast_points_provider")
    forecast_runtime.configure(a, SimpleNamespace(forecast_lane_enabled=True))
    assert a.forecast_lane_enabled is True and callable(a.forecast_points_provider)
    forecast_runtime.configure(a, SimpleNamespace(forecast_lane_enabled=False))
    assert a.forecast_lane_enabled is False and not hasattr(a, "forecast_points_provider")
    forecast_runtime.configure(a, SimpleNamespace(forecast_lane_enabled="true"))     # not the boolean
    assert a.forecast_lane_enabled is False


# ------------------------------------------------------ points provider -----

@pytest.fixture(scope="module")
def state(tmp_path_factory):
    """Eight rounds. A perfect, B worse, OWNER perfect; B has no reveal on day 7."""
    root = tmp_path_factory.mktemp("records")
    f.build_state(root, 8, {A: lambda day: 0, B: lambda day: "skip" if day == 7 else 3_000,
                            OWNER: lambda day: 0})
    return root


def points(state, day, roster=ROSTER, history_start=None):
    return forecast_runtime.points_for_day(state, day=day, day_anchor_ts=ANCHOR, roster=roster,
                                           history_start=history_start)


def test_first_paid_day_is_day_14_and_rounds_resolve_eight_days_after_their_date(state):
    assert forecast_runtime.last_round_date(ANCHOR, 14) == f.round_date(6)
    assert forecast_runtime.last_round_date(ANCHOR, 8) == f.round_date(0)
    for day in range(8, 14):                                    # rounds 0..(day-8): fewer than 7
        got, status = points(state, day)
        assert got == {} and status["result"] == "insufficient_history"
        assert status["resolved_rounds"] == day - 7
    got, status = points(state, 14)
    assert status["result"] == "ready" and status["round_dates"] == [f.round_date(d) for d in range(7)]
    assert set(got) == {4, 9} and got[4] > got[9] > 0
    assert all(type(v) is int and 0 < v <= 100_000 for v in got.values())
    for day in range(0, 8):                                     # no round can have resolved yet
        assert points(state, day)[0] == {}


def test_points_are_keyed_by_uid_and_follow_the_seated_hotkey(state):
    got, _ = points(state, 14)
    moved, _ = points(state, 14, [(31, A, True), (9, B, True), (0, OWNER, False)])
    assert moved == {31: got[4], 9: got[9]}
    # A new hotkey at UID 4 has no history: it never committed, so it earns nothing.
    replaced, _ = points(state, 14, [(4, f.hotkey(77), True), (9, B, True)])
    assert 4 not in replaced and replaced[9] > 0


def test_owner_and_shut_door_rows_get_no_points_and_do_not_set_the_denominator(state):
    got, status = points(state, 14)
    assert 0 not in got
    # If the owner counted, its perfect forecast would tie A and nothing else would change;
    # here A alone holds the best edge among eligible rows.
    alone, alone_status = points(state, 14, [(4, A, True), (9, B, True)])
    assert alone == got and alone_status["best_edge_micronats"] == status["best_edge_micronats"]
    shut, _ = points(state, 14, [(4, A, False), (9, B, True)])
    assert set(shut) == {9} and shut[9] >= got[9]               # B is now measured against itself


def test_one_missing_reveal_in_the_window_removes_that_miner_only(state):
    got, status = points(state, 15)                             # rounds 1..7; B skipped round 7
    assert status["result"] == "ready" and set(got) == {4}


def test_incomplete_or_altered_state_fails_closed_for_everyone(tmp_path):
    from noah.reports.forecast_collector import round_path
    f.build_state(tmp_path, 7, {A: lambda day: 0, B: lambda day: 3_000})
    assert set(points(tmp_path, 14)[0]) == {4, 9}
    original = round_path(tmp_path, f.round_date(3)).read_bytes()
    round_path(tmp_path, f.round_date(3)).write_bytes(original.replace(b'"reason":"exact_match"', b'"reason":"x"', 1)
                                                       .replace(b'"hurdle_micronats":', b'"hurdle_micronats":1', 1))
    got, status = points(tmp_path, 14)
    assert got == {} and status["result"] == "refused"
    round_path(tmp_path, f.round_date(3)).unlink()
    got, status = points(tmp_path, 14)
    assert got == {} and status["result"] == "insufficient_history"
    assert status["skipped_round_dates"] == [f.round_date(3)]
    empty, status = points(tmp_path / "nothing-here", 14)
    assert empty == {} and status["result"] == "insufficient_history"
    twice, status = points(tmp_path, 14, [(4, A, True), (4, B, True)])
    assert twice == {} and status["reason"] == "roster identity is ambiguous"


def test_provider_reads_the_roster_from_the_day_calculation(state, monkeypatch):
    request, result, score, submission = scored("young")
    score = copy.deepcopy(score)
    manifest = {"day": 14, "height": 900}
    monkeypatch.setattr(forecast_runtime, "verify", lambda root, reference: manifest)
    monkeypatch.setattr(forecast_runtime, "artifact", lambda root, m, name: score)
    uids = [row["uid"] for row in score["miners"]]
    hotkeys = {uids[0]: address_of(bytes.fromhex(A)), uids[1]: address_of(bytes.fromhex(B)),
               uids[2]: address_of(bytes.fromhex(OWNER))}
    a = SimpleNamespace(_submitted_record_dir=state, _calculation_reference={"path": "x"}, day_anchor_ts=ANCHOR,
                        fixture_hotkeys=lambda height: hotkeys if height == 900 else {},
                        owner_uids=lambda: [uids[2]])
    forecast_runtime.configure(a, SimpleNamespace(forecast_lane_enabled=True))
    got = a.forecast_points_provider(14)
    assert set(got) == {uids[0], uids[1]} and a.forecast_points_status["result"] == "ready"
    assert a.forecast_points_provider(13) is None                 # the calculation is for day 14
    assert a.forecast_points_status["reason"] == "calculation is for another day"
    manifest["day"] = 13
    assert a.forecast_points_provider(13) is None                 # day 13: only 6 resolved rounds
    assert a.forecast_points_status["result"] == "insufficient_history"


# ------------------------------ weekly day with no usable report assignment --

def split_bonus_day(p):
    """Move the prepared weekly day onto bonus-110-split-v1 (as a restart would)."""
    activation = t.read_document(p.root / t.ACTIVATION)
    forecast = dict(
        schema=t.FORECAST_SCHEMA, activation_sha256=t.digest(activation), previous_transition_sha256=None,
        genesis_hash=activation["genesis_hash"], mining_netuid=activation["mining_netuid"],
        day_anchor_ts=p.a.day_anchor_ts, effective_day=p.day, from_reward="bonus-20", to_reward=FORECAST_REWARD,
        announcement=dict(configuration=p.configuration, sha256=t.digest(p.configuration)),
        observed=dict(block_number=10, block_hash="cd" * 32,
                      timestamp_ms=(p.a.day_anchor_ts + p.day * 86400) * 1000 - 1))
    (p.root / t.FORECAST_PATH).write_bytes(encoded(forecast))
    for name in ("_report_transition_digest", "_report_reward_transition", "_report_activation"):
        delattr(p.a, name)
    p.a.report_reward = FORECAST_REWARD
    runtime.bind_activation(p.a, p.configuration, persist=True)
    score = artifact(p.root, verify(p.root, p.raw), "agreed_score")
    owners = set(p.a.owner_uids())
    paid = [row["uid"] for row in score["miners"]
            if row.get("uid") is not None and row.get("doorOpen") is True and row["uid"] not in owners]
    return score, paid


def submission_for(p, monkeypatch=None):
    """The allocation inputs of the prepared day (one scored seat at UID 3, owner at UID 0)."""
    hotkeys = artifact(p.root, verify(p.root, p.raw), "context")["scored_hotkeys"]
    submission = dict(live_uids=[3], owner_uids=[0], fixture_hotkeys=hotkeys, chain_hotkeys=hotkeys)
    if monkeypatch is not None:
        monkeypatch.setattr(runtime, "allocation_inputs", lambda adapter, height: copy.deepcopy(submission))
    return submission


def share(vector, uid):
    total = sum(vector.values())
    return vector.get(uid, 0) / total if total else 0


def test_forecast_only_vector_pays_the_forecast_part_and_no_report_part():
    """Five scored miners: the same amounts as the split bonus on a day where no report earns."""
    from noah.core.report_publication import derive_vector
    request, result, score, submission = scored(list(CASES)[0])
    assert [row["uid"] for row in score["miners"]] == [0, 1, 2, 3, 4] and submission["owner_uids"] == []
    nobody = copy.deepcopy(result)
    for decision in nobody["scored_decisions"]:
        decision.update(effect="preserve", outcome="unresolved")
    for pts in ({0: 100_000}, {1: 40_000, 3: 12_345}, {0: 1, 1: 1, 2: 1, 3: 1, 4: 1}, {4: 100_000}):
        with_reports_absent = derive_vector(score, request, nobody, nobody["manifest_sha256"], submission,
                                            reward=FORECAST_REWARD, forecast_points_milli=pts)
        assert derive_forecast_only_vector(score, submission, pts) == with_reports_absent
    plain = derive_forecast_only_vector(score, submission, {})
    paid = derive_forecast_only_vector(score, submission, {3: 100_000})
    assert share(paid, 3) > share(plain, 3)
    assert all(share(paid, uid) <= share(plain, uid) for uid in plain if uid != 3)
    # The report part is never added here, even for a miner whose reports would verify.
    with_report = derive_vector(score, request, result, result["manifest_sha256"], submission,
                                reward=FORECAST_REWARD, forecast_points_milli={3: 100_000})
    assert with_report != paid


def test_no_assignment_day_still_pays_the_forecast_bonus(prepared, monkeypatch):  # noqa: F811
    p = prepared
    score, paid = split_bonus_day(p)
    submission = submission_for(p, monkeypatch)
    uid = paid[0]
    asked = []
    p.a.forecast_lane_enabled = True
    p.a.forecast_points_provider = lambda day: asked.append(day) or {uid: 100_000}
    expected = derive_forecast_only_vector(score, submission, {uid: 100_000})

    vector = runtime.prepare_daily(p.a, p.vector)
    assert asked == [p.day]
    assert vector == expected and any(vector.values())
    ref = p.a._calculation_reference
    proof = verify_no_bonus(p.root, ref)
    assert proof["reason"] == "assignment_unavailable"
    assert proof["forecast_points_milli"] == {str(uid): 100_000}       # frozen with the day
    assert proof["submission"] == submission
    final = verify(p.root, ref)
    assert final["publishable_weights_u16"] == {str(k): v for k, v in vector.items()}
    raw = verify(p.root, p.raw)
    assert final["artifacts"]["fixture"] == raw["artifacts"]["fixture"]
    assert final["artifacts"]["agreed_score"] == raw["artifacts"]["agreed_score"]

    # Both final send checks accept the frozen forecast record.
    runtime.check_before_send(p.a, ref, vector)
    from noah.points.publication import check_before_send
    check_before_send(p.a, ref, vector)
    with pytest.raises(ReportPublicationRefused, match="differs from frozen policy or allocation"):
        runtime.check_before_send(p.a, ref, {**vector, uid: vector[uid] - 1})

    # A retry returns the frozen vector and never asks the forecast source again,
    # even if that source now answers differently.
    p.a.forecast_points_provider = lambda day: asked.append(day) or {uid: 1}
    p.a._calculation_reference = p.raw
    assert runtime.prepare_daily(p.a, p.vector) == vector and asked == [p.day]
    assert p.a._calculation_reference == ref
    marker = json.loads(marker_path(p.root, p.day).read_bytes())
    assert validate_no_bonus_marker(p.root, marker) == proof


def test_no_assignment_day_without_forecast_scores_is_exactly_the_old_no_bonus_record(prepared):  # noqa: F811
    p = prepared
    split_bonus_day(p)
    p.a.forecast_lane_enabled = True
    for answer in (None, {}):
        p.a.forecast_points_provider = lambda day: answer
    assert runtime.prepare_daily(p.a, p.vector) == p.vector
    proof = verify_no_bonus(p.root, p.a._calculation_reference)
    assert set(proof) == {"schema", "source", "configuration", "configuration_sha256", "reason", "week",
                          "reward_transition"}
    assert verify(p.root, p.a._calculation_reference)["publishable_weights_u16"] == \
        verify(p.root, p.raw)["publishable_weights_u16"]


def test_lane_off_ignores_an_attached_source_on_a_no_assignment_day(prepared):  # noqa: F811
    p = prepared
    _, paid = split_bonus_day(p)
    asked = []
    p.a.forecast_points_provider = lambda day: asked.append(day) or {paid[0]: 100_000}
    assert runtime.prepare_daily(p.a, p.vector) == p.vector and asked == []
    assert "forecast_points_milli" not in verify_no_bonus(p.root, p.a._calculation_reference)


def test_forecast_points_on_a_no_assignment_day_need_the_split_bonus(prepared):  # noqa: F811
    p = prepared                                                           # still bonus-20
    transition = runtime.transition_reference(p.a, p.day)
    with pytest.raises(ReportPublicationRefused, match="forecast points require bonus-110-split-v1"):
        retain_no_bonus(p.root, p.raw, p.configuration, reason="assignment_unavailable", transition=transition,
                        forecast_points_milli={1: 5}, submission=submission_for(p))
    assert not marker_path(p.root, p.day).exists()


def test_owner_unseated_and_malformed_scores_cannot_move_a_no_assignment_day(prepared):  # noqa: F811
    p = prepared
    score, paid = split_bonus_day(p)
    submission = submission_for(p)
    base = derive_forecast_only_vector(score, submission, {paid[0]: 50_000})
    extra = {paid[0]: 50_000, 65_535: 100_000, 0: 100_000}             # unseated UID and the owner UID
    assert derive_forecast_only_vector(score, submission, extra) == base
    transition = runtime.transition_reference(p.a, p.day)
    for bad in ({paid[0]: 100_001}, {paid[0]: -1}, {paid[0]: 1.5}, {"4": 5}, {70_000: 5}, [1, 2]):
        with pytest.raises(ReportPublicationRefused):
            retain_no_bonus(p.root, p.raw, p.configuration, reason="assignment_unavailable",
                            transition=transition, forecast_points_milli=bad, submission=submission)
    with pytest.raises(ReportPublicationRefused, match="need the allocation inputs"):
        retain_no_bonus(p.root, p.raw, p.configuration, reason="assignment_unavailable",
                        transition=transition, forecast_points_milli={paid[0]: 5})
    assert not marker_path(p.root, p.day).exists()


@pytest.mark.parametrize("kind", ["points", "vector", "drop-points", "drop-submission"])
def test_tampered_forecast_no_bonus_record_does_not_verify(prepared, kind):  # noqa: F811
    from noah.core.calculation_record import retain
    p = prepared
    score, paid = split_bonus_day(p)
    ref = retain_no_bonus(p.root, p.raw, p.configuration, reason="assignment_unavailable",
                          transition=runtime.transition_reference(p.a, p.day),
                          forecast_points_milli={paid[0]: 40_000}, submission=submission_for(p))
    manifest = verify(p.root, ref)
    context = artifact(p.root, manifest, "context")
    proof = copy.deepcopy(context["report_no_bonus"])
    vector = {int(k): v for k, v in manifest["publishable_weights_u16"].items()}
    if kind == "points":
        proof["forecast_points_milli"] = {str(paid[0]): 100_001}          # above 100.000 points
    elif kind == "vector":
        vector = {uid: weight - 1 if weight else 0 for uid, weight in vector.items()}
    elif kind == "drop-points":
        del proof["forecast_points_milli"]
    else:
        del proof["submission"]
    forged = retain(p.root, fixture=artifact(p.root, manifest, "fixture"),
                    agreed_text=encoded(artifact(p.root, manifest, "agreed_score")).decode(),
                    vector=vector, context={**context, "report_no_bonus": proof}, canonical_day=False)
    with pytest.raises(ReportPublicationRefused):
        verify_no_bonus(p.root, forged)
    assert verify_no_bonus(p.root, ref)["forecast_points_milli"] == {str(paid[0]): 40_000}


def test_lane_off_configure_never_imports_the_private_forecast_modules(monkeypatch):
    """A source copy without the forecast files must still start with the lane off."""
    import builtins
    import sys
    real = builtins.__import__

    def guarded(name, globals=None, locals=None, fromlist=(), level=0):
        if "forecast_runtime" in name or (fromlist and "forecast_runtime" in fromlist):
            raise ImportError("forecast modules are absent in this copy")
        return real(name, globals, locals, fromlist, level)

    monkeypatch.delitem(sys.modules, "noah.core.forecast_runtime", raising=False)
    monkeypatch.setattr(builtins, "__import__", guarded)
    a = SimpleNamespace()
    runtime.configure(a, SimpleNamespace(report_gate_enabled=False))
    assert a.forecast_lane_enabled is False and a.report_gate_enabled is False
    assert runtime.forecast_points_for(a, 0) is None


# ------------------------- policy /8: forecast history starts at registration --

def test_a_seat_registered_on_or_after_the_switch_day_restarts_its_forecast_history():
    # Switch day 1368: UID 4 registered before it and keeps its history; UID 9
    # registered on it and UID 0 after it, so both restart at their own day.
    fixture = {"miners": [{"uid": 4}, {"uid": 9}, {"uid": 0}, {"uid": None}],
               "pointsMaintenanceDepositDay": 1368,
               "pointsCurrentRegistrationDays": {"4": 1367, "9": 1368, "0": 1370}}
    assert forecast_runtime.history_starts(fixture, 1375) == {9: 1368, 0: 1370}
    assert forecast_runtime.history_starts({"miners": [{"uid": 4}]}, 1375) == {}


@pytest.mark.parametrize("fields", [
    {"pointsMaintenanceDepositDay": 1368},
    {"pointsCurrentRegistrationDays": {"4": 1368, "9": 1368}},
    {"pointsMaintenanceDepositDay": 1368, "pointsCurrentRegistrationDays": {"4": 1368}},
    {"pointsMaintenanceDepositDay": 1368, "pointsCurrentRegistrationDays": {"4": 1368, "9": 1376}},
    {"pointsMaintenanceDepositDay": "1368", "pointsCurrentRegistrationDays": {"4": 1368, "9": 1368}},
])
def test_malformed_registration_fields_are_refused(fields):
    with pytest.raises(ValueError):
        forecast_runtime.history_starts({"miners": [{"uid": 4}, {"uid": 9}], **fields}, 1375)


def test_a_re_registered_seat_gets_no_credit_for_rounds_before_its_registration(state):
    got, status = points(state, 14)                             # rounds 0..6
    assert set(got) == {4, 9} and got[4] > got[9]
    # UID 4 (hotkey A) re-registered on day 3: rounds 0..2 are not its own.
    fresh, fresh_status = points(state, 14, history_start={4: 3})
    assert set(fresh) == {9} and fresh_status["result"] == "ready"
    assert fresh_status["round_dates"] == status["round_dates"]
    # A no longer sets the best edge, so B is measured against itself.
    assert fresh[9] >= got[9] and fresh_status["best_edge_micronats"] < status["best_edge_micronats"]
    # Its registration day belongs to it: a start on round 0's own day changes nothing.
    assert points(state, 14, history_start={4: 0}) == (got, status)


def test_a_seat_registered_before_the_switch_day_keeps_its_forecast_history(state):
    got, status = points(state, 14)
    fixture = {"miners": [{"uid": 4}, {"uid": 9}, {"uid": 0}],
               "pointsMaintenanceDepositDay": 5,
               "pointsCurrentRegistrationDays": {"4": 3, "9": 6, "0": 0}}
    starts = forecast_runtime.history_starts(fixture, 14)
    assert starts == {9: 6}
    kept, _ = points(state, 14, history_start=starts)
    assert set(kept) == {4} and kept[4] == got[4]


def test_restarted_history_is_paid_once_the_whole_window_follows_registration(tmp_path):
    f.build_state(tmp_path, 10, {A: lambda day: 0, B: lambda day: 3_000})
    starts = {9: 3}
    assert 9 not in points(tmp_path, 16, history_start=starts)[0]   # rounds 2..8 include round 2
    paid, status = points(tmp_path, 17, history_start=starts)       # rounds 3..9
    assert status["result"] == "ready" and set(paid) == {4, 9}
    assert paid == points(tmp_path, 17)[0]


def test_provider_reads_registration_days_from_the_day_calculation(state, monkeypatch):
    request, result, score, submission = scored("young")
    score = copy.deepcopy(score)
    uids = [row["uid"] for row in score["miners"]]
    fixture = {"miners": [{"uid": uid} for uid in uids], "pointsMaintenanceDepositDay": 2,
               "pointsCurrentRegistrationDays": {str(uids[0]): 3, str(uids[1]): 1, str(uids[2]): 0}}
    manifest = {"day": 14, "height": 900}
    monkeypatch.setattr(forecast_runtime, "verify", lambda root, reference: manifest)
    monkeypatch.setattr(forecast_runtime, "artifact",
                        lambda root, m, name: fixture if name == "fixture" else score)
    hotkeys = {uids[0]: address_of(bytes.fromhex(A)), uids[1]: address_of(bytes.fromhex(B)),
               uids[2]: address_of(bytes.fromhex(OWNER))}
    a = SimpleNamespace(_submitted_record_dir=state, _calculation_reference={"path": "x"}, day_anchor_ts=ANCHOR,
                        fixture_hotkeys=lambda height: hotkeys, owner_uids=lambda: [uids[2]])
    forecast_runtime.configure(a, SimpleNamespace(forecast_lane_enabled=True))
    got = a.forecast_points_provider(14)                          # A restarted on day 3; B kept history
    assert set(got) == {uids[1]} and a.forecast_points_status["result"] == "ready"
    fixture["pointsCurrentRegistrationDays"] = {str(uids[0]): 3}  # wrong uid set
    assert a.forecast_points_provider(14) is None
    assert a.forecast_points_status == {"schema": "noah.forecast.points-status/1", "day": 14, "result": "refused",
                                        "reason": "registration days unavailable (ValueError)"}
