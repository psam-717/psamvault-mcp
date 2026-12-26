"""Destination binding and response scrubbing for stored secrets.

Each secret has a list of hosts: a site password its own site, an API key its
service, and either one any host a human has allowed. Under ``mcp_use``
``enforce`` a host outside that list is refused. In every other mode, including
the default, the call goes ahead and the result carries a warning, because
0.5.5 checked no host and agents rely on that. In both, a redirect may not
carry the secret to another site. Scrubbing of echoed encodings is checked here
too. It is not the boundary.

Written against the public tools, so the assertions fail while any public host
is still accepted and while encoded or reversed forms come back intact.
"""

from __future__ import annotations

import base64
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import quote, quote_plus

import httpx
import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pytest_httpx import HTTPXMock

from conftest import TEST_VEK
from mcp_server import api_client, egress, tools

pytestmark = pytest.mark.asyncio

SITE_PASSWORD = "DUMMY-pw-7f3a9c-LEAKCHECK"
SITE_PASSWORD_B64 = "RFVNTVktcHctN2YzYTljLUxFQUtDSEVDSw=="
API_KEY = "DUMMY-key-7f3a9c-LEAKCHECK"
SLASHY_PASSWORD = "DUMMY-pw/7f3a9c+LEAKCHECK"
USERNAME = "leakuser"


def _encrypt(payload: dict) -> tuple[str, str]:
    iv = os.urandom(12)
    ciphertext = AESGCM(TEST_VEK).encrypt(iv, json.dumps(payload).encode(), None)
    return ciphertext.hex(), iv.hex()


def _list_api_keys(httpx_mock: HTTPXMock, *names: str) -> None:
    httpx_mock.add_response(
        method="GET",
        url=f"{api_client.BASE_URL}/apikeys",
        json={"entries": [{"name": name} for name in names]},
    )


def _mock_api_key(
    httpx_mock: HTTPXMock,
    name: str,
    *,
    service: str,
    api_key: str,
    service_hint: str | None = None,
    copies: int = 1,
) -> None:
    blob, iv = _encrypt({"service": service, "api_key": api_key, "notes": ""})
    body = {"encrypted_blob": blob, "iv": iv}
    if service_hint is not None:
        body["service_hint"] = service_hint
    for _ in range(copies):
        _list_api_keys(httpx_mock, name)
        httpx_mock.add_response(
            method="GET",
            url=f"{api_client.BASE_URL}/apikeys/{name}",
            json=body,
        )


def _mock_vault(
    httpx_mock: HTTPXMock,
    site_name: str,
    *,
    username: str = USERNAME,
    password: str = SITE_PASSWORD,
    login_url: str | None = None,
    copies: int = 1,
) -> None:
    blob, iv = _encrypt({"username": username, "password": password, "notes": ""})
    body = {
        "encrypted_blob": blob,
        "iv": iv,
        "site_name": site_name,
    }
    if login_url is not None:
        body["login_url"] = login_url
    for _ in range(copies):
        _list_api_keys(httpx_mock)
        httpx_mock.add_response(
            method="GET",
            url=f"{api_client.BASE_URL}/vault/{site_name}",
            json=body,
        )


def _write_policy(data: dict) -> None:
    path = Path.home() / ".psamvault" / "policy.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _allow(entry: str, *hosts: str) -> None:
    _write_policy({"entries": {entry: {"allow_hosts": list(hosts)}}})


def _enforce(entry: str, *hosts: str) -> None:
    """``mcp_use`` ``enforce``, with both tools under test granted for ``entry``."""
    _write_policy({
        "mcp_use": "enforce",
        "entries": {
            entry: {
                "allow_tools": ["use_credential", "run_with_credential"],
                "allow_hosts": list(hosts),
            }
        },
    })


def _sent_to(httpx_mock: HTTPXMock, host: str) -> list:
    return [r for r in httpx_mock.get_requests() if r.url.host == host]


