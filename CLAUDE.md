# psamvault-mcp — AI Agent Instructions

You have access to the **psamvault MCP server** which provides tools for managing credentials securely. These tools let you use stored credentials without ever seeing their plaintext values.

**Working on this repository itself** (a release, an issue, a pull request)? Follow
[AGENT_WORKFLOW.md](AGENT_WORKFLOW.md). The rest of this file is about using the tools.

## Installing / repairing the MCP connection

If tools are missing or the host cannot start the server, follow
**[docs/troubleshooting/MCP-INSTALL-AND-CONNECT.md](docs/troubleshooting/MCP-INSTALL-AND-CONNECT.md)**.

Summary: install with **pipx**, configure the host with the **absolute pipx
path**, set **`PYTHONPATH=""`**, **reload the session**, ensure **`psamvault login`**,
smoke-test with **`psamvault-mcp --version`** or **`psamvault-mcp --help`**
(never leave a bare stdio process running as a “test”). Also see
[docs/troubleshooting/PYTHONPATH-CONFLICT.md](docs/troubleshooting/PYTHONPATH-CONFLICT.md).

## Available Tools

| Tool | Purpose |
|------|---------|
| `get_version` | Get the installed psamvault-mcp version |
| `search_vault_tools(query)` | Find which tool to use for a task — call this first! |
| `list_vault_sites` | List all stored credential sites (names only, no passwords) |
| `list_api_keys(project_name)` | List stored API key names with optional project filter |
| `check_credential_exists(site_name)` | Check if a credential is stored for a site |
| `get_username_for_site(site_name)` | Get the stored username (never the password) |
| `use_credential(site_name, target_url, method, inject_as, fields)` | Authenticated HTTP to the entry's own site or the API key's service. Other hosts are refused, or get a warning when `mcp_use` is `audit` |
| `browser_login(site_name)` | Open a browser and log into a website — credentials filled silently |
| `generate_and_store_password(site_name, username, notes, length, upper, lower, digits, symbols)` | Generate a password and store a new site entry. The password is never returned. An existing site is refused |
| `scan_and_protect(project_dir, patterns, project_name)` | Scan a project for `.env` secrets, encrypt them into psamvault |
| `run_with_credential(site_name, command, inject_as, env_var_name, extra_env, workdir, timeout)` | CLI with the credential in env or stdin. URLs in the command are host-checked; output is scrubbed |

## How to Use

### 1. Always call `search_vault_tools` first

When the user asks about credentials or vault operations, start by discovering what tools are available:

```
search_vault_tools("")  → list all tools
search_vault_tools("login")  → find browser login tools
```

### 2. Check what's available before acting

```python
# See what sites are stored
list_vault_sites()

# See what API keys are stored
list_api_keys()

# Check a specific site
check_credential_exists("github.com")
get_username_for_site("github.com")
```

### 3. Browser login flow (for user-facing sites)

When the user says "log me into X":
1. Check the credential exists: `check_credential_exists("X")`
2. Call `browser_login(site_name="X")`
3. Relay the result message to the user verbatim
4. If `captcha_detected` or `code_needed` is true, tell the user to finish in the open browser window

**Important:** The browser stays open after login. The session is cached for reuse.

### 4. API credential flow (for programmatic access)

When the user needs an authenticated API call:
1. Check the credential exists
2. Call `use_credential(site_name="github.com", target_url="https://api.github.com/user", inject_as="bearer_token")`
3. Return only the relevant data — use the `fields` parameter to reduce tokens:

```python
# Get just what you need
use_credential(
    site_name="github.com",
    target_url="https://api.github.com/user/repos",
    inject_as="bearer_token",
    fields=["name", "html_url", "description", "language"]
)
```

The credential value is not a result field. `target_url` must be an absolute http or https URL. The secret belongs on that entry's own site (a site named `github.com` covers `api.github.com`), on the API key's service hosts, or on a host a human allowed with `psamvault policy allow-host <entry> <host>`. Any other host is refused, unless `mcp_use` is `audit` or `off`: then the call is made and the result has a `warning`. Tell the user what the warning says. A redirect never carries the secret to another site that is not listed. There is no MCP parameter that grants a host. Do not edit `~/.psamvault/policy.json`. The response is scrubbed of the secret; that scrub is defence in depth, and the host check is the boundary.

### 5. Protecting `.env` files

When the user wants to secure their project's secrets:
1. Tell them that it replaces the values in `.env` with `psamvault:KEY_NAME` placeholders and keeps no backup, and that an app reading the file then gets the placeholder, not the secret. Continue only if they agree
2. Call `scan_and_protect(project_dir="/path/to/project")`
3. This encrypts all detected secrets into psamvault
4. To give one stored key to one command, use `run_with_credential`

### 7. CLI command with credential (run_with_credential)

When the user needs to run a CLI command that requires a credential (publish, deploy, push, login):

```python
# Publish to PyPI — inject Twine password as env var
run_with_credential(
    site_name="pypi",
    command="twine upload dist/*",
    inject_as="env",
    env_var_name="TWINE_PASSWORD"
)

# Docker login — pipe password via stdin
run_with_credential(
    site_name="dockerhub",
    command="docker login --username myuser --password-stdin",
    inject_as="stdin"
)

# Git push with token — inject as env var
run_with_credential(
    site_name="github.com",
    command="git push origin main",
    inject_as="env",
    env_var_name="GITHUB_TOKEN"
)

# Private npm publish — inject npm token
run_with_credential(
    site_name="npm",
    command="npm publish",
    inject_as="env",
    env_var_name="NPM_TOKEN"
)
```

