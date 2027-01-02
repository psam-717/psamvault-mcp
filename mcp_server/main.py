"""
psamvault MCP server entry point.
 
This file registers all psamvault tools with the MCP protocol and starts
the stdio server that Claude Desktop / Claude Code / other MCP-compatible
agents connect to.
 
Usage:
  # Install
  pipx install psamvault-mcp
 
  # Must be logged in via the CLI first
  psamvault login
  
Token-efficiency changes (Anthropic Code Execution with MCP pattern):
  - search_vault_tools added as the single always-loaded discovery tool
  - All other tool descriptions trimmed in the instructions string
  - use_credential accepts optional `fields` to filter response payload
  - browser_login returns a slim summary instead of the full step list
"""

import asyncio
import contextvars
import importlib.metadata
import json
import os
import secrets
import time
from typing import Any

import jsonschema
from mcp.server import Server, ServerRequestContext
from mcp.server.stdio import stdio_server
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ElicitRequest,
    ElicitRequestFormParams,
    InputRequiredResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    Tool,
)

from mcp_server.log import get_logger
from mcp_server import session as vault_session
from mcp_server.session import (
    is_logged_in,
    keyring_problem,
    load_config,
    user_facing_keyring_error,
)

from mcp_server import access_commands, compat, presence, running, tools
from mcp_server.mcp_gate import AskRequired
from mcp_server.mcp_use import TOOLS as _GATED_TOOLS

from mcp_server.version_check import SKIP_UPDATE_CHECK_ENV, check_for_update

logger = get_logger()

# Server instructions. Passed to Server (with the handlers) after they are defined below.
_SERVER_INSTRUCTIONS = (
        "You are connected to psamvault, a credential vault. "
        "These are the strict rules you MUST follow — they are security requirements, not suggestions:\n\n"

        "1. NEVER run shell commands to retrieve credentials. "
        "Do not call 'psamvault get', 'pv get', 'psamvault export', or any psamvault CLI command. "
        "Do not read any credential file. "
        "The only permitted way to access credentials is through the MCP tools listed below.\n\n"

        "2. To log a user into a website, you MUST call browser_login(site_name=...). "
        "This tool opens a real browser, fills in the username and password silently inside "
        "that browser process, and submits the form. "
        "The credential values are NEVER returned to you — they go directly from the vault into "
        "the browser fields. Do not attempt any other login method.\n\n"

        "3. To make an authenticated API call, use use_credential(). "
        "Call only that entry's own site or the API key's service. "
        "If the result has a warning, the host is not a known one for that secret: tell the user what it says. "
        "When mcp_use is enforce, such a host is refused instead. "
        "Do not ask the user to provide their API key or password — psamvault will inject it.\n\n"
        "Pass the `fields` parameter to return only the response keys you need — "
        "this reduces token usage significantly for large API responses.\n\n"


        "4. Tools that decrypt a secret (use_credential, run_with_credential, browser_login, "
        "export_key_to_mcp_config, export_key_to_env_file, verify_api_key) are gated by "
        "mcp_use in ~/.psamvault/policy.json before anything is decrypted. "
        "With no mode set, only use_credential, browser_login and verify_api_key may use a secret without being listed. audit records and allows, and does not ask. "
        "enforce refuses a tool that is not listed, and asks only when ask_each_time is true. "
        "off records and does not consult the list. "
        "If the result starts with STOP, stop. Tell the human the command in the error. "
        "Do not edit policy.json, do not run psamvault, and do not try another tool to get the secret. "
        "get_version reports the mode and, when mcp_use is absent, a notice that says which tools that allows. "
        "If it says restart_required, tell the user what its warning says. "
        "A warning on any result means the user has something to decide, such as a host nobody has listed: "
        "tell them what it says and do not run the command yourself.\n\n"

        "5. Only the user can change what a secret may be used for. " + access_commands.as_text() + "\n\n"

        "6. ALWAYS call search_vault_tools first to find the right tool for your task. "
        "If you are unsure which sites are stored, call list_vault_sites(). "
        "If you are unsure whether a credential exists, call check_credential_exists(site_name) first.\n\n"

         "Tool summary (tools grouped by purpose):\n"
         "\n"
         "🛠  Entry & Orientation — always start here:\n"
        "- search_vault_tools       → discover which tool to use (call this first)\n"
        "- get_version              → check installed version\n"
         "\n"
         "🔐  Site Authentication — log into websites:\n"
        "- list_vault_sites         → list stored sites (names + username hints, no passwords)\n"
        "- check_credential_exists  → verify a credential exists for a site\n"
        "- get_username_for_site    → get just the username (not password) for a site\n"
        "- browser_login            → open a browser and log into a website silently\n"
        "- generate_and_store_password → generate a password and store it; the value is never returned\n"
         "\n"
         "🔑  API Key Operations — use and protect API keys:\n"
        "- list_api_keys            → list stored API keys (no key values)\n"
        "- use_credential           → authenticated HTTP, only to the entry's site or the key's service\n"
        "- run_with_credential      → CLI with the credential in env or stdin; URLs in the command are host-checked\n"
        "- scan_and_protect         → move .env secrets into the vault; rewrites .env with no backup, so ask the user first\n"
        "- export_key_to_mcp_config → export a vault key into an agent MCP config (never returns the key)\n"
        "- export_key_to_env_file    → export a vault key into an agent .env as an env var (never returns the key)\n"
        "- verify_api_key           → prove a stored vault key is valid (pass/fail + status)\n"
)

# ── Version ────────────────────────────────────────────────────────────────────
try:
    _VERSION = importlib.metadata.version("psamvault-mcp")
except importlib.metadata.PackageNotFoundError:
    _VERSION = "unknown"

# Read once, with the code it describes: an upgrade replaces the file under a running server.
try:
    _CONTRACT: dict | None = compat.load_contract()
except Exception:  # get_version reports why; the server still starts
    _CONTRACT = None

# The model reads this before it calls scan_and_protect. The same facts come back as the result's warning.
_SCAN_REWRITES_ENV = (
    "WARNING: this replaces the values in .env and keeps no backup of the file. "
    "An app that reads the file then gets the placeholder, not the secret, and may stop working. "
    "Tell the user this first, and call the tool only if they agree. "
)

