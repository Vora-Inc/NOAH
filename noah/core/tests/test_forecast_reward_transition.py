"""The prospective boundary to bonus-110-split-v1; earlier boundaries and days survive."""

import copy

import pytest

from noah.core import report_reward_transition as t
from noah.core import report_runtime as runtime
from noah.core.calculation_record import artifact, encoded, verify
from noah.core.report_publication import FORECAST_REWARD, ReportPublicationRefused
from noah.core.report_runtime import bind_activation, selected_reward, transition_reference
from noah.core.tests.test_report_reward_transition import adapter, boundary, install, next_day
from noah.core.tests.test_weekly_runtime import prepared  # noqa: F401  (pytest fixture)


def forecast_boundary(activation, previous, config, *, effective_day=3, from_reward=None):
    anchor = previous["day_anchor_ts"] if previous else boundary()[1]["day_anchor_ts"]
    return dict(
        schema=t.FORECAST_SCHEMA, activation_sha256=t.digest(activation),
        previous_transition_sha256=None if previous is None else t.digest(previous),
        genesis_hash=activation["genesis_hash"], mining_netuid=activation["mining_netuid"],
        day_anchor_ts=anchor, effective_day=effective_day,
        from_reward=from_reward or ("bonus-20" if previous else activation.get("reward", "gate")),
        to_reward=FORECAST_REWARD,
        announcement=dict(configuration=copy.deepcopy(config), sha256=t.digest(config)),
        # Observed in the last millisecond before the effective day begins.
        observed=dict(block_number=300, block_hash="cd" * 32,
                      timestamp_ms=(anchor + effective_day * 86400) * 1000 - 1))


def install_chain(root, *, effective_day=3):
    activation, transition, config = install(root)
    forecast = forecast_boundary(activation, transition, config, effective_day=effective_day)
    (root / t.FORECAST_PATH).write_bytes(encoded(forecast))
    return activation, transition, forecast, config


def stored_points(root):
    """The shared two-seat scenario with pay amounts on the V2 points scale."""
    from noah.core.calculation_record import retain
    from noah.core.report_publication import semantic_digest
    from noah.core.tests.test_report_publication import stored
    request, result, score, submission, source, package = stored(root)
    for row, pay in zip(score["miners"], (60 * 10**9, 30 * 10**9)):
        row["payWeightFp"] = str(pay)
    old = verify(root, source)
    source = retain(root, fixture=artifact(root, old, "fixture"), agreed_text=encoded(score).decode(),
                    vector={5: 43690, 6: 21845}, context=artifact(root, old, "context"), canonical_day=False)
    request["calculation"].update(
        reference=source, fixture_sha256=verify(root, source)["artifacts"]["fixture"]["sha256"])
    result["request_sha256"] = semantic_digest(request)
    return request, result, score, submission, source, package


def test_schema_constants_leave_the_original_boundary_alone():
    assert (t.SCHEMA, t.PATH) == ("noah-report-reward-transition/1", "report-state/reward-transition.json")
    assert (t.FORECAST_SCHEMA, t.FORECAST_PATH) == (
        "noah-report-reward-transition/2", "report-state/reward-transition-forecast.json")
    assert t.REWARDS == ("gate", "bonus-20", "bonus-110-split-v1")


def test_chain_gate_then_bonus_20_then_split_bonus_selects_each_day_once(tmp_path):
    activation, transition, forecast, config = install_chain(tmp_path)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    a = adapter(tmp_path, FORECAST_REWARD)
    bind_activation(a, config, persist=True)
    assert [selected_reward(a, day) for day in range(5)] == [
        "gate", "bonus-20", "bonus-20", FORECAST_REWARD, FORECAST_REWARD]
    assert transition_reference(a, 0) is None
    assert transition_reference(a, 2) == {"path": t.PATH, "sha256": t.digest(transition)}
    assert transition_reference(a, 3) == {"path": t.FORECAST_PATH, "sha256": t.digest(forecast)}
    assert all(p.read_bytes() == raw for p, raw in before.items())  # nothing rewritten
    for stale in ("gate", "bonus-20"):
        with pytest.raises(ReportPublicationRefused, match="reward differs"):
            bind_activation(adapter(tmp_path, stale), config, persist=False)


