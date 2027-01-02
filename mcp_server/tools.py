"""
psamvault MCP tools.

These are the tools exposed to AI agents. Each tool is designed so that
the agent can orchestrate credential use without ever seeing the plaintext
value.

Tools are organised into 3 groups:

  🛠  Entry & Orientation (get_version, search_vault_tools)
      — always start here to discover what to use.

  🔐  Site Authentication (list_vault_sites, check_credential_exists,
                            get_username_for_site, browser_login,
                            generate_and_store_password)
      — end-to-end: discover, check, log into websites, and store a new password.

  🔑  API Key Operations (list_api_keys, use_credential,
                           run_with_credential, scan_and_protect,
                           export_key_to_mcp_config, verify_api_key)
      — all tools that deal with API keys: discover, use, inject, and protect.

Key architecture note:
  All sensitive session values (VEK, tokens, kdf_salt) are stored in the
  OS keychain (macOS Keychain, Windows Credential Manager, Linux Secret
  Service) by the psamvault CLI at login time. The MCP server reads the
  VEK from the keychain on every credential access via session.get_vek().
  No key derivation is needed here — the CLI did all the derivation work
  (HMAC → PBKDF2 → AES-GCM-decrypt) at login time.

browser_login architecture:
  The MCP server directly manages a singleton Playwright Chromium instance.
  No subprocess daemon is needed — Playwright imports live in-process,
  eliminating the fragile process chain that caused connection errors with
  certain MCP clients (e.g. Goose). If the browser crashes during use, the
  next browser_login call auto-recovers by launching a new instance.
"""

import asyncio
import base64
import ipaddress
import json
import os
import re
import socket
import sys
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx
from cryptography.exceptions import InvalidTag

from mcp_server import api_client, browser_launch, command_line, config_targets, destinations, egress, entries, limits
from mcp_server import policy as mcp_policy
from mcp_server.redact import redact_obj, redact_text, redact_url
from mcp_server import verify as verify_executor
from mcp_server import verify_recipes
from mcp_server.entries import API_KEY, VAULT
from mcp_server.log import get_logger
from mcp_server.session import (
    get_access_token,
    get_auth_version,
    get_vek,
    is_logged_in,
    keyring_problem,
    probe_keyring,
)

# Private / loopback IP blocks blocked as SSRF protection
_PRIVATE_IP_BLOCKS = [
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
]

# Response headers that must never reach the agent context
_SENSITIVE_RESPONSE_HEADERS = frozenset({
    "set-cookie",
    "authorization",
    "www-authenticate",
    "proxy-authenticate",
    "set-cookie2",
})


