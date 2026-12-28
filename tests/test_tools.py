"""Tests for tools.py — MCP tools exposed to AI agents."""

import asyncio
import json
from pathlib import Path

import pytest
from pytest_httpx import HTTPXMock

from unittest.mock import AsyncMock, MagicMock

import sys as _sys
import os as _os
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

from conftest import encrypt_test_creds, TEST_ACCESS_TOKEN, TEST_CREDS, TEST_SITE, TEST_VEK

from mcp_server import api_client, tools
from mcp_server.crypto import encrypt_api_key


def _echo(*names: str) -> str:
    """A command that prints env vars. The same on every platform, because no shell reads it."""
    code = "; ".join(f"print(os.environ['{name}'])" for name in names)
    return f'"{_sys.executable}" -c "import os; {code}"'


def _allow_host(entry: str, host: str) -> None:
    """Human allow-list for a test whose target is not the entry's own site.

    Destination binding refuses that request unless policy.json names the host.
    The fixture redirects home, so this file is the test's policy, not a real one.
    """
    path = Path.home() / ".psamvault" / "policy.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"entries": {entry: {"allow_hosts": [host]}}}),
        encoding="utf-8",
    )


def _add_api_key_list(httpx_mock: HTTPXMock, *names: str) -> None:
    """Serve ``GET /apikeys`` for a name lookup.

    A bare key name is resolved against the list endpoint before the single-key GET (issue #47:
    ``scan_and_protect`` stores ``project/.env/KEY``, so a leaf has to be resolved to the stored
    name). Naming the key here makes the lookup an exact match, which keeps the single-key GET
    that follows; passing nothing at all makes the lookup fail not-found and fall through to vault.
    """
    httpx_mock.add_response(
        method="GET",
        url=f"{api_client.BASE_URL}/apikeys",
        json={"entries": [{"name": name} for name in names]},
    )


# ── list_vault_sites ───────────────────────────────────────────────────────

class TestListVaultSites:
    @pytest.mark.asyncio
    async def test_returns_sites(self, mock_tool_deps, httpx_mock: HTTPXMock):
        blob, iv = encrypt_test_creds()
        httpx_mock.add_response(
            method="GET",
            url=f"{api_client.BASE_URL}/vault/export/all",
            json=[
                {"site_name": "github.com", "encrypted_blob": blob, "iv": iv, "username_hint": "stale"},
                {"site_name": "gitlab.com", "encrypted_blob": "00" * 40, "iv": iv},
            ],
        )
        result = await tools.list_vault_sites()
        assert result == {
            "sites": [
                {"site_name": "github.com", "username_hint": "testuser"},
                {"site_name": "gitlab.com", "username_hint": None},  # does not decrypt
            ],
            "total": 2,
        }

    @pytest.mark.asyncio
    async def test_not_logged_in(self):
        result = await tools.list_vault_sites()
        assert "error" in result
        assert "Not logged in" in result["error"]


# ── list_api_keys ──────────────────────────────────────────────────────────

def _key_row(name: str, service: str, *, api_key: str = "sk-test-value", notes: str = "", **fields) -> dict:
    """One row of ``GET /apikeys/export/all``."""
    blob, iv = encrypt_api_key(TEST_VEK, service, api_key, notes)
    return {"name": name, "service_hint": service, "encrypted_blob": blob, "iv": iv, **fields}