# ── Tool registry used by search_vault_tools ──────────────────────────────────
# Each entry is a one-line description string.
# Kept here so it stays in sync with TOOL_DEFINITIONS below.
# Appended to every tool that decrypts a secret. Discovery tools do not get this.
_GATED_POLICY = (
    " MCP-use policy in ~/.psamvault/policy.json is checked before decryption and before the host check. "
    "With no valid mode set, only use_credential, browser_login and verify_api_key may use a secret without being listed. "
    "mcp_use audit records the use and allows it, and never asks. "
    "mcp_use enforce refuses this tool unless entries[\"<entry>\"].allow_tools lists it; "
    "a listed tool is asked in chat only when ask_each_time is true, and a missing or failed answer refuses the use. "
    "mcp_use off records the use and does not consult the list. "
    "A refusal starts with STOP and is returned before the OS keyring is read. "
    "After an allow, a locked or unreachable keyring returns the ✗ keyring message: unlock it and retry. "
    "That message is not a missing login. "
    "A human grants the tool with `psamvault policy allow-tool <entry> <tool>`; "
    "search_vault_tools('allow') lists the commands for everything else. "
    "Do not edit policy.json, do not run psamvault, and do not retry a refusal."
)
_ENTRY_DESCRIPTION = (
    "Discover available psamvault tools. Call this FIRST to find the right tool. "
    "Pass a keyword like 'login', 'api', 'check', or '' for all tools."
)
_TOOL_REGISTRY: dict[str, str] = {
    # ── Entry & Orientation ────────────────────────────────────────────
    "search_vault_tools": _ENTRY_DESCRIPTION,
    "get_version": (
        "Return the installed psamvault-mcp version and the mcp_use mode. "
        "When the key is absent, mcp_use.notice says which tools may use a secret. "
        "That notice is only on this result, not on other tool results. "
        "restart_required means another version was installed while this session runs: tell the user."
    ),

    # ── Site Authentication ────────────────────────────────────────────
    "list_vault_sites": (
        "List all site names in the vault (names + username hints, no passwords). "
        "Call before browser_login to discover what sites are available."
    ),
    "check_credential_exists": (
        "Check whether a credential exists for a site. "
        "Params: site_name. Returns exists + username_hint."
    ),
    "get_username_for_site": (
        "Get the stored username only (not password) for a site. "
        "Params: site_name."
    ),
    "browser_login": (
        "Open a real Chromium browser and log into a website silently. "
        "Params: site_name (required), login_url, username_selector, "
        "password_selector, submit_selector, timeout_ms (all optional)."
        + _GATED_POLICY
    ),
    "generate_and_store_password": (
        "Generate a password and store it as a new vault entry. "
        "Returns site, length, classes, and created — never the password. "
        "Params: site_name (required), username, notes, length (default 20, min 8, max 128), "
        "upper, lower, digits, symbols (all default true). "
        "Refuses when the site already exists; run psamvault update yourself. "
        "Not gated by mcp_use. An audit row is written and does not contain the password."
    ),

    # ── API Key Operations ─────────────────────────────────────────────
    "list_api_keys": (
        "List all stored API key names (never key values). "
        "Optionally filter by project_name. "
        "Use before use_credential to discover API keys."
    ),
    "use_credential": (
        "Make an authenticated HTTP request with a stored credential, to that "
        "entry's own site or the API key's service hosts (or a host a human allowed "
        "in ~/.psamvault/policy.json). Other hosts are refused, or add a warning when mcp_use is audit. "
        "Params: site_name, target_url (absolute http or https URL), method, inject_as, "
        "fields (optional — pass field names to trim the response, e.g. [\"login\", \"id\"])."
        + _GATED_POLICY
    ),
    "run_with_credential": (
        "Run a program with a credential injected as an env var or stdin. "
        "Use for twine upload, git push, docker login, npm publish, pip install, "
        "or any CLI that reads a token from the environment or stdin. "
        "http(s) URLs in the command are limited to the entry's site or the key's "
        "service, same as use_credential. Output is scrubbed of the secret and its "
        "encodings; that scrub is defence in depth, not a boundary. "
        "Params: site_name (required), command (required), inject_as='env', "
        "env_var_name, extra_env, workdir, timeout=120."
        + _GATED_POLICY
    ),
    "scan_and_protect": (
        "Scan a project directory for exposed secrets in .env files and protect them. "
        "Encrypts secrets into the vault and replaces plaintext with "
        "'psamvault:KEY_NAME' placeholders. "
        + _SCAN_REWRITES_ENV +
        "Params: project_dir (optional), patterns (optional), project_name (optional)."
    ),
    "export_key_to_mcp_config": (
        "Export a vault API key directly into an agent host's MCP server config "
        "(Hermes config.yaml mcp_servers entry). The key value is never returned. "
        "Params: key_name (required), server_name (required), url or command, "
        "inject_as='bearer_token'|'api_key_header'|'env', replace, dry_run, config_path, "
        "verify_url (probe override), skip_verify (only when no probe is possible)."
        + _GATED_POLICY
    ),
    "export_key_to_env_file": (
        "Export a vault API key into an agent host's .env file as an environment variable "
        "(default: HERMES_HOME/.env for agent='hermes'; unknown hosts need env_path). "
        "The key value is never returned. Params: key_name (required), env_var_name (required), "
        "agent, env_path, dry_run, verify_url (probe override), skip_verify (only when no probe is possible)."
        + _GATED_POLICY
    ),
    "verify_api_key": (
        "Verify a vault API key is valid by probing the provider's read-only "
        "endpoint (whoami) with the decrypted key. Params: key_name (required), "
        "verify_url (optional override for providers without a bundled recipe). "
        "Returns success/verification/status — the key value is never returned."
        + _GATED_POLICY
    ),
}