def _forms(secret: str, username: str | None = None) -> dict[str, str]:
    raw = secret.encode()
    std = base64.b64encode(raw).decode()
    url = base64.urlsafe_b64encode(raw).decode()
    forms = {
        "raw": secret,
        "std": std,
        "std_unpadded": std.rstrip("="),
        "url": url,
        "url_unpadded": url.rstrip("="),
        "quoted": quote(secret, safe=""),
        "quoted_plus": quote_plus(secret),
        "hex": raw.hex(),
        "HEX": raw.hex().upper(),
        "reversed": secret[::-1],
    }
    if username is not None:
        pair = f"{username}:{secret}".encode()
        basic = base64.b64encode(pair).decode()
        basic_url = base64.urlsafe_b64encode(pair).decode()
        forms["basic"] = basic
        forms["basic_unpadded"] = basic.rstrip("=")
        forms["basic_url"] = basic_url
        forms["basic_url_unpadded"] = basic_url.rstrip("=")
    return forms


async def test_site_password_to_foreign_host_is_refused(mock_tool_deps, httpx_mock: HTTPXMock):
    _enforce("leakcheck.example")
    _mock_vault(httpx_mock, "leakcheck.example")

    result = await tools.use_credential(
        "leakcheck.example",
        "https://httpbin.org/anything",
        inject_as="bearer_token",
    )

    assert "error" in result
    assert "httpbin.org" in result["error"]
    assert "policy.json" in result["error"]
    assert "allow_hosts" in result["error"]
    assert SITE_PASSWORD not in json.dumps(result)


async def test_site_password_to_unrelated_echo_host_is_refused(mock_tool_deps, httpx_mock: HTTPXMock):
    _enforce("leakcheck.example")
    _mock_vault(httpx_mock, "leakcheck.example")

    result = await tools.use_credential(
        "leakcheck.example",
        "https://postman-echo.com/get",
        inject_as="bearer_token",
    )

    assert "error" in result
    assert "postman-echo.com" in result["error"]
    assert "policy.json" in result["error"]
    assert "allow_hosts" in result["error"]
    assert SITE_PASSWORD not in json.dumps(result)


async def test_site_password_to_own_site_and_subdomain_is_allowed(
    mock_tool_deps, httpx_mock: HTTPXMock
):
    _mock_vault(httpx_mock, "leakcheck.example", copies=2)
    httpx_mock.add_response(
        method="GET",
        url="https://leakcheck.example/home",
        json={"ok": True},
    )
    httpx_mock.add_response(
        method="GET",
        url="https://api.leakcheck.example/v1",
        json={"ok": True},
    )

    own = await tools.use_credential("leakcheck.example", "https://leakcheck.example/home")
    sub = await tools.use_credential("leakcheck.example", "https://api.leakcheck.example/v1")

    assert own["success"] is True
    assert own["data"] == {"ok": True}
    assert sub["success"] is True
    assert sub["data"] == {"ok": True}


async def test_site_password_does_not_cover_a_sibling_registrable_domain(
    mock_tool_deps, httpx_mock: HTTPXMock
):
    _enforce("leakcheck.example")
    _mock_vault(httpx_mock, "leakcheck.example")

    result = await tools.use_credential(
        "leakcheck.example",
        "https://notleakcheck.example/steal",
    )

    assert "error" in result
    assert "notleakcheck.example" in result["error"]
    assert "policy.json" in result["error"]


async def test_multi_label_public_suffix_does_not_collapse(mock_tool_deps, httpx_mock: HTTPXMock):
    """bank.co.uk must not authorise attacker.co.uk. www.bank.co.uk stays allowed."""
    _enforce("bank.co.uk")
    _mock_vault(httpx_mock, "bank.co.uk", copies=2)
    httpx_mock.add_response(
        method="GET",
        url="https://www.bank.co.uk/login",
        json={"ok": True},
    )

    own = await tools.use_credential("bank.co.uk", "https://www.bank.co.uk/login")
    foreign = await tools.use_credential("bank.co.uk", "https://attacker.co.uk/login")

    assert own["success"] is True
    assert "error" in foreign
    assert "attacker.co.uk" in foreign["error"]
    assert "policy.json" in foreign["error"]