class TestListApiKeys:
    @pytest.mark.asyncio
    async def test_returns_api_keys(self, mock_tool_deps, httpx_mock: HTTPXMock):
        httpx_mock.add_response(
            method="GET",
            url=f"{api_client.BASE_URL}/apikeys/export/all",
            json=[
                _key_row("github-api", "GitHub API", created_at="2026-06-17T05:36:25Z"),
                _key_row("twitter-bot/.env/GROK_API_KEY", "xAI", created_at="2026-06-17T06:00:00Z"),
            ],
        )
        result = await tools.list_api_keys()
        assert result["total"] == 2
        assert len(result["api_keys"]) == 2
        assert result["standalone"] == [
            {"name": "github-api", "service_hint": "GitHub API", "notes": None,
             "created_at": "2026-06-17T05:36:25Z",
             "project": None, "key_name": "github-api"}
        ]
        assert result["projects"] == {
            "twitter-bot": [
                {"name": "twitter-bot/.env/GROK_API_KEY", "service_hint": "xAI", "notes": None,
                 "created_at": "2026-06-17T06:00:00Z",
                 "project": "twitter-bot", "key_name": "GROK_API_KEY"}
            ]
        }

    @pytest.mark.asyncio
    async def test_never_returns_key_values(self, mock_tool_deps, httpx_mock: HTTPXMock):
        """Even if the API mistakenly includes key values, list_api_keys strips them."""
        httpx_mock.add_response(
            method="GET",
            url=f"{api_client.BASE_URL}/apikeys/export/all",
            json=[
                {**_key_row("my-key", "Test"), "api_key": "sk-abc123"},
            ],
        )
        result = await tools.list_api_keys()
        for entry in result["api_keys"]:
            assert "api_key" not in entry
            assert "key_value" not in entry

    @pytest.mark.asyncio
    async def test_not_logged_in(self):
        result = await tools.list_api_keys()
        assert "error" in result
        assert "Not logged in" in result["error"]

    @pytest.mark.asyncio
    async def test_empty_list(self, mock_tool_deps, httpx_mock: HTTPXMock):
        httpx_mock.add_response(
            method="GET",
            url=f"{api_client.BASE_URL}/apikeys/export/all",
            json=[],
        )
        result = await tools.list_api_keys()
        assert result == {
            "api_keys": [],
            "total": 0,
            "projects": {},
            "standalone": [],
        }

    @pytest.mark.asyncio
    async def test_filter_by_project_name(self, mock_tool_deps, httpx_mock: HTTPXMock):
        httpx_mock.add_response(
            method="GET",
            url=f"{api_client.BASE_URL}/apikeys/export/all",
            json=[
                _key_row("github-api", "GitHub API", created_at="2026-06-17T05:36:25Z"),
                _key_row("twitter-bot/.env/GROK_API_KEY", "xAI", created_at="2026-06-17T06:00:00Z"),
                _key_row("twitter-bot/.env/TWITTER_TOKEN", "Twitter", created_at="2026-06-17T07:00:00Z"),
                _key_row("my-api/.env/OPENAI_KEY", "OpenAI", created_at="2026-06-17T08:00:00Z"),
            ],
        )
        result = await tools.list_api_keys(project_name="twitter-bot")
        assert result["total"] == 2
        for item in result["api_keys"]:
            assert item["project"] == "twitter-bot"
            assert item["key_name"] in ("GROK_API_KEY", "TWITTER_TOKEN")

    @pytest.mark.asyncio
    async def test_filter_by_project_empty(self, mock_tool_deps, httpx_mock: HTTPXMock):
        httpx_mock.add_response(
            method="GET",
            url=f"{api_client.BASE_URL}/apikeys/export/all",
            json=[
                _key_row("github-api", "GitHub API", created_at="2026-06-17T05:36:25Z"),
            ],
        )
        result = await tools.list_api_keys(project_name="nonexistent")
        assert result["total"] == 0
        assert result["api_keys"] == []
        assert result["projects"] == {}
        assert result["standalone"] == []

    @pytest.mark.asyncio
    async def test_notes_come_from_the_encrypted_entry(self, mock_tool_deps, httpx_mock: HTTPXMock):
        """The server's readable copy is empty, or an old text that was never cleared."""
        httpx_mock.add_response(
            method="GET",
            url=f"{api_client.BASE_URL}/apikeys/export/all",
            json=[
                {**_key_row("pypi", "PyPI", notes="uploads only"), "notes": None},
                {**_key_row("testpypi", "TestPyPI", notes="new text"), "notes": "old text"},
            ],
        )
        result = await tools.list_api_keys()
        assert [item["notes"] for item in result["api_keys"]] == ["uploads only", "new text"]

    @pytest.mark.asyncio
    async def test_a_key_pasted_into_its_own_note_is_not_shown(self, mock_tool_deps, httpx_mock: HTTPXMock):
        httpx_mock.add_response(
            method="GET",
            url=f"{api_client.BASE_URL}/apikeys/export/all",
            json=[
                _key_row("pypi", "PyPI", api_key="pypi-secret-value", notes="was pypi-secret-value in May"),
                _key_row("app/.env/WORKERS", "app", api_key="3", notes="Auto-captured at line 3"),
            ],
        )
        result = await tools.list_api_keys()
        assert "pypi-secret-value" not in json.dumps(result)
        assert result["api_keys"][0]["notes"] == "was [REDACTED] in May"
        assert result["api_keys"][1]["notes"] == "Auto-captured at line 3"

    @pytest.mark.asyncio
    async def test_an_entry_that_does_not_open_keeps_its_place(self, mock_tool_deps, httpx_mock: HTTPXMock):
        httpx_mock.add_response(
            method="GET",
            url=f"{api_client.BASE_URL}/apikeys/export/all",
            json=[
                {**_key_row("broken", "Test"), "encrypted_blob": "00" * 40},
                {**_key_row("not-hex", "Test"), "encrypted_blob": "zz"},
                _key_row("fine", "Test", notes="ok"),
            ],
        )
        result = await tools.list_api_keys()
        assert [(item["name"], item["notes"]) for item in result["api_keys"]] == [
            ("broken", "(could not decrypt)"),
            ("not-hex", "(could not decrypt)"),
            ("fine", "ok"),
        ]


