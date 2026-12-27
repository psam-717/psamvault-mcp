"""Version 2 entries: the vectors the CLI shares, and a server that answers with something else."""
from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest
from conftest import TEST_VEK
from cryptography.exceptions import InvalidTag
from pytest_httpx import HTTPXMock

from mcp_server import api_client, entries, session, tools

VECTORS = json.loads((Path(__file__).parent / "vectors" / "crypto_v2.json").read_text(encoding="utf-8"))
VEK = bytes.fromhex(VECTORS["vek"])
OURS = [sample for sample in VECTORS["entries"] if sample["kind"] in (entries.VAULT, entries.API_KEY)]
USER = OURS[0]["user_id"]
TOKEN = "h." + base64.urlsafe_b64encode(json.dumps({"sub": USER}).encode()).rstrip(b"=").decode() + ".s"
SITE = {"username": "ada", "password": "s3cret-site-password", "notes": "", "login_url": "https://github.com/login"}
KEY = {"service": "github", "api_key": "sk-bound-secret-991", "notes": ""}


@pytest.mark.parametrize("sample", OURS, ids=lambda sample: sample["kind"])
def test_the_vectors_open_and_a_new_seal_opens_too(sample):
    place = (VEK, sample["user_id"], sample["kind"], sample["id"], sample["name"])
    assert entries.open_entry(*place, sample["encrypted_blob"], sample["iv"]) == sample["data"]
    assert entries.open_entry(*place, *entries.seal_entry(*place, sample["data"])) == sample["data"]


def test_an_entry_does_not_open_anywhere_else():
    sample = OURS[0]
    right = [USER, sample["kind"], sample["id"], sample["name"]]
    for position, wrong in enumerate(["another-user", "api_key", "another-id", "gitlab.com"]):
        place = [*right[:position], wrong, *right[position + 1:]]
        with pytest.raises(InvalidTag):
            entries.open_entry(VEK, *place, sample["encrypted_blob"], sample["iv"])


def _row(kind: str, name: str, data: dict, **labels) -> dict:
    field = "name" if kind == entries.API_KEY else "site_name"
    return {field: name, **entries.seal(TEST_VEK, TOKEN, 2, kind, name, data), **labels}


def _nothing_leaked(result: dict) -> None:
    for secret in (SITE["password"], KEY["api_key"]):
        assert secret not in json.dumps(result)


@pytest.fixture
def signed_in(mock_tool_deps, monkeypatch):
    monkeypatch.setattr(tools, "get_access_token", lambda: TOKEN)
    monkeypatch.setattr(tools, "get_auth_version", lambda: 2)


@pytest.fixture
def serve(signed_in, monkeypatch):
    """Answer any lookup with this row, as a server could."""
    def answer(key: dict | None = None, site: dict | None = None):
        async def get_key(_token, name):
            if key is None:
                raise api_client.ApiKeyLookupError(name)
            return api_client._ResolvedEntry(key, key["name"])

        async def get_site(_token, name):
            return site

        monkeypatch.setattr(api_client, "get_api_key_entry", get_key)
        monkeypatch.setattr(api_client, "get_vault_entry", get_site)

    return answer


# ── reading ──────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_bound_key_is_used(serve, httpx_mock: HTTPXMock):
    serve(key=_row(entries.API_KEY, "app/.env/gh", KEY))
    httpx_mock.add_response(url="https://api.github.com/user", json={"ok": True})
    result = await tools.use_credential("gh", "https://api.github.com/user")
    assert result["status_code"] == 200
    assert httpx_mock.get_requests()[0].headers["Authorization"] == f"Bearer {KEY['api_key']}"


@pytest.mark.asyncio
async def test_another_entry_under_the_right_name_is_refused(serve):
    serve(site={**_row(entries.VAULT, "bank.example", SITE), "site_name": "github.com"})
    result = await tools.use_credential("github.com", "https://github.com/x")
    assert "is not that entry" in result["error"]
    _nothing_leaked(result)