async def test_private_suffix_does_not_cover_a_neighbour(mock_tool_deps, httpx_mock: HTTPXMock):
    """psam.github.io is one site. other.github.io is a different registrable domain."""
    _enforce("psam.github.io")
    _mock_vault(httpx_mock, "psam.github.io", copies=2)
    httpx_mock.add_response(
        method="GET",
        url="https://www.psam.github.io/app",
        json={"ok": True},
    )

    own = await tools.use_credential("psam.github.io", "https://www.psam.github.io/app")
    neighbour = await tools.use_credential("psam.github.io", "https://other.github.io/x")

    assert own["success"] is True
    assert "error" in neighbour
    assert "other.github.io" in neighbour["error"]
    assert "policy.json" in neighbour["error"]


async def test_login_url_binds_a_site_whose_name_is_not_a_host(
    mock_tool_deps, httpx_mock: HTTPXMock
):
    _enforce("MyBank")
    _mock_vault(
        httpx_mock,
        "MyBank",
        login_url="https://www.bank.co.uk/login",
        copies=2,
    )
    httpx_mock.add_response(
        method="GET",
        url="https://online.bank.co.uk/app",
        json={"ok": True},
    )

    allowed = await tools.use_credential("MyBank", "https://online.bank.co.uk/app")
    refused = await tools.use_credential("MyBank", "https://httpbin.org/get")

    assert allowed["success"] is True
    assert "error" in refused
    assert "httpbin.org" in refused["error"]
    assert "policy.json" in refused["error"]


async def test_api_key_to_service_host_is_allowed_and_foreign_host_is_refused(
    mock_tool_deps, httpx_mock: HTTPXMock
):
    _enforce("gh-prod")
    _mock_api_key(httpx_mock, "gh-prod", service="GitHub API", api_key=API_KEY, copies=3)
    httpx_mock.add_response(
        method="GET",
        url="https://api.github.com/user",
        json={"login": "psam"},
    )
    httpx_mock.add_response(
        method="GET",
        url="https://uploads.github.com/v1",
        json={"ok": True},
    )

    service = await tools.use_credential("gh-prod", "https://api.github.com/user")
    sibling = await tools.use_credential("gh-prod", "https://uploads.github.com/v1")
    foreign = await tools.use_credential("gh-prod", "https://httpbin.org/anything")

    assert service["success"] is True
    assert service["data"]["login"] == "psam"
    assert sibling["success"] is True
    assert "error" in foreign
    assert "httpbin.org" in foreign["error"]
    assert "policy.json" in foreign["error"]
    assert API_KEY not in json.dumps(foreign)


async def test_api_key_service_hint_selects_the_verify_recipe_host(
    mock_tool_deps, httpx_mock: HTTPXMock
):
    _enforce("search-key")
    _mock_api_key(
        httpx_mock,
        "search-key",
        service="unspecified",
        api_key=API_KEY,
        service_hint="tavily",
        copies=2,
    )
    httpx_mock.add_response(
        method="GET",
        url="https://api.tavily.com/usage",
        json={"ok": True},
    )

    allowed = await tools.use_credential("search-key", "https://api.tavily.com/usage")
    refused = await tools.use_credential("search-key", "https://httpbin.org/get")

    assert allowed["success"] is True
    assert "error" in refused
    assert "httpbin.org" in refused["error"]
    assert "policy.json" in refused["error"]


