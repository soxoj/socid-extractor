"""Tests for the command line interface."""
import json
import os
import subprocess
import sys

import pytest

from socid_extractor import cli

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


def test_file_option_uses_url(tmp_path, monkeypatch, capsys):
    # Flarum's search answers with several users; the address says which one was asked for.
    users = [
        {'type': 'users', 'id': str(uid), 'attributes': {'username': name, 'displayName': name, 'joinTime': '2020-01-02'}}
        for uid, name in enumerate(['alice2', 'alice'], start=1)
    ]
    page = tmp_path / 'users.json'
    page.write_text(json.dumps({'data': users}), encoding='utf-8')
    monkeypatch.setattr(cli, 'parse', lambda *args, **kwargs: pytest.fail('the page was downloaded'))
    url = 'https://forum.example/api/users?filter[q]=alice'
    monkeypatch.setattr(sys, 'argv', ['socid_extractor', '--json', '--file', str(page), '--url', url])

    cli.run()

    info = json.loads(capsys.readouterr().out)
    assert info['_extractor'] == 'Flarum API'
    assert info['uid'] == '2'
