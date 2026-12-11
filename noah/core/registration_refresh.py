"""Proof of an epoch refresh that preserves the effective current chain weights.

Only an already confirmed ordinary daily allocation may be projected. Reassigned
UIDs lose their old weight; surviving weights must already equal the chain row.
No score, daily receipt, policy or unknown-send marker is replaced.
"""
import json
from pathlib import Path

from .calculation_record import artifact, digest, retain, verify as verify_calculation
from .publish import _validated_vector
from .publish_intent import PublicationStatusUnknown
from .rescale import predict_stored

FIELD = "registration_refresh"
SCHEMA = "noah-registration-refresh/1"


def require(condition):
    if not condition:
        raise PublicationStatusUnknown("registration refresh proof or current allocation differs")


def nonzero(vector):
    return {int(k): v for k, v in vector.items() if v}


def _daily(directory, day):
    from ..points.state_files import read_file
    require(type(day) is int and day >= 0)
    raw = read_file(directory, f"day-{day}.submitted.json", required=True)
    return raw, json.loads(raw)


def _projection(source, removed, consensus):
    uids, values = _validated_vector(source)
    require(all(type(uid) is int and 0 <= uid < 65536 for uid in uids))
    require(consensus in ("Yuma", "Null") and bool(values))
    stored = values if consensus == "Null" else predict_stored(values).stored
    original = dict(zip(uids, stored))
    projected = {uid: (0 if uid in removed else value) for uid, value in original.items()}
    # With max=65535 both supported runtime transforms are identity functions.
    # Losing the maximum must not silently renormalize other recipients.
    require(max(projected.values(), default=0) == 65535)
    return original, projected


def verify(directory, reference, vector=None):
    """Validate the immutable derivation, independently of current chain state."""
    manifest = verify_calculation(directory, reference)
    context = artifact(directory, manifest, "context")
    proof = context.get(FIELD)
    if proof is None:
        return None
    require(type(reference) is dict and set(reference) == {
        "path", "sha256", "day", "genesis_hash", "candidate_sha256"}
        and reference["day"] == manifest["day"]
        and reference["genesis_hash"] == manifest["genesis_hash"]
        and reference["candidate_sha256"] == context.get("candidate", {}).get("source_sha256"))
    require(type(proof) is dict and set(proof) == {
        "schema", "source", "daily_sha256", "consensus", "removed_uids",
        "observed_block", "observed_hash", "publication_state",
    } and proof["schema"] == SCHEMA)
    parent = verify_calculation(directory, proof["source"])
    parent_context = artifact(directory, parent, "context")
    require(FIELD not in parent_context and "starter_overlay" not in parent_context)
    require(context == {**parent_context, FIELD: proof})
    raw, daily = _daily(directory, parent["day"])
    marker = daily.get("direct_intent", {})
    require(digest(raw) == proof["daily_sha256"]
            and marker.get("calculation_evidence") == daily.get("calculation_evidence") == proof["source"]
            and marker.get("refresh_epoch") is None and marker.get("successor_kind") is None
            and marker.get("vector") == daily.get("submitted_weights_u16") == parent["publishable_weights_u16"]
            and marker.get("day") == daily.get("day") == parent["day"]
            and marker.get("height") == daily.get("height") == parent["height"]
            and marker.get("netuid") == daily.get("netuid") == parent["netuid"]
            and daily.get("publish_mode") == marker.get("mode") == "direct"
            and isinstance(marker.get("result"), dict)
            and all(daily.get(k) == marker["result"].get(k)
                    for k in ("block", "block_hash", "extrinsic_index")))
    removed = proof["removed_uids"]
    require(type(removed) is list and bool(removed)
            and all(type(uid) is int and 0 <= uid < 65536 for uid in removed)
            and removed == sorted(set(removed))
            and type(proof["observed_block"]) is int and proof["observed_block"] >= parent_context["to_block"]
            and isinstance(proof["observed_hash"], str) and bool(proof["observed_hash"]))
    source = {int(uid): weight for uid, weight in parent["publishable_weights_u16"].items()}
    original, projected = _projection(source, set(removed), proof["consensus"])
    readback = daily.get("applied_weights_readback", {})
    require(readback.get("confirmed") is True
            and all(readback.get(k) == daily.get(k) for k in ("block", "block_hash", "extrinsic_index", "uid", "netuid"))
            and readback.get("consensus") == proof["consensus"]
            and {int(k): v for k, v in readback.get("weights", {}).items()} == original)
    state = proof["publication_state"]
    require(type(state) is dict and set(state) == {"weights", "last_update"}
            and type(state["last_update"]) is int and state["last_update"] > 0
            and isinstance(state["weights"], list))
    pairs = state["weights"]
    require(all(isinstance(p, (list, tuple)) and len(p) == 2
                and all(type(v) is int and 0 <= v <= 65535 for v in p) for p in pairs)
            and len({p[0] for p in pairs}) == len(pairs)
            and nonzero(dict(pairs)) == nonzero(projected))
    expected = {**parent, "artifacts": manifest["artifacts"],
                "publishable_weights_u16": {str(uid): weight for uid, weight in projected.items()},
                "changed_uids": sorted(uid for uid in set(map(int, parent["engine_weights_u16"])) | set(projected)
                                       if parent["engine_weights_u16"].get(str(uid), 0) != projected.get(uid, 0))}
    require(manifest == expected and all(manifest["artifacts"][k] == parent["artifacts"][k]
                                       for k in ("fixture", "agreed_score")))
    if vector is not None:
        _validated_vector(vector)
        require(vector == projected)
    return dict(proof=proof, parent=parent, context=parent_context, marker=marker,
                daily=daily, source_vector=source, vector=projected, source=proof["source"])