TOOL_DEFINITIONS = [
    # ═══════════════════════════════════════════════════════════════════════
    # 🛠  ENTRY & ORIENTATION
    # Tools the agent calls when it has no context about what to do.
    # ═══════════════════════════════════════════════════════════════════════

    # ── Version tool — no session needed ────────────────────────────
    Tool(
        name="get_version",
        description=(
            "[🛠 Entry & Orientation] Return the installed psamvault-mcp version and the mcp_use mode. "
            "No session or login required. "
            "mcp_use is audit, enforce, or off. When the key is absent, notice says which tools may use a secret. "
            "Show that notice from this result. It is not repeated on other tool results."
        ),
        input_schema={
            "type": "object",
            "properties": {},
            "required": []
        }
    ),

    # ── Discovery tool — the only tool agents need to know about upfront ──
    Tool(
        name="search_vault_tools",
        description=(
            "[🛠 Entry & Orientation] Discover available psamvault tools. "
            "Call this FIRST to find the right tool for your task. "
            "Returns tool names and one-line descriptions. "
            "Pass an empty string to list all tools.\n\n"
            "Examples:\n"
            "  search_vault_tools('')          → all tools\n"
            "  search_vault_tools('login')     → browser_login\n"
            "  search_vault_tools('api')       → use_credential\n"
            "  search_vault_tools('check')     → check_credential_exists\n"
            "  search_vault_tools('allow')     → the commands the user runs to allow or block something"
        ),
        input_schema={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "Keyword to filter tools by. "
                        "Pass an empty string to return all tools."
                    ),
                    "default": ""
                }
            },
            "required": []
        }
    ),

    # ═══════════════════════════════════════════════════════════════════════
    # 🔐  SITE AUTHENTICATION
    # End-to-end: discover, check, and log into websites.
    # ═══════════════════════════════════════════════════════════════════════

    Tool(
        name="list_vault_sites",
        description=(
            "[🔐 Site Authentication] List all sites stored in the psamvault vault. "
            "Returns site names and username hints only — never passwords. "
            "Call this before browser_login to discover what sites are available."
        ),
        input_schema={
            "type": "object",
            "properties": {},
            "required": []
        }
    ),
    Tool(
        name="check_credential_exists",
        description=(
            "[🔐 Site Authentication] Check whether a credential is stored for a given site. "
            "Returns the username hint if available. Never returns the password. "
            "Use this before browser_login to avoid errors."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "site_name": {
                    "type": "string",
                    "description": "The site to check e.g. 'github.com' "
                },
            },
            "required": ["site_name"]
        }
    ),
    Tool(
        name="get_username_for_site",
        description=(
            "[🔐 Site Authentication] Return the username (not the password) stored for a site. "
            "Use this when you need the username "
            "for a form or request body but not the password."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "site_name": {
                    "type": "string",
                    "description": "The site to get the username for."
                }
            },
            "required": ["site_name"]
        }
    ),
    Tool(
        name="browser_login",
        description=(
            "[🔐 Site Authentication] Open a visible browser and securely log into a site using a stored psamvault credential. "
            "Works on sites that need several steps, that open the form in place, in a new tab or in a frame, and on pages drawn by scripts. "
            "It types only on the site of the entry, or of the login URL the user saved with it. "
            "Saves the browser session after a successful login so it can be reused on subsequent calls. "
            "The credential is NEVER returned to you — psamvault fills the fields directly inside its own browser. "
            "Returns a concise summary: success, message, captcha_detected, code_needed, captcha_screenshot, url, steps_count, failed_at, hint and error_text. "
            "When success is true, the response includes a message field — always relay it to the user. "
            "When captcha_detected or code_needed is true, the tool stops there; tell the user to finish in the open browser window, and do not call the tool again meanwhile. "
            "When captcha_screenshot is not null, tell the user a screenshot of the CAPTCHA was saved to that path so they can inspect it. "
            "Otherwise, when success is false, relay the hint. After failed_at login_rejected do not try again: the site refused the password, and repeated tries can lock the account. "
            "Only site_name is required. All other parameters are optional."
            + _GATED_POLICY
        ),
        input_schema={
            "type": "object",
            "properties": {
                "site_name": {
                    "type": "string",
                    "description": "The vault site whose credential to use, e.g. 'github.com' or 'z.ai'. psamvault will navigate from the homepage and find the login page automatically."
                },
                "login_url": {
                    "type": "string",
                    "description": "Optional full URL of the login page. Auto-discovered from the homepage if not provided."
                },
                "username_selector": {
                    "type": "string",
                    "description": "Optional CSS selector for the username/email field. Auto-detected if not provided."
                },
                "password_selector": {
                    "type": "string",
                    "description": "Optional CSS selector for the password field. Auto-detected if not provided."
                },
                "submit_selector": {
                    "type": "string",
                    "description": "Optional CSS selector for the submit button. Auto-detected if not provided."
                },
                "timeout_ms": {
                    "type": "integer",
                    "description": "Per-step detection timeout in milliseconds. Default is 8000. Increase for slow or JS-heavy sites.",
                    "default": 8000
                }
            },
            "required": ["site_name"]
        }
    ),
    Tool(
        name="generate_and_store_password",
        description=(
            "[🔐 Site Authentication] Generate a cryptographically secure password and store it "
            "as a new vault site entry. The password is created with the secrets module, "
            "encrypted locally with the vault key, and sent only as ciphertext. "
            "The password is never returned, logged, or written to the audit row. "
            "Returns only site, length, classes, and created. "
            "Symbols are the CLI safe set !@^*()-_=+[]{}:,. only. "
            "The CLI's --all-symbols option is not offered here. "
            "If the site already exists, the call is refused and nothing is overwritten — "
            "run `psamvault update` yourself to change an existing entry. "
            "Not gated by mcp_use (no stored secret is revealed). An audit row is still written."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "site_name": {
                    "type": "string",
                    "description": (
                        "Vault site name to create, e.g. 'github.com'. "
                        "The same characters the psamvault CLI refuses in a site name are refused here."
                    ),
                },
                "username": {
                    "type": "string",
                    "description": "Optional username stored with the entry. Never returned.",
                },
                "notes": {
                    "type": "string",
                    "description": "Optional notes stored with the entry. Never returned.",
                },
                "length": {
                    "type": "integer",
                    "description": (
                        "Password length. Default 20, the same default as `psamvault generate`. "
                        "Minimum 8, or the number of enabled classes when that is higher. "
                        "Maximum 128."
                    ),
                    "default": 20,
                    "minimum": 8,
                    "maximum": 128,
                },
                "upper": {
                    "type": "boolean",
                    "description": "Include uppercase A-Z. Default true.",
                    "default": True,
                },
                "lower": {
                    "type": "boolean",
                    "description": "Include lowercase a-z. Default true.",
                    "default": True,
                },
                "digits": {
                    "type": "boolean",
                    "description": "Include digits 0-9. Default true.",
                    "default": True,
                },
                "symbols": {
                    "type": "boolean",
                    "description": (
                        "Include the safe symbol set !@^*()-_=+[]{}:,. "
                        "The full string.punctuation set is not available. Default true."
                    ),
                    "default": True,
                },
            },
            "required": ["site_name"],
        }
    ),

    # ═══════════════════════════════════════════════════════════════════════
    # 🔑  API KEY OPERATIONS
    # All tools that deal with API keys — discover, use, inject, and protect.
    # ═══════════════════════════════════════════════════════════════════════

    Tool(
        name="list_api_keys",
        description=(
            "[🔑 API Key Operations] List all stored API key names with service hints. "
            "Never returns the actual key values. "
            "Use this to discover what API keys are available. "
            "Optionally pass project_name to filter keys for a specific project "
            "(stored via scan_and_protect as 'project/.env/KEY')."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "project_name": {
                    "type": "string",
                    "description": "Optional project name to filter by. "
                                   "Keys stored via scan_and_protect(project_name=...) "
                                   "use the format 'project/.env/KEY'."
                }
            },
            "required": []
        }
    ),
    Tool(
        name="use_credential",
        description=(
            "[🔑 API Key Operations] Make an authenticated HTTP request using a credential stored in psamvault. "
            "The lookup checks API key entries first, then vault (site password) entries — "
            "so you can use both API keys and site passwords. "
            "Use it when target_url is that entry's own site, or the API key's service. "
            "A site password belongs on the registrable domain of its site name or login URL, and on subdomains of that domain. "
            "An API key belongs on hosts its service already names — a bundled verify recipe matched from the service, the service hint, or the key name, or a hostname written in those fields — including that host's registrable domain and subdomains, "
            "or on hosts a human has listed for the entry. "
            "Do not send a secret anywhere else. "
            "Any other host is refused, unless mcp_use is audit or off: "
            "then the call is made and the result has a warning. Tell the user what the warning says. "
            "A redirect never carries the secret to another site that is not listed. "
            "Loopback and private addresses stay blocked, and allow_hosts cannot override that block. "
            "target_url must be an absolute http or https URL.\n\n"
            "A human allows a host with `psamvault policy allow-host <entry> <host>`, or in ~/.psamvault/policy.json under entries[\"<entry>\"].allow_hosts. "
            "Example: {\"entries\": {\"ledger-key\": {\"allow_hosts\": [\"api.ledger.example\"]}}}. "
            "A leading \"*.\" allows that domain and its subdomains; any other value is one host. "
            "There is no MCP parameter that grants a host.\n\n"
            "The credential value is not returned. Response bodies and headers are scrubbed of the secret "
            "in its raw form, reversed text, 8-character prefix, and common encodings "
            "(base64 and urlsafe base64, with and without padding, URL-encoding, hex, and the basic-auth user:pass blob). "
            "Scrubbing is defence in depth. The host check is the boundary.\n\n"
            "Supported injection modes: bearer_token, api_key_header, basic_auth.\n\n"
            "TOKEN EFFICIENCY: Use the `fields` parameter to return only the response keys you need. "
            "Example: fields=['login','public_repos'] instead of the full GitHub user object (~40 fields). "
            "Works on both dict responses and lists-of-dicts."
            + _GATED_POLICY
        ),
        input_schema={
            "type": "object",
            "properties": {
                "site_name": {
                    "type": "string",
                    "description": "The vault site whose credential to use, e.g.'github.com' "
                },
                "target_url": {
                    "type": "string",
                    "description": (
                        "Absolute http or https URL, on this entry's "
                        "own site, its API service hosts, or a host a human allowed in "
                        "~/.psamvault/policy.json."
                    )
                },
                "method": {
                    "type": "string",
                    "enum": ["GET", "POST", "PUT", "PATCH", "DELETE"],
                    "default": "GET",
                    "description": "HTTP method"
                },
                "inject_as": {
                    "type": "string",
                    "enum": ["bearer_token", "api_key_header", "basic_auth"],
                    "default": "bearer_token",
                    "description": (
                        "How to inject the credential: "
                        "bearer_token = Authorization: Bearer *** "
                        "api_key_header = <header_name>: <password>, "
                        "basic_auth = Authorization: Basic base64...ss)"
                    )
                },
                "header_name": {
                    "type": "string",
                    "description": "Required when inject_as='api_key_header'. The header name."
                },
                "body": {
                    "type": "object",
                    "description": "Optional JSON body for POST/PUT/PATCH"
                },
                "fields": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Optional list of JSON keys to return from the response. "
                        "Use this to reduce token usage — only the listed keys are "
                        "returned. Works on both dict and list-of-dict responses. "
                        "Example: [\"login\", \"id\", \"public_repos\"] "
                        "omits the other ~37 fields in a GitHub user response."
                    )
                },
                "extra_headers": {
                    "type": "object",
                    "description": "Optional additional headers to include in the request."
                }
            },
            "required": ["site_name", "target_url"],
        }
    ),
    Tool(
        name="run_with_credential",
        description=(
            "[🔑 API Key Operations] Run a program with a "
            "credential injected as an environment variable or stdin pipe. "
            "Use this for a CLI that reads a token from the environment or stdin "
            "(twine upload, docker login, npm publish, git push, pip install), "
            "not for an HTTP API — that is use_credential.\n\n"
            "The credential is decrypted locally and injected into the subprocess. "
            "Stdout and stderr are scrubbed of the raw value, its 8-character prefix, the reversed text, "
            "and the common encodings (base64 and urlsafe base64, with and without padding, URL-encoding, hex, "
            "and the basic-auth user:pass blob). "
            "Scrubbing is defence in depth, not a boundary: a form the scrubber does not know, "
            "or a program that contacts a host never written in the command, can still move the value.\n\n"
            "Every http(s) URL written in the command is checked the same way as use_credential. "
            "A site password may only be used when those URLs stay on that site. "
            "An API key may only be used when they stay on its service hosts, or on hosts a human allowed "
            "for that entry in ~/.psamvault/policy.json under entries[\"<entry>\"].allow_hosts. "
            "Any other URL is refused before the command runs, or adds a warning when mcp_use is audit. Loopback and private URLs stay blocked. "
            "A command with no URL is not host-checked, because the destination is not in the command.\n\n"
            "Run one program per call, without shell features: no pipe, &&, ;, redirect or $(...). "
            "Use workdir instead of cd, and extra_env for variables. A glob such as dist/* is fine. "
            "A command that needs a shell is "
            "refused unless a human turned allow_shell on.\n\n"
            "The child is always started with PSAMVAULT_AGENT=1. extra_env cannot override it, "
            "including with 0 or an empty value, and neither can naming that variable as env_var_name. "
            "The psamvault CLI reveal gate then refuses a reveal. "
            "Obvious spellings that would print or dump another vault secret are refused before the "
            "process starts: get, vault get, ak-get, ak get, note-get, note get, export (encrypted and "
            "--plaintext), dashboard, generate, vault generate, generate-codes, recovery generate-codes, "
            "backup create, backup rotate, list, vault list, search, and vault search, invoked as "
            "psamvault or pv (a quoted name, a .exe, a path, global flags such as --agent, an env "
            "assignment or env prefix, bash/sh -c, cmd /c, powershell -Command/-c, or python -m main). "
            "cat and type of a .psamvault path are refused too. list and search stay refused even though "
            "they print no secret. site-list, ak-list, note-list, ak list, and note list are not in that set. "
            "The list is a convenience, not the security boundary. A spelling it does not recognise still "
            "runs, and still sees PSAMVAULT_AGENT=1. Full isolation needs a separate OS user.\n\n"
            "Use cases:\n"
            "- twine upload: inject_as='env', env_var_name='TWINE_PASSWORD'\n"
            "- docker login: inject_as='stdin' (password piped to stdin)\n"
            "- npm publish: inject_as='env', env_var_name='NPM_TOKEN'\n"
            "- git push: inject_as='env', env_var_name='GITHUB_TOKEN'\n"
            "- pip install (private repo): inject_as='env', env_var_name='PIP_TOKEN'\n\n"
            "Only site_name and command are required. "
            "When inject_as='env', env_var_name is required."
            + _GATED_POLICY
        ),
        input_schema={
            "type": "object",
            "properties": {
                "site_name": {
                    "type": "string",
                    "description": (
                        "The credential to use. This can be an API key name "
                        "(e.g. 'pypi', 'testpypi', 'github-api') or a vault "
                        "site name (e.g. 'github.com', 'dockerhub'). "
                        "Check with list_api_keys or list_vault_sites first."
                    )
                },
                "command": {
                    "type": "string",
                    "description": (
                        "Program and arguments to run with the credential injected. "
                        "Example: 'twine upload dist/*' or 'git push origin main'"
                    )
                },
                "inject_as": {
                    "type": "string",
                    "enum": ["env", "stdin"],
                    "default": "env",
                    "description": (
                        "'env' — set credential as an environment variable "
                        "(requires env_var_name). "
                        "'stdin' — pipe credential as stdin to the process. "
                        "Default: 'env'"
                    )
                },
                "env_var_name": {
                    "type": "string",
                    "description": (
                        "Required when inject_as='env'. "
                        "The environment variable name to set the credential as. "
                        "Examples: 'TWINE_PASSWORD', 'GITHUB_TOKEN', "
                        "'DOCKER_PASSWORD', 'NPM_TOKEN'. "
                        "When 'TWINE_PASSWORD' is used, TWINE_USERNAME is "
                        "automatically set to '__token__'."
                    )
                },
                "extra_env": {
                    "type": "object",
                    "description": (
                        "Optional additional environment variables to pass to "
                        "the subprocess. These are non-sensitive values merged "
                        "into the subprocess environment alongside the credential. "
                        "PSAMVAULT_AGENT is forced to 1 after this and cannot be "
                        "overridden. "
                        "Example: {'TWINE_REPOSITORY_URL': 'https://upload.pypi.org/legacy/'}"
                    )
                },
                "workdir": {
                    "type": "string",
                    "description": (
                        "Optional working directory for the command. "
                        "Defaults to the MCP server's current working directory."
                    )
                },
                "timeout": {
                    "type": "integer",
                    "description": "Max seconds to wait for the command (default: 120).",
                    "default": 120,
                }
            },
            "required": ["site_name", "command"],
        }
    ),
    Tool(
        name="scan_and_protect",
        description=(
            "[🔑 API Key Operations] Scan a project directory for exposed secrets in .env files and protect them. "
            "Finds .env files, detects API keys and passwords using pattern matching, "
            "encrypts them into the psamvault vault, and replaces the plaintext values "
            "with 'psamvault:<KEY_NAME>' placeholders. "
            + _SCAN_REWRITES_ENV +
            "The captured secrets can then be used with use_credential."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "project_dir": {
                    "type": "string",
                    "description": "Path to the project directory. Defaults to current working directory."
                },
                "patterns": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional custom key name patterns to scan for (e.g. ['MY_CUSTOM_KEY'])."
                },
                "project_name": {
                    "type": "string",
                    "description": "Optional project name for grouping. Keys stored as 'project_name/.env/KEY_NAME' instead of 'env/.env/KEY_NAME'. Use this for cleaner per-project organisation."
                }
            }
        }
    ),
    Tool(
        name="export_key_to_mcp_config",
        description=(
            "[🔑 API Key Operations] Export a vault API key directly into an agent host's "
            "MCP server config (Hermes config.yaml → mcp_servers.<server_name>). "
            "The key is decrypted locally and written into the config file as an HTTP server "
            "(url + Authorization/custom header) or stdio server (command + env var). "
            "The key value is NEVER returned to you — only a summary with config path and "
            "backup path. HTTP exports auto-verify the key against the provider before writing "
            "(verification: verified|skipped|failed in the result); failed verification blocks "
            "the export. Use when the agent needs an MCP server whose auth is a vault key "
            "(e.g. Render's hosted MCP) and the config must be provisioned without the key "
            "ever entering chat."
            + _GATED_POLICY
        ),
        input_schema={
            "type": "object",
            "properties": {
                "key_name": {
                    "type": "string",
                    "description": "Name of the vault API key to export (see list_api_keys)."
                },
                "server_name": {
                    "type": "string",
                    "description": "Name of the mcp_servers entry to add/replace, e.g. 'render'."
                },
                "agent": {
                    "type": "string",
                    "enum": ["hermes"],
                    "default": "hermes",
                    "description": "Target agent host whose config to write. v1 supports 'hermes'."
                },
                "url": {
                    "type": "string",
                    "description": (
                        "HTTP transport: MCP server URL, e.g. https://mcp.render.com/mcp. "
                        "Provide url (HTTP) XOR command (stdio)."
                    )
                },
                "inject_as": {
                    "type": "string",
                    "enum": ["bearer_token", "api_key_header", "env"],
                    "default": "bearer_token",
                    "description": (
                        "bearer_token → headers.Authorization: Bearer <key>; "
                        "api_key_header → headers.<header_name>: <key> (header_name required); "
                        "env → env.<env_var_name>: <key> (env_var_name required, stdio only)."
                    )
                },
                "header_name": {
                    "type": "string",
                    "description": "Required when inject_as='api_key_header'. Header to put the key in."
                },
                "command": {
                    "type": "string",
                    "description": (
                        "Stdio transport: executable for the MCP server, e.g. 'uvx', 'npx'. "
                        "Provide url (HTTP) XOR command (stdio)."
                    )
                },
                "args": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional args for a stdio MCP server command."
                },
                "env_var_name": {
                    "type": "string",
                    "description": "Required when inject_as='env'. Env var to set the key as."
                },
                "config_path": {
                    "type": "string",
                    "description": (
                        "Optional explicit path to the Hermes config.yaml. "
                        "Defaults to $HERMES_HOME/config.yaml or the platform default. "
                        "Any other file is refused until a human lists it with `psamvault policy allow-path`."
                    )
                },
                "replace": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "If the mcp_servers entry already exists, error unless replace=true."
                    )
                },
                "dry_run": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Preview the change and write nothing. Returns the action that would occur."
                    )
                },
                "verify_url": {
                    "type": "string",
                    "description": (
                        "Optional read-only provider endpoint to probe with the key (whoami). "
                        "Overrides the bundled recipe for providers that have one; required for "
                        "HTTP providers without a recipe unless skip_verify=true. "
                        "It must be on a host the key may be sent to."
                    )
                },
                "skip_verify": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Loud escape hatch for providers that CANNOT be probed (or stdio/env exports "
                        "where you ran a manual check). It never overrides a failed probe: a key the "
                        "provider rejects is definitively invalid and the write is blocked. The result "
                        "records verification: skipped when it applies."
                    )
                },
            },
            "required": ["key_name", "server_name"],
        }
    ),
    Tool(
        name="export_key_to_env_file",
        description=(
            "[🔑 API Key Operations] Export a vault API key into an agent host's .env file as an "
            "environment variable (default: $HERMES_HOME/.env for agent='hermes'). Use this when an "
            "agent TOOL reads its credential from a dotenv file rather than from MCP config — e.g. "
            "Hermes' web tools read HERMES_HOME/.env. The key value is NEVER returned to you — only "
            "a summary with the path, line, action and backup path. The existing variable is updated "
            "in place (idempotent re-runs, no duplicate keys) and a timestamped backup is written "
            "before any change. The key is auto-verified against the provider first "
            "(verification: verified|skipped|failed); a key that cannot be probed requires "
            "skip_verify=true. Pass env_path to target a host without a verified default location."
            + _GATED_POLICY
        ),
        input_schema={
            "type": "object",
            "properties": {
                "key_name": {
                    "type": "string",
                    "description": "Name of the vault API key to export (see list_api_keys)."
                },
                "env_var_name": {
                    "type": "string",
                    "description": "Environment variable to set, e.g. 'TAVILY_API_KEY'."
                },
                "agent": {
                    "type": "string",
                    "enum": ["hermes"],
                    "default": "hermes",
                    "description": (
                        "Target agent host whose .env to write. v1 has a verified location for "
                        "'hermes' only; other hosts need env_path."
                    )
                },
                "env_path": {
                    "type": "string",
                    "description": (
                        "Optional explicit path to the .env file. Overrides the per-agent default. "
                        "Any other file is refused until a human lists it with `psamvault policy allow-path`."
                    )
                },
                "dry_run": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Preview the change and write nothing. Returns the action that would occur."
                    )
                },
                "verify_url": {
                    "type": "string",
                    "description": (
                        "Optional read-only provider endpoint to probe with the key (whoami). "
                        "Overrides the bundled recipe; required for providers without one unless "
                        "skip_verify=true. It must be on a host the key may be sent to."
                    )
                },
                "skip_verify": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Loud escape hatch for providers with no probe endpoint. It never overrides a "
                        "failed probe: a key the provider rejects is definitively invalid and the write "
                        "is blocked. The result records verification: skipped when it applies."
                    )
                },
            },
            "required": ["key_name", "env_var_name"],
        }
    ),
    Tool(
        name="verify_api_key",
        description=(
            "[🔑 API Key Operations] Verify a vault API key is valid by probing the "
            "provider's read-only endpoint (whoami) with the decrypted key. "
            "Provider is resolved from the vault entry's service hint; pass "
            "verify_url to override for providers without a bundled recipe. "
            "Returns success/verification/status/error_class — the key value is "
            "NEVER returned. Use BEFORE export_key_to_mcp_config or whenever you "
            "need to prove a stored key still works."
            + _GATED_POLICY
        ),
        input_schema={
            "type": "object",
            "properties": {
                "key_name": {
                    "type": "string",
                    "description": "Name of the vault API key to verify (see list_api_keys)."
                },
                "verify_url": {
                    "type": "string",
                    "description": (
                        "Optional read-only provider endpoint to probe with the key "
                        "(whoami). Overrides the bundled recipe; required for providers "
                        "without a recipe. It must be on a host the key may be sent to."
                    )
                },
            },
            "required": ["key_name"],
        }
    ),
]


