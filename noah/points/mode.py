"""Bind each new publication to the configured scoring mode and policy.

Reconciliation of an already sent transaction is deliberately separate: changing
configuration must not prevent recovery of its exact recorded bytes.
"""

import json

from ..core.calculation_record import verify
from ..core.publish_intent import PublicationStatusUnknown
from . import amendment, ema_policy, onboarding
from .engine import INPUT_SCHEMA, POLICY

MODE = "points-402040-v2"
_ORDINARY = (onboarding.MODE, onboarding.V6_MODE, onboarding.V2_2_MODE, onboarding.V2_3_MODE)


def source_mode(directory, reference):
    from ..core.calculation_record import artifact

    manifest = verify(directory, reference)
    fixture = artifact(directory, manifest, "fixture")
    context = artifact(directory, manifest, "context")
    score = artifact(directory, manifest, "agreed_score")
    mode = context.get("scoring_mode", "legacy")
    if mode == "legacy":
        if (
            fixture.get("schema") != "noah-fixture/6"
            or score.get("schema") != "noah-score-output/6"
            or context.get("points_policy") is not None
        ):
            raise PublicationStatusUnknown("legacy evidence contains another scoring mode")
    elif mode in (MODE, amendment.MODE, ema_policy.MODE, *_ORDINARY):
        expected_schema, expected_policy = (
            (ema_policy.INPUT_SCHEMA, ema_policy.POLICY)
            if mode in (ema_policy.MODE, *_ORDINARY)
            else (amendment.INPUT_SCHEMA, amendment.POLICY)
            if mode == amendment.MODE
            else (INPUT_SCHEMA, POLICY)
        )
        if mode in _ORDINARY:
            expected_policy = onboarding.V6_POLICY if mode == onboarding.V6_MODE else onboarding.POLICY
            onboarding.validate(fixture.get("pointsRules"))
            onboarding.excluded(fixture)
            if mode in (onboarding.V2_2_MODE, onboarding.V2_3_MODE):
                pinned = context.get("points_policy")
                credit = fixture.get(onboarding.SWITCH_FIELD)
                obligation = fixture.get(onboarding.OBLIGATION_FIELD)
                direct = pinned.get("predecessor_mode") if isinstance(pinned, dict) else None
                try:
                    onboarding.validate_obligation_switch(credit, obligation, direct)
                except ValueError as exc:
                    raise PublicationStatusUnknown("V2.2 switch lineage differs from the pinned policy") from exc
                if (
                    not isinstance(pinned, dict)
                    or type(credit) is not int
                    or not 0 <= credit <= manifest["day"]
                    or credit != pinned.get("noah_credit_switch_day")
                    or type(obligation) is not int
                    or not credit <= obligation <= manifest["day"]
                    or fixture.get(onboarding.PREDECESSOR_FIELD) != direct
                    or (onboarding.PREDECESSOR_FIELD in fixture) != ("predecessor_mode" in pinned)
                    or obligation != pinned.get("obligation_switch_day")
                    or pinned.get("obligation_bps") != onboarding.V2_2_OBLIGATION_BPS
                ):
                    raise PublicationStatusUnknown(
                        "V2.2 switch day differs from the pinned policy"
                    )
                maintenance = fixture.get(onboarding.MAINTENANCE_FIELD)
                if mode == onboarding.V2_3_MODE:
                    try:
                        onboarding.validate_maintenance_switch(obligation, maintenance)
                    except ValueError as exc:
                        raise PublicationStatusUnknown(
                            "V2.3 maintenance deposit day differs from the pinned policy"
                        ) from exc
                    if (
                        not obligation < maintenance <= manifest["day"]
                        or maintenance != pinned.get("maintenance_day")
                        or pinned.get("maintenance_minimum_rao")
                        != onboarding.V2_3_MAINTENANCE_MINIMUM_RAO
                        or type(pinned.get("maintenance_minimum_rao")) is not int
                    ):
                        raise PublicationStatusUnknown(
                            "V2.3 maintenance deposit day differs from the pinned policy"
                        )
                    try:
                        live = [row["uid"] for row in fixture["miners"] if row["uid"] is not None]
                    except (KeyError, TypeError) as exc:
                        raise PublicationStatusUnknown("V2.3 evidence miners are malformed") from exc
                    if len(set(live)) != len(live):
                        raise PublicationStatusUnknown("V2.3 evidence repeats a uid")
                    try:
                        onboarding.validate_registration_days(
                            fixture.get(onboarding.REGISTRATION_FIELD),
                            live,
                            int(fixture["evalDay"]),
                        )
                    except (KeyError, TypeError, ValueError) as exc:
                        raise PublicationStatusUnknown(
                            "V2.3 evidence lacks current registration days"
                        ) from exc
                    try:
                        onboarding.validate_forecast_commits(
                            fixture.get(onboarding.FORECAST_FIELD),
                            live,
                            maintenance,
                            int(fixture["evalDay"]),
                        )
                    except (KeyError, TypeError, ValueError) as exc:
                        raise PublicationStatusUnknown(
                            "V2.3 evidence lacks forecast commits"
                        ) from exc
                    expected_policy = onboarding.V2_3_POLICY
                else:
                    if any(k in fixture for k in (onboarding.MAINTENANCE_FIELD, onboarding.REGISTRATION_FIELD, onboarding.FORECAST_FIELD)):
                        raise PublicationStatusUnknown("V2.2 evidence contains a later switch day")
                    expected_policy = onboarding.V2_2_POLICY
            elif mode == onboarding.V6_MODE:
                pinned = context.get("points_policy")
                if (
                    not isinstance(pinned, dict)
                    or type(fixture.get(onboarding.SWITCH_FIELD)) is not int
                    or not 0 <= fixture[onboarding.SWITCH_FIELD] <= manifest["day"]
                    or fixture[onboarding.SWITCH_FIELD] != pinned.get("noah_credit_switch_day")
                    or onboarding.OBLIGATION_FIELD in fixture
                    or onboarding.PREDECESSOR_FIELD in fixture
                    or onboarding.MAINTENANCE_FIELD in fixture
                    or onboarding.REGISTRATION_FIELD in fixture
                    or onboarding.FORECAST_FIELD in fixture
                ):
                    raise PublicationStatusUnknown(
                        "NOAH credit switch day differs from the pinned policy"
                    )
            elif any(k in fixture for k in (onboarding.SWITCH_FIELD, onboarding.OBLIGATION_FIELD, onboarding.PREDECESSOR_FIELD, onboarding.MAINTENANCE_FIELD, onboarding.REGISTRATION_FIELD, onboarding.FORECAST_FIELD)):
                raise PublicationStatusUnknown("V2 evidence contains a later switch day")
        elif any(k in fixture for k in ("pointsRules", "pointsExcludedUids", onboarding.SWITCH_FIELD, onboarding.OBLIGATION_FIELD, onboarding.PREDECESSOR_FIELD, onboarding.MAINTENANCE_FIELD, onboarding.REGISTRATION_FIELD, onboarding.FORECAST_FIELD)):
            raise PublicationStatusUnknown("old mode contains new scoring rules")
        if (
            fixture.get("schema") != expected_schema
            or score.get("schema")
            != (
                ema_policy.OUTPUT_SCHEMA
                if mode in (ema_policy.MODE, *_ORDINARY)
                else "noah-points-output/2"
                if mode == amendment.MODE
                else "noah-points-output/1"
            )
            or score.get("policy") != expected_policy
            or not isinstance(context.get("points_policy"), dict)
            or context["points_policy"].get("policy") != expected_policy
        ):
            raise PublicationStatusUnknown("points evidence has inconsistent mode or policy")
    else:
        raise PublicationStatusUnknown("calculation uses an unsupported scoring mode")
    return mode, context, manifest


