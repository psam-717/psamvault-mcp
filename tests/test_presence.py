"""The file that lets the dashboard list connected agents."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client

from mcp_server import api_client, presence, session


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    (tmp_path / ".psamvault").mkdir()
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(presence, "_REFUSED", None)
    monkeypatch.setattr(presence, "_CURRENT", None)


def _info(name="claude-code", version="2.1", title="Claude Code"):
    return SimpleNamespace(name=name, version=version, title=title)


def _started(monkeypatch, info=None) -> presence.Presence:
    """A presence without its thread, so a test decides when it checks in."""
    monkeypatch.setattr(presence.threading, "Thread", lambda **_kw: SimpleNamespace(start=lambda: None))
    here = presence.Presence("0.9.0")
    here.client(info or _info())
    return here


def _rows() -> list[dict]:
    folder = presence.folder()
    return [json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))] if folder.exists() else []


def test_the_file_names_the_agent_and_has_no_secret(monkeypatch):
    monkeypatch.setattr(presence, "vault_state", lambda: "ok")
    here = _started(monkeypatch)
    here.beat()
    (row,) = _rows()
    assert set(row) == {
        "schema", "pid", "name", "title", "client_version", "version", "installed_version",
        "started_at", "seen_at", "ended_at", "vault",
    }
    assert (row["name"], row["title"], row["pid"]) == ("claude-code", "Claude Code", os.getpid())
    assert row["vault"] == "ok" and row["seen_at"] and row["ended_at"] is None
    if os.name == "posix":
        (path,) = presence.folder().glob("*.json")
        assert path.stat().st_mode & 0o777 == 0o600


def test_only_the_first_name_counts_and_it_is_cleaned(monkeypatch):
    monkeypatch.setattr(presence, "vault_state", lambda: "ok")
    here = _started(monkeypatch, _info(name="bad\x1b[31m\nname" + "x" * 200))
    here.client(_info(name="other"))
    here.beat()
    (row,) = _rows()
    assert "\x1b" not in row["name"] and "\n" not in row["name"] and len(row["name"]) == 64


@pytest.mark.parametrize("info", [None, _info(name=""), _info(name="psamvault-mcp-selfcheck")])
def test_no_file_without_a_real_agent(monkeypatch, info):
    monkeypatch.setattr(presence.threading, "Thread", lambda **_kw: pytest.fail("started"))
    here = presence.Presence("0.9.0")
    here.client(info)
    here.beat()
    here.end()
    assert _rows() == []


def test_a_closed_connection_is_recorded(monkeypatch):
    monkeypatch.setattr(presence, "vault_state", lambda: "ok")
    here = _started(monkeypatch)
    here.beat()
    here.end()
    here.beat()
    (row,) = _rows()
    assert row["ended_at"]


def test_nothing_is_created_where_psamvault_is_not_set_up(monkeypatch, tmp_path):
    (tmp_path / ".psamvault").rmdir()
    monkeypatch.setattr(presence, "vault_state", lambda: "ok")
    _started(monkeypatch).beat()
    assert not (tmp_path / ".psamvault").exists()


def test_a_working_vault_is_not_checked_at_every_beat_but_a_broken_one_is(monkeypatch):
    answers = iter(["locked", "ok", "never asked"])
    monkeypatch.setattr(presence, "vault_state", lambda: next(answers))
    here = _started(monkeypatch)
    seen = []
    for _ in range(4):
        here.beat()
        seen.append(_rows()[0]["vault"])
    assert seen == ["locked", "ok", "ok", "ok"]


def test_vault_states(monkeypatch):
    monkeypatch.setattr(session, "probe_keyring", lambda: "✗ locked")
    assert presence.vault_state() == "locked"
    monkeypatch.setattr(session, "probe_keyring", lambda: None)
    monkeypatch.setattr(session, "is_logged_in", lambda: False)
    monkeypatch.setattr(session, "keyring_problem", lambda: None)
    assert presence.vault_state() == "signed-out"
    monkeypatch.setattr(session, "is_logged_in", lambda: True)
    monkeypatch.setattr(session, "get_refresh_token", lambda: "old")
    assert presence.vault_state() == "ok"
    presence.login_refused("old")
    assert presence.vault_state() == "expired"
    monkeypatch.setattr(session, "get_refresh_token", lambda: "from a new login")
    assert presence.vault_state() == "ok"


@pytest.mark.asyncio
@pytest.mark.parametrize(("error", "refused"), [
    (RuntimeError("psamvault API error 401: Invalid refresh token"), "dead"),
    (RuntimeError("connection failed"), None),
])
async def test_only_a_refusal_by_the_server_counts_as_expired(monkeypatch, error, refused):
    async def refresh(_token):
        raise error

    monkeypatch.setattr(api_client, "_refresh_access_token", refresh)
    monkeypatch.setattr(api_client, "get_refresh_token", lambda: "dead")
    with pytest.raises(RuntimeError, match="Session expired"):
        await api_client._refresh_and_retry(None)
    assert presence._REFUSED == refused


def test_old_files_are_deleted(monkeypatch):
    presence.folder().mkdir()
    old, new = presence.folder() / "old.json", presence.folder() / "new.json"
    for path in (old, new):
        path.write_text("{}")
    long_ago = time.time() - 31 * 86400
    os.utime(old, (long_ago, long_ago))
    presence.Presence._forget_old()
    assert not old.exists() and new.exists()


@pytest.mark.asyncio
async def test_a_real_stdio_session(tmp_path):
    env = os.environ.copy()
    env.update(
        HOME=str(tmp_path),
        USERPROFILE=str(tmp_path),
        PYTHONPATH="",
        PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring",
        PSAMVAULT_API_URL="https://127.0.0.1:9",
        PSAMVAULT_MCP_SKIP_UPDATE_CHECK="1",
    )
    params = StdioServerParameters(
        command=sys.executable, args=["-c", "from mcp_server.main import main; main()"], env=env
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(
            read, write, client_info=types.Implementation(name="hermes", version="1.2")
        ) as client:
            await client.initialize()
            await client.list_tools()
            for _ in range(100):
                if _rows():
                    break
                time.sleep(0.05)
            (row,) = _rows()
            assert row["name"] == "hermes" and row["client_version"] == "1.2"
            assert row["ended_at"] is None and row["vault"]
    (row,) = _rows()
    assert row["ended_at"]
