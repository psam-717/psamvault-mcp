"""A server that stays running through an upgrade says so (issue 85)."""
from __future__ import annotations

import asyncio
import importlib.metadata
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from mcp_server import compat, doctor, main, running

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(main, "_VERSION", "0.7.1")
    monkeypatch.setattr(main, "_RESTART_NOTICE_FOR", set())


def _installed(monkeypatch, version):
    monkeypatch.setattr(running, "installed_version", lambda: version)


def test_get_version_says_nothing_when_the_installed_version_runs(monkeypatch):
    _installed(monkeypatch, "0.7.1")
    payload = main._version_payload()
    assert payload["version"] == "0.7.1"
    assert "restart_required" not in payload and "warning" not in payload


@pytest.mark.parametrize("other", ["0.8.0", "0.6.0"])
def test_get_version_reports_another_installed_version_every_time(monkeypatch, other):
    _installed(monkeypatch, other)
    for _ in range(2):
        payload = main._version_payload()
        assert payload["version"] == "0.7.1"
        assert payload["installed_version"] == other
        assert payload["restart_required"] is True
        assert other in payload["warning"] and "new agent session" in payload["warning"]


def test_missing_metadata_is_not_an_upgrade(monkeypatch):
    def gone(_name):
        raise importlib.metadata.PackageNotFoundError("psamvault-mcp")

    monkeypatch.setattr(importlib.metadata, "version", gone)
    assert running.replaced_by("0.7.1") is None
    monkeypatch.setattr(importlib.metadata, "version", lambda _name: None)
    assert running.replaced_by("0.7.1") is None


def test_other_tools_carry_the_notice_once_for_each_version(monkeypatch):
    _installed(monkeypatch, "0.8.0")
    assert "0.8.0" in main._restart_notice("list_api_keys")[0].text
    assert main._restart_notice("list_api_keys") == []
    _installed(monkeypatch, "0.8.1")
    assert "0.8.1" in main._restart_notice("list_api_keys")[0].text


def test_get_version_does_not_carry_it_twice(monkeypatch):
    _installed(monkeypatch, "0.8.0")
    assert main._restart_notice("get_version") == []
    assert main._restart_notice("list_api_keys") == []


def test_compatibility_describes_the_running_release(monkeypatch):
    before = main._version_payload()["compatibility"]
    newer = json.loads(json.dumps(compat.load_contract()))
    newer["releases"].insert(0, {**newer["releases"][0], "mcp": "9.9.9"})
    monkeypatch.setattr(compat, "load_contract", lambda *a, **k: newer)
    assert main._version_payload()["compatibility"] == before


def test_every_late_import_is_loaded_at_startup():
    """A tool's first call after an upgrade must not load new code into the old server."""
    code = (
        "import ast, pathlib, sys\n"
        "import mcp_server.main as m\n"
        "m.running.load_all()\n"
        "root = pathlib.Path(m.__file__).parent\n"
        "seen, todo = set(), ['main', 'tools']\n"
        "while todo:\n"
        "    name = todo.pop()\n"
        "    if name in seen or not (root / (name + '.py')).exists(): continue\n"
        "    seen.add(name)\n"
        "    for node in ast.walk(ast.parse((root / (name + '.py')).read_text(encoding='utf-8'))):\n"
        "        if isinstance(node, ast.ImportFrom) and node.module == 'mcp_server':\n"
        "            todo += [a.name for a in node.names]\n"
        "        elif isinstance(node, ast.ImportFrom) and (node.module or '').startswith('mcp_server.'):\n"
        "            todo.append(node.module.split('.')[1])\n"
        "print(sorted(n for n in seen if 'mcp_server.' + n not in sys.modules))\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT, timeout=60)
    assert done.returncode == 0, done.stderr
    missing = set(json.loads(done.stdout.strip().replace("'", '"')))
    # Subcommands. The server never runs these.
    assert missing <= {"doctor", "selfcheck", "upgrade_safety"}, missing


@pytest.mark.asyncio
async def test_a_live_server_notices_the_upgrade(tmp_path):
    """The real server over stdio, with the installed version changed under it."""
    site = tmp_path / "site"

    def install(version: str) -> None:
        info = site / f"psamvault_mcp-{version}.dist-info"
        info.mkdir(parents=True)
        (info / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: psamvault-mcp\nVersion: {version}\n", encoding="utf-8"
        )

    install("0.7.1")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(site), str(ROOT)]), "HOME": str(tmp_path),
           "USERPROFILE": str(tmp_path)}
    server = StdioServerParameters(
        command=sys.executable, args=["-c", "from mcp_server.main import main; main()"], env=env, cwd=str(ROOT)
    )
    async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
        await session.initialize()

        async def call(name, arguments=None):
            result = await asyncio.wait_for(session.call_tool(name, arguments or {}), 30)
            return [json.loads(block.text) for block in result.content]

        first = (await call("get_version"))[0]
        assert first["version"] == "0.7.1" and "restart_required" not in first
        assert len(await call("search_vault_tools", {"query": "login"})) == 1

        old = site / "psamvault_mcp-0.7.1.dist-info"
        (old / "METADATA").unlink()
        old.rmdir()
        install("0.8.0")

        blocks = await call("search_vault_tools", {"query": "login"})
        assert len(blocks) == 2 and "0.8.0" in blocks[1]["warning"]
        assert len(await call("search_vault_tools", {"query": "login"})) == 1
        after = (await call("get_version"))[0]
        assert (after["version"], after["installed_version"], after["restart_required"]) == ("0.7.1", "0.8.0", True)


@pytest.mark.parametrize("line", [
    'python.exe -c "from mcp_server.main import main; main()"',
    r'"C:\Users\x\pipx\venvs\psamvault-mcp\Scripts\python.exe" "C:\Users\x\.local\bin\psamvault-mcp.exe"',
    "/venv/bin/python /home/x/.local/bin/psamvault-mcp",
])
def test_doctor_recognises_a_server_however_it_was_started(line):
    holder = {"pid": 1, "name": "python", "cmdline": line}
    assert doctor._holder_kind(holder) == "a running MCP server"
    advice = doctor._holder_advice([holder])
    assert "agent session" in advice and "Hermes" in advice


def test_doctor_does_not_call_another_command_a_server():
    holder = {"pid": 1, "name": "python", "cmdline": "/venv/bin/python /venv/bin/psamvault-mcp doctor"}
    assert doctor._holder_kind(holder) != "a running MCP server"