def _as_ip(hostname: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """The address a connection to ``hostname`` would use, when it spells one.

    Sockets accept more spellings than ``ipaddress`` does: ``127.1``, ``2130706433``
    and ``0x7f.0.0.1`` are all 127.0.0.1, and so is ``::ffff:127.0.0.1``.
    """
    try:
        addr = ipaddress.ip_address(hostname.split("%", 1)[0])
    except ValueError:
        try:
            addr = ipaddress.IPv4Address(socket.inet_aton(hostname))
        except (OSError, ValueError):
            return None
    return getattr(addr, "ipv4_mapped", None) or addr


def _reject_internal_target(url: str) -> str | None:
    """Return an error message if *url* targets a loopback or private IP.

    Returns ``None`` when the target is considered safe (public hostname
    or public IP literal).  This prevents SSRF — an attacker who tricks
    the agent into calling ``use_credential`` with a crafted ``target_url``
    cannot make the server send authenticated requests to internal services.

    Hostname literals (``localhost``, ``*.local``, ``*.internal``) are
    blocked immediately, and so is any name under ``.localhost``.  IP
    literals are checked against well-known private and link-local ranges.
    A public name is not resolved, so one whose DNS record points at a
    private address is not caught here.
    """
    parsed = urlparse(url)
    # The normalised host: ``127。0。0。1`` is an address once it is normalised.
    hostname = egress.destination(url) or (parsed.hostname or "").strip()

    if not hostname:
        return "target_url has no hostname"

    # ``localhost.`` is ``localhost``: the trailing dot only marks a full name.
    lower = hostname.lower().rstrip(".")

    # --- Block known internal-only hostnames ---
    if lower in ("localhost", "localhost.localdomain",
                 "127.0.0.1", "::1", "0.0.0.0",
                 "[::1]") or lower.endswith(".localhost"):
        return (
            f"target_url host '{hostname}' is a loopback address — "
            "SSRF protection blocked the request"
        )

    if lower.endswith(".local") or lower.endswith(".internal"):
        return (
            f"target_url host '{hostname}' is an internal-only domain "
            "(.local / .internal) — SSRF protection blocked the request"
        )

    # --- If the hostname is a literal IP, check against private blocks ---
    addr = _as_ip(lower)

    if addr is not None:
        for block in _PRIVATE_IP_BLOCKS:
            if addr in block:
                return (
                    f"target_url host '{hostname}' is a private IP address "
                    f"(within {block}) — SSRF protection blocked the request"
                )
        # Public IP literal — allowed.

    return None


# Redirects we will follow only when the next host is still allowed.
_REDIRECT_STATUS = frozenset({301, 302, 303, 307, 308})
_MAX_REDIRECTS = 5


def _entry_names(site_name: str, encrypted_entry: dict) -> list[str]:
    """Caller name, resolved stored name, and names the entry itself carries."""
    names = [site_name]
    resolved = getattr(encrypted_entry, "resolved_name", None)
    if isinstance(resolved, str) and resolved:
        names.append(resolved)
    for key in ("name", "site_name"):
        value = encrypted_entry.get(key)
        if isinstance(value, str) and value:
            names.append(value)
    return names


def _service_label(encrypted_entry: dict) -> str | None:
    """The readable service name, for an entry that has none sealed inside. Not for version 2."""
    return None if entries.is_bound(encrypted_entry) else encrypted_entry.get("service_hint")


def _binding_kwargs(
    site_name: str,
    encrypted_entry: dict,
    decrypted: dict,
    entry_type: str,
) -> dict:
    if entries.is_bound(encrypted_entry):
        # The labels beside the blob are the server's word. The name was checked against the sealed one.
        resolved = getattr(encrypted_entry, "resolved_name", None)
        encrypted_entry = {"name": resolved} if resolved else {}
    names = _entry_names(site_name, encrypted_entry)
    if entry_type == "vault":
        candidates = [site_name]
        for source in (encrypted_entry, decrypted):
            for key in ("site_name", "login_url"):
                value = source.get(key)
                if isinstance(value, str) and value:
                    candidates.append(value)
        return {
            "entry_type": "vault",
            "entry_names": names,
            "site_candidates": candidates,
            "service_identifiers": [],
        }
    identifiers = [
        str(decrypted.get("service") or ""),
        str(encrypted_entry.get("service_hint") or ""),
        *names,
    ]
    return {
        "entry_type": "api_key",
        "entry_names": names,
        "site_candidates": [],
        "service_identifiers": identifiers,
    }


def _url_blocked(url: str) -> str | None:
    """Why no mode sends a secret to ``url``: no usable host, or an internal address.

    SSRF wins over allow_hosts: a private or loopback target is refused even
    when a human listed it.
    """
    if egress.destination(url) is None:
        return "target_url must be an absolute http or https URL with a valid hostname."
    return _reject_internal_target(url)


logger = get_logger()


def _session_block() -> dict | None:
    """None when a session can be used.

    Called only after MCP-use has allowed the tool, so a refusal does not read
    the keyring. ``probe_keyring`` refreshes the failure: a lock recorded on an
    earlier call is not reused once the keyring answers again. A locked or
    unreachable keyring is that ``✗`` message. A missing session is the login
    sentence.
    """
    problem = probe_keyring()
    if problem:
        return {"error": problem}
    if is_logged_in():
        return None
    problem = keyring_problem()
    if problem:
        return {"error": problem}
    return {"error": "Not logged in. Run 'psamvault login' in your terminal first."}


async def _require_mcp_use(tool: str, entry: str | None, **recorded) -> dict | None:
    """Refuse this use before ``get_vek()`` when policy says so.

    ``None`` means the call may continue. The audit row is already written.
    """
    from mcp_server.mcp_gate import before_use

    return await before_use(tool, entry, **recorded)


def _add_warning(result: dict, lines: list[str | None]) -> dict:
    """Append lines to the result's ``warning``, once each."""
    present = result.get("warning") or ""
    fresh = [line for line in dict.fromkeys(lines) if line and line not in present]
    if fresh:
        result["warning"] = "\n".join(([present] if present else []) + fresh)
    return result


def _key_destination(argument: str, url: str | None, entry: str, binding: dict, *,
                     local: bool = False) -> tuple[str | None, str | None]:
    """``(refusal, warning)`` for a URL argument that receives the key itself.

    ``local`` is for an MCP server's own address: one on this machine is usual,
    and the key does not leave it.
    """
    if not url:
        return None, None
    internal = _url_blocked(url)
    if internal:
        host = (urlparse(url).hostname or "").rstrip(".").lower()
        address = _as_ip(host) if host else None
        if local and (host == "localhost" or host.endswith(".localhost") or (address and address.is_loopback)):
            return None, None
        return f"{argument}: {internal}", None
    if egress.refuses_unlisted_hosts(entry):
        found = egress.refusal(url, **binding)
        return (f"{argument}: {found}" if found else None), None
    return None, egress.refusal(url, warn=True, **binding)


def _known_variables(env_var_name: str | None, extra_env: dict | None) -> dict[str, str]:
    """Names a command may use as ``$NAME``, without the secret's value."""
    names = {str(key): str(value) for key, value in (extra_env or {}).items()}
    if env_var_name:
        names[env_var_name] = ""
        if env_var_name.upper() == "TWINE_PASSWORD":
            names["TWINE_USERNAME"] = "__token__"
    return names


def _read_command(command: str, inject_as: str, env_var_name: str | None,
                  extra_env: dict | None) -> command_line.Parsed:
    injected = env_var_name if inject_as == "env" else None
    return command_line.parse(command, _known_variables(injected, extra_env), environment=os.environ)

# ── Singleton Playwright browser manager ───────────────────────────────────────
# We keep one browser instance alive for the lifetime of the MCP server.
# If it crashes, the next call restarts it automatically.

_BROWSER = None  # playwright.async_api.Browser
_PLAYWRIGHT = None  # playwright.async_api.Playwright
_BROWSER_LOCK = asyncio.Lock()
_FINISHING: set[asyncio.Task] = set()  # sign-ins that a person is finishing in the window


async def _get_browser():
    """Return the singleton browser, starting one if needed.

    Auto-recovers: if the browser was closed or crashed, this silently
    launches a new one. Chrome, then Edge, then Playwright's Chromium.
    """
    global _BROWSER, _PLAYWRIGHT

    async with _BROWSER_LOCK:
        # Closing the last window ends the browser, and the object that is left can only fail.
        if _BROWSER is not None and _BROWSER.is_connected():
            return _BROWSER

        # Launch fresh browser (and Playwright context if needed)
        if _PLAYWRIGHT is None:
            from playwright.async_api import async_playwright
            _PLAYWRIGHT = await async_playwright().start()

        logger.info("launching browser")
        _BROWSER, name = await browser_launch.launch(_PLAYWRIGHT, headless=False)
        logger.info("%s browser started", name)
        return _BROWSER


def _launch_failure(exc: Exception) -> dict:
    """The browser did not start. ``missing`` tells whether installing Chromium helps."""
    text = str(exc)
    missing = bool(getattr(exc, "missing", False))
    reason = text or type(exc).__name__
    if not missing:
        return {
            "success": False,
            "failed_at": "browser_launch_failed",
            "error": f"The browser could not start: {reason}",
            "hint": f"The browser could not start: {reason}",
        }
    command = "psamvault-mcp doctor --install-browser"
    return {
        "success": False,
        "failed_at": "browser_not_installed",
        "error": "The browser for browser_login is not installed yet.",
        "hint": f"Ask the user to run this in a terminal, and then try again: {command}\n{reason}",
        "install": command,
    }


async def _discard_browser():
    """Close the browser if it exists but don't kill the Playwright context.
    
    Call this when a login flow fails in a way that suggests the browser
    is in a bad state. The next _get_browser() call will open a fresh one.
    """
    global _BROWSER
    async with _BROWSER_LOCK:
        if _BROWSER is not None:
            try:
                await _BROWSER.close()
            except Exception:
                pass
            _BROWSER = None


async def close_all_browsers() -> None:
    """Force-close the singleton browser and Playwright context.
    
    Called from main.py when the MCP server shuts down to ensure no
    orphaned Chromium processes remain.
    """
    global _BROWSER, _PLAYWRIGHT
    async with _BROWSER_LOCK:
        try:
            if _BROWSER is not None:
                await _BROWSER.close()
        except Exception:
            pass
        _BROWSER = None
        try:
            if _PLAYWRIGHT is not None:
                await _PLAYWRIGHT.stop()
        except Exception:
            pass
        _PLAYWRIGHT = None
    logger.info("browser and Playwright context closed")


# ── Shared helpers ────────────────────────────────────────────────────────────


async def _decrypt_site_credential(site_name: str) -> dict:
    """Fetch the encrypted vault entry and decrypt locally using the VEK."""
    access_token = get_access_token()
    entry = await api_client.get_vault_entry(access_token, site_name)
    return entries.open_row(get_vek(), access_token, VAULT, entry, site_name)


# ── Tool functions ────────────────────────────────────────────────────────────


def _username(vek: bytes, access_token: str, row: dict, asked: str | None = None) -> str | None:
    """The username inside one site entry. None when there is none, or the entry does not open."""
    try:
        return entries.open_row(vek, access_token, VAULT, row, asked).get("username") or None
    except (entries.EntryMismatch, InvalidTag):
        return None


async def list_vault_sites() -> dict:
    """List all sites stored in the vault, with the username read from each encrypted entry."""
    if not is_logged_in():
        return {"error": "Not logged in. Run 'psamvault login' in your terminal first"}
    try:
        access_token = get_access_token()
        rows = await api_client.export_vault_entries(access_token)
        vek = get_vek()
        return {
            "sites": [
                {"site_name": row["site_name"], "username_hint": _username(vek, access_token, row)}
                for row in rows
            ],
            "total": len(rows),
        }
    except Exception as e:
        return {"error": str(e)}


_UNREADABLE_NOTE = "(could not decrypt)"


def _api_key_note(vek: bytes, access_token: str, row: dict) -> str | None:
    """The note inside one API key entry, without the key if somebody pasted it there.

    The server's own ``notes`` field is ignored: it is no longer filled, so that notes stay encrypted.
    """
    try:
        entry = entries.open_row(vek, access_token, API_KEY, row)
    except (entries.EntryMismatch, InvalidTag):
        return _UNREADABLE_NOTE
    note, key = entry.get("notes"), entry.get("api_key")
    # Cutting a very short value out of a sentence would point at it instead of hiding it.
    if note and key and len(key) >= 8:
        note = note.replace(key, "[REDACTED]")
    return note or None


async def list_api_keys(project_name: str | None = None) -> dict:
    """List all stored API keys — names, service hints and notes, never key values.

    Each entry is decrypted on this machine to read its note, and the key is dropped.

    When project_name is provided, only keys belonging to that project
    (stored as ``project_name/.env/KEY_NAME``) are returned.

    Args:
        project_name: Optional project name to filter by. Keys stored via
                      scan_and_protect(project_name="...") use the format
                      ``project/.env/KEY`` — pass the project name here
                      to see only those keys.
    """
    if not is_logged_in():
        return {"error": "Not logged in. Run 'psamvault login' in your terminal first"}
    try:
        access_token = get_access_token()
        rows = await api_client.export_api_key_entries(access_token)
        vek = get_vek()

        # Build the response items
        items = []
        for e in rows:
            name = e["name"]
            # Check if this key belongs to a project (format: project/.env/KEY)
            parts = name.split("/.env/")
            is_project_key = len(parts) == 2

            if project_name:
                # Filter: only keys whose project prefix matches
                if not is_project_key or parts[0] != project_name:
                    continue

            items.append({
                "name": name,
                "service_hint": e.get("service_hint"),
                "notes": _api_key_note(vek, access_token, e),
                "created_at": e.get("created_at"),
                "project": parts[0] if is_project_key else None,
                "key_name": parts[1] if is_project_key else name,
            })

        # Group by project for display
        projects: dict[str, list] = {}
        standalone: list = []
        for item in items:
            if item["project"]:
                projects.setdefault(item["project"], []).append(item)
            else:
                standalone.append(item)

        return {
            "api_keys": items,  # flat list (backwards-compatible)
            "total": len(items),
            "projects": projects,  # grouped by project
            "standalone": standalone,  # keys with no project
        }
    except Exception as e:
        return {"error": str(e)}


async def check_credential_exists(site_name: str) -> dict:
    """Check whether a credential is stored for a given site."""
    if not is_logged_in():
        return {"error": "Not logged in. Run 'psamvault login' in your terminal first."}
    try:
        access_token = get_access_token()
        found = await api_client.check_site_exists(access_token, site_name)
        if found.get("exists"):
            # The server may still have a readable copy of the username. The encrypted one is the right one.
            found["username_hint"] = None
            try:
                row = await api_client.get_vault_entry(access_token, site_name)
                found["username_hint"] = _username(get_vek(), access_token, row, site_name)
            except Exception as exc:  # the question was whether it exists, and that is answered
                logger.warning("check_credential_exists: no username: %s", type(exc).__name__)
        return found
    except Exception as e:
        return {"error": str(e)}


async def get_username_for_site(site_name: str) -> dict:
    """Return the username (not password) stored for a site."""
    if not is_logged_in():
        return {"error": "Not logged in. Run 'psamvault login' in your terminal first."}
    try:
        credentials = await _decrypt_site_credential(site_name)
        return {"site_name": site_name, "username": credentials["username"]}
    except Exception as e:
        return {"error": str(e)}


async def browser_login(
    site_name: str,
    login_url: str | None = None,
    username_selector: str | None = None,
    password_selector: str | None = None,
    submit_selector: str | None = None,
    timeout_ms: int = 8000,
) -> dict:
    """Open a visible browser and securely log into a site.

    Uses the singleton Playwright browser directly — no subprocess daemon.
    The credential is decrypted locally and typed into the browser fields.
    The credential value is NEVER returned to the caller.
    """
    blocked = await _require_mcp_use("browser_login", site_name)
    if blocked:
        return blocked
    session_block = _session_block()
    if session_block:
        return session_block

    # Reject non-http(s) schemes
    if login_url:
        _parsed_login = urlparse(login_url)
        if _parsed_login.scheme not in ("http", "https"):
            return {
                "error": f"login_url scheme '{_parsed_login.scheme}' is not allowed. Only http and https are permitted.",
            }

        # Verify login_url host belongs to the same domain as site_name
        # (prevent credential phishing via prompt injection)
        _login_host = (_parsed_login.hostname or "").lower()
        _site_host = site_name.lower()
        if _login_host != _site_host and not _login_host.endswith("." + _site_host):
            return {
                "error": (
                    f"login_url host '{_parsed_login.hostname}' does not match "
                    f"site_name '{site_name}'. The login URL must belong "
                    "to the same domain."
                ),
            }

    # Decrypt the credential upfront
    # in parallel with the decrypt.
    try:
        credentials = await _decrypt_site_credential(site_name)
    except Exception as e:
        return {"success": False, "error": f"Failed to decrypt credential: {e}"}

    # Get or start the singleton browser
    try:
        browser = await _get_browser()
    except Exception as e:
        logger.error("failed to launch browser: %s", e)
        return _launch_failure(e)

    # Run the login flow — import here so it's only loaded when browser_login is called
    from mcp_server import browser_login_flow as flow

    try:
        before = set(browser.contexts)
        result = await flow.run_login_flow(
            browser=browser,
            site_name=site_name,
            credentials=credentials,
            login_url=login_url,
            username_selector=username_selector,
            password_selector=password_selector,
            submit_selector=submit_selector,
            timeout_ms=timeout_ms,
        )
        if result["captcha_detected"] or result["code_needed"]:
            # The person finishes in the window. Keep the session when they do.
            for context in set(browser.contexts) - before:
                task = asyncio.create_task(flow.finish_by_hand(context, site_name, 600))
                _FINISHING.add(task)
                task.add_done_callback(_FINISHING.discard)
        return result
    except Exception as e:
        logger.error("browser_login flow failed: %s", type(e).__name__)
        # If the browser crashed, discard so next call restarts fresh
        await _discard_browser()
        return {
            "success": False,
            "error": f"Login flow failed: {type(e).__name__}",  # its text could repeat what was typed
            "failed_at": "unexpected_error",
        }


# ── use_credential tool ────────────────────────────────────────────────────


async def use_credential(
    site_name: str,
    target_url: str,
    method: str = "GET",
    inject_as: str = "bearer_token",
    header_name: str | None = None,
    body: dict | None = None,
    extra_headers: dict | None = None,
    fields: list[str] | None = None,
) -> dict:
    """Fetch a credential (vault entry or API key), decrypt locally, make an
    authenticated HTTP request, and return the response. The credential value
    is not a result field.

    The credential is looked up first in the API key entries, then in the
    vault entries (site passwords). A site password belongs on that
    entry's own site. An API key belongs on its service's hosts, or on
    a host a human has listed for the entry in ``~/.psamvault/policy.json``.
    Any other host is refused when ``mcp_use`` is ``enforce``. Otherwise the
    request is made and the result carries a ``warning``. Redirects are checked
    one hop at a time, and the secret does not follow one to another site that
    nobody listed. Response bodies and headers are scrubbed of the secret and its
    common encodings; that scrub is defence in depth, and the host check
    is the boundary.

    Args:
        site_name:    Name of the credential to use (API key name or site name).
        target_url:   URL to make the authenticated request to.
        method:       HTTP method (GET, POST, PUT, PATCH, DELETE, etc.).
        inject_as:    How to inject the credential into the request.
                      "bearer_token" (default): Authorization: Bearer &lt;value&gt;
                      "api_key_header": <header_name>: <value>
                      "basic_auth": Authorization: Basic base64(user:pass)
        header_name:  Required when inject_as="api_key_header".
        body:         JSON body for POST/PUT/PATCH requests.
        extra_headers: Additional headers to include.
        fields:       If set, filter the JSON response to only these keys.
    """
    blocked = await _require_mcp_use("use_credential", site_name)
    if blocked:
        return blocked
    session_block = _session_block()
    if session_block:
        return session_block

    # Validate method
    method = method.upper()

    try:
        access_token = get_access_token()
        vek = get_vek()

        encrypted_entry = None
        entry_type = None  # "api_key" or "vault"

        # Try API key entries first
        try:
            encrypted_entry = await api_client.get_api_key_entry(access_token, site_name)
            entry_type = "api_key"
        except api_client.AmbiguousApiKeyError as exc:
            # A leaf that names several stored keys must not fall through to "not found" (nor be
            # silently resolved to one of them): the caller has to pick the full stored name.
            return {"error": str(exc)}
        except Exception:
            # Fall through to vault entries
            pass

        # Fallback to vault entries
        if encrypted_entry is None:
            try:
                encrypted_entry = await api_client.get_vault_entry(access_token, site_name)
                entry_type = "vault"
            except Exception:
                return {
                    "error": f"Credential '{site_name}' not found in API keys or vault entries."
                }

        # Decrypt locally
        if entry_type == "api_key":
            decrypted = entries.open_row(vek, access_token, API_KEY, encrypted_entry, site_name)
            credential_value = decrypted["api_key"]
        else:
            decrypted = entries.open_row(vek, access_token, VAULT, encrypted_entry, site_name)
            credential_value = decrypted["password"]

        if entry_type == "vault":
            basic_username = str(decrypted.get("username") or "")
        else:
            basic_username = str(decrypted.get("service") or "")

        # Reject an unknown mode before any network call, and before the secret
        # is placed on a request.
        if inject_as == "api_key_header" and not header_name:
            return {"error": "header_name is required when inject_as='api_key_header'."}
        if inject_as not in ("bearer_token", "api_key_header", "basic_auth"):
            return {
                "error": (
                    f"Unknown inject_as mode: '{inject_as}'. "
                    "Use 'bearer_token', 'api_key_header', or 'basic_auth'."
                )
            }

        policy = egress.load_policy()
        binding = _binding_kwargs(site_name, encrypted_entry, decrypted, entry_type)

        refuse_unlisted = egress.refuses_unlisted_hosts(site_name)

        if inject_as == "bearer_token":
            secret_header = ("Authorization", f"Bearer {credential_value}")
        elif inject_as == "api_key_header":
            secret_header = (header_name, credential_value)
        else:
            if entry_type == "vault":
                username = basic_username
                password = decrypted.get("password", "")
            else:
                username = basic_username
                password = decrypted.get("api_key", "")
            basic = base64.b64encode(f"{username}:{password}".encode()).decode()
            secret_header = ("Authorization", f"Basic {basic}")
        plain_headers = {
            k: v for k, v in (extra_headers or {}).items()
            if k.lower() != secret_header[0].lower()
        }
        headers = {**plain_headers, secret_header[0]: secret_header[1]}

        # Each hop is checked before the secret is attached to it. httpx is not
        # asked to follow redirects: a cross-host redirect would otherwise keep
        # a custom API-key header, and a redirect to a private address would
        # skip the SSRF check that only saw the first URL.
        current = target_url
        current_method = method
        current_body = body if method in ("POST", "PUT", "PATCH") else None
        previous: str | None = None
        response = None
        warnings: list[str] = []

        def _shown(url: str) -> str:
            # A redirect URL is the server's text, so it can echo the secret.
            # Scrub before quoting: ``repr`` would hide a value with a backslash.
            return repr(redact_url(url, credential_value, username=basic_username))

        async with httpx.AsyncClient(follow_redirects=False) as client:
            for _hop in range(_MAX_REDIRECTS + 1):
                blocked = _url_blocked(current)
                if blocked:
                    if previous:
                        blocked = (
                            f"Refused to follow a redirect from {_shown(previous)} "
                            f"to {_shown(current)}. {blocked}"
                        )
                    return {"error": redact_text(
                        blocked, credential_value, username=basic_username
                    )}
                unlisted = egress.refusal(
                    current, policy=policy, warn=not refuse_unlisted, **binding
                )
                if unlisted and refuse_unlisted:
                    if previous:
                        unlisted = (
                            f"Refused to follow a redirect from {_shown(previous)} "
                            f"to {_shown(current)} with the credential attached. {unlisted}"
                        )
                    return {"error": redact_text(
                        unlisted, credential_value, username=basic_username
                    )}
                # The caller chose the first host. A redirect is the server's choice,
                # so it does not carry the secret to another site that nobody listed.
                leaves_site = bool(
                    unlisted and previous and not egress.host_covered_by(
                        egress.destination(target_url), egress.destination(current)
                    )
                )
                if leaves_site and _shown(current) != repr(current):
                    return {"error": (
                        f"Refused to follow a redirect from {_shown(previous)}: "
                        "the next URL contains the credential, or is escaped too many times "
                        "to tell, and its host is not a known one."
                    )}
                if unlisted and headers is not plain_headers:
                    if leaves_site:
                        headers = plain_headers
                        unlisted = (
                            f"Warning: the credential was not sent to {_shown(current)}, "
                            f"a redirect from {_shown(previous)}, because it is another site."
                        )
                    if unlisted not in warnings:
                        warnings.append(unlisted)
                response = await client.request(
                    method=current_method,
                    url=current,
                    headers=headers,
                    json=current_body if current_method in ("POST", "PUT", "PATCH") else None,
                    timeout=30.0,
                )
                if response.status_code not in _REDIRECT_STATUS:
                    break
                location = response.headers.get("location")
                if not location:
                    break
                nxt = urljoin(current, location)
                if response.status_code in (301, 302, 303) and current_method not in ("GET", "HEAD"):
                    current_method = "GET"
                    current_body = None
                previous = current
                current = nxt
            else:
                return {
                    "error": (
                        f"Refused to follow more than {_MAX_REDIRECTS} redirects "
                        f"from {target_url!r}."
                    )
                }

        try:
            response_data = response.json()
        except Exception:
            response_data = response.text

        visible_headers = {
            k: v
            for k, v in response.headers.items()
            if k.lower() not in _SENSITIVE_RESPONSE_HEADERS
        }
        scrubbed = redact_obj(
            {"headers": visible_headers, "data": response_data},
            credential_value,
            username=basic_username,
        )
        response_data = scrubbed["data"]
        visible_headers = scrubbed["headers"]

        if fields and isinstance(response_data, dict):
            response_data = {k: v for k, v in response_data.items() if k in fields}
        elif fields and isinstance(response_data, list):
            response_data = [
                {k: v for k, v in item.items() if k in fields}
                for item in response_data
                if isinstance(item, dict)
            ]

        result = {
            "success": True,
            "status_code": response.status_code,
            "headers": visible_headers,
            "data": response_data,
        }
        if warnings:
            result["warning"] = redact_text(
                "\n".join(warnings), credential_value, username=basic_username
            )
        return result

    except Exception as e:
        logger.error("use_credential failed: %s", type(e).__name__)
        message = f"use_credential failed: {e}"
        if "credential_value" in locals() and credential_value:
            message = redact_text(
                message,
                credential_value,
                username=locals().get("basic_username"),
            )
        return {"error": message}


# ── scan_and_protect tool ──────────────────────────────────────────────────


def _placeholder_warning(files: list[str]) -> str:
    return (
        f"The values in {', '.join(files)} were replaced with psamvault: placeholders, and no backup of the "
        "file was kept. An app that reads the file now gets the placeholder, not the secret, and may stop "
        "working. Tell the user this. The values are in the vault: to put one back, the user runs "
        "`psamvault ak-get <stored_as>` in their own terminal and edits the file. To give one key to one "
        "command, use run_with_credential."
    )


async def scan_and_protect(
    project_dir: str | None = None,
    patterns: list[str] | None = None,
    project_name: str | None = None,
) -> dict:
    """Scan a project directory for exposed secrets in .env files and protect them.

    Discovers .env files, detects API keys and secrets using pattern matching,
    encrypts them into the psamvault API key store, and replaces the plaintext
    values with "psamvault:<KEY_NAME>" placeholders.

    When project_name is provided, keys are stored as
    ``project_name/.env/KEY_NAME`` — this groups them under a project namespace
    for cleaner listing and filtering. When omitted, keys are stored as
    ``env/.env/KEY_NAME`` (backwards-compatible).

    Args:
        project_dir: Path to the project directory (defaults to CWD).
        patterns:    Optional custom key name patterns to scan for
                     (e.g. ["MY_CUSTOM_KEY"]). Added on top of built-in patterns.
        project_name: Optional project name for grouping. Keys stored as
                      ``project_name/.env/KEY_NAME``.

    Returns:
        A dict with: scanned_dir, files_scanned, secrets_found, captured,
        files_modified, errors, and a warning when a file was changed.
    """
    from mcp_server.env_scanner import scan_project
    from mcp_server import api_client as ac

    if not is_logged_in():
        return {"error": "Not logged in. Run 'psamvault login' in your terminal first."}

    # Default to CWD if no directory specified
    if project_dir is None:
        project_dir = str(Path.cwd())

    try:
        # Scan the project
        scan_result = scan_project(project_dir)

        if scan_result["secrets_found"] == 0:
            return {
                "scanned_dir": scan_result["scanned_dir"],
                "files_scanned": scan_result["files_scanned"],
                "secrets_found": 0,
                "already_protected": scan_result["already_protected"],
                "message": "No unprotected secrets found. Everything is clean!"
                if scan_result["already_protected"] > 0
                else "No secrets detected in .env files.",
                "files_not_gitignored": scan_result["files_not_gitignored"],
            }

        # Capture each candidate into the vault
        access_token = get_access_token()
        vek = get_vek()
        captured = []
        errors = []
        files_modified = set()

        for candidate in scan_result["candidates"]:
            if candidate["already_protected"]:
                continue

            try:
                # Read the actual full value from the file
                env_path = None
                for f in scan_result["files_scanned"]:
                    if f.endswith(candidate["file"]):
                        env_path = f
                        break
                if not env_path:
                    continue

                lines = Path(env_path).read_text(encoding="utf-8", errors="replace").splitlines()
                line = lines[candidate["index"]]
                # Extract the value after KEY=
                match = re.match(r"(?:export\s+)?[A-Za-z_][A-Za-z0-9_]*\s*=\s*(.*)", line)
                if not match:
                    continue
                raw_value = match.group(1).strip()
                # Strip quotes
                if len(raw_value) >= 2 and raw_value[0] == raw_value[-1] and raw_value[0] in ('"', "'"):
                    raw_value = raw_value[1:-1]

                # Encrypt the key value
                service_hint = candidate.get("detected_by", "env_scanner")[:255]
                # Store in vault via API
                if project_name:
                    vault_name = f"{project_name}/.env/{candidate['key']}"
                else:
                    vault_name = f"env/{candidate['file']}/{candidate['key']}"
                sealed = entries.seal(vek, access_token, get_auth_version(), API_KEY, vault_name, {
                    "service": service_hint,
                    "api_key": raw_value,
                    "notes": f"Auto-captured from {candidate['file']} at line {candidate['index'] + 1}",
                })
                await ac.add_api_key_entry(
                    access_token=access_token, name=vault_name, service_hint=service_hint, vek=vek,
                    **sealed,
                )

                # Replace in .env file
                old_line = lines[candidate["index"]]
                new_line = re.sub(
                    r"(=)(\s*).*",
                    lambda m: f"{m.group(1)}{m.group(2)}psamvault:{candidate['key']}",
                    old_line,
                )
                lines[candidate["index"]] = new_line
                Path(env_path).write_text("\n".join(lines) + "\n", encoding="utf-8")
                files_modified.add(candidate["file"])

                captured.append({
                    "key": candidate["key"],
                    "file": candidate["file"],
                    "stored_as": vault_name,
                    "confidence": candidate["confidence"],
                })

            except Exception as e:
                logger.error("Failed to capture %s: %s", candidate["key"], e)
                errors.append({"key": candidate["key"], "file": candidate["file"], "error": str(e)})

        result = {
            "scanned_dir": scan_result["scanned_dir"],
            "files_scanned": scan_result["files_scanned"],
            "secrets_found": scan_result["secrets_found"],
            "already_protected": scan_result["already_protected"],
            "captured": captured,
            "captured_count": len(captured),
            "files_modified": sorted(files_modified),
            "errors": errors if errors else None,
            "files_not_gitignored": scan_result["files_not_gitignored"],
            "message": f"Captured {len(captured)} secrets into psamvault. "
                       f"Plaintext values replaced with psamvault: placeholders."
                       + (f" {len(errors)} errors." if errors else ""),
        }
        if files_modified:
            result["warning"] = _placeholder_warning(sorted(files_modified))
        return result

    except Exception as e:
        logger.error("scan_and_protect failed: %s", e)
        return {"error": f"scan_and_protect failed: {e}"}


# ── run_with_credential tool ─────────────────────────────────────────────


def _not_run(reason: str) -> dict:
    return {"exit_code": -1, "stdout": "", "stderr": reason, "error": reason}


async def run_with_credential(
    site_name: str,
    command: str,
    inject_as: str = "env",
    env_var_name: str | None = None,
    extra_env: dict | None = None,
    workdir: str | None = None,
    timeout: int = 120,
) -> dict:
    """Run a program with a credential injected via env var or stdin.

    The credential is decrypted locally and injected into the subprocess.
    Stdout and stderr are scrubbed of the secret and its common encodings.
    That scrub is defence in depth, not a boundary. Every http(s) URL in the
    command is limited to the entry's own site or the API key's service hosts,
    or to a host a human listed in ``~/.psamvault/policy.json``. So is a host given
    to curl, wget, HTTPie or netcat without ``http(s)://``. A command that names no
    host is not host-checked.

    The program is started directly, without a shell. A command that needs one (a
    pipe, ``&&``, a redirect, ``$(...)``) is refused before anything is decrypted,
    unless a human turned ``allow_shell`` on. Globs, a leading ``~``,
    ``NAME=value`` prefixes and ``$NAME`` for a variable this call sets work.

    The credential is looked up first in API key entries, then vault entries.

    Args:
        site_name:    The credential to use (API key name or vault site name).
        command:      Program and arguments to run with the credential injected.
        inject_as:    ``"env"`` (default) — set credential as environment var.
                      ``"stdin"`` — pipe credential as stdin to the process.
        env_var_name: Required when ``inject_as="env"``. The environment
                      variable name to set the credential as.
        extra_env:    Optional extra env vars (non-sensitive). Merged into
                      the subprocess environment alongside the credential.
        workdir:      Working directory for the subprocess. Defaults to
                      the MCP server's CWD.
        timeout:      Max seconds to wait (default 120). Set higher for
                      long-running operations like uploads or builds.

    Returns:
        A dict with keys:
        - ``exit_code``: int — subprocess exit code (-1 for errors)
        - ``stdout``: str — stdout with the credential scrubbed
        - ``stderr``: str — stderr with the credential scrubbed
        - ``error``: str — error details if command could not run
        - ``warning``: str — an unknown host, when ``mcp_use`` lets it through
    """
    parsed = _read_command(command, inject_as, env_var_name, extra_env)
    blocked = await _require_mcp_use(
        "run_with_credential",
        site_name,
        program=next(iter(parsed.programs()), None),
        shell=not parsed.plain,
    )
    if blocked:
        return blocked
    loaded = mcp_policy.load()
    needs_shell = limits.shell(loaded, parsed)
    if needs_shell:
        return _not_run(needs_shell)
    session_block = _session_block()
    if session_block:
        return session_block

    try:
        access_token = get_access_token()
        vek = get_vek()

        # Try API key entries first, then vault entries
        encrypted_entry = None
        entry_type = None

        try:
            encrypted_entry = await api_client.get_api_key_entry(access_token, site_name)
            entry_type = "api_key"
        except api_client.AmbiguousApiKeyError as exc:
            # A leaf that names several stored keys must not fall through to "not found" (nor be
            # silently resolved to one of them): the caller has to pick the full stored name.
            return {"error": str(exc)}
        except Exception:
            pass

        if encrypted_entry is None:
            try:
                encrypted_entry = await api_client.get_vault_entry(access_token, site_name)
                entry_type = "vault"
            except Exception:
                return {
                    "error": f"Credential '{site_name}' not found in API keys or vault entries."
                }

        # Decrypt locally
        if entry_type == "api_key":
            decrypted = entries.open_row(vek, access_token, API_KEY, encrypted_entry, site_name)
            credential_value = decrypted["api_key"]
        else:
            decrypted = entries.open_row(vek, access_token, VAULT, encrypted_entry, site_name)
            credential_value = decrypted["password"]

        if entry_type == "vault":
            basic_username = str(decrypted.get("username") or "")
        else:
            basic_username = str(decrypted.get("service") or "")

        # Every http(s) URL written in the command is treated as a destination,
        # the same way the SSRF scan already treats one. A program can still
        # contact a host that is not written in the command; this check cannot
        # see that.
        policy = egress.load_policy()
        binding = _binding_kwargs(site_name, encrypted_entry, decrypted, entry_type)
        refuse_unlisted = egress.refuses_unlisted_hosts(site_name)
        warnings: list[str] = []
        _url_re = re.compile(r"(?i)https?://[^\s\"'<>|;&$`!(){}]+")
        # Each word is read as the program receives it: with the value of every
        # variable the call sets, and a stand-in where the secret goes.
        _known = {str(k): str(v) for k, v in (extra_env or {}).items()}
        if inject_as == "env" and env_var_name:
            _known[env_var_name] = destinations.SECRET
        _words = "\n".join(command_line.spelled(word, _known) for words in parsed.segments for word in words)
        for _match in _url_re.finditer(_words):
            _url = _match.group(0)
            _shown = _url.replace(destinations.SECRET, f"${env_var_name}")
            _ssrf_err = _url_blocked(_url)
            if _ssrf_err:
                return {
                    "exit_code": -1,
                    "stdout": "",
                    "stderr": _ssrf_err,
                    "error": (
                        f"Command contains a URL that is never allowed: "
                        f"'{_shown[:80]}'. {_ssrf_err}"
                    ),
                }
            _dest = egress.refusal(_url, policy=policy, warn=not refuse_unlisted, **binding)
            if _dest and not refuse_unlisted:
                if _dest not in warnings:
                    warnings.append(_dest)
                continue
            if _dest:
                return {
                    "exit_code": -1,
                    "stdout": "",
                    "stderr": _dest,
                    "error": (
                        f"Command contains a URL this credential may not be sent to: "
                        f"'{_shown[:120]}'. {_dest}"
                    ),
                }

        for _found in destinations.bare_destinations(parsed, _known, through_shell=not parsed.plain):
            if _found.url is None or egress.destination(_found.url) is None:
                _dest = limits.unknown_host(_found.program, _found.shown)
            else:
                _internal = _url_blocked(_found.url)
                if _internal:
                    return _not_run(f"{_found.program} {_found.shown}: {_internal}")
                _dest = egress.refusal(_found.url, policy=policy, warn=not refuse_unlisted, **binding)
            if _dest and refuse_unlisted:
                return _not_run(_dest)
            if _dest and _dest not in warnings:
                warnings.append(_dest)

        from mcp_server.cmd_runner import run_command_with_credential as _run_cmd

        result = await _run_cmd(
            command=command,
            credential_value=credential_value,
            inject_as=inject_as,
            env_var_name=env_var_name,
            extra_env=extra_env,
            workdir=workdir,
            timeout=timeout,
            username=basic_username,
            allow_shell=loaded.allow_shell,
        )
        if warnings:
            result["warning"] = "\n".join(warnings)
        return result

    except Exception as e:
        logger.error("run_with_credential failed: %s", type(e).__name__)
        message = f"run_with_credential failed: {e}"
        if "credential_value" in locals() and credential_value:
            message = redact_text(
                message,
                credential_value,
                username=locals().get("basic_username"),
            )
        return {"error": message}


# ── export_key_to_mcp_config tool ─────────────────────────────────────────────

def _own_file(resolve) -> Path | None:
    try:
        return resolve()
    except ValueError:
        return None


async def export_key_to_mcp_config(
    key_name: str,
    server_name: str,
    agent: str = "hermes",
    url: str | None = None,
    inject_as: str = "bearer_token",
    header_name: str | None = None,
    command: str | None = None,
    args: list[str] | None = None,
    env_var_name: str | None = None,
    config_path: str | None = None,
    replace: bool = False,
    dry_run: bool = False,
    verify_url: str | None = None,
    skip_verify: bool = False,
) -> dict:
    """Export a vault API key into an agent host's MCP server config.

    The key is decrypted locally and written directly into the target
    config file (e.g. Hermes ``config.yaml`` → ``mcp_servers.<server_name>``)
    as an HTTP server (``url`` + auth header) or stdio server (``command`` +
    env var). The key value is NEVER returned to the caller.

    inject_as:
      - ``bearer_token`` (default): HTTP server with
        ``headers.Authorization: Bearer <key>``
      - ``api_key_header``: HTTP server with ``headers.<header_name>: <key>``
      - ``env``: stdio server with ``env.<env_var_name>: <key>``

    Verification gate (never export an unverified key):
      - HTTP exports auto-verify against the provider's bundled recipe when
        one exists; ``verify_url`` overrides the probe URL for providers
        without a recipe. Failed verification hard-blocks before any write.
      - A probe that CAN be attempted is always attempted, even when
        ``skip_verify=true``: a key the provider rejects is definitively
        invalid, and skip_verify means "cannot check", not "write anyway".
      - Stdio/env exports cannot auto-verify in v1: they require
        ``skip_verify=true`` (loud acknowledgment that a manual check was
        performed). The result records ``verification: verified|skipped``.
    """
    blocked = await _require_mcp_use("export_key_to_mcp_config", key_name)
    if blocked:
        return blocked
    session_block = _session_block()
    if session_block:
        return session_block

    if agent != "hermes":
        return {"error": f"Unsupported agent '{agent}'. Supported agents: hermes"}

    loaded = mcp_policy.load()
    unlisted = limits.export_path(
        loaded, config_path, _own_file(config_targets.resolve_hermes_config_path), "config_path"
    )
    if unlisted and mcp_policy.refuses_unlisted(loaded, key_name):
        return {"error": unlisted}

    try:
        access_token = get_access_token()
        vek = get_vek()
        encrypted_entry = await api_client.get_api_key_entry(access_token, key_name)
        decrypted = entries.open_row(vek, access_token, API_KEY, encrypted_entry, key_name)
        credential_value = decrypted["api_key"]
    except Exception as exc:
        return {"error": f"Failed to load API key '{key_name}': {exc}"}

    # Build the transport entry around the (never-returned) credential.
    headers: dict[str, str] | None = None
    env: dict[str, str] | None = None
    if inject_as == "bearer_token":
        headers = {"Authorization": f"Bearer {credential_value}"}
    elif inject_as == "api_key_header":
        if not header_name:
            return {"error": "header_name is required when inject_as='api_key_header'."}
        headers = {header_name: credential_value}
    elif inject_as == "env":
        if not env_var_name:
            return {"error": "env_var_name is required when inject_as='env'."}
        env = {env_var_name: credential_value}
    else:
        return {
            "error": (
                f"Unknown inject_as mode: '{inject_as}'. "
                "Use 'bearer_token', 'api_key_header', or 'env'."
            )
        }

    spec = config_targets.ServerSpec(
        name=server_name,
        url=url,
        headers=headers,
        command=command,
        args=args,
        env=env,
    )
    try:
        spec.validate()
    except ValueError as exc:
        return {"error": str(exc)}

    # Both addresses receive the key: one now, the other each time the server is used.
    binding = _binding_kwargs(key_name, encrypted_entry, decrypted, "api_key")
    warnings = [unlisted]
    for argument, address, local in (("url", url, True), ("verify_url", verify_url, False)):
        refused, warning = _key_destination(argument, address, key_name, binding, local=local)
        if refused:
            return {"error": refused}
        warnings.append(warning)

    # ── Verification gate: never export an unverified key (PLAN.md) ──────
    async def _gate_fail(detail: str) -> dict:
        return {
            "success": False,
            "verification": "failed",
            "detail": detail,
            "error": detail,
            "server_name": server_name,
        }

    verification: str | None = None
    provider = str(
        decrypted.get("service")
        or _service_label(encrypted_entry)
        or server_name
        or ""
    )
    recipe = verify_recipes.get_verify_recipe(provider) if spec.url else None
    can_probe = bool(spec.url) and (recipe is not None or bool(verify_url))
    if can_probe:
        # Always probe when a probe is possible — skip_verify does NOT authorize writing a key the
        # provider has already rejected.
        probe_url = verify_url or recipe["url"]
        method = recipe["method"] if recipe else "GET"
        expect = recipe["expect"] if recipe else 200
        if recipe:
            v_auth_kind = recipe["auth_kind"]
            v_header_name = None
        elif inject_as == "api_key_header":
            v_auth_kind = "api_key_header"
            v_header_name = header_name
        else:
            v_auth_kind = "bearer"
            v_header_name = None
        try:
            v_result = await verify_executor.verify_key_http(
                credential_value,
                url=probe_url,
                method=method,
                expect=expect,
                auth_kind=v_auth_kind,
                header_name=v_header_name,
            )
        except ValueError as exc:
            return await _gate_fail(str(exc))
        if not v_result["success"]:
            return await _gate_fail(
                f"key verification failed: {v_result['detail']} "
                f"(error_class={v_result['error_class']}, "
                f"probe={v_result['probe_url']})"
                + (" — skip_verify cannot override a definitive failure" if skip_verify else "")
            )
        verification = "verified"
    elif skip_verify:
        verification = "skipped"
    elif spec.command:
        return await _gate_fail(
            "stdio/env export cannot auto-verify in v1; run a manual check "
            "(e.g. run_with_credential) then pass skip_verify=true"
        )
    else:
        return await _gate_fail(
            f"no verify recipe for provider '{provider}' and no verify_url "
            "given; pass verify_url=<read-only whoami endpoint> or "
            "skip_verify=true"
        )

    try:
        path = (
            Path(config_path)
            if config_path
            else config_targets.resolve_hermes_config_path()
        )
        result = config_targets.write_hermes_mcp_server(
            config_path=path,
            spec=spec,
            dry_run=dry_run,
            replace=replace,
        )
    except Exception as exc:
        return {"error": str(exc)}

    logger.info(
        "export_key_to_mcp_config: %s mcp_servers.%s in %s (agent=%s, dry_run=%s)",
        result["action"],
        server_name,
        path,
        agent,
        dry_run,
    )
    return _add_warning({
        "success": True,
        "verification": verification,
        "action": result["action"],
        "agent": agent,
        "server_name": server_name,
        "config_path": result["config_path"],
        "backup_path": result.get("backup_path"),
        "dry_run": dry_run,
        "credential": f"vault key '{key_name}' (redacted)",
        "note": "Restart the agent host (new session) for the MCP server tools to load.",
    }, warnings)


async def export_key_to_env_file(
    key_name: str,
    env_var_name: str,
    agent: str = "hermes",
    env_path: str | None = None,
    dry_run: bool = False,
    verify_url: str | None = None,
    skip_verify: bool = False,
) -> dict:
    """Export a vault API key into an agent host's ``.env`` file as an environment variable.

    Most agent *tools* read their credentials from a dotenv file rather than from MCP config
    (Hermes' web tools read ``HERMES_HOME/.env``), so this is the path that makes a vault key usable
    without anyone copy-pasting the plaintext. The key value is NEVER returned.

    Target resolution: an explicit ``env_path`` wins; otherwise ``agent`` must have a VERIFIED
    location (only ``hermes`` today — a guessed path would mean writing a secret where nothing
    reads it, or where something else does).

    Verification gate (same policy as ``export_key_to_mcp_config``): HTTP keys are auto-verified
    against the provider's bundled recipe (or ``verify_url``). An INVALID key is never written — a
    failed probe blocks the write even when ``skip_verify=true``, which covers only the case where no
    probe is possible ("cannot check", not "write anyway"); it is then a loud acknowledgement and the
    result records ``verification: skipped``.

    Write semantics: the variable's line is updated in place when it already exists (idempotent
    re-runs, no duplicate keys), otherwise appended, with a timestamped backup before any change.
    """
    blocked = await _require_mcp_use("export_key_to_env_file", key_name)
    if blocked:
        return blocked
    loaded = mcp_policy.load()
    unlisted = limits.export_path(
        loaded, env_path, _own_file(lambda: config_targets.resolve_agent_env_path(agent)), "env_path"
    )
    if unlisted and mcp_policy.refuses_unlisted(loaded, key_name):
        return {"error": unlisted}
    session_block = _session_block()
    if session_block:
        return session_block

    try:
        access_token = get_access_token()
        vek = get_vek()
        encrypted_entry = await api_client.get_api_key_entry(access_token, key_name)
        decrypted = entries.open_row(vek, access_token, API_KEY, encrypted_entry, key_name)
        credential_value = decrypted["api_key"]
    except Exception as exc:
        return {"error": f"Failed to load API key '{key_name}': {exc}"}

    try:
        target = config_targets.resolve_agent_env_path(agent=agent, env_path=env_path)
    except ValueError as exc:
        return {"error": str(exc)}

    binding = _binding_kwargs(key_name, encrypted_entry, decrypted, "api_key")
    refused, warning = _key_destination("verify_url", verify_url, key_name, binding)
    if refused:
        return {"error": refused}

    async def _gate_fail(detail: str) -> dict:
        return {
            "success": False,
            "verification": "failed",
            "detail": detail,
            "error": detail,
            "agent": agent,
            "variable": env_var_name,
        }

    verification: str | None = None
    provider = str(
        decrypted.get("service")
        or _service_label(encrypted_entry)
        or agent
        or ""
    )
    recipe = verify_recipes.get_verify_recipe(provider)
    if recipe is not None or verify_url:
        # A probe that CAN be attempted is ALWAYS attempted, even with skip_verify: a key the provider
        # rejects is definitively invalid, and skip_verify means "I cannot check this", not "write it
        # even though it is bad".
        probe_url = verify_url or recipe["url"]
        method = recipe["method"] if recipe else "GET"
        expect = recipe["expect"] if recipe else 200
        auth_kind = recipe["auth_kind"] if recipe else "bearer"
        try:
            v_result = await verify_executor.verify_key_http(
                credential_value,
                url=probe_url,
                method=method,
                expect=expect,
                auth_kind=auth_kind,
                header_name=None,
            )
        except ValueError as exc:
            return await _gate_fail(str(exc))
        if not v_result["success"]:
            return await _gate_fail(
                f"key verification failed: {v_result['detail']} "
                f"(error_class={v_result['error_class']}, probe={v_result['probe_url']})"
                + (" — skip_verify cannot override a definitive failure" if skip_verify else "")
            )
        verification = "verified"
    elif skip_verify:
        # No probe is possible for this provider: skip_verify is the loud acknowledgement and the
        # result records verification: skipped.
        verification = "skipped"
    else:
        return await _gate_fail(
            f"no verify recipe for provider '{provider}' and no verify_url given; "
            "pass verify_url=<read-only whoami endpoint> or skip_verify=true"
        )

    try:
        written = config_targets.write_env_var(
            target, env_var_name, credential_value, dry_run=dry_run
        )
    except ValueError as exc:
        return {"error": str(exc)}
    except OSError as exc:
        return {"error": f"could not write {target}: {exc}"}

    logger.info(
        "export_key_to_env_file: %s %s in %s (agent=%s, dry_run=%s)",
        written["action"],
        env_var_name,
        target,
        agent,
        dry_run,
    )
    return _add_warning({
        "success": True,
        "verification": verification,
        "agent": agent,
        "variable": env_var_name,
        "action": written["action"],
        "env_path": written["env_path"],
        "line": written["line"],
        "backup_path": written["backup_path"],
        "dry_run": dry_run,
        "credential": f"vault key '{key_name}' (redacted)",
        "note": "Restart the agent host (new session) so tools pick up the new variable.",
    }, [unlisted, warning])


async def verify_api_key(
    key_name: str,
    verify_url: str | None = None,
) -> dict:
    """Prove a vault API key is valid against its provider's read-only endpoint.

    Resolves the provider from the vault entry's service hint, probes the
    bundled recipe endpoint (or an explicit ``verify_url`` override) with the
    decrypted key, and returns pass/fail plus the probe status. The key value
    is NEVER returned. This is the standalone half of the shared verify
    executor also used as the gate inside ``export_key_to_mcp_config``.
    """
    blocked = await _require_mcp_use("verify_api_key", key_name)
    if blocked:
        return blocked
    session_block = _session_block()
    if session_block:
        return session_block

    try:
        access_token = get_access_token()
        vek = get_vek()
        encrypted_entry = await api_client.get_api_key_entry(access_token, key_name)
        decrypted = entries.open_row(vek, access_token, API_KEY, encrypted_entry, key_name)
        credential_value = decrypted["api_key"]
    except Exception as exc:
        return {"error": f"Failed to load API key '{key_name}': {exc}"}

    provider = str(
        decrypted.get("service")
        or _service_label(encrypted_entry)
        or ""
    )
    recipe = verify_recipes.get_verify_recipe(provider)
    if recipe is None and not verify_url:
        return {
            "success": False,
            "verification": "failed",
            "key_name": key_name,
            "detail": (
                f"no verify recipe for provider '{provider or 'unknown'}' and no "
                "verify_url given; pass verify_url=<read-only whoami endpoint>"
            ),
        }

    binding = _binding_kwargs(key_name, encrypted_entry, decrypted, "api_key")
    refused, warning = _key_destination("verify_url", verify_url, key_name, binding)
    if refused:
        return {
            "success": False,
            "verification": "failed",
            "key_name": key_name,
            "detail": refused,
            "error": refused,
        }

    probe_url = verify_url or recipe["url"]
    method = recipe["method"] if recipe else "GET"
    expect = recipe["expect"] if recipe else 200
    if recipe:
        auth_kind = recipe["auth_kind"]
        header_name: str | None = None
    else:
        auth_kind = "bearer"
        header_name = None
    try:
        v_result = await verify_executor.verify_key_http(
            credential_value,
            url=probe_url,
            method=method,
            expect=expect,
            auth_kind=auth_kind,
            header_name=header_name,
        )
    except ValueError as exc:
        return {
            "success": False,
            "verification": "failed",
            "key_name": key_name,
            "detail": str(exc),
        }

    detail = v_result["detail"]
    if not v_result["success"]:
        detail = f"{detail} (error_class={v_result['error_class']})"
    return _add_warning({
        "success": v_result["success"],
        "verification": "verified" if v_result["success"] else "failed",
        "key_name": key_name,
        "provider": provider or None,
        "status": v_result["status"],
        "error_class": v_result["error_class"],
        "detail": detail,
    }, [warning])


# ── generate_and_store_password ────────────────────────────────────────────


def _audit_generate(site_name: str) -> None:
    """One MCP-use row. Not a gate: the decision is always allow.

    ``generate_and_store_password`` reveals no stored secret, so ``mcp_use``
    does not refuse it. The row is still written, the way a gated tool's row
    is written, before the password exists. ``scan_and_protect`` is the other
    tool that stores a secret and is not gated; it writes no row. This one
    does, because creating a password is a use worth recording. The row names
    the tool and the site. It has no field that can hold the password.
    """
    from mcp_server import audit, mcp_use, policy

    mode = mcp_use.MODE_AUDIT
    try:
        loaded = policy.load()
        if loaded.mcp_use in mcp_use.MODES:
            mode = loaded.mcp_use
    except Exception as exc:
        logger.warning("generate_and_store_password policy read failed: %s", type(exc).__name__)
    reason = mcp_use.REASON_OFF if mode == mcp_use.MODE_OFF else mcp_use.REASON_NOT_LISTED
    try:
        audit.record_mcp_use(
            tool="generate_and_store_password",
            entry=site_name,
            decision=mcp_use.ALLOW,
            reason=reason,
            mcp_use=mode,
            ask=False,
        )
    except Exception as exc:
        logger.warning("generate_and_store_password audit was not written: %s", type(exc).__name__)


def _conflict(site_name: str) -> dict:
    return {
        "error": (
            f"Entry for {site_name!r} already exists. Nothing was overwritten. "
            "Run `psamvault update` yourself to change it."
        ),
        "site": site_name,
        "created": False,
    }


async def generate_and_store_password(
    site_name: str,
    username: str | None = None,
    notes: str | None = None,
    length: int | None = None,
    upper: bool | None = None,
    lower: bool | None = None,
    digits: bool | None = None,
    symbols: bool | None = None,
) -> dict:
    """Generate a password and store it as a new vault site entry.

    The password is generated with :mod:`secrets`, encrypted with the VEK,
    and sent as ciphertext via ``POST /vault``. The return value is a
    confirmation only. The password is not a result field, not logged, and
    not written to the audit row.

    An existing site (``check_site_exists`` or HTTP 409) is refused. This
    function does not call the vault update endpoint.

    Not gated by ``mcp_use``. An audit row is written after the arguments
    are accepted and before the password is generated.
    """
    from mcp_server.api_client import VaultConflictError
    from mcp_server.password_gen import (
        DEFAULT_LENGTH,
        class_flag_problem,
        enabled_alphabets,
        generate_password,
        length_problem,
        site_name_problem,
    )

    problem = site_name_problem(site_name)
    if problem:
        return {"error": problem}

    flags = {
        "upper": True if upper is None else upper,
        "lower": True if lower is None else lower,
        "digits": True if digits is None else digits,
        "symbols": True if symbols is None else symbols,
    }
    for name, value in flags.items():
        flag_problem = class_flag_problem(name, value)
        if flag_problem:
            return {"error": flag_problem}
    if username is not None and not isinstance(username, str):
        return {"error": "username must be a string."}
    if notes is not None and not isinstance(notes, str):
        return {"error": "notes must be a string."}

    chosen = length if length is not None else DEFAULT_LENGTH
    pools = enabled_alphabets(**flags)
    if not pools:
        return {"error": "At least one character class must be enabled."}
    length_error = length_problem(chosen, enabled=len(pools))
    if length_error:
        return {"error": length_error}

    session_block = _session_block()
    if session_block:
        return session_block

    _audit_generate(site_name)

    stored_username = username or ""
    stored_notes = notes or ""
    password: str | None = None
    try:
        access_token = get_access_token()
        vek = get_vek()
        existing = await api_client.check_site_exists(access_token, site_name)
        if isinstance(existing, dict) and existing.get("exists") is True:
            return _conflict(site_name)

        password = generate_password(chosen, **flags)
        sealed = entries.seal(
            vek, access_token, get_auth_version(), VAULT, site_name,
            {"username": stored_username, "password": password, "notes": stored_notes},
        )
        await api_client.add_vault_entry(
            access_token=access_token, site_name=site_name, vek=vek, **sealed
        )
    except VaultConflictError:
        return _conflict(site_name)
    except Exception as exc:
        logger.error("generate_and_store_password failed: %s", type(exc).__name__)
        return {"error": "generate_and_store_password failed."}
    finally:
        password = None

    return {
        "site": site_name,
        "length": chosen,
        "classes": flags,
        "created": True,
    }
