from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))


def _controller():
    # Tests import the controller through the package.  Clearing a separately
    # imported direct-script module leaves the tested module's cached profile
    # untouched and makes profile-sensitive assertions order dependent.
    return importlib.import_module("scripts.ojw_controller")


@pytest.fixture(autouse=True)
def _reset_routing_profile_cache():
    """Clear the controller's cached routing profile around every test.

    The profile is memoized for the process lifetime, so without this a test
    that changes ``OJW_ROUTING_PROFILE`` would leak its profile into unrelated
    tests and make ordering significant.
    """
    controller = _controller()
    controller._routing_profile.cache_clear()
    yield
    controller._routing_profile.cache_clear()


@pytest.fixture
def codex_profile(monkeypatch: pytest.MonkeyPatch):
    """Pin routing to the Codex profile.

    Tests that assert exact ``gpt-5.6-*`` model IDs are asserting the Codex
    routing contract specifically. Pinning keeps them as real regression tests
    of that provider's path regardless of which profile is active by default.
    """
    monkeypatch.setenv("OJW_ROUTING_PROFILE", "codex")
    controller = _controller()
    controller._routing_profile.cache_clear()
    yield
    controller._routing_profile.cache_clear()
