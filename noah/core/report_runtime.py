"""Opt-in report enforcement at allocation and direct-publication boundaries."""

import json
import os
from pathlib import Path
import stat
import tempfile

from ..chain.ss58 import public_key_of
from .calculation_record import artifact, durable_write, encoded, verify
from .report_publication import (
    FORECAST_REWARD, ReportPublicationRefused, ReportReaderUnavailable, allocation_inputs,
    replay_package, require, retain_report, run_worker, semantic_digest, validate_result,
    verify_report,
)

ELIGIBILITY = "registered-at-b-accurate-report-v1"
# No new reader pair starts after this much collection time (one full shared attempt).
SWITCH_TIME_LIMIT_SECONDS = 3900


def with_reader_fallback(endpoints, read, label):
    """Read with the first configured reader; only an availability failure
    (timeout, connection, rate limit) tries the second. The caller applies the
    same validation to either answer."""
    readers = list(endpoints)[:2]
    for index, endpoint in enumerate(readers):
        try:
            return read(endpoint)
        except ReportReaderUnavailable as error:
            if index + 1 >= len(readers):
                raise
            from ..diagnostics import write as diagnostic
            diagnostic(f"[weekly] {label}: reader 1 unavailable ({error.reason}); trying reader 2",
                       severity="warning")


def enabled(adapter):
    return getattr(adapter, "report_gate_enabled", False) is True


def load_policy(path):
    from ..reports.adjudication_contract import MAX_REQUEST_BYTES, strict_json
    try:
        with Path(path).open("rb") as handle:
            policy = strict_json(handle.read(MAX_REQUEST_BYTES + 1))
        return validate_policy(policy)
    except (OSError, ValueError) as exc:
        raise ReportPublicationRefused("report configuration is missing or invalid") from exc


def validate_policy(policy):
    """Pure frozen-policy validation, also used by recovery configuration checks."""
    if type(policy) is dict and policy.get("schema") == "noah.report-schedule/1":
        from ..reports.schedule import validate_schedule
        validate_schedule(policy)
        return policy
    if type(policy) is dict and policy.get("schema") == "noah.weekly-assignment-template/2":
        from ..reports.assignments import validate_template
        validate_template(policy)
        return policy
    from ..reports.verification import validate_round
    require(type(policy) is dict and set(policy) == {
        "schema", "effective_day", "genesis_hash", "mining_netuid",
        "eligibility_policy_version", "required_rounds"}, "report policy fields differ")
    require(policy["schema"] == "noah.report-policy/1"
            and policy["eligibility_policy_version"] == ELIGIBILITY
            and type(policy["effective_day"]) is int and policy["effective_day"] >= 0,
            "unsupported report policy")
    rounds = policy["required_rounds"]
    require(type(rounds) is list and 0 < len(rounds) <= 256, "report schedule is empty or excessive")
    for contract in rounds:
        validate_round(contract)
        require(contract["eligibility_policy_version"] == ELIGIBILITY
                and contract["genesis_hash"] == policy["genesis_hash"]
                and contract["mining_netuid"] == policy["mining_netuid"],
                "report round and policy differ")
    require(len({semantic_digest(row) for row in rounds}) == len(rounds), "duplicate report rounds")
    return policy


def resolve_schedule(configuration, endpoints, day):
    """Private IPC keeps potentially credentialed endpoints out of process argv."""
    with tempfile.TemporaryDirectory(prefix="noah-report-schedule-") as temporary:
        path = Path(temporary) / "invocation.json"
        path.write_bytes(encoded(dict(schedule=configuration, day=day,
                                      endpoints=endpoints, require_pair=True)))
        path.chmod(0o600)
        return run_worker("resolve-day", "--invocation", path)


def select_policy(configuration, endpoints, day, anchor):
    resolution = None
    if configuration["schema"] == "noah.report-schedule/1":
        require(configuration["day_anchor_ts"] == anchor, "report schedule calendar differs")
        resolution = resolve_schedule(configuration, endpoints, day)
        from ..reports.schedule import verify_resolution
        verify_resolution(configuration, day, resolution, require_pair=True)
        policy = resolution["policy"]
    else:
        policy = policy_for_day(configuration, day, anchor)
    selection = dict(schema="noah-report-selection/1", configuration=configuration,
                     configuration_sha256=semantic_digest(configuration), resolution=resolution)
    return policy, selection


def verify_selection(selection, request):
    require(type(selection) is dict and set(selection) == {
        "schema", "configuration", "configuration_sha256", "resolution"}
            and selection["schema"] == "noah-report-selection/1", "invalid report selection proof")
    configuration = validate_policy(selection["configuration"])
    require(semantic_digest(configuration) == selection["configuration_sha256"],
            "report selection configuration digest differs")
    if configuration["schema"] == "noah.report-schedule/1":
        from ..reports.schedule import verify_resolution
        require(configuration["day_anchor_ts"] == request["day_anchor_ts"],
                "frozen report schedule calendar differs")
        verify_resolution(configuration, request["eval_day"], selection["resolution"], require_pair=True)
        policy = selection["resolution"]["policy"]
    elif configuration["schema"] == "noah.weekly-assignment-template/2":
        policy = _verify_weekly_selection(configuration, selection["resolution"], request)
    else:
        require(selection["resolution"] is None, "explicit report policy has schedule evidence")
        policy = policy_for_day(configuration, request["eval_day"], request["day_anchor_ts"])
    require(policy == request["policy"] and semantic_digest(policy) == request["policy_sha256"],
            "frozen report selection does not reproduce policy")


def policy_for_day(policy, day, anchor):
    from ..reports.gate import eval_day_for_close
    require(day >= policy["effective_day"], "report policy is not effective for this day")
    rounds = [row for row in policy["required_rounds"]
              if eval_day_for_close(row["reveal_close_ms"], anchor) == day]
    require(rounds, "report schedule has no required round for the scoring day")
    return {**policy, "required_rounds": rounds}


