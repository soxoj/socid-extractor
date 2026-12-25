"""Tests for the command line interface."""
import os
import subprocess
import sys

PAGE = '<title>caf\u00e9 \u00c1 \u201d</title>'
SCRIPT = """
from socid_extractor import cli

cli.extract = lambda page, **kwargs: {'page': ascii(page)}
cli.run()
"""


def test_file_option_reads_utf8(tmp_path):
    page = tmp_path / 'page.html'
    page.write_text(PAGE, encoding='utf-8')

    # Run without UTF-8 as the default encoding, as is usual on Windows.
    env = {**os.environ, 'LC_ALL': 'C', 'PYTHONCOERCECLOCALE': '0', 'PYTHONUTF8': '0'}
    result = subprocess.run(
        [sys.executable, '-c', SCRIPT, '--file', str(page)],
        env=env,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f'page: {ascii(PAGE)}'