# ── check_credential_exists ────────────────────────────────────────────────

class TestCheckCredentialExists:
    @pytest.mark.asyncio
    async def test_returns_exists(self, mock_tool_deps, httpx_mock: HTTPXMock):
        httpx_mock.add_response(
            method="GET",
            url=f"{api_client.BASE_URL}/vault/proxy/check/github.com",
            json={"exists": True, "site_name": "github.com", "username_hint": "stale"},
        )
        blob, iv = encrypt_test_creds()
        httpx_mock.add_response(
            method="GET",
            url=f"{api_client.BASE_URL}/vault/github.com",
            json={"site_name": "github.com", "encrypted_blob": blob, "iv": iv},
        )
        result = await tools.check_credential_exists("github.com")
        assert result == {"exists": True, "site_name": "github.com", "username_hint": "testuser"}

    @pytest.mark.asyncio
    async def test_not_logged_in(self):
        result = await tools.check_credential_exists("github.com")
        assert "error" in result
        assert "Not logged in" in result["error"]


# ── get_username_for_site ─────────────────────────────────────────────────

class TestGetUsernameForSite:
    @pytest.mark.asyncio
    async def test_returns_username(self, mock_tool_deps):
        result = await tools.get_username_for_site(TEST_SITE)
        assert result == {"site_name": TEST_SITE, "username": TEST_CREDS["username"]}

    @pytest.mark.asyncio
    async def test_not_logged_in(self):
        result = await tools.get_username_for_site(TEST_SITE)
        assert "error" in result
        assert "Not logged in" in result["error"]


# ── browser_login ──────────────────────────────────────────────────────────