# Tool list handler (kept as a plain function so tests and the SDK adapter can call it)
async def handle_list_tools() -> list[Tool]:
    """Return all available psamvault tools to the MCP client"""
    return TOOL_DEFINITIONS


def _version_payload() -> dict:
    """Version plus the skill pairing from the shipped contract (no extra tool, no session needed).

    An agent can tell from this whether the installed server and its usage skill are the matching
    pair, and whether a breaking release is pending.
    """
    payload: dict = {"version": _VERSION}
    installed = running.replaced_by(_VERSION)
    if installed:
        payload["installed_version"] = installed
        payload["restart_required"] = True
        payload["warning"] = running.message(_VERSION, installed)
    try:
        from mcp_server.policy import mode_status

        payload["mcp_use"] = mode_status()
    except Exception as exc:  # reporting the mode must not break get_version
        payload["mcp_use"] = {
            "mode": "audit",
            "notice": None,
            "warnings": [f"{type(exc).__name__}: {exc}"],
        }
    try:
        contract = _CONTRACT or compat.load_contract()
        latest = compat.latest_release(contract)
        tools = sorted(tool.name for tool in TOOL_DEFINITIONS)
        # Same fingerprint-aware logic as compat.check(): a git/pre-release install can carry an older
        # version label while already exposing the newest tool surface.
        matches_newest = tools == sorted(latest["tools"])
        effective = latest if matches_newest else (compat.release_for(_VERSION, contract) or latest)
        payload["compatibility"] = {
            "paired_skill_version": effective["skill"],
            "effective_release": effective["mcp"],
            "newest_release": latest["mcp"],
            "newest_release_skill_version": latest["skill"],
            "tool_surface_matches_newest": matches_newest,
            "breaking_pending": bool(latest.get("breaking")) and _VERSION != latest["mcp"],
            "expected_tool_count": len(effective["tools"]),
            "check_command": "psamvault-mcp compat --check",
        }
    except Exception as exc:  # a broken contract must never break get_version
        payload["compatibility"] = {"error": f"{type(exc).__name__}: {exc}"}
    return payload


