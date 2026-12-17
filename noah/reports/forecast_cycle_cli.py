"""``noah-validator reports forecast-cycle``: one read-only forecast collection cycle.

Started by the validator loop when the forecast lane is on, or by hand in a
rehearsal. It opens one read-only chain session, runs ``forecast_cycle.run_cycle``
and prints the cycle status. It verifies a published round document against a
public key given on the command line. It takes no key file, signs nothing and
submits nothing.

The endpoint may carry an access key, so it is never an argument: it comes from
the file named by ``--endpoint-file`` or from the ``NOAH_FORECAST_CYCLE_ENDPOINT``
environment variable, and it is never printed.
"""
from argparse import Namespace
import os
from pathlib import Path

from . import forecast_cycle as cycle

ENDPOINT_ENV = "NOAH_FORECAST_CYCLE_ENDPOINT"
INVOCATION_ENV = "NOAH_FORECAST_CYCLE_INVOCATION"


def add_arguments(parser):
    parser.add_argument('--state', type=Path, required=True,
                        help='private validator record directory that holds forecast-state/')
    parser.add_argument('--netuid', type=int, required=True, help='the mining subnet')
    parser.add_argument('--endpoint-file', type=Path,
                        help=f'file holding the archive endpoint URL; otherwise {ENDPOINT_ENV} is read')
    parser.add_argument('--documents', type=Path,
                        help='directory where signed round documents <YYYY-MM-DD>.json are delivered')
    parser.add_argument('--signer', help='trusted round-document public key, 64 lowercase hex; verification only')
    parser.add_argument('--deadline-seconds', type=int, default=cycle.DEFAULT_DEADLINE_SECONDS)
    return parser


def _refuse(condition, message):
    if not condition:
        raise ValueError('forecast cycle: ' + message)


def endpoint_from(args, environ=None):
    environ = os.environ if environ is None else environ
    if args.endpoint_file is not None:
        source = Path(args.endpoint_file)
        _refuse(source.is_absolute() and source.is_file() and not source.is_symlink()
                and source.stat().st_size <= 4096, 'endpoint file')
        value = source.read_text(encoding='utf-8').strip()
    else:
        value = environ.get(ENDPOINT_ENV, '').strip()
    _refuse(value.startswith(('ws://', 'wss://', 'http://', 'https://')) and '\n' not in value,
            'no usable endpoint was supplied')
    return value


def execute(args, *, connect=None, environ=None):
    state = Path(args.state)
    _refuse(state.is_absolute() and state.is_dir() and not state.is_symlink(), 'state directory')
    _refuse((args.documents is None) == (args.signer is None), '--documents and --signer go together')
    if args.documents is not None:
        _refuse(Path(args.documents).is_absolute(), 'documents directory must be absolute')
    _refuse(type(args.deadline_seconds) is int and 1 <= args.deadline_seconds <= 3_600, 'deadline seconds')
    endpoint = endpoint_from(args, environ)
    if connect is None:
        from .backing.sdk_client import live_sdk

        def connect(url):
            return live_sdk(url, auto_discover=False)
    from .forecast_archive import SubstrateArchiveSource
    sessions = []

    def close_all():
        for session in sessions:
            close = getattr(session, 'close', None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass

    def open_session():
        # A new session from the same constructor; a timed-out one is closed by
        # the SDK itself and refuses every later request.
        close_all()
        session = connect(endpoint)
        sessions.append(session)
        session.init_runtime()
        return session

    try:
        source = SubstrateArchiveSource(open_session(), mining_netuid=args.netuid, reopen=open_session)
        return cycle.run_cycle(state, source, mining_netuid=args.netuid, documents=args.documents,
                               trusted_public_key=args.signer, deadline_seconds=args.deadline_seconds)
    finally:
        close_all()


def scheduled_invocation(environ):
    """Decode the bounded validator handoff before opening any file or connection."""
    from .adjudication_contract import _strict_json

    raw = environ.get(INVOCATION_ENV, "").encode()
    values = _strict_json(raw, 16_384, "forecast cycle invocation")
    required = {"state", "netuid", "deadline_seconds", "endpoint_file", "documents", "signer"}
    _refuse(type(values) is dict and values.keys() == required, "invalid invocation fields")
    _refuse(type(values["state"]) is str and type(values["netuid"]) is int
            and 1 <= values["netuid"] <= 65535, "invalid invocation state or subnet")
    _refuse(all(values[key] is None or type(values[key]) is str
                for key in ("endpoint_file", "documents", "signer")), "invalid invocation option")
    return Namespace(**values)


if __name__ == "__main__":
    try:
        execute(scheduled_invocation(os.environ))
    except (OSError, ValueError):
        # The validator records the exit. Do not print paths or RPC credentials.
        raise SystemExit(1) from None