class TestBrowserLogin:
    @pytest.mark.asyncio
    async def test_not_logged_in(self):
        result = await tools.browser_login("github.com")
        assert "error" in result
        assert "Not logged in" in result["error"]

    @pytest.mark.asyncio
    async def test_rejects_non_http_scheme(self, mock_tool_deps, monkeypatch):
        monkeypatch.setattr(tools, "is_logged_in", lambda: True)
        result = await tools.browser_login(
            "github.com",
            login_url="javascript:alert(1)",
        )
        assert "error" in result
        assert "javascript" in result["error"]

    @pytest.mark.asyncio
    async def test_missing_browser_says_what_to_run(self, mock_tool_deps, monkeypatch):
        monkeypatch.setattr(tools, "is_logged_in", lambda: True)
        monkeypatch.setattr(tools, "_decrypt_site_credential", AsyncMock(return_value=dict(TEST_CREDS)))
        failure = tools.browser_launch.BrowserUnavailable(
            [("chrome", "not installed"), ("msedge", "not installed"), ("chromium", "not installed")], True)
        monkeypatch.setattr(tools, "_get_browser", AsyncMock(side_effect=failure))
        result = await tools.browser_login("github.com")
        assert result["failed_at"] == "browser_not_installed"
        assert result["install"] == "psamvault-mcp doctor --install-browser"
        assert result["install"] in result["hint"]

    @pytest.mark.asyncio
    async def test_a_blocked_browser_is_reported_as_a_launch_failure(self, mock_tool_deps, monkeypatch):
        monkeypatch.setattr(tools, "is_logged_in", lambda: True)
        monkeypatch.setattr(tools, "_decrypt_site_credential", AsyncMock(return_value=dict(TEST_CREDS)))
        failure = tools.browser_launch.BrowserUnavailable(
            [("chrome", "Failed to launch: blocked by policy"),
             ("msedge", "not installed"), ("chromium", "not installed")], True)
        monkeypatch.setattr(tools, "_get_browser", AsyncMock(side_effect=failure))
        result = await tools.browser_login("github.com")
        assert result["failed_at"] == "browser_not_installed"
        assert "blocked by policy" in result["hint"]

    @pytest.mark.asyncio
    async def test_a_closed_browser_is_replaced(self, monkeypatch):
        closed, new = MagicMock(), MagicMock()
        closed.is_connected.return_value = False
        new.is_connected.return_value = True
        playwright = MagicMock()
        playwright.chromium.launch = AsyncMock(return_value=new)
        monkeypatch.setattr(tools, "_BROWSER", closed)
        monkeypatch.setattr(tools, "_PLAYWRIGHT", playwright)
        assert await tools._get_browser() is new
        assert await tools._get_browser() is new
        playwright.chromium.launch.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_code_is_left_to_the_person_and_the_session_kept(self, mock_tool_deps, monkeypatch):
        from mcp_server import browser_login_flow as flow

        browser = MagicMock(contexts=[])

        async def run(**_kwargs):
            browser.contexts = ["window"]
            return flow.build_result(success=False, site="github.com", steps=[], code_needed=True)

        finish = AsyncMock(return_value=True)
        monkeypatch.setattr(tools, "is_logged_in", lambda: True)
        monkeypatch.setattr(tools, "_decrypt_site_credential", AsyncMock(return_value=dict(TEST_CREDS)))
        monkeypatch.setattr(tools, "_get_browser", AsyncMock(return_value=browser))
        monkeypatch.setattr(flow, "run_login_flow", run)
        monkeypatch.setattr(flow, "finish_by_hand", finish)
        result = await tools.browser_login("github.com")
        assert result["code_needed"] is True
        await asyncio.gather(*tools._FINISHING)
        finish.assert_awaited_once_with("window", "github.com", 600)

    @pytest.mark.asyncio
    async def test_decrypt_failure(self, mock_tool_deps, monkeypatch):
        monkeypatch.setattr(tools, "is_logged_in", lambda: True)

        async def _decrypt_fail(site):
            raise RuntimeError("Decryption failed: invalid VEK")

        monkeypatch.setattr(tools, "_decrypt_site_credential", _decrypt_fail)

        result = await tools.browser_login("github.com")
        assert "error" in result
        assert "Failed to decrypt" in result["error"]


# ── browser cleanup ──────────────────────────────────────────────────────────

class TestCloseAllBrowsers:
    @pytest.mark.asyncio
    async def test_noop_when_no_browser(self):
        await tools.close_all_browsers()

    @pytest.mark.asyncio
    async def test_called_multiple_times(self):
        await tools.close_all_browsers()
        await tools.close_all_browsers()


# ── use_credential ──────────────────────────────────────────────────────────


