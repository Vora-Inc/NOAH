"""Use the dedicated assignment signer for one immutable forecast round per day."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import time

from .calculation_record import encoded
from .report_publication import require, run_worker
from .weekly_runtime import signing_pair
from ..reports.assignments import snapshot_target_ms
from ..reports.forecast_cycle import document_path, load_publication, retain_publication
from ..reports.forecast_round_doc import attach_signature, signature_payload, unsigned_publication, verify_publication
from ..reports.forecast_state import DOCUMENTS

RETRY_SECONDS = 300
REWARD_WARMUP_DAYS = 14


def configure(adapter, template):
    key = template["assignment_signer_public_key"]
    transition = getattr(adapter, "_report_forecast_transition", None)
    require(transition is not None and transition["day_anchor_ts"] == template["day_anchor_ts"]
            and transition["effective_day"] - REWARD_WARMUP_DAYS >= template["effective_day"],
            "forecast publication needs the prospective reward transition and its UTC calendar")
    first_round = datetime.fromtimestamp(
        transition["day_anchor_ts"] + (transition["effective_day"] - REWARD_WARMUP_DAYS) * 86400,
        timezone.utc).date().isoformat()
    root = Path(adapter._submitted_record_dir)
    documents = root / DOCUMENTS
    require(documents.is_absolute() and documents.resolve() == documents, "forecast document directory aliases")
    adapter._forecast_round_publication = {
        "template": template, "first_round": first_round, "pending": None, "executor": None, "next": 0, "completed": None,
    }
    adapter._forecast_cycle.update(signer=key, documents=str(documents))


def _read(invocation):
    with tempfile.TemporaryDirectory(prefix="noah-forecast-round-") as directory:
        path = Path(directory) / "invocation.json"
        path.write_bytes(encoded(invocation))
        path.chmod(0o600)
        return run_worker("forecast-round", "--invocation", path)


def _check_document(document, template, day):
    require(document["round_date"] == day and document["genesis_hash"] == template["genesis_hash"]
            and document["mining_netuid"] == template["mining_netuid"]
            and document["block_timestamp_ms"] >= snapshot_target_ms(template, day),
            "forecast round identity differs from assignment authority")


def tick(adapter, *, instant=None, clock=time.monotonic):
    """Poll a bounded unsigned read. The key never leaves the existing process."""
    state = adapter._forecast_round_publication
    template = state["template"]
    trusted = template["assignment_signer_public_key"]
    instant = datetime.now(timezone.utc) if instant is None else instant
    day = instant.date().isoformat()
    if (day < state["first_round"] or state["completed"] == day
            or instant.timestamp() * 1000 < snapshot_target_ms(template, day)):
        return

    root = Path(adapter._submitted_record_dir)
    path = document_path(root, day)
    require(path.parent.resolve() == path.parent, "forecast document directory aliases")
    now = clock()
    if state["pending"] is None:
        if now < state["next"]:
            return
        state["next"] = now + RETRY_SECONDS
        retained = load_publication(root, day)
        if retained is not None:
            _check_document(verify_publication(retained, trusted_public_key=trusted), template, day)
            state["completed"] = day
            return
        endpoints = list(adapter.runner_chain.endpoints.values())
        require(len(endpoints) == 2, "forecast round publication requires paired chain readers")
        if state["executor"] is None:
            state["executor"] = ThreadPoolExecutor(max_workers=1)
        request = {"template": template, "day": day, "endpoints": endpoints}
        state["pending"] = (day, state["executor"].submit(_read, request))
        return

    submitted_day, future = state["pending"]
    if not future.done():
        return
    state["pending"] = None
    if submitted_day != day:
        return
    document = future.result()
    _check_document(document, template, day)
    # No signature is created when another writer has already completed the day.
    retained = load_publication(root, day)
    if retained is not None:
        require(verify_publication(retained, trusted_public_key=trusted) == document,
                "forecast round conflicts with retained publication")
    else:
        import sr25519

        unsigned = unsigned_publication(document, trusted_public_key=trusted)
        pair = signing_pair(adapter.weekly_assignment_signing_key_file, trusted)
        signature = sr25519.sign(pair, signature_payload(unsigned)).hex()
        publication = attach_signature(unsigned, signature, trusted_public_key=trusted)
        retain_publication(root, publication)
    state["completed"] = day
