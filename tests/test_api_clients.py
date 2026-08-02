from __future__ import annotations

import sys

import pytest

from scripts import api_clients


def test_legacy_direct_client_fails_closed_without_a_default_model() -> None:
    with pytest.raises(RuntimeError, match="Direct provider calls are retired"):
        api_clients.call_openai("system", "user")


def test_legacy_cli_is_a_non_network_migration_error(monkeypatch, capsys) -> None:
    monkeypatch.setattr(sys, "argv", ["api_clients.py", "test"])

    assert api_clients.main() == 2

    assert "provider_gateway.py" in capsys.readouterr().err