def test_original_boundary_alone_still_behaves_exactly_as_before(tmp_path):
    activation, transition, config = install(tmp_path)
    a = adapter(tmp_path)
    bind_activation(a, config, persist=True)
    assert a._report_forecast_transition is None
    assert a._report_transition_digest == t.digest(transition)
    assert [selected_reward(a, day) for day in (0, 1, 100)] == ["gate", "bonus-20", "bonus-20"]
    assert t.reward_for_day(activation, transition, 100) == "bonus-20"
    assert t.reference_for(transition, 100) == {"path": t.PATH, "sha256": t.digest(transition)}
    with pytest.raises(ReportPublicationRefused, match="reward differs"):
        bind_activation(adapter(tmp_path, FORECAST_REWARD), config, persist=False)


@pytest.mark.parametrize("native", ["gate", "bonus-20"])
def test_boundary_directly_from_a_native_activation(tmp_path, native):
    _, _, config = boundary()
    a = adapter(tmp_path, native)
    bind_activation(a, config, persist=True)
    activation = t.read_document(tmp_path / t.ACTIVATION)
    assert activation.get("reward", "gate") == native
    forecast = forecast_boundary(activation, None, config, effective_day=2)
    assert forecast["from_reward"] == native and forecast["previous_transition_sha256"] is None
    (tmp_path / t.FORECAST_PATH).write_bytes(encoded(forecast))
    b = adapter(tmp_path, FORECAST_REWARD)
    bind_activation(b, config, persist=False)
    assert [selected_reward(b, day) for day in (0, 1, 2, 9)] == [native, native, FORECAST_REWARD, FORECAST_REWARD]
    assert transition_reference(b, 1) is None
    with pytest.raises(ReportPublicationRefused, match="reward differs"):
        bind_activation(adapter(tmp_path, native), config, persist=False)


def test_native_split_bonus_activation_needs_and_accepts_no_boundary(tmp_path):
    _, _, config = boundary()
    a = adapter(tmp_path, FORECAST_REWARD)
    bind_activation(a, config, persist=False)
    assert not (tmp_path / t.ACTIVATION).exists()
    bind_activation(a, config, persist=True)
    activation = t.read_document(tmp_path / t.ACTIVATION)
    assert activation["reward"] == FORECAST_REWARD and selected_reward(a, 0) == FORECAST_REWARD
    # A state directory activated in another mode cannot be silently reused.
    for other in ("gate", "bonus-20"):
        with pytest.raises(ReportPublicationRefused, match="reward differs"):
            bind_activation(adapter(tmp_path, other), config, persist=False)
    # And a boundary "to" the reward already in force is meaningless.
    forecast = forecast_boundary(activation, None, config, from_reward=FORECAST_REWARD)
    with pytest.raises(ReportPublicationRefused, match="prior boundary differs"):
        t.validate_forecast_transition(forecast, activation, None)


@pytest.mark.parametrize("change", [
    {"from_reward": "gate"}, {"from_reward": FORECAST_REWARD}, {"to_reward": "bonus-20"},
    {"to_reward": "gate"}, {"to_reward": "bonus-110-split-v2"},
    {"effective_day": 1},      # not after the previous boundary's first day
    {"effective_day": 0}, {"effective_day": True}, {"effective_day": 2**32},
    {"day_anchor_ts": 1}, {"day_anchor_ts": 86400},
    {"activation_sha256": "cc" * 32}, {"previous_transition_sha256": "cc" * 32},
    {"previous_transition_sha256": None}, {"genesis_hash": "cc" * 32}, {"mining_netuid": 7},
    {"schema": t.SCHEMA}, {"extra": True},
])
def test_crossed_reordered_or_generalized_forecast_boundaries_refuse(change):
    activation, transition, config = boundary()
    forecast = forecast_boundary(activation, transition, config)
    t.validate_forecast_transition(forecast, activation, transition)
    forecast.update(change)
    with pytest.raises(ReportPublicationRefused):
        t.validate_forecast_transition(forecast, activation, transition)