def check_historical_refresh(adapter, reference, manifest, refresh, predecessor):
    """Only a previously confirmed canonical daily vector may cross the switch."""
    day = manifest["day"]
    if (type(refresh) is not dict or set(refresh) != {"day", "height", "epoch"}
            or any(type(refresh[k]) is not int for k in refresh)
            or refresh["day"] != day or refresh["height"] != manifest["height"]
            or refresh["epoch"] <= 0):
        raise PublicationStatusUnknown("pre-switch calculation is refresh-only")
    check_confirmed_daily(adapter, reference, manifest, predecessor)


def check_confirmed_daily(adapter, reference, manifest, predecessor, *, require_paired=False):
    # V2.2 cutover requires both publication readers even on a fully initialized
    # adapter. Its identity checker must not downgrade the paired preflight gate.
    from ..core.burn_publication import confirmed_transition
    from ..core.direct import reconcile, same_address
    from ..core.submitted_record import SCHEMA
    from ..core.version import version_key_for
    from .state_files import read_file

    day = manifest["day"]
    root = adapter._submitted_record_dir
    try:
        if type(day) is not int or day < 0:
            raise ValueError("invalid receipt day")
        daily = json.loads(read_file(root, f"day-{day}.submitted.json", required=True))
        record = confirmed_transition(root, day) or daily
        marker = record["direct_intent"]
        result = marker["result"]
        if (record["schema"] != SCHEMA or record["publish_mode"] != "direct"
                or record["day"] != marker["day"] or marker["day"] != day
                or record["height"] != marker["height"] or marker["height"] != manifest["height"]
                or record["netuid"] != adapter.netuid or marker["netuid"] != adapter.netuid
                or record["calculation_evidence"] != reference or marker["calculation_evidence"] != reference
                or record["submitted_weights_u16"] != marker["vector"]
                or marker["vector"] != manifest["publishable_weights_u16"]
                or marker.get("refresh_epoch") is not None
                or marker["version_key"] != version_key_for(predecessor["policy"] + "/" + predecessor["sha256"])
                or type(result["block"]) is not int or type(result["extrinsic_index"]) is not int
                or result["block"] != record["block"] or result["block_hash"] != record["block_hash"]
                or result["extrinsic_index"] != record["extrinsic_index"]):
            raise ValueError("receipt differs")
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise PublicationStatusUnknown("no exact confirmed pre-switch daily receipt") from exc
    check_identity = getattr(adapter, "_check_direct_identity", None)
    if check_identity is None:
        # The Ark designation belongs to the scoring policy. A deployment
        # can publish from a different explicitly configured validator seat.
        validator = getattr(adapter, "expected_signer_address", None) or adapter.designated_validator_hotkey
        proxy = getattr(adapter, "proxy_signer_address", None)
        route = "proxy" if proxy else "direct"
        if (marker.get("mode") != "direct" or marker.get("mecid") != 0
                or marker.get("route") != route
                or not same_address(marker.get("hotkey"), validator)
                or not same_address(marker.get("signer"), proxy or validator)):
            raise PublicationStatusUnknown("last V2 publisher differs from configured identity")
        from .transition import confirm_paired_receipt

        confirm_paired_receipt(adapter.runner_chain, marker)
    else:
        check_identity(marker)
        if require_paired:
            from .transition import confirm_paired_receipt

            confirm_paired_receipt(adapter.runner_chain, marker)
        else:
            reconcile(adapter.reader, marker, finalized_chain=adapter.runner_chain)