def configure(adapter, settings):
    if hasattr(adapter, "_forecast_round_publication"):
        del adapter._forecast_round_publication
    adapter.report_gate_enabled = False
    adapter.weekly_assignments = False
    adapter.late_joiner_publish = False
    adapter.late_joiner_scoring = False
    adapter.forecast_lane_enabled = False
    if not getattr(settings, "report_gate_enabled", False):
        return
    require(settings.publish_mode == "direct", "report enforcement requires direct publication")
    require(adapter._submitted_record_dir is not None and adapter._publish_intent is not None,
            "report enforcement requires durable calculation and intent storage")
    policy = load_policy(settings.report_gate_policy)
    weekly = getattr(settings, "weekly_assignments", False) is True
    require((policy.get("schema") == "noah.weekly-assignment-template/2") == weekly,
            "weekly assignments require NOAH_WEEKLY_ASSIGNMENTS and the weekly template")
    require(policy["genesis_hash"] == adapter.runner_chain.genesis_hash().removeprefix("0x")
            and policy["mining_netuid"] == adapter.netuid, "report policy network differs")
    adapter.report_reward = getattr(settings, "report_reward", "gate")
    require(adapter.report_reward in ("gate", "bonus-20", FORECAST_REWARD), "unsupported report reward")
    # The split bonus is defined on V2 maturity/debt state; Legacy has neither.
    require(adapter.report_reward != FORECAST_REWARD
            or settings.scoring_mode in ("points-204040-v5", "points-204040-v6", "points-204040-v2-2", "points-204040-v2-3"),
            "bonus-110-split-v1 requires V2 points scoring")
    if getattr(settings, "forecast_lane_enabled", False) is True:
        # Imported only when the lane is switched on: the forecast modules are
        # private and a source copy without them must still run with the lane off.
        from .forecast_runtime import configure as configure_forecast
        configure_forecast(adapter, settings)
        from .forecast_cycle_runtime import configure as configure_forecast_cycle
        configure_forecast_cycle(adapter, settings)
    adapter.report_gate_policy_path = settings.report_gate_policy
    adapter.report_source_handoff = getattr(settings, "report_source_handoff", None)
    adapter.report_source_handoff_sha256 = getattr(settings, "report_source_handoff_sha256", None)
    if adapter.report_source_handoff is not None:
        from .report_source_handoff import configured
        configured(adapter)
    bind_activation(adapter, policy, persist=False)
    adapter.report_gate_enabled = True
    adapter.weekly_assignments = weekly
    adapter.weekly_assignment_signing_key_file = getattr(settings, "weekly_assignment_signing_key_file", None)
    if weekly:
        require(settings.scoring_mode in ("points-204040-v5", "points-204040-v6", "points-204040-v2-2", "points-204040-v2-3")
                and adapter.report_reward in ("bonus-20", FORECAST_REWARD),
                "weekly assignments require V2 bonus-20")
        from .weekly_runtime import bind_template, signing_pair
        bind_template(adapter._submitted_record_dir, policy)
        if adapter.weekly_assignment_signing_key_file:
            signing_pair(adapter.weekly_assignment_signing_key_file, policy["assignment_signer_public_key"])
        if getattr(settings, "forecast_publish_rounds", False) is True:
            from .forecast_round_publisher import configure as configure_forecast_publisher
            configure_forecast_publisher(adapter, policy)
        adapter.late_joiner_publish = getattr(settings, "late_joiner_publish", False) is True
        adapter.late_joiner_scoring = getattr(settings, "late_joiner_scoring", False) is True


