"""Offline regression for authentication support output."""

import asyncio
import runpy
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from tests.module_loader import load_integration_module


def test_login_script_omits_private_output(monkeypatch, capsys):
    """Cover the pre-inspection summary and a successful account check."""
    script = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/test_login_flow.py"))
    marker = "SYNTHETIC_ECHO"
    api = MagicMock()
    api._auth_url.return_value = marker
    api._json_headers.return_value = {"Example": marker}
    api.authenticate = AsyncMock(return_value=True)
    api.auth_method = "web_v3"
    api._token = marker
    api.get_current_user = AsyncMock(return_value={"email": marker})
    api.get_stations = AsyncMock(return_value={marker: marker})
    session = MagicMock()
    session.__aenter__.return_value = session
    response = session.post.return_value.__aenter__.return_value
    response.status = 200
    response.json = AsyncMock(return_value={"data": {"n": marker, "a": marker}, "message": marker})
    monkeypatch.setitem(sys.modules, script["PACKAGE_NAME"] + ".const", load_integration_module("const"))
    monkeypatch.setattr(sys, "argv", ["test_login_flow.py", "--dump-raw", "--auth-base-url", marker])
    monkeypatch.setattr(script["aiohttp"], "ClientSession", lambda: session)
    monkeypatch.setitem(script["main"].__globals__, "load_api_class", lambda: MagicMock(return_value=api))
    monkeypatch.setitem(script["main"].__globals__, "resolve_credentials", lambda _: (marker, marker))

    assert asyncio.run(script["main"]()) == 0
    output = capsys.readouterr().out
    assert "Nonce present: True" in output and "Stations found: 1" in output
    assert marker not in output