def test_boundary_must_bind_the_previous_boundary_or_its_absence():
    activation, transition, config = boundary()
    forecast = forecast_boundary(activation, transition, config)
    with pytest.raises(ReportPublicationRefused, match="prior boundary differs"):
        t.validate_forecast_transition(forecast, activation, None)  # /1 file removed
    lone = forecast_boundary(activation, None, config)
    with pytest.raises(ReportPublicationRefused, match="prior boundary differs"):
        t.validate_forecast_transition(lone, activation, transition)  # /1 file added later
    other = copy.deepcopy(transition)
    other["effective_day"] = 2
    with pytest.raises(ReportPublicationRefused, match="prior boundary differs"):
        t.validate_forecast_transition(forecast, activation, other)


@pytest.mark.parametrize("late_ms", [0, 1, 86_400_000, 30 * 86_400_000])
def test_retroactive_boundary_is_refused(late_ms):
    """Observed at or after the first millisecond of its effective day: not prospective."""
    activation, transition, config = boundary()
    forecast = forecast_boundary(activation, transition, config)
    start = (forecast["day_anchor_ts"] + forecast["effective_day"] * 86400) * 1000
    forecast["observed"]["timestamp_ms"] = start - 1
    t.validate_forecast_transition(forecast, activation, transition)
    forecast["observed"]["timestamp_ms"] = start + late_ms
    with pytest.raises(ReportPublicationRefused, match="not prospective"):
        t.validate_forecast_transition(forecast, activation, transition)


def test_retroactive_boundary_file_cannot_be_bound_at_startup(tmp_path):
    activation, transition, forecast, config = install_chain(tmp_path)
    forecast["observed"]["timestamp_ms"] += 1  # first millisecond of the effective day
    (tmp_path / t.FORECAST_PATH).write_bytes(encoded(forecast))
    for reward in ("gate", "bonus-20", FORECAST_REWARD):
        with pytest.raises(ReportPublicationRefused, match="not prospective"):
            bind_activation(adapter(tmp_path, reward), config, persist=False)


def test_original_schema_cannot_carry_the_new_reward():
    activation, transition, _ = boundary()
    transition["to_reward"] = FORECAST_REWARD
    with pytest.raises(ReportPublicationRefused):
        t.validate_transition(transition, activation)


def test_forecast_boundary_changed_added_or_removed_during_process_refuses(tmp_path):
    _, _, forecast, config = install_chain(tmp_path)
    a = adapter(tmp_path, FORECAST_REWARD)
    bind_activation(a, config, persist=False)
    forecast["effective_day"] = 4
    forecast["observed"]["timestamp_ms"] += 86_400_000
    (tmp_path / t.FORECAST_PATH).write_bytes(encoded(forecast))
    with pytest.raises(ReportPublicationRefused, match="changed during"):
        bind_activation(a, config, persist=False)
    (tmp_path / t.FORECAST_PATH).unlink()
    with pytest.raises(ReportPublicationRefused, match="reward differs"):
        bind_activation(a, config, persist=False)
    # A live bonus-20 process refuses a boundary that appears underneath it.
    live = adapter(tmp_path, "bonus-20")
    bind_activation(live, config, persist=False)
    (tmp_path / t.FORECAST_PATH).write_bytes(encoded(forecast))
    with pytest.raises(ReportPublicationRefused, match="reward differs"):
        bind_activation(live, config, persist=False)


def test_forecast_boundary_alias_noncanonical_hardlink_and_oversize_refuse(tmp_path):
    import os
    _, _, _, config = install_chain(tmp_path)
    path = tmp_path / t.FORECAST_PATH
    raw = path.read_bytes()
    bind = lambda: bind_activation(adapter(tmp_path, FORECAST_REWARD), config, persist=False)
    bind()
    path.unlink(); elsewhere = tmp_path / "elsewhere"; elsewhere.write_bytes(raw); path.symlink_to(elsewhere)
    with pytest.raises(ReportPublicationRefused, match="link"):
        bind()
    path.unlink(); path.write_bytes(raw + b" ")
    with pytest.raises(ReportPublicationRefused, match="canonical"):
        bind()
    path.write_bytes(raw); os.link(path, tmp_path / "second-name")
    with pytest.raises(ReportPublicationRefused, match="file refused"):
        bind()
    (tmp_path / "second-name").unlink(); path.write_bytes(b" " * (t.MAX_BYTES + 1))
    with pytest.raises(ReportPublicationRefused, match="file refused"):
        bind()


