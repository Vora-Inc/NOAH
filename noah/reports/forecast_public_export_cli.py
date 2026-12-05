"""Offline command for the public forecast feed. No endpoint, key or upload.

The dispatcher owns parsing and printing: call ``add_arguments(parser)``, then
emit ``execute(args)``. All work runs with process-local network access
blocked, the same guard as the report export command. The command writes the
dated file and ``latest.json`` into ``--out`` and stops. Publishing those
files anywhere is a separate, separately authorized step.
"""
from pathlib import Path

from . import forecast_public_export as export
from .public_export_cli import _offline


def add_arguments(parser):
    parser.add_argument('--state', type=Path, required=True,
                        help='private validator record directory that holds forecast-state/')
    parser.add_argument('--roster', type=Path, required=True,
                        help='private JSON list of {"uid", "hotkey", "eligible"} for the scoring day')
    parser.add_argument('--spec-version', type=int, required=True, help='runtime spec version shown in the feed')
    parser.add_argument('--generated-at', required=True,
                        help='explicit UTC timestamp YYYY-MM-DDTHH:MM:SSZ; reuse it for a retry')
    parser.add_argument('--out', type=Path, required=True, help='local public JSON directory; does not upload')
    return parser


def _inside(path, parent):
    return path == parent or parent in path.parents


def execute(args):
    state, out, roster = Path(args.state), Path(args.out), Path(args.roster)
    export._require(not out.is_symlink() and not state.is_symlink(), 'state or output symlink')
    state, out, roster = state.resolve(), out.resolve(), roster.resolve()
    export._require(not _inside(out, state) and not _inside(state, out),
                    'public output and private state must be separate trees')
    export._require(not _inside(roster, out), 'private roster inside public output')
    with _offline():
        result = export.export_feed(state, roster=export.load_roster(roster),
                                    spec_version=args.spec_version, generated_at=args.generated_at)
        written = export.write_feed(out, result)
    return {'schema': 'noah.forecast-public-export-result/1', 'status': 'PREPARED',
            'feed_schema': export.FEED_SCHEMA, 'feed_sha256': result['sha256'],
            'feed_bytes': len(result['json_bytes']), **written,
            'rounds': len(result['feed']['rounds']),
            'leaderboard_entries': len(result['feed']['leaderboard']['entries']),
            'publication_performed': False}