def check_publication_mode(adapter, reference, *, refresh=None):
    return _check_calculation_mode(adapter, reference, refresh=refresh)


def check_accounting_mode(adapter, reference):
    """Prove the calculation for an explicitly non-publishing catch-up record."""
    return _check_calculation_mode(adapter, reference, accounting=True)


def _check_calculation_mode(adapter, reference, *, refresh=None, accounting=False):
    policy = getattr(adapter, "points_policy", None)
    mode = getattr(adapter, "scoring_mode", MODE if policy is not None else "legacy")
    selected, context, manifest = source_mode(adapter._submitted_record_dir, reference)
    expected = getattr(policy, "manifest", None)
    if mode in (onboarding.V6_MODE, onboarding.V2_2_MODE, onboarding.V2_3_MODE) and policy is not None:
        expected = policy.manifest_for_day(manifest["day"])
        mode = expected["scoring_mode"]
        if selected == mode == onboarding.MODE and not accounting:
            check_historical_refresh(adapter, reference, manifest, refresh, expected)
    if selected != mode:
        raise PublicationStatusUnknown("calculation scoring mode differs from configured mode")
    if mode in (MODE, amendment.MODE, ema_policy.MODE, *_ORDINARY):
        if policy is None or context.get("points_policy") != expected:
            raise PublicationStatusUnknown(
                "calculation points policy differs from configured policy"
            )
        if hasattr(policy, "fixture_migration"):
            from ..core.calculation_record import artifact
            from .any_deposit import FIELD as ANY_DEPOSIT_FIELD

            fixture = artifact(adapter._submitted_record_dir, manifest, "fixture")
            from ..chain.sources import Refusal

            try:
                hotkeys = {int(k): v for k, v in context.get("scored_hotkeys", {}).items()}
                historical = {
                    k: v
                    for k, v in fixture.items()
                    if k
                    not in (
                        "pointsMigration",
                        "pointsReceipts",
                        "pointsHotkeys",
                        "pointsOwners",
                        "pointsPricing",
                        "pointsPricingBoundary",
                        "pointsRules",
                        "pointsExcludedUids",
                        ANY_DEPOSIT_FIELD,
                        onboarding.SWITCH_FIELD,
                        onboarding.OBLIGATION_FIELD,
                        onboarding.PREDECESSOR_FIELD,
                        onboarding.MAINTENANCE_FIELD,
                        onboarding.REGISTRATION_FIELD,
                        onboarding.FORECAST_FIELD,
                    )
                }
                if selected in (amendment.MODE, ema_policy.MODE, *_ORDINARY):
                    if fixture.get("pointsHotkeys") != {str(k): v for k, v in hotkeys.items()}:
                        raise ValueError("points fixture hotkeys differ from retained context")
                    if fixture.get("pointsOwners") != context.get("scored_coldkeys"):
                        raise ValueError("points fixture owners differ from retained context")
                    from .receipts import from_evidence, reconcile_fixture

                    if fixture.get("pointsReceipts") != from_evidence(
                        context.get("foreign_valuations", []),
                        ema=selected in (ema_policy.MODE, *_ORDINARY),
                    ):
                        raise ValueError(
                            "points receipt population differs from retained input context"
                        )
                    reconcile_fixture(fixture, fixture["pointsReceipts"])
                    if selected in (ema_policy.MODE, *_ORDINARY):
                        from .ema_reference import verify_dispositions

                        verify_dispositions(adapter._submitted_record_dir, fixture, policy)
                    else:
                        from .eligibility import verify_dispositions

                        verify_dispositions(
                            adapter._submitted_record_dir, fixture.get("pointsReceipts"), policy
                        )
                if selected in _ORDINARY and fixture.get("pointsExcludedUids") != sorted(
                    adapter.owner_uids()
                ):
                    raise ValueError("owner-seat exclusions changed")
                policy.check_snapshot(adapter, historical, hotkeys)
                if fixture.get("pointsMigration") != policy.fixture_migration(fixture, hotkeys):
                    raise ValueError("migration seed differs")
            except (Refusal, ValueError, KeyError, TypeError) as exc:
                raise PublicationStatusUnknown(
                    "calculation migration history or seed differs from pinned policy"
                ) from exc
        if manifest["day"] <= policy.manifest["cutoff_day"]:
            raise PublicationStatusUnknown("points publication precedes activation cutoff")
    return selected
