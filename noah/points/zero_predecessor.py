"""Explicit zero-allocation V5 cutover proof; never a publication receipt.

The immutable canonical inputs are replayed, not freshly rescanned from events.
Live selection separately rechecks finalized boundaries and seat identities on
both configured readers. This narrow direct-V5 path cannot forgive old debt,
create weights, alter a canonical calculation, or turn a failed send into proof.
"""
import json
import os
import re
from pathlib import Path

from ..core.calculation_record import artifact, digest, encoded, verify as verify_calculation
from . import onboarding, state_files

SCHEMA = "noah-points-zero-allocation-predecessor/1"
STATUS = "verified_zero_allocation_not_published"
VERIFICATION = "retained_twin_replay_and_fresh_paired_chain_boundaries"
FIELDS = {"schema", "status", "day", "calculation_evidence", "predecessor_sha256",
          "successor_base_sha256", "observation", "verification"}
FIELD = "zero_predecessor_reference"


def require(value, reason):
    if not value:
        raise ValueError("zero-allocation predecessor: " + reason)


def validate_reference(reference, switch_day):
    require(type(reference) is dict and set(reference) == {"path", "sha256", "day"}, "reference fields")
    day = reference["day"]
    require(type(day) is int and day >= 0 and day == switch_day - 1, "reference day")
    require(reference["path"] == f"day-{day}.zero-allocation-predecessor.json", "reference path")
    require(type(reference["sha256"]) is str and re.fullmatch(r"[0-9a-f]{64}", reference["sha256"]), "reference digest")


def _base(document):
    return {k: v for k, v in document.items() if k != FIELD}


def _no_publication(root, day):
    # Even a failed/ambiguous marker is evidence to reconcile, never absence of a send.
    root = Path(root)
    for kind in ("submitted", "confirmed", "accounted"):
        require(not any(root.rglob(f"day-{day}.{kind}.json")), "day already has a publication/accounting disposition")
    require(not (root / "burn-transitions" / f"day-{day}").exists(), "day has a burn transition")
    # Later-day uncertain sends belong to the ordinary recovery reconciler.
    # Only a predecessor-day intent contradicts this retained disposition.
    paths = [root / name for name in ("starter-pending.json", "starter-intent.json")]
    paths.append(root.parent.parent / "ticket-14/state/publish-intent.json")
    for path in paths:
        if path.exists():
            try:
                intent = json.loads(path.read_bytes())
            except ValueError:
                # A later runtime's malformed intent is the reconciler's job;
                # first selection below refuses every intent regardless of shape.
                continue
            require(not isinstance(intent, dict) or intent.get("day") != day,
                    "predecessor has an unresolved publication intent")


