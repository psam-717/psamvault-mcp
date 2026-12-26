"""An agent asked to allow or block something can hand over the exact command (issue 84)."""
import json
import re
from pathlib import Path

import pytest

from mcp_server import access_commands, agent_guide
from mcp_server.main import _SERVER_INSTRUCTIONS, handle_call_tool

ROOT = Path(__file__).resolve().parents[1]

# `psamvault policy` in psamvault 0.8.3.
CLI = {
    "allow-host", "remove-host", "hosts", "allow-tool", "remove-tool", "tools", "ask-each-time",
    "mcp-use", "mode", "allow-path", "remove-path", "paths", "allow-shell",
}


def named(text: str) -> set[str]:
    return set(re.findall(r"psamvault policy ([a-z][a-z-]*)", text))


def test_every_policy_command_is_listed_and_no_other():
    assert named(" ".join(command for _goal, command in access_commands.COMMANDS)) == CLI
    assert named(_SERVER_INSTRUCTIONS) == CLI


@pytest.mark.parametrize("path", ["mcp_server/prompts/general-rules.md", "docs/guides/mcp-use.md"])
def test_the_written_guides_list_the_same_commands(path):
    text = (ROOT / path).read_text(encoding="utf-8").replace("\\|", "|")
    for _goal, command in access_commands.COMMANDS:
        for part in command.split(", "):
            assert f"`{part}`" in text


def test_the_prompt_matches_the_written_guide():
    content = agent_guide.PROMPT_REGISTRY["general-rules"]["content"]
    heading = "### When the user asks to allow, block or restrict something"
    section = content.split(heading)[1].split("###")[0]
    assert section in (ROOT / "mcp_server/prompts/general-rules.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("query", ["allow", "Block a tool", "policy", "permissions"])
@pytest.mark.asyncio
async def test_a_search_about_access_returns_the_commands_first(query):
    found = json.loads((await handle_call_tool("search_vault_tools", {"query": query}))[0].text)
    first = next(iter(found))
    assert "not a tool" in first
    assert "psamvault policy mode enforce <entry>" in found[first]


@pytest.mark.asyncio
async def test_other_searches_return_only_tools():
    for query in ("", "login"):
        found = json.loads((await handle_call_tool("search_vault_tools", {"query": query}))[0].text)
        assert not any("not a tool" in key for key in found)