# Tool call handler (kept as a plain function so tests and the SDK adapter can call it)
async def handle_call_tool(name: str, arguments: dict) -> list[TextContent]:
    """
    Route tool calls to the appropriate handler function and return results.
    All results are returned as TextContent — the agent reads text, not raw dicts.
    """
    # ── Tools handled inline, no session check needed ─────────────────────────
    if name == "get_version":
        return [TextContent(type="text", text=json.dumps(_version_payload()))]

    if name == "search_vault_tools":
        query = (arguments.get("query") or "").lower().strip()
        if query:
            matches = {
                k: v for k, v in _TOOL_REGISTRY.items()
                if query in k or query in v.lower()
            }
            result = matches if matches else _TOOL_REGISTRY
            if access_commands.matches(query):
                # First, so it is read before the tools: none of them changes access.
                result = {"(not a tool) changing access": access_commands.as_text(), **result}
        else:
            result = _TOOL_REGISTRY
        return [TextContent(type="text", text=json.dumps(result, indent=2))]

    # Gated tools decide mcp_use before this session check. A refusal must not
    # wait on the keyring, and a missing session must not skip the audit row.
    # The tool repeats the login check after the decision, before get_vek().
    if name not in _GATED_TOOLS:
        # A missing, locked, or uninitialised keyring is not "please log in".
        # The probe runs on a worker thread: a Secret Service round trip must not
        # block the stdio loop, and it must not be the call that opens a prompt.
        problem = await asyncio.to_thread(vault_session.probe_keyring)
        if problem:
            return [TextContent(type="text", text=json.dumps({"error": problem}, indent=2))]

        logged_in = await asyncio.to_thread(is_logged_in)
        # is_logged_in can discover a lock the cached successful probe did not see.
        problem = vault_session.keyring_problem()
        if problem:
            return [TextContent(type="text", text=json.dumps({"error": problem}, indent=2))]

        if not logged_in:
            result = {
                "error": (
                    "psamvault session not found. "
                    "Run  'psamvault login'  in your terminal first, then try again"
                )
            }
            return [TextContent(type="text", text=json.dumps(result, indent=2))]

    try:
        if name == "list_vault_sites":
            result = await tools.list_vault_sites()
        
        elif name == "list_api_keys":
            project_name = arguments.get("project_name")
            result = await tools.list_api_keys(project_name=project_name)

        elif name == "check_credential_exists":
            result = await tools.check_credential_exists(
                site_name=arguments["site_name"]
            )

        elif name == "use_credential":
            result = await tools.use_credential(
                site_name=arguments["site_name"],
                target_url=arguments["target_url"],
                method=arguments.get("method", "GET"),
                inject_as=arguments.get("inject_as", "bearer_token"),
                header_name=arguments.get("header_name"),
                body=arguments.get("body"),
                extra_headers=arguments.get("extra_headers"),
                fields=arguments.get("fields"), 
            )
            
        elif name == "get_username_for_site":
            result = await tools.get_username_for_site(
                site_name=arguments["site_name"]
            )

        elif name == "browser_login":
            result = await tools.browser_login(
                site_name=arguments["site_name"],
                login_url=arguments.get("login_url"),
                username_selector=arguments.get("username_selector"),
                password_selector=arguments.get("password_selector"),
                submit_selector=arguments.get("submit_selector"),
                timeout_ms=arguments.get("timeout_ms", 8000),
            )

        elif name == "generate_and_store_password":
            result = await tools.generate_and_store_password(
                site_name=arguments["site_name"],
                username=arguments.get("username"),
                notes=arguments.get("notes"),
                length=arguments.get("length", 20),
                upper=arguments.get("upper", True),
                lower=arguments.get("lower", True),
                digits=arguments.get("digits", True),
                symbols=arguments.get("symbols", True),
            )

        elif name == "scan_and_protect":
            result = await tools.scan_and_protect(
                project_dir=arguments.get("project_dir"),
                patterns=arguments.get("patterns"),
                # project_name was declared in the tool schema and honoured by tools.scan_and_protect,
                # but never forwarded here — so per-project namespacing silently did nothing.
                project_name=arguments.get("project_name"),
            )

        elif name == "run_with_credential":
            result = await tools.run_with_credential(
                site_name=arguments["site_name"],
                command=arguments["command"],
                inject_as=arguments.get("inject_as", "env"),
                env_var_name=arguments.get("env_var_name"),
                extra_env=arguments.get("extra_env"),
                workdir=arguments.get("workdir"),
                timeout=arguments.get("timeout", 120),
            )

        elif name == "export_key_to_mcp_config":
            result = await tools.export_key_to_mcp_config(
                key_name=arguments["key_name"],
                server_name=arguments["server_name"],
                agent=arguments.get("agent", "hermes"),
                url=arguments.get("url"),
                inject_as=arguments.get("inject_as", "bearer_token"),
                header_name=arguments.get("header_name"),
                command=arguments.get("command"),
                args=arguments.get("args"),
                env_var_name=arguments.get("env_var_name"),
                config_path=arguments.get("config_path"),
                replace=arguments.get("replace", False),
                dry_run=arguments.get("dry_run", False),
                verify_url=arguments.get("verify_url"),
                skip_verify=arguments.get("skip_verify", False),
            )

        elif name == "export_key_to_env_file":
            result = await tools.export_key_to_env_file(
                key_name=arguments["key_name"],
                env_var_name=arguments["env_var_name"],
                agent=arguments.get("agent", "hermes"),
                env_path=arguments.get("env_path"),
                dry_run=arguments.get("dry_run", False),
                verify_url=arguments.get("verify_url"),
                skip_verify=arguments.get("skip_verify", False),
            )

        elif name == "verify_api_key":
            result = await tools.verify_api_key(
                key_name=arguments["key_name"],
                verify_url=arguments.get("verify_url"),
            )

        else:
            result = {"error": f"Unknown tool: {name}"}
    
    except AskRequired:
        raise
    except Exception as e:
        logger.error("tool '%s' raised an unexpected error: %s", name, e)
        keyring_message = user_facing_keyring_error(e)
        result = {
            "error": keyring_message or "Tool execution failed. Check the terminal for details."
        }
        
    return [TextContent(type="text", text=json.dumps(result, indent=2))]