def _calculation(root, document, reference, *, replay):
    from . import ema_policy
    from .engine import evaluate
    from .mode import source_mode
    from .run import agreed

    require(document.get("predecessor_mode") == onboarding.MODE, "only explicit direct V5 transitions qualify")
    parts = onboarding.v2_2_components(document)
    day = document["switch_day"] - 1
    _no_publication(root, day)
    canonical = json.loads(state_files.read_file(root, f"day-{day}.calculation.json", required=True))
    require(canonical.get("reference") == reference and canonical.get("day") == day, "canonical reference changed")
    manifest = verify_calculation(root, reference)
    mode, context, proof = source_mode(root, reference)
    expected = onboarding.manifest(ema_policy.manifest(parts["pricing"], context["netuid"]))
    require(mode == onboarding.MODE and context.get("points_policy") == expected, "predecessor calculation policy differs")
    require(manifest["day"] == day == context["day"] and manifest["height"] == context["height"], "calculation day/height")
    require(context.get("source_agreement") == "required_by_ingestion", "paired ingestion provenance missing")
    require(not any(k in context for k in ("starter_overlay", "report_gate", "burn_allocation")), "ordinary canonical calculation required")
    baseline = ema_policy.baseline(parts["pricing"])
    require(context["genesis_hash"] == baseline["migration"]["genesis"] == manifest["genesis_hash"]
            and context["netuid"] == baseline["lineages"]["netuid"] == manifest["netuid"]
            and context["ark_address"] == baseline["ark_address"]
            and context["designated_validator_hotkey"] == baseline["validator_hotkey"], "calculation chain/policy identity differs")
    fixture = artifact(root, manifest, "fixture")
    score = artifact(root, manifest, "agreed_score")
    require(fixture.get("pointsPricingBoundary") == ema_policy.fixture_boundary(parts["pricing"], context["netuid"]),
            "authenticated pricing boundary differs")
    # Reuse the runtime's authenticated frozen-lineage checks without creating
    # a runtime or touching any installed policy/history.
    from types import SimpleNamespace
    from .lineages import validate_document
    from .runtime import RuntimePolicy
    baselines = validate_document(baseline, netuid=context["netuid"])
    policy = SimpleNamespace(baselines=baselines, migration=baseline["migration"],
        frozen={key: row["input"] for key, row in baselines.items()},
        _empty_lineage=RuntimePolicy._empty_lineage, manifest_for_day=lambda day: expected)
    hotkeys = {int(k): v for k, v in context["scored_hotkeys"].items()}
    historical_fixture = {k: v for k, v in fixture.items()
                          if k not in ("pointsRules", "pointsExcludedUids", "pointsMigration")}
    RuntimePolicy.check_snapshot(policy, None, historical_fixture, hotkeys)
    require(fixture.get("pointsMigration") == RuntimePolicy.fixture_migration(policy, fixture, hotkeys),
            "authenticated migration balances differ")
    require(json.loads(state_files.read_file(root, f"day-{day}.fixture.json", required=True)) == fixture, "canonical fixture differs")
    canonical_score = json.loads(state_files.read_file(root, f"day-{day}.json", required=True))
    require(all(canonical_score.get(k) == v for k, v in score.items())
            and canonical_score.get("publishable_weights_u16") == manifest["publishable_weights_u16"], "canonical score differs")
    require(manifest.get("agreement") == "python_typescript_identical"
            and (agreed(fixture) if replay else evaluate(fixture)) == score, "retained score fails exact replay")
    rows = score.get("miners")
    require(type(rows) is list and rows and all(int(row["state"]["points"]) == 0 for row in rows), "nonempty zero-point roster required")
    _zero_eligibility(rows, onboarding.excluded(fixture))
    require(type(manifest.get("publishable_weights_u16")) is dict
            and all(type(v) is int and v == 0 for v in manifest["publishable_weights_u16"].values())
            and manifest["engine_weights_u16"] == score["weightsU16"]
            and not any(score["weightsU16"].values()), "nonzero allocation")
    require(fixture.get("pointsHotkeys") == context.get("scored_hotkeys")
            and fixture.get("pointsOwners") == context.get("scored_coldkeys")
            and context["scored_hotkeys"], "retained identity roster differs")
    return manifest, context


def _zero_eligibility(rows, excluded):
    # Zero base points alone do not exclude report or forecast bonus rewards.
    # Their common hard debt stop is the second uncovered day.
    participants = [row for row in rows if row["uid"] not in excluded]
    require(participants and all(int(row["state"]["missed"]) >= 2 for row in participants),
            "all non-owner participants must be in hard debt stop")


def verify_retained(root, document, *, replay=False):
    """Offline graph validation for backup/restart; no chain reads or writes."""
    onboarding.validate_v2_2_document(document)
    ref = document.get(FIELD)
    validate_reference(ref, document["switch_day"])
    raw = state_files.read_file(root, ref["path"], required=True)
    require(digest(raw) == ref["sha256"], "disposition bytes changed")
    record = json.loads(raw)
    require(type(record) is dict and set(record) == FIELDS, "disposition fields")
    require(record["schema"] == SCHEMA and record["status"] == STATUS
            and record["verification"] == VERIFICATION, "disposition identity")
    require(record["day"] == ref["day"] and type(record["day"]) is int
            and record["predecessor_sha256"] == document["predecessor_sha256"]
            and record["successor_base_sha256"] == digest(encoded(_base(document))), "disposition policy binding differs")
    observation = record["observation"]
    require(type(observation) is dict and set(observation) == {"block", "block_hash", "timestamp"}
            and all(type(observation[k]) is int and observation[k] >= 0 for k in ("block", "timestamp"))
            and type(observation["block_hash"]) is str and re.fullmatch(r"0x[0-9a-f]{64}", observation["block_hash"]), "observation fields")
    _, context = _calculation(root, document, record["calculation_evidence"], replay=replay)
    require(observation["block"] > context["to_block"] and observation["timestamp"] >= context["day_end_utc_unix"], "observation precedes closure")
    return record


