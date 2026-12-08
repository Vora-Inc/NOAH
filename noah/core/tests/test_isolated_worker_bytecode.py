"""Real isolated child processes must not mutate writable installation caches."""
import hashlib
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
from types import SimpleNamespace
import venv

import pytest

from noah.core import report_publication
from noah.reports import dispatch


def inventory(root):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob('*') if p.is_file()}


@pytest.fixture(scope='module')
def installed(tmp_path_factory):
    root = tmp_path_factory.mktemp('writable-report-install')
    source = root / 'source'
    original = Path(__file__).resolve().parents[2]
    shutil.copytree(original, source / 'noah', ignore=shutil.ignore_patterns('__pycache__', '*.pyc', 'tests'))
    environment = root / 'venv'
    venv.EnvBuilder(with_pip=False).create(environment)
    python = environment / 'bin/python'
    sites = list((environment / 'lib').glob('python*/site-packages'))
    assert len(sites) == 1
    dependencies = [p for p in sys.path if p.endswith('site-packages') and Path(p).is_dir()]
    (sites[0] / 'noah-source.pth').write_text('\n'.join([str(source), *dependencies]) + '\n')
    caches = root / 'installation-caches'
    caches.mkdir()
    # Redirect both source AND real stdlib caches into a writable test-only tree.
    # -X is explicit because -I correctly ignores environment-based cache settings.
    worker = root / 'report-python'
    worker.write_text('#!/bin/sh\nexec ' + shlex.quote(str(python)) + ' -X ' +
                      shlex.quote('pycache_prefix=' + str(caches)) + ' "$@"\n')
    worker.chmod(0o755)
    return SimpleNamespace(root=root, source=source, caches=caches, worker=worker)


def test_control_proves_isolation_ignores_environment_and_writes_both_caches(installed):
    result = subprocess.run([str(installed.worker), '-I', '-c',
        'import sys, fractions, noah.reports.dispatch; print(int(sys.dont_write_bytecode))'],
        env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'}, capture_output=True, text=True, check=True)
    assert result.stdout.strip() == '0'
    files = list(installed.caches.rglob('*.pyc'))
    assert any('fractions.' in p.name for p in files)
    assert any('dispatch.' in p.name for p in files)
    # Leave existing caches present: the fixed paths must neither add nor replace them.


@pytest.mark.parametrize('entry', ['publication', 'dispatch'])
def test_real_isolated_entry_preserves_source_and_stdlib_cache_inventory(installed, monkeypatch, entry):
    before = inventory(installed.caches)
    source_before = inventory(installed.source)
    monkeypatch.setenv('PYTHONDONTWRITEBYTECODE', '1')
    if entry == 'publication':
        monkeypatch.setattr(report_publication, 'worker_python', lambda: str(installed.worker))
        # Actual report CLI help exits successfully; run_worker then correctly refuses
        # its non-JSON response. The real child imports still exercise cache behavior.
        with pytest.raises(report_publication.ReportPublicationRefused, match='response is invalid'):
            report_publication.run_worker('resolve-day', '--help')
    elif entry == 'dispatch':
        monkeypatch.setenv('NOAH_REPORT_PYTHON', str(installed.worker))
        assert dispatch.dispatch('validator', ['--help']) == 0
    assert inventory(installed.caches) == before
    assert inventory(installed.source) == source_before