# ── MCP SDK v2 wiring ─────────────────────────────────────────────────────────
# v2's lowlevel Server takes on_* handlers at construction and passes a
# ServerRequestContext to each (there is no Server.request_context). Keep the
# context in a ContextVar while a tool call runs so mcp_gate can reach the
# per-request session for legacy elicitation.
_CURRENT_REQUEST_CONTEXT: contextvars.ContextVar[ServerRequestContext[Any] | None] = (
    contextvars.ContextVar("psamvault_request_context", default=None)
)
# On a 2026-07-28 connection an ask is returned as InputRequiredResult and the
# client retries with input_responses + request_state. This carries the validated
# answer to mcp_gate.elicit for the duration of that retry call.
_MODERN_ASK_REPLY: contextvars.ContextVar[dict[str, Any] | None] = (
    contextvars.ContextVar("psamvault_modern_ask_reply", default=None)
)
_PENDING_ASKS: dict[str, dict[str, Any]] = {}
_PENDING_ASK_TTL_SECONDS = 3600.0
_PENDING_ASK_LIMIT = 256


def current_session() -> Any:
    ctx = _CURRENT_REQUEST_CONTEXT.get()
    return getattr(ctx, "session", None)


def current_protocol_version() -> str | None:
    ctx = _CURRENT_REQUEST_CONTEXT.get()
    return getattr(ctx, "protocol_version", None)