def publish_weekly(adapter):
    """One tick of the validator loop. Off unless weekly assignments are configured.

    The finalized chain clock selects the UTC week. No date is supplied. A
    valid file is not rewritten. The first tick after a restart catches up
    when Sunday's file is missing. Failures wait five minutes and do not
    stop the scoring loop.
    """
    if getattr(adapter, "weekly_assignments", False) is not True or not enabled(adapter):
        return None
    import time
    now = time.monotonic()
    if now < getattr(adapter, "_weekly_publish_not_before", 0):
        return getattr(adapter, "_weekly_publish_last", None)
    key = getattr(adapter, "weekly_assignment_signing_key_file", None)
    if not key:
        return None  # Read-only follower; never substitute a transaction signer.
    from ..chain.sources import Refusal
    try:
        from ..reports.assignments import (validate_unsigned_week, template_from_document,
                                           week_start_date, sign_week, retain_week)
        from .weekly_runtime import bind_template, signing_pair
        configuration = load_policy(adapter.report_gate_policy_path)
        bind_activation(adapter, configuration, persist=True)
        bind_template(adapter._submitted_record_dir, configuration, persist=True)
        endpoints = list(adapter.runner_chain.endpoints.values())
        require(endpoints, "weekly publication needs a chain endpoint")
        def build(endpoint):
            invocation = {"schema": "noah.weekly-assignment-build/1", "template": configuration,
                          "endpoint": endpoint}
            with tempfile.TemporaryDirectory(prefix="noah-weekly-build-") as directory:
                path = Path(directory) / "invocation.json"
                path.write_bytes(encoded(invocation))
                path.chmod(0o600)
                return run_worker("assignment-week", "--invocation", path)
        result = with_reader_fallback(endpoints, build, "weekly assignment file")
        require(type(result) is dict and set(result) == {"schema", "week", "finalized"}
                and result["schema"] == "noah.weekly-assignment-build-result/1", "invalid weekly builder result")
        body, finalized = result["week"], result["finalized"]
        validate_unsigned_week(body, trusted_public_key=configuration["assignment_signer_public_key"])
        require(template_from_document(body) == template_from_document(configuration), "weekly builder template differs")
        chain = adapter.runner_chain
        current_head = chain.head_block()
        current_timestamp_ms = chain.block_timestamp_ms(current_head)
        require(type(finalized) is dict and set(finalized) == {"block_number", "block_hash", "timestamp_ms"}
                and type(finalized["block_number"]) is int and finalized["block_number"] >= 0
                and current_head >= finalized["block_number"]
                and chain.block_hash(finalized["block_number"]).removeprefix("0x") == finalized["block_hash"]
                and chain.block_timestamp_ms(finalized["block_number"]) == finalized["timestamp_ms"]
                and type(finalized["timestamp_ms"]) is int
                and 0 <= current_timestamp_ms - finalized["timestamp_ms"] <= 300_000
                and body["week_start"] == week_start_date(finalized["timestamp_ms"] // 1000).isoformat()
                and body["week_start"] == week_start_date(current_timestamp_ms // 1000).isoformat(),
                "weekly builder finalized identity differs")
        signed = sign_week(body, signing_pair(key, configuration["assignment_signer_public_key"]),
                           trusted_public_key=configuration["assignment_signer_public_key"])
        result = retain_week(Path(adapter._submitted_record_dir) / "report-state/weekly-assignments", signed,
                             trusted_public_key=configuration["assignment_signer_public_key"])
    except (Exception, Refusal) as error:
        from ..diagnostics import write as diagnostic
        adapter._weekly_publish_not_before = now + 300
        diagnostic(f"[weekly] assignment file not written ({type(error).__name__})", severity="error")
        return None
    adapter._weekly_publish_last = result
    adapter._weekly_publish_not_before = now + 300
    return result


def _read_daily_assignment(invocation):
    with tempfile.TemporaryDirectory(prefix="noah-daily-assignment-") as directory:
        path = Path(directory) / "invocation.json"
        path.write_bytes(encoded(invocation))
        path.chmod(0o600)
        return run_worker("assignment-day", "--invocation", path)


def _read_daily_assignment_from(configuration, day, endpoints):
    return with_reader_fallback(
        endpoints,
        lambda endpoint: _read_daily_assignment({"schema": "noah.daily-assignment-build/1",
                                                 "template": configuration,
                                                 "endpoint": endpoint, "day": day}),
        "daily late-joiner file")


def _poll_daily_assignment(adapter, configuration, day, endpoints):
    """Only the isolated roster read runs in the background. Signing stays on the loop."""
    from concurrent.futures import ThreadPoolExecutor
    from ..reports.assignments import snapshot_target_ms

    pending = getattr(adapter, "_daily_roster_pending", None)
    endpoints = tuple(endpoints)[:2]
    identity = (semantic_digest(configuration), day, endpoints)
    if pending is None:
        executor = getattr(adapter, "_daily_roster_executor", None)
        if executor is None:
            executor = adapter._daily_roster_executor = ThreadPoolExecutor(max_workers=1)
        adapter._daily_roster_pending = (identity, executor.submit(
            _read_daily_assignment_from, configuration, day, endpoints))
        return None
    original, future = pending
    if not future.done():
        return None
    adapter._daily_roster_pending = None
    if original != identity:
        return None
    result = future.result()
    require(type(result) is dict and set(result) == {"schema", "snapshot", "members", "finalized"}
            and result["schema"] == "noah.daily-assignment-build-result/1", "invalid daily roster result")
    snapshot = result["snapshot"]
    require(type(snapshot) is dict and set(snapshot) == {"block_number", "block_hash", "timestamp_ms"}
            and type(snapshot["block_number"]) is int and snapshot["block_number"] > 0
            and type(snapshot["timestamp_ms"]) is int, "invalid daily roster snapshot")
    number = snapshot["block_number"]
    target = snapshot_target_ms(configuration, day)
    chain = adapter.runner_chain
    require(chain.head_block() >= number
            and chain.block_hash(number).removeprefix("0x") == snapshot["block_hash"]
            and chain.block_timestamp_ms(number) == snapshot["timestamp_ms"] >= target
            and (number == 1 or chain.block_timestamp_ms(number - 1) < target),
            "daily roster snapshot differs from finalized chain")
    return number, snapshot["block_hash"], result["members"]


def publish_daily_supplements(adapter, *, now_ms=None, build_fn=None, post_fn=None, keypair=None):
    """Retain this week's daily supplements. Off unless the publish flag is set.

    Days run from Sunday through the latest finalized daily snapshot. A day
    with nobody new still gets an empty file. A failure leaves the Sunday
    file and any supplement already retained untouched.
    """
    if getattr(adapter, "late_joiner_publish", False) is not True or not enabled(adapter):
        return None
    if getattr(adapter, "weekly_assignments", False) is not True:
        return None
    import time
    now = time.monotonic()
    if now < getattr(adapter, "_daily_publish_not_before", 0):
        return getattr(adapter, "_daily_publish_last", None)
    key_file = getattr(adapter, "weekly_assignment_signing_key_file", None)
    if keypair is None and not key_file:
        return None
    from ..chain.sources import Refusal
    try:
        from ..reports.assignments import (supplement_dates, publish_supplement_sequence,
                                           week_start_date, load_retained_week, load_supplement_prefix)
        from .weekly_runtime import signing_pair
        configuration = load_policy(adapter.report_gate_policy_path)
        directory = Path(adapter._submitted_record_dir) / "report-state/weekly-assignments"
        if now_ms is None:
            chain = adapter.runner_chain
            now_ms = chain.block_timestamp_ms(chain.head_block())
        week_name = week_start_date(now_ms // 1000).isoformat()
        trusted = configuration["assignment_signer_public_key"]
        try:
            week = load_retained_week(directory, week_name, trusted_public_key=trusted)
        except FileNotFoundError:
            return None
        from ..reports.assignments import template_from_document
        require(template_from_document(week) == template_from_document(configuration),
                "daily supplement weekly template differs")
        dates = supplement_dates(week_name, now_ms, configuration["snapshot_offset_seconds"])
        if not dates:
            return None
        loaded = load_supplement_prefix(directory, week, dates[-1], trusted_public_key=trusted)
        if build_fn is None:
            if len(loaded) == len(dates):
                adapter._daily_publish_not_before = now + 300
                return loaded
            day = dates[len(loaded)]
            endpoints = list(adapter.runner_chain.endpoints.values())
            require(endpoints, "daily supplement requires a chain endpoint")
            roster = _poll_daily_assignment(adapter, configuration, day, endpoints)
            if roster is None:
                return None
            build_fn = lambda _: roster
            dates = dates[:len(loaded) + 1]
        if keypair is None:
            keypair = signing_pair(key_file, trusted)
        steps, rosters = [], {}
        for index, day in enumerate(dates):
            if index < len(loaded) and loaded[index]["day"] == day:
                steps.append({"day": day, "roster_block_number": loaded[index]["roster_block_number"],
                              "roster_block_hash": loaded[index]["roster_block_hash"]})
                continue
            number, block_hash, members = build_fn(day)
            steps.append({"day": day, "roster_block_number": number, "roster_block_hash": block_hash})
            rosters[day] = members
        result = publish_supplement_sequence(
            directory, week, steps, lambda step: rosters[step["day"]], keypair=keypair,
            trusted_public_key=trusted, post=post_fn)
    except (Exception, Refusal) as error:
        from ..diagnostics import write as diagnostic
        adapter._daily_publish_not_before = now + 300
        diagnostic(f"[weekly] daily supplement not written ({type(error).__name__})", severity="error")
        return None
    adapter._daily_publish_last = result
    return result


def startup_binding(settings, genesis, directory):
    """Reuse normal configuration checks before wallet load, without writes."""
    if not getattr(settings, "report_gate_enabled", False):
        return
    from types import SimpleNamespace
    adapter = SimpleNamespace(
        netuid=settings.netuid, _submitted_record_dir=directory,
        _publish_intent=object(),
        runner_chain=SimpleNamespace(genesis_hash=lambda: genesis),
    )
    configure(adapter, settings)  # bind_activation(persist=False); no collection.


def bind_activation(adapter, configuration, *, persist):
    """Freeze only network/cutoff; never silently move activation on restart."""
    activation = dict(schema="noah-report-activation/1", genesis_hash=configuration["genesis_hash"],
                      mining_netuid=configuration["mining_netuid"], effective_day=configuration["effective_day"])
    if getattr(adapter, "report_reward", "gate") != "gate":
        activation["reward"] = adapter.report_reward
    validate_activation(activation)
    require(activation["genesis_hash"] == adapter.runner_chain.genesis_hash().removeprefix("0x")
            and activation["mining_netuid"] == adapter.netuid, "report activation network differs")
    from .report_reward_transition import (
        read_document, configured_transition, digest, load_forecast_transition)
    path = Path(adapter._submitted_record_dir) / "report-state" / "activation.json"
    require(not path.is_symlink() and not path.parent.is_symlink(), "report activation link refused")
    if path.exists():
        retained = validate_activation(read_document(path))
        require(all(retained[k] == activation[k] for k in
                    ("genesis_hash", "mining_netuid", "effective_day")),
                "retained report activation cutoff differs")
        activation = retained
    else:
        require(not any(path.parent.glob("day-*.request.json"))
                and not any(path.parent.glob("day-*.no-bonus.json"))
                and not (path.parent / "weekly-template.json").exists()
                and not (path.parent / "weekly-template.json").is_symlink(),
                "report request or weekly evidence exists without its activation boundary")
        reports = Path(adapter._submitted_record_dir) / "reports"
        require(not reports.exists() and not reports.is_symlink(),
                "report evidence exists without its activation boundary")
    transition = configured_transition(adapter._submitted_record_dir, activation,
                                       getattr(adapter, "report_reward", "gate"))
    if transition is not None and hasattr(adapter, "day_anchor_ts"):
        require(adapter.day_anchor_ts == transition["day_anchor_ts"], "report transition calendar differs")
    forecast = load_forecast_transition(adapter._submitted_record_dir, activation, transition)
    if forecast is not None and hasattr(adapter, "day_anchor_ts"):
        require(adapter.day_anchor_ts == forecast["day_anchor_ts"], "report transition calendar differs")
    # The forecast boundary binds the /1 digest, so its digest covers the chain.
    binding = digest(forecast) if forecast is not None else None if transition is None else digest(transition)
    require(getattr(adapter, "_report_transition_digest", binding) == binding,
            "report reward transition changed during execution")
    require(getattr(adapter, "_report_activation", activation) == activation,
            "report activation cutoff changed during execution")
    if persist and not path.exists():
        durable_write(path, encoded(activation))
    adapter._report_transition_digest = binding
    adapter._report_reward_transition = transition
    adapter._report_forecast_transition = forecast
    adapter._report_activation = activation
    return activation


def validate_activation(value):
    from .report_publication import SHA
    require(type(value) is dict and set(value) == ({
        "schema", "genesis_hash", "mining_netuid", "effective_day"}
        | ({"reward"} if "reward" in value else set()))
            and value.get("reward", "gate") in ("gate", "bonus-20", FORECAST_REWARD)
            and value["schema"] == "noah-report-activation/1", "invalid report activation schema")
    require(type(value["genesis_hash"]) is str and SHA.fullmatch(value["genesis_hash"])
            and type(value["mining_netuid"]) is int and 1 <= value["mining_netuid"] <= 65535
            and type(value["effective_day"]) is int and 0 <= value["effective_day"] < 2**32,
            "invalid report activation identity")
    return value


def selected_reward(adapter, day):
    from .report_reward_transition import reward_for_day
    return reward_for_day(adapter._report_activation, adapter._report_reward_transition, day,
                          getattr(adapter, "_report_forecast_transition", None))


def transition_reference(adapter, day):
    from .report_reward_transition import reference_for
    return reference_for(adapter._report_reward_transition, day,
                         getattr(adapter, "_report_forecast_transition", None))


def run_forecast_cycle(adapter, report=None):
    """Opt-in forecast step for the independent dispatcher. Never raises.

    A complete no-op unless ``NOAH_FORECAST_LANE_ENABLED`` is true, which needs
    ``NOAH_REPORT_REWARD=bonus-110-split-v1``. With the lane on it only starts
    (or leaves running) a separate read-only process and returns at once. A
    failure here is reported and dropped: it never stops or delays ordinary
    publication or report scoring, and forecast points stay fail-closed.
    """
    if getattr(adapter, "forecast_lane_enabled", False) is not True:
        return None
    if hasattr(adapter, "_forecast_round_publication"):
        try:
            from .forecast_round_publisher import tick as publish_round
            publish_round(adapter)
        except Exception as error:
            from ..diagnostics import write as diagnostic
            try:
                diagnostic(f"[forecast] round document not published ({type(error).__name__})", severity="error")
            except Exception:
                pass
    try:
        from .forecast_cycle_runtime import tick
        return tick(adapter)
    except Exception as error:
        if report is not None:
            try:
                report(f"[forecast] collection cycle was not started: {type(error).__name__}")
            except Exception:
                pass
        return None


def forecast_points_for(adapter, day):
    """Input boundary for forecast scores; ``None`` unless the lane is on.

    Asked only on ``bonus-110-split-v1`` days and only when
    ``NOAH_FORECAST_LANE_ENABLED`` is true (``adapter.forecast_lane_enabled``).
    ``configure`` then attaches
    ``adapter.forecast_points_provider(day) -> Mapping[int, int] | None``
    (uid -> integer milli-points, 0..100_000) from ``forecast_runtime``.
    With the lane off, or with no verified score, every forecast part is zero
    and the day pays the report part alone.
    """
    if getattr(adapter, "forecast_lane_enabled", False) is not True:
        return None
    if selected_reward(adapter, day) != FORECAST_REWARD:
        return None
    provider = getattr(adapter, "forecast_points_provider", None)
    return None if provider is None else provider(day)


def _verify_weekly_selection(configuration, resolution, request):
    from ..reports.assignments import schedule_for_target, template_from_document
    from ..reports.schedule import verify_resolution
    require(type(resolution) is dict, "invalid weekly resolution")
    compact = resolution.get("schema") == "noah.weekly-resolution/2"
    daily = resolution.get("schema") == "noah.weekly-resolution/3"
    require((compact and set(resolution) == {"schema", "week", "base"}) or
            (daily and set(resolution) == {"schema", "week", "base", "supplements"}) or
            (resolution.get("schema") == "noah.weekly-resolution/1" and
             set(resolution) == {"schema", "week", "rounds"}), "invalid weekly resolution")
    from .weekly_runtime import verify_week_for
    week = verify_week_for(configuration, resolution["week"], request["eval_day"], request["day_anchor_ts"])
    require(template_from_document(week) == template_from_document(configuration),
            "weekly template differs from the signed file")
    rows = week["assignments"]
    if daily:
        from ..reports.assignments import merged_assignments, scoring_day_name
        rows = merged_assignments(
            week, resolution["supplements"],
            scoring_day_name(request["day_anchor_ts"], request["eval_day"]),
            trusted_public_key=configuration["assignment_signer_public_key"])
    needed = sorted({netuid for row in rows for netuid in row["targets"]})
    if compact or daily:
        from .weekly_runtime import expand_resolution
        rounds = expand_resolution(configuration, week, request["eval_day"], request["day_anchor_ts"],
                                   resolution["base"], rows=None if compact else rows)
    else:
        rounds = resolution["rounds"]
    require(type(rounds) is list and len(rounds) == len(needed), "weekly round count differs")
    template = template_from_document(configuration)
    collected = []
    for netuid, item in zip(needed, rounds):
        schedule = schedule_for_target(template, netuid)
        verify_resolution(schedule, request["eval_day"], item, require_pair=True)
        collected.append(item["round"])
    policy = _weekly_policy(configuration, collected)
    require(request.get("assignments") == rows, "frozen assignments differ")
    return policy


def _weekly_policy(configuration, rounds):
    return {"schema": "noah.report-policy/1", "effective_day": configuration["effective_day"],
            "genesis_hash": configuration["genesis_hash"], "mining_netuid": configuration["mining_netuid"],
            "eligibility_policy_version": configuration["eligibility_policy_version"],
            "required_rounds": rounds}


def _retained_week(root, day, anchor, configuration):
    from ..reports.assignments import week_start_date
    week = week_start_date(anchor + day * 86400).isoformat()
    path = Path(root) / "report-state" / "weekly-assignments" / f"{week}.json"
    if not path.is_file():
        return None
    from .weekly_runtime import verify_week_for
    require(not path.is_symlink() and not path.parent.is_symlink(), "weekly file link refused")
    from ..reports.adjudication_contract import strict_json, MAX_REQUEST_BYTES
    with path.open("rb") as stream:
        data = stream.read(MAX_REQUEST_BYTES + 1)
    require(len(data) <= MAX_REQUEST_BYTES, "weekly file exceeds byte limit")
    return verify_week_for(configuration, strict_json(data), day, anchor)


def select_weekly(configuration, week, endpoints, day, anchor, supplements=None):
    from ..reports.assignments import schedule_for_target, template_from_document
    from .weekly_runtime import verify_week_for
    week = verify_week_for(configuration, week, day, anchor)
    require(template_from_document(week) == template_from_document(configuration),
            "weekly template differs from the signed file")
    rows = week["assignments"]
    if supplements:
        from ..reports.assignments import merged_assignments, scoring_day_name
        rows = merged_assignments(
            week, supplements, scoring_day_name(anchor, day),
            trusted_public_key=configuration["assignment_signer_public_key"])
    needed = sorted({netuid for row in rows for netuid in row["targets"]})
    require(needed, "weekly file has no assigned subnet")
    template = template_from_document(configuration)
    from .weekly_runtime import expand_resolution
    schedule = schedule_for_target(template, needed[0])
    require(schedule["day_anchor_ts"] == anchor, "weekly calendar differs")
    base = resolve_schedule(schedule, endpoints, day)
    resolutions = expand_resolution(configuration, week, day, anchor, base, rows=None if not supplements else rows)
    policy = _weekly_policy(configuration, [item["round"] for item in resolutions])
    resolution = {"schema": "noah.weekly-resolution/2", "week": week, "base": base}
    if supplements:
        resolution = {"schema": "noah.weekly-resolution/3", "week": week, "base": base,
                      "supplements": supplements}
    selection = {"schema": "noah-report-selection/1", "configuration": configuration,
                 "configuration_sha256": semantic_digest(configuration),
                 "resolution": resolution}
    return policy, selection


def configuration_for_day(adapter, configuration, day):
    transition = getattr(adapter, "_report_reward_transition", None)
    if configuration.get("schema") == "noah.weekly-assignment-template/2" and transition is not None and day < transition["effective_day"]:
        return validate_policy(transition["announcement"]["configuration"])
    return configuration


def report_lineage(lineages):
    """The report request's ``coldkey_lineage`` from a calculation's lineage
    evidence: hex public keys, each member once, ending at the current coldkey.

    Report identities carry no blocks, so each coldkey is listed once (a
    reverse swap A -> B -> A becomes [B, A]), and a coldkey with tenures in two
    lineages (rare) is left unmapped rather than guessed; its rounds then match
    only under its own coldkey. Returns ``[]`` when nothing maps."""
    claimed = {}
    for entry in lineages or ():
        for member in {m["coldkey"] for m in entry["members"]}:
            claimed[member] = claimed.get(member, 0) + 1
    entries = []
    for entry in lineages or ():
        names = [m["coldkey"] for m in entry["members"]]
        ordered = [
            name
            for index, name in enumerate(names)
            if name not in names[index + 1:] and (claimed[name] == 1 or name == entry["coldkey"])
        ]
        if len(ordered) > 1:
            entries.append(
                {
                    "coldkey": public_key_of(entry["coldkey"]).hex(),
                    "members": [public_key_of(name).hex() for name in ordered],
                }
            )
    return sorted(entries, key=lambda entry: entry["coldkey"])


def request_for(adapter, reference, policy, assignments=None, *, historical_evaluation=None):
    from ..reports.adjudication_contract import validate_request
    root = adapter._submitted_record_dir
    manifest = verify(root, reference)
    context = artifact(root, manifest, "context")
    fixture = artifact(root, manifest, "fixture")
    require("report_gate" not in context and "starter_overlay" not in context,
            "report request needs raw daily evidence")
    chain = adapter.runner_chain
    observed = context["to_block"]
    finalized = chain.head_block()
    evaluation = finalized
    if historical_evaluation is not None:
        # Preparation only: signing still requires separately reviewed,
        # exact-request historical-close authority and full native replay.
        from ..reports.adjudication_contract import _block
        try:
            _block(historical_evaluation, "historical evaluation", timestamp=True)
        except (ValueError, TypeError, KeyError) as error:
            raise ReportPublicationRefused("invalid historical evaluation") from error
        evaluation = historical_evaluation["block_number"]
        require(evaluation <= finalized, "historical evaluation is not finalized")
        require(chain.block_hash(evaluation).removeprefix("0x") == historical_evaluation["block_hash"]
                and chain.block_timestamp_ms(evaluation) == historical_evaluation["timestamp_ms"],
                "historical evaluation differs from chain")
    require(evaluation >= observed, "report evaluation precedes scored identities")
    hotkeys = chain.seat_hotkeys(observed)
    registrations = chain.registration_blocks(observed)
    owners = chain.hotkey_owners(list(hotkeys.values()), observed)
    seats = []
    for row in sorted((r for r in fixture["miners"] if r.get("uid") is not None),
                      key=lambda r: r["uid"]):
        uid = row["uid"]
        hot = context["scored_hotkeys"].get(str(uid))
        require(hot is not None and hotkeys.get(uid) == hot
                and owners.get(hot) == row["coldkey"], "report scored identity differs")
        registration = registrations.get(uid)
        require(type(registration) is int and 0 < registration <= observed,
                "report scored registration is missing")
        seats.append(dict(uid=uid, hotkey=public_key_of(hot).hex(),
                          coldkey=public_key_of(row["coldkey"]).hex(),
                          registration_block=registration,
                          registration_day=(chain.block_timestamp(registration) - adapter.day_anchor_ts) // 86400,
                          observed_at={"block_number": observed,
                                       "block_hash": chain.block_hash(observed).removeprefix("0x")}))
    from ..reports.adjudication_contract import ASSIGNMENT_MATCH_FIELD, UID_MATCH_VERSION
    request = dict(schema="noah.report-adjudication-request/1", policy=policy,
                   policy_sha256=semantic_digest(policy),
                   genesis_hash=manifest["genesis_hash"].removeprefix("0x"),
                   mining_netuid=adapter.netuid, eval_day=manifest["day"],
                   day_anchor_ts=adapter.day_anchor_ts,
                   evaluation={"block_number": evaluation,
                               "block_hash": chain.block_hash(evaluation).removeprefix("0x"),
                               "timestamp_ms": chain.block_timestamp_ms(evaluation)},
                   calculation={"reference": reference,
                                "fixture_sha256": manifest["artifacts"]["fixture"]["sha256"]},
                   scored_seats=seats)
    request[ASSIGNMENT_MATCH_FIELD] = UID_MATCH_VERSION
    if assignments is not None:
        request["assignments"] = assignments
    # Coldkey-swap lineage recorded with the scored calculation: lets an
    # assignment or round roster taken before a swap match the same
    # incarnation under its current coldkey. Absent when there is none.
    entries = report_lineage((context.get("coldkey_lineage") or {}).get("lineages"))
    if entries:
        request["coldkey_lineage"] = entries
    validate_request(request)
    return request


def resume_raw_source(adapter, current, frozen, *, request_raw=None):
    """Resume a frozen pre-send request without changing its financial evidence.

    A later loop pin changes only the attempt height in an otherwise identical
    raw calculation. Keep that new attempt's audit record, but use the original
    R0 for its existing request/marker. A changed producer needs an explicit
    request-bound operator handoff; every financial difference still refuses.
    """
    root = adapter._submitted_record_dir
    latest = verify(root, current)
    intent = getattr(adapter, "_publish_intent", None)
    require(intent is None or intent.load() is None,
            "frozen report retry has an unresolved publication intent")
    original = verify(root, frozen)
    contexts = [artifact(root, manifest, "context") for manifest in (latest, original)]
    for reference, manifest, context in zip((current, frozen), (latest, original), contexts):
        require(reference == {
            "path": reference["path"], "sha256": reference["sha256"],
            "day": manifest["day"], "genesis_hash": manifest["genesis_hash"],
            "candidate_sha256": context.get("candidate", {}).get("source_sha256"),
        } and context["height"] == manifest["height"]
            and not any(name in context for name in
                        ("report_gate", "report_no_bonus", "starter_overlay", "burn_allocation")),
                "frozen report retry requires authentic raw calculation references")
    require(type(original["height"]) is int and type(latest["height"]) is int
            and original["height"] <= latest["height"], "frozen report retry moves backwards")
    same_context = ({k: v for k, v in contexts[0].items() if k != "height"}
                    == {k: v for k, v in contexts[1].items() if k != "height"})
    adapter._report_source_handoff_reference = None
    if not same_context and request_raw is not None:
        from .report_source_handoff import authorize
        adapter._report_source_handoff_reference = authorize(adapter, current, frozen, request_raw)
    else:
        require(same_context, "frozen report retry calculation context differs")
    expected = {**latest, "height": original["height"],
                "artifacts": {**latest["artifacts"], "context": original["artifacts"]["context"]}}
    require(original == expected, "frozen report retry financial evidence or vector differs")
    return frozen, original


def _weekly_evaluation_assignments(root, week, configuration, day, anchor, enabled, request):
    assignments = week["assignments"]
    if request is not None:
        enabled = request.get("assignments") != assignments
    if not enabled:
        return assignments, None

    from ..reports.assignments import load_supplement_prefix, merged_assignments, scoring_day_name
    from ..reports.common import ReportError
    key = configuration["assignment_signer_public_key"]
    day_name = scoring_day_name(anchor, day)
    try:
        found = load_supplement_prefix(
            root / "report-state" / "weekly-assignments", week, day_name, trusted_public_key=key)
        if found:
            merged = merged_assignments(week, found, day_name, trusted_public_key=key)
            if merged != assignments:
                return merged, found
    except (OSError, ValueError, ReportError, ReportPublicationRefused):
        pass
    return assignments, None


def prepare_daily(adapter, vector):
    if not enabled(adapter):
        return vector
    root = Path(adapter._submitted_record_dir)
    source = adapter._calculation_reference
    require(source is not None, "report enforcement needs raw calculation evidence")
    manifest = verify(root, source)
    attempt_height = manifest["height"]
    configuration = load_policy(adapter.report_gate_policy_path)
    bind_activation(adapter, configuration, persist=True)
    if manifest["day"] < configuration["effective_day"]:
        require("report_gate" not in artifact(root, manifest, "context"),
                "pre-effective source unexpectedly contains report proof")
        return vector
    configuration = configuration_for_day(adapter, configuration, manifest["day"])
    endpoints = list(adapter.runner_chain.endpoints.values())
    # A frozen request determines its assignment roster across flag changes.
    path = root / "report-state" / f"day-{manifest['day']}.request.json"
    request_raw = path.read_bytes() if path.exists() else None
    request = json.loads(request_raw) if request_raw is not None else None
    require(request_raw is None or type(request) is dict, "invalid frozen report request")
    assignments = None
    adapter._report_source_handoff_reference = None
    if configuration.get("schema") == "noah.weekly-assignment-template/2":
        from .weekly_runtime import (
            bind_template, marker_path, no_bonus_vector, validate_no_bonus_marker, retain_no_bonus)
        from .report_reward_transition import read_document
        bind_template(root, configuration, persist=True)
        marker = marker_path(root, manifest["day"])
        if marker.exists() or marker.is_symlink():
            saved = read_document(marker)
            validate_no_bonus_marker(root, saved)
            source, manifest = resume_raw_source(adapter, source, saved["source"])
            require({str(k): v for k, v in vector.items()} == manifest["publishable_weights_u16"],
                    "frozen no-bonus source or vector differs; preserve original attempt")
            adapter._calculation_reference = saved["reference"]
            # Frozen on the first attempt: the ordinary vector, or that vector
            # with the forecast part. A retry never asks the forecast source again.
            return no_bonus_vector(root, saved["reference"])
        try:
            week = _retained_week(root, manifest["day"], adapter.day_anchor_ts, configuration)
        except (OSError, ValueError, ReportPublicationRefused):
            week = None  # Invalid/unavailable infrastructure can never earn a bonus.
        supplements = None
        if week is not None:
            assignments, supplements = _weekly_evaluation_assignments(
                root, week, configuration, manifest["day"], adapter.day_anchor_ts,
                getattr(adapter, "late_joiner_scoring", False) is True, request)
        if week is None or not any(row["targets"] for row in assignments):
            require({str(k): v for k, v in vector.items()} == manifest["publishable_weights_u16"], "no-bonus raw vector differs")
            # No report can be assigned, so no report part is paid. The forecast
            # part of bonus-110-split-v1 does not depend on reports and is still
            # paid when verified forecast points exist for this day.
            points = forecast_points_for(adapter, manifest["day"])
            adapter._calculation_reference = retain_no_bonus(root, source, configuration,
                reason="assignment_unavailable" if week is None else "no_assigned_targets", week=week,
                transition=transition_reference(adapter, manifest["day"]),
                forecast_points_milli=points or None,
                submission=allocation_inputs(adapter, attempt_height) if points else None)
            return no_bonus_vector(root, adapter._calculation_reference)
        policy, selection = select_weekly(
            configuration, week, endpoints, manifest["day"], adapter.day_anchor_ts, supplements=supplements)
    else:
        policy, selection = select_policy(configuration, endpoints, manifest["day"], adapter.day_anchor_ts)
    # Freeze the first evaluation and policy before any provider collection.
    # Restart/retry never silently retimes a signed round or substitutes a policy.
    if request is not None:
        source, manifest = resume_raw_source(adapter, source, request["calculation"]["reference"], request_raw=request_raw)
        require(request["calculation"]["fixture_sha256"] == manifest["artifacts"]["fixture"]["sha256"]
                and request["policy"] == policy
                and request.get("assignments") == assignments,
                "frozen report request differs; preserve original attempt")
    else:
        request = request_for(adapter, source, policy, assignments)
        durable_write(path, encoded(request))
    require(len(endpoints) == 2, "report collection requires two independent readers")
    sha, result = collect_frozen_request(adapter, root, request, path, endpoints)
    package = {"path": f"reports/{sha}/manifest.json", "sha256": sha}
    ref, gated = retain_report(root, source, request, package,
                               allocation_inputs(adapter, attempt_height), selection=selection,
                               reward=selected_reward(adapter, manifest["day"]),
                               reward_transition=transition_reference(adapter, manifest["day"]),
                               source_handoff=adapter._report_source_handoff_reference,
                               forecast_points_milli=forecast_points_for(adapter, manifest["day"]))
    adapter._calculation_reference = ref
    return gated


def collect_frozen_request(adapter, root, request, path, endpoints):
    """Collect the frozen request; on a reader outage retry it on standby pairs.

    The request, its file, scores and evaluation block never change: only the
    reader pair in the worker invocation does. A switch happens only for a
    ReportReaderUnavailable (timeout, connection, rate limit) and only while
    no publication intent exists, so never after a send whose result is
    unknown. Evidence, policy and identity refusals are never retried here.
    """
    import time
    frozen = path.read_bytes()
    started = time.monotonic()
    pairs = None
    pair, number = list(endpoints), 1
    while True:
        try:
            return _collect_package(root, request, path, pair)
        except ReportReaderUnavailable as error:
            if pairs is None:
                from .report_readers import standby_pairs
                pairs = standby_pairs(adapter, endpoints)
            if number > len(pairs):
                raise
            # Fast outages may try every pair; slow timeouts get at most one more
            # full attempt, so a switch can never stall the close for hours.
            if time.monotonic() - started > SWITCH_TIME_LIMIT_SECONDS:
                raise
            intent = getattr(adapter, "_publish_intent", None)
            require(intent is None or intent.load() is None,
                    "report reader switch refused: a publication intent exists")
            require(path.read_bytes() == frozen, "report reader switch refused: frozen request changed")
            from ..diagnostics import write as diagnostic
            diagnostic(f"[report] day {request['eval_day']}: reader pair {number} unavailable "
                       f"({error.reason}); retrying the same frozen request on reader pair {number + 1}",
                       severity="warning")
            pair, number = pairs[number - 1], number + 1


def _collect_package(root, request, path, endpoints):
    from ..reports.adjudication_contract import validate_invocation
    invocation = {"schema": "noah.report-adjudication-invocation/1", "request": request,
                  "sources": [{"id": name, "endpoint": endpoint, "history": None}
                              for name, endpoint in zip(("reader_a", "reader_b"), endpoints)]}
    validate_invocation(invocation)
    packages = root / "reports"
    packages.mkdir(mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".report-collection-", dir=root) as temporary:
        scratch = Path(temporary)
        invoke = scratch / "invocation.json"
        invoke.write_bytes(encoded(invocation))
        invoke.chmod(0o600)
        output = scratch / "package"
        from ..reports.shared_window import eligible
        import sys
        options = ("--parallel-readers",) if sys.platform == "linux" and eligible(request) else ()
        result = run_worker("adjudicate", "--invocation", invoke, "--output", output, *options)
        sha = result.get("manifest_sha256") if type(result) is dict else None
        validate_result(result, request, sha)
        replay = run_worker("adjudicate-verify", "--package", output,
                            "--manifest-sha256", sha, "--request", path)
        require(result == replay, "live report provider differs from offline reconstruction")
        sync_package(output)
        destination = packages / sha
        if destination.exists():
            replay = replay_package(root, {"path": f"reports/{sha}/manifest.json", "sha256": sha}, request)
            require(replay == result, "retained report package differs")
        else:
            os.rename(output, destination)
            fd = os.open(packages, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    return sha, result



def sync_package(directory):
    """Commit provider-owned, already validated raw files before linking R1."""
    root = Path(directory)
    require(root.is_dir() and not root.is_symlink(), "report package directory refused")
    directories = [root]
    for path in sorted(root.rglob("*")):
        require(not path.is_symlink(), "report package link refused")
        if path.is_dir():
            directories.append(path)
            continue
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            metadata = os.fstat(fd)
            require(stat.S_ISREG(metadata.st_mode) and metadata.st_nlink == 1,
                    "report package member must be an unlinked regular file")
            os.fsync(fd)
        finally:
            os.close(fd)
    for path in reversed(directories):
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def starter_input(adapter, source_reference, raw):
    """Bind report exclusions before Legacy pool allocation; never post-scale."""
    proof = verify_report(adapter._submitted_record_dir, source_reference)
    if proof is None:
        if enabled(adapter):
            manifest = verify(adapter._submitted_record_dir, source_reference)
            configuration = load_policy(adapter.report_gate_policy_path)
            bind_activation(adapter, configuration, persist=False)
            require(manifest["day"] < configuration["effective_day"],
                    "report-enabled starter source lacks report proof")
        return raw
    require(enabled(adapter), "new starter allocation cannot silently discard report policy")
    require(proof.get("reward", "gate") in ("gate", "bonus-20"),
            "starter allocation does not support this report reward")
    request = proof["request"]
    result = replay_package(adapter._submitted_record_dir, proof["package"], request)
    excluded = validate_result(result, request, proof["package"]["sha256"])
    bonus = proof.get("reward") == "bonus-20"
    if bonus:
        excluded = set()
        from ..reports.assignments import earns_reporting_bonus
    registrations = {row["uid"]: row for row in request["scored_seats"]}
    current = adapter.runner_chain.registration_blocks(raw["snapshot"]["finalizedBlock"])
    rows = []
    for seat in sorted(raw["snapshot"]["seats"], key=lambda r: r["uid"]):
        uid = seat["uid"]
        bound = registrations.get(uid)
        require(bound is not None and current.get(uid) == bound["registration_block"]
                and public_key_of(seat["hotkey"]).hex() == bound["hotkey"]
                and public_key_of(seat["coldkey"]).hex() == bound["coldkey"],
                "starter report identity changed since scoring")
        rows.append(dict(uid=uid, coldkey=seat["coldkey"], hotkey=seat["hotkey"],
                         registrationBlock=bound["registration_block"]))
    return {**raw, "schema": "noah-starter-epoch-preview/5",
            "reportGate": {"schema": "noah-starter-report-exclusions/1",
                           "proofSha256": source_reference["sha256"],
                           "evalDay": request["eval_day"], "registrations": rows,
                           "exclusions": [row for row in rows if row["uid"] in excluded],
                           **({"bonusUids": sorted(r["uid"] for r in result["scored_decisions"]
                                                   if earns_reporting_bonus(r, request))} if bonus else {})}}


def check_before_send(adapter, reference, vector, *, refresh=None):
    """A new send uses the current selected policy and the original frozen proof."""
    outer_reference, outer_vector = reference, vector
    root = adapter._submitted_record_dir
    from .registration_refresh import unwrap, check_live
    reference, vector = unwrap(root, reference, vector)
    registration_projected = reference != outer_reference
    if registration_projected:
        check_live(adapter, outer_reference, outer_vector, refresh=refresh)
    manifest = verify(root, reference)
    context = artifact(root, manifest, "context")
    if "burn_allocation" in context:
        from .burn_publication import report_subject
        reference, vector = report_subject(root, reference, vector)
        manifest = verify(root, reference)
        context = artifact(root, manifest, "context")
    if "report_no_bonus" in context:
        from .weekly_runtime import verify_no_bonus, bind_template
        proof = verify_no_bonus(root, reference)
        require(enabled(adapter) and getattr(adapter, "weekly_assignments", False), "new no-bonus send requires selected weekly mode")
        configuration = load_policy(adapter.report_gate_policy_path)
        bind_activation(adapter, configuration, persist=True)
        bind_template(root, configuration)
        require(proof["configuration"] == configuration
                and selected_reward(adapter, manifest["day"]) in ("bonus-20", FORECAST_REWARD)
                and proof["reward_transition"] == transition_reference(adapter, manifest["day"])
                and manifest["publishable_weights_u16"] == {str(k): v for k, v in vector.items()},
                "no-bonus send differs from frozen policy or allocation")
        return  # Ordinary V2 caller still verifies twin calculation, current identities and expiry.
    if not enabled(adapter) and "report_gate" not in context:
        return
    proof = verify_report(root, reference)
    require(enabled(adapter), "new send lacks selected report enforcement")
    configuration = load_policy(adapter.report_gate_policy_path)
    if proof is not None:
        require(configuration["effective_day"] == proof["request"]["policy"]["effective_day"],
                "new report cutoff would bypass an existing frozen proof")
    bind_activation(adapter, configuration, persist=True)
    if manifest["day"] < configuration["effective_day"]:
        require(proof is None, "new report cutoff would bypass an existing frozen proof")
        return  # Pre-effective financial days keep their original allocation.
    require(proof is not None, "new send lacks selected report enforcement")
    from .report_source_handoff import check_send
    check_send(adapter, proof, refresh=refresh, reference=outer_reference, vector=outer_vector)
    require(proof.get("reward", "gate") == selected_reward(adapter, manifest["day"]),
            "report reward differs from frozen calculation")
    require(proof.get("reward_transition") == transition_reference(adapter, manifest["day"]),
            "report reward transition differs from frozen calculation")
    request = proof["request"]
    configuration = configuration_for_day(adapter, configuration, manifest["day"])
    if configuration["schema"] == "noah.weekly-assignment-template/2":
        from .weekly_runtime import bind_template
        bind_template(root, configuration)
        require(proof.get("selection", {}).get("configuration_sha256") == semantic_digest(configuration),
                "current weekly policy differs from frozen report selection")
        verify_selection(proof["selection"], request)
        selected = request["policy"]
    elif configuration["schema"] == "noah.report-schedule/1":
        require(proof.get("selection", {}).get("configuration_sha256") == semantic_digest(configuration),
                "current schedule differs from frozen report selection")
        selected, _ = select_policy(configuration, list(adapter.runner_chain.endpoints.values()),
                                     request["eval_day"], adapter.day_anchor_ts)
    else:
        selected = policy_for_day(configuration, request["eval_day"], adapter.day_anchor_ts)
    require(semantic_digest(selected) == request["policy_sha256"],
            "new send report policy differs from frozen calculation")
    require(manifest["publishable_weights_u16"] == {str(k): v for k, v in vector.items()}
            and any(vector.values()), "new send differs from report allocation or has no eligible weight")
    chain = adapter.runner_chain
    evaluation = request["evaluation"]
    head = chain.head_block()
    require(head >= evaluation["block_number"]
            and chain.block_hash(evaluation["block_number"]).removeprefix("0x") == evaluation["block_hash"]
            and chain.genesis_hash().removeprefix("0x") == request["genesis_hash"]
            and adapter.netuid == request["mining_netuid"], "report evaluation identity changed")
    paid_vector = outer_vector if registration_projected else vector
    paid = {uid for uid, value in paid_vector.items() if value}
    seats = {row["uid"]: row for row in request["scored_seats"]}
    hotkeys = chain.seat_hotkeys(head)
    registrations = chain.registration_blocks(head)
    owners = chain.hotkey_owners([hotkeys[uid] for uid in paid if uid in hotkeys], head)
    require(paid <= set(seats), "new send includes an unscored report identity")
    for uid in paid:
        seat = seats[uid]
        hot = hotkeys.get(uid)
        require(hot is not None and public_key_of(hot).hex() == seat["hotkey"]
                and owners.get(hot) is not None and public_key_of(owners[hot]).hex() == seat["coldkey"]
                and registrations.get(uid) == seat["registration_block"],
                "report payout miner incarnation changed before signing")