The credential is **decrypted locally** and injected into the subprocess. Every `http(s)` URL in the command is checked against the same hosts as `use_credential`, with the same warning or refusal; a command with no URL is not host-checked. Stdout and stderr are scrubbed of the raw secret, the reversed text, and the common encodings (base64, URL-encoding, hex, the basic-auth blob). That scrub is defence in depth, not a boundary. The child is always started with `PSAMVAULT_AGENT=1`, which `extra_env` cannot override. The psamvault CLI reveal gate then refuses a reveal. Obvious spellings that would dump another secret are refused first; that list is a convenience, not the boundary. Full isolation needs a separate OS user.

**Key parameters:**
- `site_name`: API key name (e.g. "pypi") or vault site name (e.g. "github.com")
- `command`: Program and arguments to run with the credential injected
- `inject_as`: `"env"` (default) or `"stdin"`
- `env_var_name`: Required when `inject_as="env"`. The env var name (e.g. `"TWINE_PASSWORD"`)
- `extra_env`: Optional non-sensitive extra env vars
- `workdir`: Working directory for the command
- `timeout`: Max seconds to wait (default 120, increase for long uploads/builds)

## Security Rules

These rules are non-negotiable:

- **NEVER ask the user to paste a credential into the chat.** Use `use_credential`, `browser_login`, or `run_with_credential` instead — the credential stays server-side.
- **NEVER print a raw credential value.** If you somehow have one, stop and use the MCP tools.
- **ALWAYS use MCP tools for credential operations.** Do not try to read `~/.psamvault/` files or environment variables containing secrets.
- **A result that starts with `STOP` is a refusal.** `mcp_use` is checked before decryption. With no mode set, only `use_credential`, `browser_login` and `verify_api_key` may use a secret without being listed. `audit` records and allows and does not ask. `enforce` refuses a tool that is not listed and asks only when `ask_each_time` is true. `off` records and does not consult the list. Relay the human command (`psamvault policy allow-tool <entry> <tool>` when the tool is not listed). Do not edit `policy.json`, do not run `psamvault`, and do not try another tool.
- **The `use_credential` tool returns the HTTP response, after scrubbing the secret out of the body and headers.** A host that is not the entry's own site or the key's service is refused, or gets a warning when `mcp_use` is `audit`. That host check runs only after MCP-use has allowed the tool.
- **The `browser_login` tool fills credentials directly in the browser.** The agent never sees them.
- **The `run_with_credential` tool scrubs credential values from command output** (raw, reversed, and the common encodings). That scrub is defence in depth. `http(s)` URLs in the command are host-checked; a command with no URL is not. The child is started with `PSAMVAULT_AGENT=1` so the CLI reveal gate refuses a different vault secret. The early command list is a convenience, not that boundary.

## Authentication

psamvault uses OS keychain auth by default. The user must have:
- `psamvault` CLI installed (`pipx install psamvault`)
- Run `psamvault configure && psamvault login` at least once
- A working OS keyring (Linux: Secret Service; macOS: login keychain; Windows: Credential Manager)

`--version`, `--help`, and `selfcheck` do not need a keyring. Vault tools do. This server does not
read `PSAMVAULT_VEK` or `PSAMVAULT_TOKEN`, and it does not fall back to a plaintext file. On Linux
the server adopts `/run/user/<uid>/bus` when `DBUS_SESSION_BUS_ADDRESS` is unset and that socket
belongs to this user; otherwise the host `env` must pass the bus address. See
[OS keyring](docs/reference/configuration.md#os-keyring).

## Common Workflows

### "What credentials do I have?"
```
1. list_vault_sites() → shows all stored site names
2. list_api_keys() → shows all stored API key names
3. For each site, get_username_for_site() shows the username hint
```

### "Log me into GitHub"
```
1. check_credential_exists("github.com") → verify it's stored
2. browser_login(site_name="github.com") → opens browser
3. Relay result to user
```

### "Check my GitHub profile"
```
use_credential(site_name="github.com", target_url="https://api.github.com/user", inject_as="bearer_token")
```

### "Publish to PyPI"
```
run_with_credential(
    site_name="pypi",
    command="twine upload dist/*",
    inject_as="env",
    env_var_name="TWINE_PASSWORD"
)
```

### "Protect my project secrets"
```
# First tell the user: an app that reads .env will get placeholders, not the secrets
scan_and_protect(project_dir="/path/to/project")
```

## MCP Server Setup

The MCP server runs as a local process. Install:

```bash
pipx install psamvault-mcp
# Chrome or Edge is enough for browser_login. If neither is installed:
psamvault-mcp doctor --install-browser
psamvault-mcp --version   # smoke test: prints and exits; does not need a keyring
```

**Stdio mode** (most MCP clients including Claude Code, Cline). Clear `PYTHONPATH`. On Linux the
server adopts the per-user session bus; pass `DBUS_SESSION_BUS_ADDRESS` only when
`/run/user/<uid>/bus` is not visible:
```json
{
  "mcpServers": {
    "psamvault": {
      "command": "psamvault-mcp",
      "args": [],
      "env": { "PYTHONPATH": "" }
    }
  }
}
```

**HTTP/SSE mode** (for agents that connect via HTTP, e.g. Hermes Agent):
```yaml
mcp_servers:
  psamvault:
    url: "http://127.0.0.1:8433/sse"
    enabled: true
```