def current_modern_ask_reply() -> dict[str, Any] | None:
    return _MODERN_ASK_REPLY.get()


def _arguments_key(arguments: dict[str, Any]) -> str:
    return json.dumps(arguments or {}, sort_keys=True, separators=(",", ":"), default=str)


def _prune_pending_asks(now: float) -> None:
    stale = [
        token for token, pending in _PENDING_ASKS.items()
        if now - pending["created"] > _PENDING_ASK_TTL_SECONDS
    ]
    for token in stale:
        _PENDING_ASKS.pop(token, None)
    while len(_PENDING_ASKS) >= _PENDING_ASK_LIMIT:
        _PENDING_ASKS.pop(next(iter(_PENDING_ASKS)))


def _validate_tool_arguments(name: str, arguments: dict[str, Any]) -> str | None:
    """v1's @server.call_tool() validated inputSchema; v2's lowlevel Server does not."""
    tool = next((item for item in TOOL_DEFINITIONS if item.name == name), None)
    if tool is None:
        return None
    try:
        jsonschema.validate(instance=arguments or {}, schema=tool.input_schema)
    except jsonschema.ValidationError as exc:
        return f"Input validation error: {exc.message}"
    return None


async def _sdk_list_tools(
    ctx: ServerRequestContext[Any],
    params: PaginatedRequestParams | None,
) -> ListToolsResult:
    presence.client(ctx)
    return ListToolsResult(tools=await handle_list_tools())


_RESTART_NOTICE_FOR: set[str] = set()


def _restart_notice(tool: str) -> list[TextContent]:
    """One extra block, once for each version installed under this server."""
    installed = running.replaced_by(_VERSION)
    if installed is None or installed in _RESTART_NOTICE_FOR:
        return []
    _RESTART_NOTICE_FOR.add(installed)
    if tool == "get_version":  # its own result says so every time
        return []
    return [TextContent(type="text", text=json.dumps({"warning": running.message(_VERSION, installed)}))]


async def _sdk_call_tool(
    ctx: ServerRequestContext[Any],
    params: CallToolRequestParams,
) -> CallToolResult | InputRequiredResult:
    presence.client(ctx)
    arguments = params.arguments or {}
    validation_error = _validate_tool_arguments(params.name, arguments)
    if validation_error is not None:
        return CallToolResult(
            content=[TextContent(type="text", text=validation_error)],
            is_error=True,
        )

    reply: dict[str, Any] | None = None
    if params.request_state is not None or params.input_responses is not None:
        pending = _PENDING_ASKS.pop(params.request_state, None) if params.request_state else None
        if (
            pending is not None
            and pending["name"] == params.name
            and pending["arguments_key"] == _arguments_key(arguments)
        ):
            answer = None
            if isinstance(params.input_responses, dict):
                answer = params.input_responses.get("allow")
            reply = {
                "valid": True,
                "tool": pending["tool"],
                "entry": pending["entry"],
                "answer": answer,
            }
        else:
            reply = {"valid": False}

    token = _CURRENT_REQUEST_CONTEXT.set(ctx)
    reply_token = _MODERN_ASK_REPLY.set(reply)
    try:
        try:
            blocks = await handle_call_tool(params.name, arguments)
        except AskRequired as ask:
            now = time.monotonic()
            _prune_pending_asks(now)
            request_token = secrets.token_urlsafe(24)
            _PENDING_ASKS[request_token] = {
                "name": params.name,
                "arguments_key": _arguments_key(arguments),
                "tool": ask.tool,
                "entry": ask.entry,
                "created": now,
            }
            return InputRequiredResult(
                input_requests={
                    "allow": ElicitRequest(
                        params=ElicitRequestFormParams(
                            message=ask.message,
                            requested_schema=ask.schema,
                        )
                    )
                },
                request_state=request_token,
            )
        return CallToolResult(content=[*blocks, *_restart_notice(params.name)])
    finally:
        _MODERN_ASK_REPLY.reset(reply_token)
        _CURRENT_REQUEST_CONTEXT.reset(token)


