"""scan_and_protect rewrites .env and keeps no backup, so agents must hear it before and after the call."""
import pytest
from pytest_httpx import HTTPXMock

from mcp_server import agent_guide, api_client, main, tools

SECRET = "made-up-value-for-this-test"


@pytest.fixture
def signed_in(mock_session, monkeypatch):
    monkeypatch.setattr(tools, "is_logged_in", lambda: True)


def _says_it_all(text: str) -> bool:
    return all(part in text for part in ("no backup", "placeholder", "may stop working"))


def test_the_agent_is_warned_before_the_call():
    (tool,) = [tool for tool in main.TOOL_DEFINITIONS if tool.name == "scan_and_protect"]
    for text in (tool.description, main._TOOL_REGISTRY["scan_and_protect"]):
        assert _says_it_all(text)
        assert "only if they agree" in text


def test_no_guide_tells_the_agent_to_run_it_unasked():
    for prompt in agent_guide.PROMPT_REGISTRY.values():
        assert "Never skip scan_and_protect" not in prompt["content"]
        assert "**First** when working in a project with .env files" not in prompt["content"]


@pytest.mark.asyncio
async def test_a_changed_file_comes_back_with_a_warning(signed_in, httpx_mock: HTTPXMock, tmp_path):
    (tmp_path / ".env").write_text(f"DB_PASSWORD={SECRET}\n")
    httpx_mock.add_response(method="POST", url=f"{api_client.BASE_URL}/apikeys", json={})
    result = await tools.scan_and_protect(str(tmp_path))
    assert result["files_modified"] == [".env"]
    assert _says_it_all(result["warning"])
    assert ".env" in result["warning"] and "psamvault ak-get" in result["warning"]
    assert SECRET not in str(result)


@pytest.mark.asyncio
async def test_an_unchanged_file_has_no_warning(signed_in, httpx_mock: HTTPXMock, tmp_path):
    env = tmp_path / ".env"
    env.write_text(f"DB_PASSWORD={SECRET}\n")
    httpx_mock.add_response(method="POST", url=f"{api_client.BASE_URL}/apikeys", status_code=500)
    result = await tools.scan_and_protect(str(tmp_path))
    assert result["errors"] and "warning" not in result
    assert SECRET in env.read_text()


@pytest.mark.asyncio
async def test_a_project_without_secrets_has_no_warning(signed_in, tmp_path):
    (tmp_path / ".env").write_text("DEBUG=true\n")
    assert "warning" not in await tools.scan_and_protect(str(tmp_path))
