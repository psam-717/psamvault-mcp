"""MCP SDK v2 lowlevel handler tests.

v1's @server.call_tool() validated tool arguments against inputSchema before
calling the handler. v2's lowlevel Server does not, so _sdk_call_tool must do it.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from mcp.types import CallToolRequestParams

from mcp_server import main


def _ctx():
    return SimpleNamespace(session=None, protocol_version="2026-07-28")


@pytest.mark.asyncio
async def test_export_key_to_mcp_config_rejects_string_replace():
    result = await main._sdk_call_tool(
        _ctx(),
        CallToolRequestParams(
            name="export_key_to_mcp_config",
            arguments={
                "key_name": "hermes_atlas_render",
                "server_name": "render",
                "replace": "false",
            },
        ),
    )
    assert result.is_error is True
    text = result.content[0].text
    assert text.startswith("Input validation error:")
    assert "boolean" in text


@pytest.mark.asyncio
async def test_scan_and_protect_rejects_string_patterns():
    result = await main._sdk_call_tool(
        _ctx(),
        CallToolRequestParams(name="scan_and_protect", arguments={"patterns": "KEY"}),
    )
    assert result.is_error is True
    text = result.content[0].text
    assert text.startswith("Input validation error:")
    assert "array" in text


@pytest.mark.asyncio
async def test_generate_and_store_password_rejects_string_symbols():
    result = await main._sdk_call_tool(
        _ctx(),
        CallToolRequestParams(
            name="generate_and_store_password",
            arguments={"site_name": "example.com", "symbols": "false"},
        ),
    )
    assert result.is_error is True
    text = result.content[0].text
    assert text.startswith("Input validation error:")
    assert "boolean" in text


@pytest.mark.asyncio
async def test_run_with_credential_requires_command():
    result = await main._sdk_call_tool(
        _ctx(),
        CallToolRequestParams(name="run_with_credential", arguments={"site_name": "postgresql"}),
    )
    assert result.is_error is True
    text = result.content[0].text
    assert text.startswith("Input validation error:")
    assert "'command' is a required property" in text


@pytest.mark.asyncio
async def test_valid_arguments_still_reach_the_handler():
    result = await main._sdk_call_tool(
        _ctx(),
        CallToolRequestParams(name="get_version", arguments={}),
    )
    assert result.is_error is False
    assert '"version"' in result.content[0].text