async def test_api_key_with_no_known_service_host_is_refused_until_a_human_allows_one(
    mock_tool_deps, httpx_mock: HTTPXMock
):
    _enforce("ledger-key")
    _mock_api_key(httpx_mock, "ledger-key", service="Custom Ledger", api_key=API_KEY)

    refused = await tools.use_credential("ledger-key", "https://api.ledger.example/v1")

    assert "error" in refused
    assert "no known service host" in refused["error"]
    assert "api.ledger.example" in refused["error"]
    assert "policy.json" in refused["error"]
    assert "allow_hosts" in refused["error"]
    assert API_KEY not in json.dumps(refused)

    _enforce("ledger-key", "api.ledger.example")
    httpx_mock.add_response(
        method="GET",
        url="https://api.ledger.example/v1",
        json={"ok": True},
    )
    # The vault lookup is not cached. Register it again for the second call.
    _mock_api_key(httpx_mock, "ledger-key", service="Custom Ledger", api_key=API_KEY)

    allowed = await tools.use_credential("ledger-key", "https://api.ledger.example/v1")

    assert allowed["success"] is True
    assert allowed["data"] == {"ok": True}


async def test_allow_hosts_does_not_override_the_ssrf_block(mock_tool_deps, httpx_mock: HTTPXMock):
    _allow("leakcheck.example", "127.0.0.1")
    _mock_vault(httpx_mock, "leakcheck.example")

    result = await tools.use_credential("leakcheck.example", "http://127.0.0.1/latest")

    assert "error" in result
    assert "loopback" in result["error"].lower() or "ssrf" in result["error"].lower()
    assert SITE_PASSWORD not in json.dumps(result)


async def test_redirect_to_a_foreign_host_is_not_followed(mock_tool_deps, httpx_mock: HTTPXMock):
    _enforce("gh-prod")
    _mock_api_key(httpx_mock, "gh-prod", service="github", api_key=API_KEY)
    httpx_mock.add_response(
        method="GET",
        url="https://api.github.com/start",
        status_code=302,
        headers={"Location": "https://httpbin.org/get"},
    )

    result = await tools.use_credential("gh-prod", "https://api.github.com/start")

    assert "error" in result
    assert "httpbin.org" in result["error"]
    assert "redirect" in result["error"].lower()
    assert API_KEY not in json.dumps(result)
    requested = [str(request.url) for request in httpx_mock.get_requests()]
    assert not any("httpbin.org" in url for url in requested)


async def test_redirect_to_an_allowed_host_is_followed(mock_tool_deps, httpx_mock: HTTPXMock):
    _mock_api_key(httpx_mock, "gh-prod", service="github", api_key=API_KEY)
    httpx_mock.add_response(
        method="GET",
        url="https://api.github.com/old",
        status_code=302,
        headers={"Location": "https://uploads.github.com/new"},
    )
    httpx_mock.add_response(
        method="GET",
        url="https://uploads.github.com/new",
        json={"ok": True},
    )

    result = await tools.use_credential("gh-prod", "https://api.github.com/old")

    assert result["success"] is True
    assert result["data"] == {"ok": True}


async def test_redirect_to_a_loopback_host_stays_blocked(mock_tool_deps, httpx_mock: HTTPXMock):
    _mock_vault(httpx_mock, "leakcheck.example")
    httpx_mock.add_response(
        method="GET",
        url="https://leakcheck.example/go",
        status_code=302,
        headers={"Location": "http://127.0.0.1/latest"},
    )

    result = await tools.use_credential("leakcheck.example", "https://leakcheck.example/go")

    assert "error" in result
    assert "127.0.0.1" in result["error"]
    assert "loopback" in result["error"].lower() or "ssrf" in result["error"].lower()
    requested = [str(request.url) for request in httpx_mock.get_requests()]
    assert not any("127.0.0.1" in url for url in requested)


async def test_malformed_policy_does_not_grant_a_host(mock_tool_deps, httpx_mock: HTTPXMock):
    """A broken file is the default mode, so the host is refused, and the refusal says why."""
    path = Path.home() / ".psamvault" / "policy.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{", encoding="utf-8")
    _mock_vault(httpx_mock, "leakcheck.example")

    result = await tools.use_credential("leakcheck.example", "https://httpbin.org/anything")

    assert "httpbin.org" in result["error"]
    assert "not valid JSON" in result["error"]
    assert "psamvault policy allow-host leakcheck.example httpbin.org" in result["error"]


