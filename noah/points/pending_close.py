"""Operator-approved completion of one exact, still-unpublished report close.

This is opt-in for one request and executable. It cannot renew an epoch refresh,
change the frozen calculation, waive report replay, or authorize an unknown send.
The extra window ends at the next UTC boundary, independently of restarts.
The historical mode records a new post-deadline authorization explicitly; it
does not assert that its request was frozen before the original deadline.
"""
from pathlib import Path
import re

from ..core.calculation_record import artifact, digest, encoded, source_identity, verify
from ..core.publish_intent import PublicationStatusUnknown

AUTHORIZATION = Path('/etc/noah-validator/pending-close.json')
SCHEMA = 'noah-pending-report-close/1'
HISTORICAL_SCHEMA = 'noah-reviewed-historical-report-close/1'
FIELDS = {'schema', 'day', 'netuid', 'genesis_hash', 'request_sha256', 'source',
          'executable_sha256', 'expires_at', 'approval'}
HISTORICAL_FIELDS = FIELDS | {'authorized_at', 'historical_evaluation'}
SHA = re.compile(r'[0-9a-f]{64}')
SECONDS = 86400


def require(ok, reason):
    if not ok:
        raise PublicationStatusUnknown('pending report close: ' + reason)


def _authorization():
    from ..core.report_source_handoff import read_bytes
    from ..reports.adjudication_contract import strict_json
    try:
        raw = read_bytes(AUTHORIZATION, protected=True)
    except FileNotFoundError:
        return None
    value = strict_json(raw)
    require(type(value) is dict, 'authorization fields differ')
    historical = value.get('schema') == HISTORICAL_SCHEMA
    require((historical and set(value) == HISTORICAL_FIELDS)
            or (value.get('schema') == SCHEMA and set(value) == FIELDS),
            'authorization fields differ')
    require(encoded(value) == raw, 'authorization is not canonical')
    require(all(type(value[k]) is int and value[k] >= 0
                for k in ('day', 'netuid', 'expires_at')), 'authorization numbers differ')
    require(all(type(value[k]) is str and SHA.fullmatch(value[k])
                for k in ('request_sha256', 'executable_sha256')), 'authorization digest differs')
    require(type(value['approval']) is str and 1 <= len(value['approval']) <= 256
            and all(32 <= ord(c) < 127 for c in value['approval']), 'approval reference missing')
    require(value['executable_sha256'] == source_identity()['source_sha256'],
            'authorization selects another executable')
    if historical:
        from ..reports.adjudication_contract import _block
        try:
            _block(value['authorized_at'], 'late authority', timestamp=True)
            _block(value['historical_evaluation'], 'historical evaluation', timestamp=True)
        except (ValueError, TypeError, KeyError) as error:
            raise PublicationStatusUnknown('pending report close: invalid historical authority boundary') from error
    return value


def _historical_authority(adapter, authorization, request, due, expiry, now):
    """Explicitly late creation, never a claim of an earlier frozen request.

    The only selectable evaluation is the last canonical block before the
    original deadline. Both it and the later authority block are read through
    the adapter's normal agreeing chain; report collection still reconstructs
    its own finalized ancestry and all required round evidence.
    """
    selected = authorization['historical_evaluation']
    granted = authorization['authorized_at']
    require(request['evaluation'] == selected, 'historical request anchor differs')
    require(due * 1000 <= granted['timestamp_ms'] < expiry * 1000
            and granted['timestamp_ms'] <= now * 1000
            and selected['block_number'] < granted['block_number'],
            'historical authority is not a genuine post-deadline grant')
    chain = adapter.runner_chain
    require(granted['block_number'] <= chain.head_block(),
            'historical authority is not finalized')
    for boundary in (selected, granted):
        number = boundary['block_number']
        require(chain.block_hash(number) == '0x' + boundary['block_hash']
                and chain.block_timestamp_ms(number) == boundary['timestamp_ms'],
                'historical authority differs from finalized chain')
    require(chain.block_timestamp_ms(selected['block_number'] + 1) >= due * 1000,
            'historical evaluation is not the final original-window block')