@pytest.mark.asyncio
async def test_one_entrys_contents_in_anothers_row_are_refused(serve):
    mine, other = (_row(entries.API_KEY, name, KEY) for name in ("gh", "bank"))
    serve(key={**mine, "encrypted_blob": other["encrypted_blob"], "iv": other["iv"]})
    result = await tools.use_credential("gh", "https://api.github.com/user")
    assert "is not that entry" in result["error"]
    _nothing_leaked(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("labels", [
    {"login_url": "https://evil.example/login"}, {"service_hint": "evil.example"}, {"name": "evil.example"},
])
async def test_the_labels_beside_a_bound_entry_open_no_host(serve, labels):
    """In version 1 a login URL or a service hint from the server widened where a secret may go."""
    serve(site={**_row(entries.VAULT, "github.com", SITE), **labels})
    refused = await tools.use_credential("github.com", "https://evil.example/x")
    assert "Refused to send the site password" in refused["error"]
    if "name" not in labels:
        serve(key=_row(entries.API_KEY, "gh", KEY, **labels))
        refused = await tools.use_credential("gh", "https://evil.example/x")
        assert "Refused to send API key" in refused["error"]


@pytest.mark.asyncio
async def test_the_sealed_login_url_does_count(serve, httpx_mock: HTTPXMock):
    data = {**SITE, "login_url": "https://login.github-sso.example/start"}
    serve(site=_row(entries.VAULT, "work", data))
    httpx_mock.add_response(url="https://login.github-sso.example/api", json={})
    assert (await tools.use_credential("work", "https://login.github-sso.example/api"))["status_code"] == 200


@pytest.mark.asyncio
async def test_key_notes_come_from_the_encrypted_part(signed_in, httpx_mock: HTTPXMock):
    noted = {**KEY, "notes": "read only"}
    moved = {**_row(entries.API_KEY, "bank", noted), "name": "pypi"}
    httpx_mock.add_response(
        url=f"{api_client.BASE_URL}/apikeys/export/all",
        json=[_row(entries.API_KEY, "gh", noted, notes="stale"), moved],
    )
    result = await tools.list_api_keys()
    assert [item["notes"] for item in result["api_keys"]] == ["read only", "(could not decrypt)"]
    _nothing_leaked(result)


@pytest.mark.asyncio
async def test_usernames_come_from_the_encrypted_part(signed_in, httpx_mock: HTTPXMock):
    moved = {**_row(entries.VAULT, "bank.example", SITE), "site_name": "gitlab.com"}
    httpx_mock.add_response(
        url=f"{api_client.BASE_URL}/vault/export/all",
        json=[_row(entries.VAULT, "github.com", SITE, username_hint="a stale copy"), moved],
    )
    result = await tools.list_vault_sites()
    assert result == {"total": 2, "sites": [
        {"site_name": "github.com", "username_hint": "ada"},
        {"site_name": "gitlab.com", "username_hint": None},
    ]}


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", [
    {"encrypted_blob": "not hex"}, {"iv": "ab"}, {"iv": None}, {"id": None}, {"format_version": 1, "iv": ""},
])
async def test_a_damaged_row_costs_only_its_own_username(signed_in, httpx_mock: HTTPXMock, damage):
    damaged = {**_row(entries.VAULT, "gitlab.com", SITE), **damage}
    httpx_mock.add_response(
        url=f"{api_client.BASE_URL}/vault/export/all", json=[_row(entries.VAULT, "github.com", SITE), damaged]
    )
    result = await tools.list_vault_sites()
    assert [site["username_hint"] for site in result["sites"]] == ["ada", None]


@pytest.mark.asyncio
async def test_that_a_site_exists_is_said_even_when_its_entry_cannot_be_read(signed_in, httpx_mock: HTTPXMock):
    httpx_mock.add_response(
        url=f"{api_client.BASE_URL}/vault/proxy/check/github.com",
        json={"exists": True, "site_name": "github.com", "username_hint": "stale"},
    )
    httpx_mock.add_response(url=f"{api_client.BASE_URL}/vault/github.com", status_code=500)
    assert await tools.check_credential_exists("github.com") == {
        "exists": True, "site_name": "github.com", "username_hint": None,
    }


# ── writing ──────────────────────────────────────────────────────────────────


def _posted(httpx_mock: HTTPXMock) -> dict:
    (request,) = [request for request in httpx_mock.get_requests() if request.method == "POST"]
    return json.loads(request.content)


@pytest.mark.asyncio
async def test_a_generated_password_is_bound(signed_in, httpx_mock: HTTPXMock):
    httpx_mock.add_response(url=f"{api_client.BASE_URL}/vault/proxy/check/New.example", json={"exists": False})
    httpx_mock.add_response(method="POST", url=f"{api_client.BASE_URL}/vault", json={})
    assert (await tools.generate_and_store_password("New.example", username="ada"))["created"] is True
    body = _posted(httpx_mock)
    assert body["format_version"] == 2 and "username_hint" not in body
    assert "ada" not in body.values()
    stored = {**body, "site_name": "new.example"}
    assert entries.open_row(TEST_VEK, TOKEN, entries.VAULT, stored)["username"] == "ada"


@pytest.mark.asyncio
async def test_a_captured_key_is_bound(signed_in, httpx_mock: HTTPXMock, tmp_path):
    (tmp_path / ".env").write_text("OPENAI_API_KEY=sk-proj-abcdefghijklmnopqrstuvwxyz0123456789ABCD\n")
    httpx_mock.add_response(method="POST", url=f"{api_client.BASE_URL}/apikeys", json={})
    result = await tools.scan_and_protect(str(tmp_path), project_name="App")
    assert result["captured_count"] == 1
    body = _posted(httpx_mock)
    assert body["format_version"] == 2
    opened = entries.open_row(TEST_VEK, TOKEN, entries.API_KEY, {**body, "name": "app/.env/openai_api_key"})
    assert opened["api_key"].startswith("sk-proj-")


def test_the_account_version_comes_from_the_session(mock_session, monkeypatch):
    values = {}
    monkeypatch.setattr(session, "_keyring_get", values.get)
    assert session.get_auth_version() == 1  # saved by a psamvault before 0.9
    values["session.auth_version"] = "2"
    assert session.get_auth_version() == 2