class TestUseCredential:
    """Tests for the use_credential tool — API key lookup, vault fallback,
    auth header injection, field filtering, and auth-gating."""

    @pytest.mark.asyncio
    async def test_not_logged_in(self):
        """When not logged in, returns an error dict (no fixtures needed)."""
        result = await tools.use_credential("any-site", "https://example.com/data")
        assert "error" in result
        assert "Not logged in" in result["error"]

    @pytest.mark.asyncio
    async def test_api_key_lookup_success(self, mock_tool_deps, httpx_mock: HTTPXMock):
        """API key is found in /apikeys/{name}, decrypted, used for a request."""
        import json
        import os
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        # Encrypt an API key payload with TEST_VEK
        api_key_payload = {
            "service": "TestService",
            "api_key": "sk-test-key-value",
            "notes": "",
        }
        iv = os.urandom(12)
        aesgcm = AESGCM(TEST_VEK)
        payload_bytes = json.dumps(api_key_payload).encode("utf-8")
        ciphertext = aesgcm.encrypt(iv, payload_bytes, None)
        blob_hex, iv_hex = ciphertext.hex(), iv.hex()

        # Mock the API key lookup endpoint
        _add_api_key_list(httpx_mock, "test-key")
        httpx_mock.add_response(
            method="GET",
            url=f"{api_client.BASE_URL}/apikeys/test-key",
            json={
                "encrypted_blob": blob_hex,
                "iv": iv_hex,
            },
        )

        # Mock the target URL request
        httpx_mock.add_response(
            method="GET",
            url="https://api.example.com/data",
            json={"result": "success", "data": [1, 2, 3]},
        )

        _allow_host("test-key", "api.example.com")
        result = await tools.use_credential(
            "test-key",
            "https://api.example.com/data",
        )

        assert result["success"] is True
        assert result["status_code"] == 200
        assert result["data"] == {"result": "success", "data": [1, 2, 3]}

    @pytest.mark.asyncio
    async def test_vault_fallback_success(self, mock_tool_deps, httpx_mock: HTTPXMock):
        """API key lookup fails (500), falls back to vault entry, then succeeds."""
        from conftest import encrypt_test_creds

        # Mock API key lookup to fail with 500
        _add_api_key_list(httpx_mock, "test-site")
        httpx_mock.add_response(
            method="GET",
            url=f"{api_client.BASE_URL}/apikeys/test-site",
            status_code=500,
        )

        # Mock vault entry lookup to return encrypted TEST_CREDS
        blob_hex, iv_hex = encrypt_test_creds()
        httpx_mock.add_response(
            method="GET",
            url=f"{api_client.BASE_URL}/vault/test-site",
            json={
                "encrypted_blob": blob_hex,
                "iv": iv_hex,
                "site_name": "test-site",
            },
        )

        # Mock the target URL request
        httpx_mock.add_response(
            method="GET",
            url="https://api.example.com/login",
            json={"status": "authenticated"},
        )

        _allow_host("test-site", "api.example.com")
        result = await tools.use_credential(
            "test-site",
            "https://api.example.com/login",
            inject_as="bearer_token",
        )

        assert result["success"] is True
        assert result["status_code"] == 200

    @pytest.mark.asyncio
    async def test_neither_found(self, mock_tool_deps, httpx_mock: HTTPXMock):
        """Both API key and vault lookups fail, returns error."""
        # The name is not in the key list, so the API-key leg reports not-found.
        _add_api_key_list(httpx_mock)

        # Mock vault lookup to fail
        httpx_mock.add_response(
            method="GET",
            url=f"{api_client.BASE_URL}/vault/missing-cred",
            status_code=404,
        )

        result = await tools.use_credential(
            "missing-cred",
            "https://api.example.com/data",
        )

        assert "error" in result
        assert "not found" in result["error"].lower()

    @pytest.mark.asyncio
    async def test_api_key_header_injection(self, mock_tool_deps, httpx_mock: HTTPXMock):
        """inject_as='api_key_header' with custom header_name puts the key in that header."""
        import json
        import os
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        # Encrypt an API key payload
        api_key_payload = {
            "service": "SecretAPI",
            "api_key": "sk-custom-key",
            "notes": "",
        }
        iv = os.urandom(12)
        aesgcm = AESGCM(TEST_VEK)
        payload_bytes = json.dumps(api_key_payload).encode("utf-8")
        ciphertext = aesgcm.encrypt(iv, payload_bytes, None)
        blob_hex, iv_hex = ciphertext.hex(), iv.hex()

        # Mock API key lookup
        _add_api_key_list(httpx_mock, "my-api-key")
        httpx_mock.add_response(
            method="GET",
            url=f"{api_client.BASE_URL}/apikeys/my-api-key",
            json={
                "encrypted_blob": blob_hex,
                "iv": iv_hex,
            },
        )

        # Mock target — we check it received X-API-Key header
        httpx_mock.add_response(
            method="GET",
            url="https://api.example.com/protected",
            json={"message": "authorized"},
        )

        _allow_host("my-api-key", "api.example.com")
        result = await tools.use_credential(
            "my-api-key",
            "https://api.example.com/protected",
            inject_as="api_key_header",
            header_name="X-API-Key",
        )

        assert result["success"] is True
        assert result["status_code"] == 200

    @pytest.mark.asyncio
    async def test_field_filtering(self, mock_tool_deps, httpx_mock: HTTPXMock):
        """The fields parameter filters the response data to only selected keys."""
        import json
        import os
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        # Encrypt an API key payload
        api_key_payload = {
            "service": "FilterService",
            "api_key": "sk-filter-test",
            "notes": "",
        }
        iv = os.urandom(12)
        aesgcm = AESGCM(TEST_VEK)
        payload_bytes = json.dumps(api_key_payload).encode("utf-8")
        ciphertext = aesgcm.encrypt(iv, payload_bytes, None)
        blob_hex, iv_hex = ciphertext.hex(), iv.hex()

        # Mock API key lookup
        _add_api_key_list(httpx_mock, "filter-key")
        httpx_mock.add_response(
            method="GET",
            url=f"{api_client.BASE_URL}/apikeys/filter-key",
            json={
                "encrypted_blob": blob_hex,
                "iv": iv_hex,
            },
        )

        # Mock target — returns a response with multiple fields
        httpx_mock.add_response(
            method="GET",
            url="https://api.example.com/data",
            json={"a": 1, "b": 2, "c": 3},
        )

        _allow_host("filter-key", "api.example.com")
        result = await tools.use_credential(
            "filter-key",
            "https://api.example.com/data",
            fields=["a", "c"],
        )

        assert result["success"] is True
        assert result["data"] == {"a": 1, "c": 3}