def test_proof_reference_is_exact_per_day_and_per_boundary(tmp_path):
    _, transition, forecast, _ = install_chain(tmp_path)
    request = dict(genesis_hash=transition["genesis_hash"], mining_netuid=82,
                   day_anchor_ts=transition["day_anchor_ts"])
    good = [(1, "bonus-20", t.reference_for(transition, 1)),
            (2, "bonus-20", t.reference_for(transition, 2, forecast)),
            (3, FORECAST_REWARD, t.reference_for(transition, 3, forecast)),
            (9, FORECAST_REWARD, t.reference_for(transition, 9, forecast))]
    for day, reward, reference in good:
        t.verify_proof_reference(tmp_path, {"reward": reward, "reward_transition": reference,
                                            "request": {**request, "eval_day": day}})
    bad = [(3, "bonus-20", good[2][2]),            # old reward after the boundary
           (2, FORECAST_REWARD, good[2][2]),       # new reward before the boundary
           (2, FORECAST_REWARD, good[1][2]),
           (3, FORECAST_REWARD, good[0][2]),       # new day citing only the old boundary
           (3, FORECAST_REWARD, {"path": t.FORECAST_PATH, "sha256": "ac" * 32}),
           (3, FORECAST_REWARD, {"path": "report-state/other.json", "sha256": t.digest(forecast)})]
    for day, reward, reference in bad:
        with pytest.raises(ReportPublicationRefused):
            t.verify_proof_reference(tmp_path, {"reward": reward, "reward_transition": reference,
                                                "request": {**request, "eval_day": day}})
    for changed in ({"genesis_hash": "cd" * 32}, {"mining_netuid": 7}, {"day_anchor_ts": 0}):
        with pytest.raises(ReportPublicationRefused):
            t.verify_proof_reference(tmp_path, {"reward": FORECAST_REWARD, "reward_transition": good[2][2],
                                                "request": {**request, "eval_day": 3, **changed}})


def test_mixed_history_gate_then_split_bonus_replays_in_full(tmp_path):
    from noah.core.report_publication import retain_report, verify_report
    request, result, _, submission, source, package = stored_points(tmp_path)
    old, old_vector = retain_report(tmp_path, source, request, package, submission, replay=lambda *_: result)
    activation, transition, config = install(tmp_path)
    (tmp_path / t.PATH).unlink()  # gate natively, then one boundary straight to the split bonus
    forecast = forecast_boundary(activation, None, config, effective_day=1)
    (tmp_path / t.FORECAST_PATH).write_bytes(encoded(forecast))
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    new, req, res = next_day(tmp_path, request, result, source)
    reference = t.reference_for(None, 1, forecast)
    fresh, vector = retain_report(tmp_path, new, req, package, submission, replay=lambda *_: res,
                                  reward=FORECAST_REWARD, reward_transition=reference,
                                  forecast_points_milli={5: 100_000, 6: 25_000})
    assert old_vector[5] == 0 and vector[5] > 0  # the failed reporter is not zeroed by a bonus policy
    assert verify_report(tmp_path, old, replay=lambda *_: result).get("reward", "gate") == "gate"
    proof = verify_report(tmp_path, fresh, replay=lambda *_: res)
    assert proof["reward"] == FORECAST_REWARD and proof["reward_transition"] == reference
    assert proof["forecast_points_milli"] == {"5": 100_000, "6": 25_000}
    assert all(p.read_bytes() == raw for p, raw in before.items())  # day zero bytes untouched
    # A day before the boundary cannot be retained under the new reward.
    with pytest.raises(ReportPublicationRefused):
        retain_report(tmp_path, source, request, package, submission, replay=lambda *_: result,
                      reward=FORECAST_REWARD, reward_transition=reference)
    (tmp_path / t.FORECAST_PATH).unlink()
    with pytest.raises(ReportPublicationRefused):
        verify_report(tmp_path, fresh, replay=lambda *_: res)
    assert verify_report(tmp_path, old, replay=lambda *_: result).get("reward", "gate") == "gate"