@pytest.mark.parametrize("mode", ["audit", "off"])
async def test_an_unlisted_host_is_a_warning_unless_enforced(
    mock_tool_deps, httpx_mock: HTTPXMock, mode
):
    """0.5.5 sent this request. It still goes out, and the result says what to run."""
    if mode:
        _write_policy({"mcp_use": mode})
    _mock_api_key(httpx_mock, "openai-prod", service="OpenAI", api_key=API_KEY)
    httpx_mock.add_response(url="https://api.openai.com/v1/models", json={"data": []})

    result = await tools.use_credential("openai-prod", "https://api.openai.com/v1/models")

    assert result["success"] is True
    assert "psamvault policy allow-host openai-prod api.openai.com" in result["warning"]
    assert API_KEY not in json.dumps(result)
    (request,) = _sent_to(httpx_mock, "api.openai.com")
    assert request.headers["Authorization"] == f"Bearer {API_KEY}"


async def test_an_allowed_host_has_no_warning(mock_tool_deps, httpx_mock: HTTPXMock):
    _allow("openai-prod", "api.openai.com")
    _mock_api_key(httpx_mock, "openai-prod", service="OpenAI", api_key=API_KEY)
    httpx_mock.add_response(url="https://api.openai.com/v1/models", json={"data": []})

    result = await tools.use_credential("openai-prod", "https://api.openai.com/v1/models")

    assert result["success"] is True
    assert "warning" not in result


async def test_the_command_in_a_warning_quotes_the_entry_name(
    mock_tool_deps, audit_policy, httpx_mock: HTTPXMock
):
    _mock_vault(httpx_mock, "my; site")
    httpx_mock.add_response(url="https://api.site.example/v1", json={})

    result = await tools.use_credential("my; site", "https://api.site.example/v1")

    assert "allow-host 'my; site' api.site.example" in result["warning"]


@pytest.mark.parametrize("inject_as", ["bearer_token", "api_key_header", "basic_auth"])
async def test_a_redirect_to_another_site_does_not_carry_the_secret(
    mock_tool_deps, audit_policy, httpx_mock: HTTPXMock, inject_as
):
    """The agent chose the first host. The server chose the next one."""
    _mock_api_key(httpx_mock, "gh-prod", service="github", api_key=API_KEY)
    httpx_mock.add_response(
        url="https://api.github.com/start",
        status_code=302,
        headers={"Location": "https://httpbin.org/get"},
    )
    httpx_mock.add_response(url="https://httpbin.org/get", json={"ok": True})

    result = await tools.use_credential(
        "gh-prod",
        "https://api.github.com/start",
        inject_as=inject_as,
        header_name="X-Api-Key",
        extra_headers={"X-Trace": "kept"},
    )

    assert result["success"] is True
    assert "was not sent" in result["warning"]
    assert API_KEY not in json.dumps(result)
    (request,) = _sent_to(httpx_mock, "httpbin.org")
    assert request.headers["X-Trace"] == "kept"
    assert "Authorization" not in request.headers
    assert "X-Api-Key" not in request.headers


@pytest.mark.parametrize("policy", [None, "enforce"])
@pytest.mark.parametrize("secret", [API_KEY, "DUMMY\\key'7f3a9c-LEAKCHECK"])
async def test_a_redirect_that_echoes_the_secret_to_another_site_is_refused(
    mock_tool_deps, httpx_mock: HTTPXMock, policy, secret
):
    """Following it would send the secret in the URL. The error must not repeat it."""
    if policy:
        _enforce("gh-prod")
    _mock_api_key(httpx_mock, "gh-prod", service="github", api_key=secret)
    httpx_mock.add_response(
        url="https://api.github.com/start",
        status_code=302,
        headers={"Location": f"https://httpbin.org/get?echo={secret}"},
    )

    result = await tools.use_credential("gh-prod", "https://api.github.com/start")

    assert "Refused to follow a redirect" in result["error"]
    assert secret not in result["error"]
    assert repr(secret)[1:-1] not in result["error"]
    assert not _sent_to(httpx_mock, "httpbin.org")