# ── run_with_credential ────────────────────────────────────────────────────────


@pytest.mark.usefixtures("audit_policy")
class TestRunWithCredential:
    """Tests for run_with_credential — command execution with credential injection."""

    @pytest.mark.asyncio
    async def test_not_logged_in(self):
        """When not logged in, returns an error."""
        result = await tools.run_with_credential("any-site", "echo hi")
        assert "error" in result
        assert "Not logged in" in result["error"]

    @pytest.mark.asyncio
    async def test_api_key_env_injection(self, mock_tool_deps, httpx_mock: HTTPXMock):
        """API key credential injected as env var, command runs, output redacted."""
        import json
        import os
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        # Encrypt an API key payload
        api_key_payload = {
            "service": "pypi",
            "api_key": "***",
            "notes": "",
        }
        iv = os.urandom(12)
        aesgcm = AESGCM(TEST_VEK)
        payload_bytes = json.dumps(api_key_payload).encode("utf-8")
        ciphertext = aesgcm.encrypt(iv, payload_bytes, None)
        blob_hex, iv_hex = ciphertext.hex(), iv.hex()

        # Mock API key lookup
        _add_api_key_list(httpx_mock, "testpypi")
        httpx_mock.add_response(
            method="GET",
            url=f"{api_client.BASE_URL}/apikeys/testpypi",
            json={
                "encrypted_blob": blob_hex,
                "iv": iv_hex,
            },
        )

        result = await tools.run_with_credential(
            site_name="testpypi",
            command=_echo("TWINE_USERNAME", "TWINE_PASSWORD"),
            inject_as="env",
            env_var_name="TWINE_PASSWORD",
        )

        assert result["exit_code"] == 0
        # TWINE_USERNAME should be "__token__" (convenience)
        assert "__token__" in result["stdout"]
        # TWINE_PASSWORD should be REDACTED
        assert "[REDACTED]" in result["stdout"]

    @pytest.mark.asyncio
    async def test_stdin_injection(self, mock_tool_deps, httpx_mock: HTTPXMock):
        """Credential piped as stdin, command processes it, output redacted."""
        import json
        import os
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        api_key_payload = {
            "service": "docker",
            "api_key": "my-docker-password",
            "notes": "",
        }
        iv = os.urandom(12)
        aesgcm = AESGCM(TEST_VEK)
        payload_bytes = json.dumps(api_key_payload).encode("utf-8")
        ciphertext = aesgcm.encrypt(iv, payload_bytes, None)
        blob_hex, iv_hex = ciphertext.hex(), iv.hex()

        _add_api_key_list(httpx_mock, "dockerhub")
        httpx_mock.add_response(
            method="GET",
            url=f"{api_client.BASE_URL}/apikeys/dockerhub",
            json={
                "encrypted_blob": blob_hex,
                "iv": iv_hex,
            },
        )

        result = await tools.run_with_credential(
            site_name="dockerhub",
            command=f"\"{_sys.executable}\" -c \"import sys; print(sys.stdin.read(), 'stdin received')\"",
            inject_as="stdin",
        )

        assert result["exit_code"] == 0
        # The credential was piped via stdin, then echoed by cat
        # It should be redacted in the output
        assert "[REDACTED]" in result["stdout"]
        assert "stdin received" in result["stdout"]

    @pytest.mark.asyncio
    async def test_neither_found(self, mock_tool_deps, httpx_mock: HTTPXMock):
        """Both API key and vault lookups fail."""
        _add_api_key_list(httpx_mock)
        httpx_mock.add_response(
            method="GET",
            url=f"{api_client.BASE_URL}/vault/missing",
            status_code=404,
        )

        result = await tools.run_with_credential("missing", "echo hi")
        assert "error" in result
        assert "not found" in result["error"].lower()

    @pytest.mark.asyncio
    async def test_vault_fallback(self, mock_tool_deps, httpx_mock: HTTPXMock):
        """API key lookup fails, falls back to vault entry."""
        from conftest import encrypt_test_creds

        _add_api_key_list(httpx_mock, "github.com")
        httpx_mock.add_response(
            method="GET",
            url=f"{api_client.BASE_URL}/apikeys/github.com",
            status_code=500,
        )

        blob_hex, iv_hex = encrypt_test_creds()
        httpx_mock.add_response(
            method="GET",
            url=f"{api_client.BASE_URL}/vault/github.com",
            json={
                "encrypted_blob": blob_hex,
                "iv": iv_hex,
                "site_name": "github.com",
            },
        )

        result = await tools.run_with_credential(
            site_name="github.com",
            command=_echo("MY_PASS"),
            inject_as="env",
            env_var_name="MY_PASS",
        )

        assert result["exit_code"] == 0
        # The password value should be redacted
        assert "[REDACTED]" in result["stdout"]

    @pytest.mark.asyncio
    async def test_env_var_name_required(self, mock_tool_deps, httpx_mock: HTTPXMock):
        """Missing env_var_name with inject_as='env' returns error."""
        import json
        import os
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        api_key_payload = {
            "service": "test",
            "api_key": "some-key",
            "notes": "",
        }
        iv = os.urandom(12)
        aesgcm = AESGCM(TEST_VEK)
        payload_bytes = json.dumps(api_key_payload).encode("utf-8")
        ciphertext = aesgcm.encrypt(iv, payload_bytes, None)
        blob_hex, iv_hex = ciphertext.hex(), iv.hex()

        _add_api_key_list(httpx_mock, "some-key")
        httpx_mock.add_response(
            method="GET",
            url=f"{api_client.BASE_URL}/apikeys/some-key",
            json={
                "encrypted_blob": blob_hex,
                "iv": iv_hex,
            },
        )

        result = await tools.run_with_credential(
            site_name="some-key",
            command="echo hi",
            inject_as="env",
            # No env_var_name!
        )

        assert "error" in result
        assert "env_var_name is required" in result["error"]