def _bound_request(adapter, reference, now):
    """Authorize waiting/collection only; this does not authorize a send."""
    authorization = _authorization()
    if authorization is None:
        return None
    manifest = verify(adapter._submitted_record_dir, reference)
    day = manifest['day']
    if authorization['day'] != day:
        return None
    require(type(now) is int and now >= 0, 'finalized clock missing')
    due = adapter.day_anchor_ts + (day + 2) * SECONDS
    expiry = due + SECONDS
    require(authorization['expires_at'] == expiry, 'restart cannot move deadline')
    if not due <= now < expiry:
        return None
    from .onboarding import V2_3_MODE
    require(adapter.publish_mode == 'direct' and adapter.scoring_mode == V2_3_MODE,
            'unsupported publication route or scoring mode')
    root = Path(adapter._submitted_record_dir)
    for d in (day, day + 1):
        require(not any((root / f'day-{d}.{kind}.json').exists()
                        or (root / f'day-{d}.{kind}.json').is_symlink()
                        for kind in ('submitted', 'confirmed', 'accounted')),
                'day already has a disposition or successor')
    from ..core.report_source_handoff import read_bytes, raw_pair
    from ..reports.adjudication_contract import strict_json, validate_request
    raw = read_bytes(root / 'report-state' / f'day-{day}.request.json')
    require(digest(raw) == authorization['request_sha256'], 'frozen request changed')
    request = strict_json(raw)
    validate_request(request)
    source = request['calculation']['reference']
    require(source == authorization['source'], 'frozen source changed')
    original, context, _new, _financial = raw_pair(root, reference, source)
    require(request['eval_day'] == day == original['day']
            and request['day_anchor_ts'] == adapter.day_anchor_ts
            and request['mining_netuid'] == adapter.netuid == authorization['netuid']
            and '0x' + request['genesis_hash'] == original['genesis_hash']
            == authorization['genesis_hash'], 'request chain or day changed')
    historical = authorization['schema'] == HISTORICAL_SCHEMA
    require((adapter.day_anchor_ts + (day + 1) * SECONDS) * 1000
            <= request['evaluation']['timestamp_ms'] < due * 1000,
            ('historical evaluation is outside the original publication window'
             if historical else 'evaluation was not frozen in the original publication window'))
    if historical:
        _historical_authority(adapter, authorization, request, due, expiry, now)
    require(request['calculation']['fixture_sha256']
            == original['artifacts']['fixture']['sha256'], 'financial fixture changed')
    expected = (adapter.points_policy.manifest_for_day(day)
                if getattr(adapter.points_policy, 'v6', False) else adapter.points_policy.manifest)
    require(context.get('points_policy') == expected
            and context.get('ark_address') == adapter.ark_coldkey
            and context.get('designated_validator_hotkey') == adapter.designated_validator_hotkey
            and context.get('validator_hotkey') == adapter.wallet_hotkey.ss58_address
            and context.get('publisher_uid') == adapter.uid,
            'financial policy or publisher identity changed')
    return request, expiry


def may_complete(adapter, reference, now):
    """Keep this exact pending day ahead of its successor, without sending."""
    if _bound_request(adapter, reference, now) is None:
        return False
    require(adapter._publish_intent is not None and adapter._publish_intent.load() is None,
            'unresolved publication intent')
    if adapter._publish_hold is not None:
        adapter._publish_hold.raise_if_held()
    return True


def authorize_report(adapter, reference, now):
    """Only a fully reconstructed R1 can use the narrowly approved extra window."""
    # Do not run an additional full replay on installations without an opt-in.
    authorization = _authorization()
    if authorization is None:
        return None
    root = adapter._submitted_record_dir
    manifest = verify(root, reference)
    if manifest['day'] != authorization['day']:
        return None
    context = artifact(root, manifest, 'context')
    if 'registration_refresh' in context:
        return None  # Initial daily publication only; never a refresh/repair.
    if 'burn_allocation' in context:
        from ..core.burn_publication import report_subject
        reference, _ = report_subject(root, reference,
                                     {int(k): v for k, v in manifest['publishable_weights_u16'].items()})
    from ..core.report_publication import verify_report
    proof = verify_report(root, reference)
    if proof is None:
        return None
    require(_authorization() == authorization, 'authorization changed during report replay')
    bound = _bound_request(adapter, proof['source'], now)
    if bound is None:
        return None
    request, expiry = bound
    require(proof['request'] == request, 'report does not reconstruct the frozen request')
    # Full reconstruction can take minutes. The caller's pre-replay timestamp
    # cannot authorize a transport after the fixed window has elapsed.
    head = adapter.runner_chain.head_block()
    observed = adapter.runner_chain.block_timestamp(head)
    require(type(observed) is int and now <= observed < expiry,
            'finalized clock changed or close expired during report replay')
    require(_authorization() == authorization, 'authorization changed before send')
    return expiry
