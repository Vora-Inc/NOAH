"""CLI diagnostics must not expose synthetic RPC credentials; no network calls."""
import os
from pathlib import Path
import subprocess
import sys

import pytest

SYNTHETIC_MARKER = "SYNTHETIC_ZERO_GATE_SECRET_87391"
SCRIPT = r"""
import json, logging, sys, types
from pathlib import Path
from types import SimpleNamespace
root = Path(sys.argv[1])
kind, token = sys.argv[2:]
url = 'wss://user:' + token + '@rpc.invalid/private/' + token + '?api_key=' + token
logging.basicConfig(level=logging.DEBUG)
def connection(*, url):
    logging.getLogger('async_substrate_interface').warning('connecting %s', url)
    if kind == 'connection':
        raise RuntimeError('connection failed: ' + url)
    return None
class Client:
    def close(self):
        if kind == 'cleanup':
            raise RuntimeError('cleanup failed: ' + url)
def client(*a, **kw):
    if kind == 'client':
        raise RuntimeError('client failed: ' + url)
    return Client()
live = types.ModuleType('noah.chain.live')
live.LiveRunnerChain = client
sys.modules[live.__name__] = live
read = types.ModuleType('noah.chain.read_connection')
read.ReadSubstrateInterface = connection
sys.modules[read.__name__] = read
settings = types.ModuleType('noah.core.settings')
settings.SettingsError = ValueError
settings.Settings = SimpleNamespace(from_mapping=lambda mapping: SimpleNamespace(
    points_policy=str(root/'predecessor'), chain_endpoint=url,
    second_chain_endpoint='wss://second.invalid', netuid=2, scoring_mode='points-204040-v5'))
settings.parse_env_file = lambda text: {'NOAH_RUNTIME_ROOT':str(root)}
sys.modules[settings.__name__] = settings
(root/'predecessor').write_text('{}')
(root/'policy').write_text(json.dumps({'predecessor_json':'{}'}))
(root/'env').write_text('')
from noah.points.zero_predecessor import main
from noah.points import zero_predecessor
from noah.chain import dayblocks
dayblocks.day_anchor = lambda chain: 0
def prepare(*a):
    logging.getLogger('synthetic.application').warning('endpoint token %s', token)
    raise RuntimeError('preparation failed: ' + token)
zero_predecessor.prepare = prepare
args = ['--env',str(root/'env'),'--policy',str(root/'policy'),'--output',str(root/'output')]
if kind == 'argument':
    args += ['--mistyped-endpoint', url]
main(args)
"""


@pytest.mark.parametrize("kind", ["argument", "connection", "client", "preparation", "cleanup"])
def test_cli_failure_never_echoes_endpoint_credentials(tmp_path, kind):
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[3]))
    result = subprocess.run([sys.executable, "-c", SCRIPT, str(tmp_path), kind, SYNTHETIC_MARKER],
                            env=env, capture_output=True, text=True)
    assert result.returncode == (2 if kind == "argument" else 1)
    assert ("arguments" if kind == "argument" else kind + " failed") in result.stderr
    assert SYNTHETIC_MARKER not in result.stdout + result.stderr
    assert "user:" not in result.stdout + result.stderr
    assert not (tmp_path/"output").exists()
