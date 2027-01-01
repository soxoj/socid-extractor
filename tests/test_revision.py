import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent


def test_revision_writes_utf8_under_a_non_utf8_locale(tmp_path):
    pytest.importorskip('tomllib')  # revision.py needs it, Python 3.11+
    shutil.copy(ROOT / 'pyproject.toml', tmp_path)
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONUTF8='0',
               PYTHONCOERCECLOCALE='0', LC_ALL='C')
    subprocess.run([sys.executable, str(ROOT / 'revision.py')], cwd=tmp_path, env=env,
                   check=True, capture_output=True)
    assert '| № | Method |' in (tmp_path / 'METHODS.md').read_text(encoding='utf-8')