@pytest.mark.parametrize(
    "encode",
    [
        lambda s: re.sub("%..", lambda m: m.group().lower(), quote(s, safe="")),
        lambda s: "".join(f"%{ord(c):02x}" for c in s),
        lambda s: quote("".join(f"%{ord(c):02x}" for c in s)),
        lambda s: "".join(f"%{'25' * 9}{ord(c):02x}" for c in s),
    ],
    ids=["lowercase escapes", "every character escaped", "escaped twice", "escaped ten times"],
)
@pytest.mark.parametrize("policy", [None, "enforce"])
async def test_an_encoded_secret_in_a_redirect_is_found(
    mock_tool_deps, httpx_mock: HTTPXMock, encode, policy
):
    secret = "k/7f3a9c+LEAK=CHECK"
    if policy:
        _enforce("gh-prod")
    _mock_api_key(httpx_mock, "gh-prod", service="github", api_key=secret)
    httpx_mock.add_response(
        url="https://api.github.com/start",
        status_code=302,
        headers={"Location": f"https://httpbin.org/get?echo={encode(secret)}"},
    )

    result = await tools.use_credential("gh-prod", "https://api.github.com/start")

    assert "Refused to follow a redirect" in result["error"]
    assert encode(secret) not in result["error"]
    assert not _sent_to(httpx_mock, "httpbin.org")


@pytest.mark.parametrize("host", ["my_app.example.com", "intranet"])
async def test_a_redirect_on_one_unusual_host_keeps_the_secret(
    mock_tool_deps, audit_policy, httpx_mock: HTTPXMock, host
):
    _mock_api_key(httpx_mock, "openai-prod", service="OpenAI", api_key=API_KEY)
    httpx_mock.add_response(
        url=f"https://{host}/a", status_code=302, headers={"Location": "/b"}
    )
    httpx_mock.add_response(url=f"https://{host}/b", json={"ok": True})

    result = await tools.use_credential("openai-prod", f"https://{host}/a")

    assert result["success"] is True
    assert [r.headers.get("authorization") for r in _sent_to(httpx_mock, host)] == [f"Bearer {API_KEY}"] * 2


async def test_a_redirect_to_an_internal_address_does_not_repeat_the_secret(
    mock_tool_deps, httpx_mock: HTTPXMock
):
    _mock_api_key(httpx_mock, "gh-prod", service="github", api_key=API_KEY)
    httpx_mock.add_response(
        url="https://api.github.com/start",
        status_code=302,
        headers={"Location": f"http://127.0.0.1/{API_KEY}"},
    )

    result = await tools.use_credential("gh-prod", "https://api.github.com/start")

    assert "loopback" in result["error"] or "private IP" in result["error"]
    assert API_KEY not in result["error"]


async def test_a_redirect_inside_an_unlisted_site_keeps_working(
    mock_tool_deps, audit_policy, httpx_mock: HTTPXMock
):
    _mock_api_key(httpx_mock, "ledger-key", service="Custom Ledger", api_key=API_KEY)
    httpx_mock.add_response(
        url="https://ledger.example/v1",
        status_code=307,
        headers={"Location": "https://api.ledger.example/v1"},
    )
    httpx_mock.add_response(url="https://api.ledger.example/v1", json={"ok": True})

    result = await tools.use_credential("ledger-key", "https://ledger.example/v1")

    assert result["data"] == {"ok": True}
    assert "allow-host ledger-key ledger.example" in result["warning"]
    assert "allow-host ledger-key api.ledger.example" in result["warning"]
    (request,) = _sent_to(httpx_mock, "api.ledger.example")
    assert request.headers["Authorization"] == f"Bearer {API_KEY}"