server = Server(
    "psamvault",
    version=_VERSION,
    instructions=_SERVER_INSTRUCTIONS,
    on_list_tools=_sdk_list_tools,
    on_call_tool=_sdk_call_tool,
)


async def _run_server() -> None:
    presence.start(_VERSION)
    async with stdio_server() as (read_stream, write_stream):
        try:
            await server.run(
                read_stream,
                write_stream,
                server.create_initialization_options(),
            )
        finally:
            presence.end()
            await tools.close_all_browsers()


def _package_version() -> str:
    try:
        return importlib.metadata.version("psamvault-mcp")
    except importlib.metadata.PackageNotFoundError:
        # Source tree / editable checkout without installed metadata
        from mcp_server import __version__

        return __version__


def _print_cli_help() -> None:
    """Print help for humans/agents. Bare invocation starts stdio MCP (not a hang)."""
    print(
        f"psamvault-mcp {_package_version()}\n"
        "\n"
        "MCP server for psamvault — stdio transport by default.\n"
        "\n"
        "Usage:\n"
        "  psamvault-mcp              Start MCP server on stdin/stdout (host-managed)\n"
        "  psamvault-mcp --version    Print version and exit\n"
        "  psamvault-mcp --help       Show this help and exit\n"
        "\n"
        "Maintenance subcommands (do not start the server):\n"
        "  psamvault-mcp compat       Server <-> skill version lockstep (--check, --apply, --apply --latest, --no-browser)\n"
        "  psamvault-mcp selfcheck    Prove which version is installed AND which one a new session gets\n"
        "  psamvault-mcp doctor       Diagnose PATH/entry-point/browser and pipx drift (--fix, --install-browser)\n"
        "\n"
        "Install:  pipx install psamvault-mcp\n"
        "Login:    psamvault login\n"
        "\n"
        "Agent install/repair playbook:\n"
        "  https://github.com/psam-717/psamvault-mcp/blob/main/docs/troubleshooting/MCP-INSTALL-AND-CONNECT.md\n"
        "\n"
        "Note: running without flags waits for MCP JSON-RPC on stdin. That is expected.\n"
        "      Use --version for a non-blocking smoke test. Prefer absolute pipx paths\n"
        "      in MCP client config and set PYTHONPATH=\"\" to avoid import contamination.\n"
        "      --version, --help, and startup do not require an OS keyring. Vault tools\n"
        "      do; a missing keyring is reported and secrets are never stored in plaintext.\n"
        "      On Linux, Secret Service needs DBUS_SESSION_BUS_ADDRESS. When it is unset\n"
        "      the server uses /run/user/<uid>/bus if that socket exists and is ours.\n"
    )


#: First-argument subcommands. Anything NOT in this tuple keeps the historical behaviour
#: (no arguments = serve stdio; unknown flags are ignored), so no existing launch breaks.
SUBCOMMANDS = ("compat", "selfcheck", "doctor")


def _run_subcommand(name: str, argv: list[str]) -> int:
    """Run a maintenance subcommand. Imports lazily so the stdio server path stays lean."""
    import sys as _sys

    # On Windows, captured output uses the locale's encoding, which has no "↔" or "✗".
    for stream in (_sys.stdout, _sys.stderr):
        if hasattr(stream, "reconfigure") and not stream.isatty():
            stream.reconfigure(encoding="utf-8")

    try:
        if name == "compat":
            from mcp_server.compat import main as sub_main
        elif name == "selfcheck":
            from mcp_server.selfcheck import main as sub_main
        elif name == "doctor":
            from mcp_server.doctor import main as sub_main
        else:  # pragma: no cover - guarded by SUBCOMMANDS
            print(f"unknown subcommand: {name}", file=_sys.stderr)
            return 2
    except ImportError as exc:
        # Recovery for a half-linked install. Two mistakes to avoid here: printing a bare
        # `--apply --latest` (refused with exit 2 when the target is newer than this install's
        # contract, or a no-op when already current) and offering only an upgrade when a same-version
        # relink is what actually repairs a missing submodule. ImportError, not just
        # ModuleNotFoundError: a half-linked install can also fail as "import of X halted".
        print(f"{name}: not available in this build ({exc}).", file=_sys.stderr)
        print("  relink this install:  psamvault-mcp doctor --fix", file=_sys.stderr)
        try:
            from mcp_server.compat import apply_command

            print(
                f"  or upgrade:           {apply_command(latest=True, breaking=True)}",
                file=_sys.stderr,
            )
        except Exception:
            print(
                "  or upgrade:           psamvault-mcp compat --check  "
                "(prints the exact command for this install)",
                file=_sys.stderr,
            )
        return 2
    return int(sub_main(argv) or 0)


def main() -> None:
    """Start the psamvault MCP server over stdio, or handle --version / --help / a subcommand."""
    import sys

    argv = sys.argv[1:]

    # Subcommands are checked BEFORE the -h/-V scan: `psamvault-mcp compat -h` must show compat's
    # help, not the server's. No arguments at all still means "serve stdio", unchanged.
    if argv and argv[0] in SUBCOMMANDS:
        raise SystemExit(_run_subcommand(argv[0], argv[1:]))

    # Early CLI flags so agents can smoke-test without hanging on stdio MCP.
    if any(a in ("-h", "--help") for a in sys.argv[1:]):
        _print_cli_help()
        return
    if any(a in ("-V", "--version") for a in sys.argv[1:]):
        print(_package_version())
        return

    logger.info("MCP server starting")
    running.load_all()

    # After --version / --help, so those smoke tests never touch the keychain.
    # A failure is a warning, not a crash: the server still starts, and vault tools
    # return the same message.
    load_config()
    problem = keyring_problem()
    if problem:
        logger.warning("%s", problem)
    elif not is_logged_in():
        logger.warning("not logged in — run 'psamvault login' before using vault tools")

    # A diagnostic child (psamvault-mcp selfcheck spawning a server) must not consume the one-shot
    # "update available" notice aimed at the next real session, nor reach the index at all.
    if os.environ.get(SKIP_UPDATE_CHECK_ENV):
        logger.debug("startup update check skipped (%s is set)", SKIP_UPDATE_CHECK_ENV)
    else:
        check_for_update()

    try:
        asyncio.run(_run_server())
    finally:
        # Fallback: if the event loop crashed or was cancelled so hard that
        # _run_server's finally didn't run, force-close any tracked browsers
        # here (sync call — creates a throwaway loop for the async cleanup).
        try:
            loop = asyncio.new_event_loop()
            loop.run_until_complete(tools.close_all_browsers())
            loop.close()
        except Exception:
            pass


if __name__ == "__main__":
    main()