def test_new_day_sends_only_the_split_bonus_proof_after_the_boundary(tmp_path, monkeypatch):
    from noah.core.report_publication import retain_report
    from noah.core.report_runtime import check_before_send
    from noah.core.tests.test_report_publication import _sending
    request, result, _, submission, source, package = stored_points(tmp_path)
    activation, transition, config = install(tmp_path)
    forecast = forecast_boundary(activation, transition, config, effective_day=1)
    forecast["effective_day"] = 2  # /1 takes day 1; the split bonus starts on day 2
    forecast["observed"]["timestamp_ms"] = (forecast["day_anchor_ts"] + 2 * 86400) * 1000 - 1
    (tmp_path / t.FORECAST_PATH).write_bytes(encoded(forecast))
    new, req, res = next_day(tmp_path, request, result, source)
    replay = lambda *_: res
    bonus20, v20 = retain_report(tmp_path, new, req, package, submission, replay=replay, reward="bonus-20",
                                 reward_transition=t.reference_for(transition, 1, forecast))
    monkeypatch.setattr("noah.core.report_publication.replay_package", replay)
    monkeypatch.setattr("noah.core.report_runtime.load_policy", lambda _: req["policy"])
    a = _sending(tmp_path, req, submission)
    a.report_reward = FORECAST_REWARD
    check_before_send(a, bonus20, v20)  # day 1 still belongs to bonus-20 and is not repriced
    assert selected_reward(a, 1) == "bonus-20" and selected_reward(a, 2) == FORECAST_REWARD
    # Day 1 retained as if it were already a split-bonus day is refused outright.
    with pytest.raises(ReportPublicationRefused):
        retain_report(tmp_path, new, req, package, submission, replay=replay, reward=FORECAST_REWARD,
                      reward_transition=t.reference_for(transition, 2, forecast))
    split, vs = retain_report(tmp_path, new, req, package, submission, replay=replay, reward=FORECAST_REWARD)
    with pytest.raises(ReportPublicationRefused, match="reward differs"):
        check_before_send(a, split, vs)


def test_weekly_day_without_assignments_keeps_ordinary_pay_under_the_split_bonus(prepared):  # noqa: F811
    from noah.core.weekly_runtime import verify_no_bonus
    p = prepared
    activation = t.read_document(p.root / t.ACTIVATION)
    assert activation["reward"] == "bonus-20" and p.day > 0
    forecast = dict(
        schema=t.FORECAST_SCHEMA, activation_sha256=t.digest(activation), previous_transition_sha256=None,
        genesis_hash=activation["genesis_hash"], mining_netuid=activation["mining_netuid"],
        day_anchor_ts=p.a.day_anchor_ts, effective_day=p.day, from_reward="bonus-20", to_reward=FORECAST_REWARD,
        announcement=dict(configuration=p.configuration, sha256=t.digest(p.configuration)),
        observed=dict(block_number=10, block_hash="cd" * 32,
                      timestamp_ms=(p.a.day_anchor_ts + p.day * 86400) * 1000 - 1))
    (p.root / t.FORECAST_PATH).write_bytes(encoded(forecast))
    for name in ("_report_transition_digest", "_report_reward_transition", "_report_activation"):
        delattr(p.a, name)  # the required restart; a live process refuses a new boundary
    p.a.report_reward = FORECAST_REWARD
    assert runtime.prepare_daily(p.a, p.vector) == p.vector
    ref = p.a._calculation_reference
    proof = verify_no_bonus(p.root, ref)
    assert proof["reason"] == "assignment_unavailable"
    assert proof["reward_transition"] == {"path": t.FORECAST_PATH, "sha256": t.digest(forecast)}
    assert verify(p.root, ref)["publishable_weights_u16"] == verify(p.root, p.raw)["publishable_weights_u16"]
    runtime.check_before_send(p.a, ref, p.vector)
    p.a.report_reward = "bonus-20"
    for name in ("_report_transition_digest", "_report_reward_transition", "_report_activation"):
        delattr(p.a, name)
    with pytest.raises(ReportPublicationRefused, match="reward differs"):
        runtime.check_before_send(p.a, ref, p.vector)