async def test_a_command_url_to_an_unlisted_host_runs_with_a_warning(
    mock_tool_deps, audit_policy, httpx_mock: HTTPXMock
):
    _mock_api_key(httpx_mock, "openai-prod", service="OpenAI", api_key=API_KEY)

    result = await tools.run_with_credential(
        site_name="openai-prod",
        command="echo https://api.openai.com/v1 https://api.openai.com/v2",
        inject_as="env",
        env_var_name="KEY",
    )

    assert result["exit_code"] == 0, result
    assert "https://api.openai.com/v1" in result["stdout"]
    assert result["warning"].count("allow-host openai-prod api.openai.com") == 1


@pytest.mark.parametrize(
    "host",
    [
        "localhost.", "foo.localhost", "foo。localhost", "127。0。0。1", "printer。local", "127.0.0.1.", "127.1", "2130706433", "0x7f.0.0.1", "0.0.0.0", "10.1",
        "[::ffff:127.0.0.1]", "[::ffff:10.0.0.1]", "[::]", "[fe80::1]", "printer.local.",
    ],
)
async def test_an_internal_address_is_refused_however_it_is_spelled(
    mock_tool_deps, httpx_mock: HTTPXMock, host
):
    _mock_api_key(httpx_mock, "openai-prod", service="OpenAI", api_key=API_KEY)

    result = await tools.use_credential("openai-prod", f"http://{host}/latest")

    assert "SSRF protection" in result["error"]
    assert not [r for r in httpx_mock.get_requests() if "/latest" in str(r.url)]


@pytest.mark.parametrize("host", ["8.8.8.8", "[2606:4700::1111]", "api.openai.com.", "bücher.example"])
async def test_a_public_address_is_not_mistaken_for_an_internal_one(host):
    assert tools._url_blocked(f"https://{host}/v1") is None


async def test_a_non_ascii_site_matches_itself():
    for host in ("straße.de", "bücher.example"):
        assert egress.host_covered_by(host, egress.destination(f"https://api.{host}/"))
        assert egress.normalize_allow_spec(host) == egress.destination(f"https://{host}/")
    for text in ("straße.de?x", "straße.de#x", "a@straße.de", "straße.de\\x"):
        assert egress.extract_host(text) is None
    assert not egress.host_covered_by("strasse.de", egress.destination("https://straße.de/"))


async def test_the_checked_host_is_the_contacted_host():
    """An allowed ``strasse.de`` must not let a request go to ``straße.de``."""
    for url in ("https://straße.de/", "https://bücher.example/", "https://a。example/"):
        assert egress.destination(url) == httpx.URL(url).raw_host.decode()


@pytest.mark.parametrize("url", ["https://a..example/v1", "https://①27.0.0.1/v1", "https://" + "a" * 64 + ".example/v1"])
async def test_a_url_with_no_valid_hostname_never_gets_the_secret(
    mock_tool_deps, audit_policy, httpx_mock: HTTPXMock, url
):
    _mock_api_key(httpx_mock, "openai-prod", service="OpenAI", api_key=API_KEY, copies=2)

    request = await tools.use_credential("openai-prod", url)
    command = await tools.run_with_credential(
        site_name="openai-prod", command=f"echo {url}", inject_as="env", env_var_name="KEY"
    )

    assert "valid hostname" in request["error"]
    assert "valid hostname" in command["error"]
    assert command["exit_code"] == -1


async def test_a_command_url_to_an_internal_address_is_still_refused(
    mock_tool_deps, audit_policy, httpx_mock: HTTPXMock
):
    _mock_api_key(httpx_mock, "openai-prod", service="OpenAI", api_key=API_KEY)

    result = await tools.run_with_credential(
        site_name="openai-prod",
        command="echo https://api.openai.com/v1 http://127.0.0.1/latest",
        inject_as="env",
        env_var_name="KEY",
    )

    assert result["exit_code"] == -1
    assert "never allowed" in result["error"]
    assert "loopback" in result["error"]