def _owner_uids(seats, owners, owner):
    # LiveRunnerChain returns the decoded (coldkey, hotkey) pair. Match the
    # validator reader: either ownership relation excludes a registered seat.
    require(type(owner) is tuple and len(owner) == 2
            and all(type(value) is str and value for value in owner),
            "subnet owner must be a coldkey/hotkey pair")
    coldkey, hotkey = owner
    return {int(uid) for uid, seat in seats.items()
            if seat == hotkey or owners.get(seat) == coldkey}


def _live(adapter, document, context, observation=None, *, excluded):
    from ..chain.agreeing import AgreeingChain
    chain = adapter.runner_chain
    require(isinstance(chain, AgreeingChain), "genuine paired chain required")
    require(chain.genesis_hash() == context["genesis_hash"] and adapter.netuid == context["netuid"], "live chain identity differs")
    intent_path = Path(adapter._submitted_record_dir).parent.parent / "ticket-14/state/publish-intent.json"
    require(not intent_path.exists() and not intent_path.is_symlink(), "pending publication intent")
    require(adapter._publish_intent is not None and adapter._publish_intent.load() is None, "pending publication intent")
    for name in ("starter-pending.json", "starter-intent.json"):
        require(state_files.read_file(adapter._submitted_record_dir, name) is None, "pending starter publication")
    day = document["switch_day"] - 1
    head = chain.head_block()
    stamp = chain.block_timestamp(head)
    require((stamp - adapter.day_anchor_ts) // 86400 - 1 in (day, day + 1), "planned predecessor closed day differs")
    first, last = context["from_block"], context["to_block"]
    start, end = context["day_start_utc_unix"], context["day_end_utc_unix"]
    require(all(type(v) is int for v in (first, last, start, end, context["height"]))
            and 0 < first <= context["height"] <= last < head
            and start == adapter.day_anchor_ts + day * 86400 and end == start + 86400, "complete day bounds differ")
    require(chain.block_hash(first) == context["from_block_hash"]
            and chain.block_hash(last) == context["to_block_hash"], "historical finalized hash differs")
    require(chain.block_timestamp(first - 1) < start <= chain.block_timestamp(first)
            and chain.block_timestamp(last) < end <= chain.block_timestamp(last + 1), "actual UTC boundary differs")
    seats = {str(k): v for k, v in chain.seat_hotkeys(context["height"]).items()}
    require(seats == context["scored_hotkeys"], "fresh historical seat map differs")
    owners = chain.hotkey_owners(list(seats.values()), context["height"])
    require({uid: owners.get(hotkey) for uid, hotkey in seats.items()} == context["scored_coldkeys"],
            "fresh historical ownership differs")
    historical_owner = chain.subnet_owner(context["height"])
    require(_owner_uids(seats, owners, historical_owner) == excluded,
            "retained owner exclusions differ from chain")
    current_seats = chain.seat_hotkeys(head)
    current_owners = chain.hotkey_owners(list(current_seats.values()), head)
    current_owner = chain.subnet_owner(head)
    require(_owner_uids(current_seats, current_owners, current_owner) == excluded,
            "owner exclusions changed before selection")
    if observation is not None:
        require(head >= observation["block"] and chain.block_hash(observation["block"]) == observation["block_hash"]
                and chain.block_timestamp(observation["block"]) == observation["timestamp"], "preparation observation changed")
    return dict(block=head, block_hash=chain.block_hash(head), timestamp=stamp)


def verify(adapter, document, root):
    record = verify_retained(root, document, replay=True)
    manifest = verify_calculation(root, record["calculation_evidence"])
    _live(adapter, document, artifact(root, manifest, "context"), record["observation"],
          excluded=onboarding.excluded(artifact(root, manifest, "fixture")))
    return record


def prepare(adapter, document):
    """Return proof and bound policy; caller exclusively saves them after review."""
    require(FIELD not in document, "policy already has a zero disposition")
    onboarding.validate_v2_2_document(document)
    require(getattr(adapter, "scoring_mode", None) == onboarding.MODE, "preparation requires installed V5")
    root = adapter._submitted_record_dir
    require(state_files.read_file(root, "points-policy.json", required=True) == document["predecessor_json"].encode(), "installed predecessor bytes differ")
    day = document["switch_day"] - 1
    canonical = json.loads(state_files.read_file(root, f"day-{day}.calculation.json", required=True))
    reference = canonical["reference"]
    manifest, context = _calculation(root, document, reference, replay=True)
    observation = _live(adapter, document, context,
                        excluded=onboarding.excluded(artifact(root, manifest, "fixture")))
    record = dict(schema=SCHEMA, status=STATUS, day=day, calculation_evidence=reference,
                  predecessor_sha256=document["predecessor_sha256"], successor_base_sha256=digest(encoded(document)),
                  observation=observation, verification=VERIFICATION)
    policy = {**document, FIELD: dict(path=f"day-{day}.zero-allocation-predecessor.json", sha256=digest(encoded(record)), day=day)}
    onboarding.validate_v2_2_document(policy)
    return record, policy


def main(argv=None):
    """No wallet, signing, history ingestion, service changes, or canonical writes."""
    from ..chain.sources import QuietArgumentParser, connect_scrubbed, guard_endpoint_logging

    guard_endpoint_logging()
    from types import SimpleNamespace
    from ..chain.agreeing import AgreeingChain
    from ..chain.dayblocks import day_anchor
    from ..chain.live import LiveRunnerChain
    from ..chain.read_connection import ReadSubstrateInterface
    from ..core.settings import Settings, parse_env_file

    parser = QuietArgumentParser(description=__doc__)
    parser.add_argument("--env", required=True, type=Path)
    parser.add_argument("--policy", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    require(not args.output.exists(), "output already exists")
    mapping = parse_env_file(args.env.read_text())
    settings = Settings.from_mapping(mapping)
    from .. import secretscrub

    secretscrub.activate(settings)
    document = json.loads(args.policy.read_bytes())
    require(Path(settings.points_policy).read_bytes() == document["predecessor_json"].encode(), "configured predecessor bytes differ")
    endpoints = {"primary": settings.chain_endpoint, "secondary": settings.second_chain_endpoint}
    sources = {}
    try:
        for name, endpoint in endpoints.items():
            sources[name] = connect_scrubbed(
                lambda: LiveRunnerChain(ReadSubstrateInterface(url=endpoint),
                                        netuid=settings.netuid, endpoint=endpoint),
                endpoint, ValueError,
            )
        chain = AgreeingChain(sources, endpoints)
        root = Path(mapping["NOAH_RUNTIME_ROOT"])
        intent = root / "ticket-14/state/publish-intent.json"
        adapter = SimpleNamespace(runner_chain=chain, netuid=settings.netuid, scoring_mode=settings.scoring_mode,
                                  day_anchor_ts=(day_anchor(chain)//86400)*86400,
                                  _submitted_record_dir=root/"ticket-16/scores",
                                  _publish_intent=SimpleNamespace(load=lambda: json.loads(intent.read_bytes()) if intent.exists() else None))
        record, policy = prepare(adapter, document)
        # Exclusive writes: a collision leaves all existing bytes untouched.
        with state_files.directory(adapter._submitted_record_dir) as fd:
            name = policy[FIELD]["path"]
            out = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            with os.fdopen(out, "wb") as stream:
                stream.write(encoded(record)); stream.flush(); os.fsync(stream.fileno())
            os.fsync(fd)
        with args.output.open("xb") as stream:
            stream.write(encoded(policy)); stream.flush(); os.fsync(stream.fileno())
        print(json.dumps(dict(status="prepared_not_activated", disposition=policy[FIELD], policy_sha256=digest(encoded(policy)), verification=VERIFICATION)))
    finally:
        for source in sources.values():
            source.close()


if __name__ == "__main__":
    main()