def unwrap(directory, reference, vector):
    value = verify(directory, reference, vector)
    return (value["source"], value["source_vector"]) if value is not None else (reference, vector)


def check_live(adapter, reference, vector, *, refresh):
    """Recheck the derivation and unchanged applied allocation before every send."""
    value = verify(adapter._submitted_record_dir, reference, vector)
    if value is None:
        return
    from ..points.onboarding import no_pool_mode
    from .direct import reconcile
    from .epoch_work import confirmed_refresh_block
    from .report_source_handoff import refresh_attempt
    require(no_pool_mode(adapter) and getattr(adapter, "burn_allocation_bps", 0) == 0)
    require(type(refresh) is dict and set(refresh) == {"day", "height", "epoch"}
            and all(type(v) is int for v in refresh.values())
            and refresh["day"] == value["parent"]["day"]
            and refresh["height"] == value["parent"]["height"])
    pending = adapter._publish_intent.load()
    if pending is not None:
        require(refresh_attempt(adapter) == refresh
                and pending.get("calculation_evidence") == reference
                and pending.get("vector") == {str(k): v for k, v in vector.items()})
    adapter._check_direct_identity(value["marker"])
    chain = adapter.runner_chain
    head = chain.head_block()
    proof, context = value["proof"], value["context"]
    require(chain.genesis_hash() == value["parent"]["genesis_hash"]
            and value["parent"]["netuid"] == adapter.netuid
            and chain.block_hash(context["to_block"]) == context["to_block_hash"]
            and context.get("ark_address") == adapter.ark_coldkey
            and context.get("designated_validator_hotkey") == adapter.designated_validator_hotkey
            and context.get("scoring_dials") == adapter.dials
            and context.get("day_start_utc_unix") == adapter.day_anchor_ts + refresh["day"] * 86400
            and head >= proof["observed_block"]
            and chain.block_hash(proof["observed_block"]) == proof["observed_hash"]
            and (chain.block_timestamp(head) - adapter.day_anchor_ts) // 86400 - 1 == refresh["day"]
            and adapter.reader._query("LastEpochBlock", [adapter.netuid], block=head) == refresh["epoch"])
    old = chain.seat_hotkeys(context["to_block"])
    def removed(at):
        live = chain.seat_hotkeys(at)
        return sorted(uid for uid, hotkey in old.items() if live.get(uid) != hotkey)
    require(removed(proof["observed_block"]) == removed(head) == proof["removed_uids"]
            and adapter.uid not in proof["removed_uids"]
            and not set(nonzero(vector)).intersection(adapter.owner_uids()))
    mecid = getattr(adapter.publisher, "mecid", 0)
    observed = chain.publication_state(adapter.netuid, adapter.uid, proof["observed_block"], mecid)
    current = chain.publication_state(adapter.netuid, adapter.uid, head, mecid)
    require(observed == current == proof["publication_state"])
    evidence = reconcile(adapter.reader, value["marker"], finalized_chain=chain)
    require(evidence["consensus"] == proof["consensus"]
            and {int(k): v for k, v in evidence["weights"].items()}
                == {int(k): v for k, v in value["daily"]["applied_weights_readback"]["weights"].items()})
    require(current["last_update"] == evidence["block"]
            or confirmed_refresh_block(adapter, current["last_update"], refresh["day"] + 1))


def create(adapter, source, removed, *, epoch, head):
    """Retain a noncanonical child; the original calculation/receipt stay intact."""
    from ..points.onboarding import no_pool_mode
    require(no_pool_mode(adapter) and getattr(adapter, "burn_allocation_bps", 0) == 0)
    root = adapter._submitted_record_dir
    parent = verify_calculation(root, source)
    context = artifact(root, parent, "context")
    require(FIELD not in context and "starter_overlay" not in context)
    raw, daily = _daily(root, parent["day"])
    consensus = daily["applied_weights_readback"]["consensus"]
    original = {int(k): v for k, v in parent["publishable_weights_u16"].items()}
    _, vector = _projection(original, set(removed), consensus)
    proof = dict(schema=SCHEMA, source=source, daily_sha256=digest(raw), consensus=consensus,
                 removed_uids=sorted(removed), observed_block=head,
                 observed_hash=adapter.runner_chain.block_hash(head),
                 publication_state=adapter.runner_chain.publication_state(
                     adapter.netuid, adapter.uid, head, getattr(adapter.publisher, "mecid", 0)))
    reference = retain(root, fixture=artifact(root, parent, "fixture"),
                       agreed_text=(Path(root) / parent["artifacts"]["agreed_score"]["path"]).read_text(),
                       vector=vector, context={**context, FIELD: proof}, canonical_day=False)
    refresh = dict(day=parent["day"], height=parent["height"], epoch=epoch)
    check_live(adapter, reference, vector, refresh=refresh)
    return reference, vector