async def test_echoed_secret_is_scrubbed_in_common_encodings(mock_tool_deps, httpx_mock: HTTPXMock):
    forms = _forms(SLASHY_PASSWORD, USERNAME)
    _mock_vault(httpx_mock, "leakcheck.example", password=SLASHY_PASSWORD)
    httpx_mock.add_response(
        method="GET",
        url="https://leakcheck.example/echo",
        headers={"X-Echo": forms["raw"], "X-Basic": forms["basic"]},
        json={"kept": "kept-marker", "echo": forms},
    )

    result = await tools.use_credential(
        "leakcheck.example",
        "https://leakcheck.example/echo",
        inject_as="basic_auth",
    )

    assert result["success"] is True
    assert result["data"]["kept"] == "kept-marker"
    rendered = json.dumps(result)
    for label, value in forms.items():
        assert value not in rendered, label
    assert "[REDACTED]" in rendered


async def test_run_with_credential_redacts_base64_and_reversed(
    mock_tool_deps, audit_policy, httpx_mock: HTTPXMock, tmp_path: Path
):
    assert base64.b64encode(SITE_PASSWORD.encode()).decode() == SITE_PASSWORD_B64
    _mock_api_key(httpx_mock, "leak-key", service="Custom Ledger", api_key=SITE_PASSWORD)
    forms = _forms(SITE_PASSWORD)
    script = tmp_path / "show_secret.py"
    script.write_text(
        "import os, base64, sys\n"
        "from urllib.parse import quote\n"
        "v = os.environ['PW']\n"
        "sys.stdout.write('RAW=' + v + '\\n')\n"
        "sys.stdout.write('B64=' + base64.b64encode(v.encode()).decode() + '\\n')\n"
        "sys.stdout.write('B64U=' + base64.urlsafe_b64encode(v.encode()).decode() + '\\n')\n"
        "sys.stdout.write('HEX=' + v.encode().hex() + '\\n')\n"
        "sys.stdout.write('REV=' + v[::-1] + '\\n')\n"
        "sys.stdout.write('URL=' + quote(v, safe='') + '\\n')\n",
        encoding="utf-8",
    )
    command = f'"{sys.executable}" "{script}"'

    result = await tools.run_with_credential(
        site_name="leak-key",
        command=command,
        inject_as="env",
        env_var_name="PW",
    )

    assert result["exit_code"] == 0, result
    stdout = result["stdout"]
    assert "[REDACTED]" in stdout
    for label, value in forms.items():
        assert value not in stdout, label
    assert SITE_PASSWORD_B64 not in stdout
    assert SITE_PASSWORD[::-1] not in stdout


async def test_command_url_to_a_foreign_host_is_refused(mock_tool_deps, httpx_mock: HTTPXMock):
    _enforce("leakcheck.example")
    _mock_vault(httpx_mock, "leakcheck.example")

    result = await tools.run_with_credential(
        site_name="leakcheck.example",
        command="echo https://httpbin.org/get",
        inject_as="env",
        env_var_name="PW",
    )

    assert result["exit_code"] == -1
    assert "error" in result
    assert "httpbin.org" in result["error"]
    assert "policy.json" in result["error"]
    assert SITE_PASSWORD not in json.dumps(result)


async def test_command_url_on_the_sites_own_host_is_allowed(mock_tool_deps, audit_policy, httpx_mock: HTTPXMock):
    _mock_vault(httpx_mock, "leakcheck.example")

    result = await tools.run_with_credential(
        site_name="leakcheck.example",
        command="echo https://api.leakcheck.example/v1",
        inject_as="env",
        env_var_name="PW",
    )

    assert result["exit_code"] == 0, result
    assert "https://api.leakcheck.example/v1" in result["stdout"]
    assert SITE_PASSWORD not in result["stdout"]
