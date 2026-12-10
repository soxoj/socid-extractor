"""Test configuration shared by the whole suite.

The suite mixes two kinds of test: ones that parse saved pages, and ones that
fetch live third-party sites. The second kind is skipped by default, because a
packager or a contributor on a bad network should get a clean offline run
rather than timeouts and failures that say nothing about the code. Set
SOCID_NETWORK_TESTS=1 to include them.
"""
import os

import pytest


def pytest_collection_modifyitems(config, items):
    if os.environ.get("SOCID_NETWORK_TESTS") == "1":
        return
    skip = pytest.mark.skip(reason="needs the network; set SOCID_NETWORK_TESTS=1 to run")
    for item in items:
        if "network" in item.keywords:
            item.add_marker(skip)
