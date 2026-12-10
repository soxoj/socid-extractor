"""The sdist has to carry every file the test suite reads.

A distribution is built from the sdist, not from the git checkout, so a data
file that exists only in git makes the suite unrunnable for whoever packages
the release. That is easy to miss locally, where the fixtures are simply there,
and it is exactly what a packager hits first: `pytest` inside the unpacked
tarball fails with FileNotFoundError before it tests any code.

These tests build the sdist and the wheel the way `python -m build` does and
check what lands in them.
"""
from __future__ import annotations

import os
import tarfile
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

# Directories whose contents are read by the tests.
DATA_DIRS = (
    ROOT / "tests" / "fixtures",
    ROOT / "tests" / "ai_fallback" / "fixtures",
)
# Single files at the top level that the tests read.
DATA_FILES = (ROOT / "FIELDS.md",)


def _required_files():
    """Every path, relative to the project root, that the sdist must contain."""
    files = [p.relative_to(ROOT).as_posix() for p in DATA_FILES if p.exists()]
    for directory in DATA_DIRS:
        files += sorted(
            p.relative_to(ROOT).as_posix() for p in directory.rglob("*") if p.is_file()
        )
    files += sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "tests").glob("*.py"))
    return files


def _build(kind, out_dir):
    """Build an sdist or a wheel from the project root, as `python -m build` does."""
    build_meta = pytest.importorskip("setuptools.build_meta")
    build = getattr(build_meta, "build_" + kind)
    cwd = os.getcwd()
    os.chdir(ROOT)
    try:
        return out_dir / build(str(out_dir))
    finally:
        os.chdir(cwd)


@pytest.fixture(scope="module")
def sdist(tmp_path_factory):
    return _build("sdist", tmp_path_factory.mktemp("sdist"))


def test_sdist_ships_the_files_the_tests_read(sdist):
    with tarfile.open(sdist) as archive:
        # Strip the socid_extractor-<version>/ prefix the sdist puts on every member.
        members = {
            name.split("/", 1)[1]
            for name in archive.getnames()
            if "/" in name
        }
    missing = [path for path in _required_files() if path not in members]
    assert not missing, "the sdist is missing files the tests read: " + ", ".join(missing)


def test_sdist_is_self_contained_enough_to_run_the_suite(sdist, tmp_path):
    """Unpack the sdist and check the files are still there in a fresh directory."""
    with tarfile.open(sdist) as archive:
        archive.extractall(tmp_path)
    (root,) = [p for p in tmp_path.iterdir() if p.is_dir()]
    for path in _required_files():
        assert (root / path).exists(), f"{path} is missing from the unpacked sdist"


def test_wheel_does_not_ship_the_tests(tmp_path):
    """The fixtures belong to the sdist. The wheel carries the package only."""
    pytest.importorskip("wheel")
    wheel = _build("wheel", tmp_path)
    with zipfile.ZipFile(wheel) as archive:
        shipped = [n for n in archive.namelist() if n.split("/", 1)[0] in ("tests", "FIELDS.md")]
    assert not shipped, "the wheel should not carry test data: " + ", ".join(shipped)
