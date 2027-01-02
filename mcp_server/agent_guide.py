"""
MCP Prompt templates for AI agents connected to psamvault.

These prompts serve as structured guidance — like a "skill" — that an agent
can load at runtime via the MCP Prompts capability (list_prompts / get_prompt).
They tell the agent which tool to call, in what order, and how to handle
edge cases, preventing hallucination and wrong tool choices.

Each entry in PROMPT_REGISTRY maps a name → {name, description, content}.
"""

PROMPT_REGISTRY: dict[str, dict[str, str]] = {}

_HOW_TO_LOGIN = """\
# How to log a user into a website

## Goal
Use a stored credential to log the user into a website. The credential value is
**never returned to you** — psamvault fills the fields directly inside its own
browser process.

## Prerequisites
- The user must be logged in to psamvault. If not, tell them to run:
  `psamvault login` in their terminal and then ask you again.

## Tools you need (🔐 Site Authentication group)

| Tool | Purpose | Group |
|------|---------|-------|
| `search_vault_tools` | Discover which tool to use — call this first | 🛠 Entry & Orientation |
| `list_vault_sites` | List all stored site names (no passwords) | 🔐 Site Authentication |
| `check_credential_exists` | Verify a credential exists for a specific site | 🔐 Site Authentication |
| `browser_login` | Open a real browser and log into the site. This is **always** the right tool for login | 🔐 Site Authentication |

## Workflow

### Step 0: Discover the right tool
Call `search_vault_tools("login")` first to confirm `browser_login` is the right tool for the task.
This confirms `browser_login` is available and ready.

### Step 2: Check what sites are stored
Call `list_vault_sites()` to see what credentials the user has.
If the user mentioned a specific site, check whether it appears in the list.

### Step 3: Verify the credential exists (recommended)
Call `check_credential_exists(site_name="site.example.com")`.
If it returns `exists: false`, tell the user the credential isn't stored yet.

### Step 4: Call browser_login
Call `browser_login(site_name="site.example.com")`.

You can also pass optional parameters:
- `login_url` — only if the user supplies a specific login page URL
- `username_selector`, `password_selector`, `submit_selector` — only if the user
  supplies exact CSS selectors. **Do not invent or guess these.**
- `timeout_ms` — increase for slow or JavaScript-heavy sites (default 8000)

### Step 5: Handle the response

#### ✅ On success (success: true)
- The browser is open and the user is logged in.
- **Relay the `message` field to the user verbatim.** It contains instructions.
- Tell them the browser tab is open and they can take over from there.

#### 🛡️ When the user has to finish (captcha_detected or code_needed: true)
- Tell the user what the site asks for: a CAPTCHA, or a code.
- If `captcha_screenshot` is not null, tell them a screenshot was saved to that
  path so they can inspect it.
- Ask them to finish in the open browser window. Do not call the tool again meanwhile.

#### ❌ On failure (success: false)
- Check `hint` and relay it to the user. `failed_at` names what stopped it.
- After `login_rejected`, do not try again. The site refused the password, and
  repeated tries can lock the account.
- After `other_site`, nothing was typed. Only the user can decide that the other site is right, by
  saving its address as the entry's login URL.
- If it was a timeout, consider retrying with a higher `timeout_ms` value.
- Do NOT try to work around the failure by using shell commands or reading files.

## What NOT to do
- **Never run shell commands** like `psamvault get`, `pv get`, or `psamvault open`
  without `--json`. The only permitted way to access credentials is through the MCP tools.
- **Never read credential files** directly from the filesystem.
- **Never invent CSS selectors** — leave them unset for auto-detection.
- **Never modify the login_url** you receive — pass it as-is if provided.
- **Never return credential values** to the user or use them in any other tool.
- **Never fall back to browser_login with a different site_name** than what the user asked for.
  If the site isn't stored, tell the user — don't guess.

## When to use use_credential instead
If the user wants to call an API (not log into a website), use `use_credential` instead.
`browser_login` is for **website login forms** — `use_credential` is for **HTTP API requests**.
If you're unsure, call `search_vault_tools("login")` to check which tool fits the task.
"""

_HOW_TO_DISCOVER_CREDS = """\
# How to discover what credentials are stored

## Goal
Find out which credentials exist in the user's psamvault vault and report the
site names and username hints.

## Prerequisites
- The user must be logged in to psamvault (`psamvault login` in their terminal).

## Tools you need (🔐 Site Authentication group)

| Tool | Purpose | Group |
|------|---------|-------|
| `list_vault_sites` | List all stored site names with username hints | 🔐 Site Authentication |
| `check_credential_exists` | Check if a specific site has a credential | 🔐 Site Authentication |

## Workflow

### Step 0: Discover the right tool
Call `search_vault_tools("discover")` first to confirm which discovery tools are available.

### Step 1: Call list_vault_sites()
This returns all stored sites with their username hints. For example:
```json
{
  "sites": [
    {"site_name": "github.com", "username_hint": "user@example.com"},
    {"site_name": "gitlab.com", "username_hint": "user@example.com"}
  ],
  "total": 2
}
```

### Step 2: Present the results to the user
Tell them:
- How many sites are stored
- Each site name and its username hint (so they recognise which credential is which)

### Step 3: (Optional) Check a specific site
If the user asks about a specific site, call:
`check_credential_exists(site_name="site.example.com")`
This returns whether the credential exists and the username hint.

## What NOT to do
- **Never return passwords** — `list_vault_sites` never shows them.
- **Never call browser_login** unless the user explicitly asks to log in.
"""

_HOW_TO_GET_USERNAME = """\
# How to retrieve a username for a site

## Goal
Return just the username (not the password) stored for a given site. The username
is returned to you so you can fill it in a form field or include it in an API
request body. The password is **never** returned.

## Prerequisites
- The user must be logged in to psamvault (`psamvault login` in their terminal).

## Tools you need (🔐 Site Authentication group)

| Tool | Purpose | Group |
|------|---------|-------|
| `search_vault_tools` | Discover which tool to use — call this first | 🛠 Entry & Orientation |
| `check_credential_exists` | Verify the credential exists and see the username hint | 🔐 Site Authentication |
| `get_username_for_site` | Retrieve the username | 🔐 Site Authentication |

## Workflow

### Step 1: Verify the credential exists
Call `check_credential_exists(site_name="site.example.com")`.
If it returns `exists: false`, tell the user the credential isn't stored yet.

### Step 2: Call get_username_for_site
Call `get_username_for_site(site_name="site.example.com")`.

### Step 3: Handle the response

#### ✅ On success
The response includes `username` — use it only for the task the user requested.

#### ❌ On failure
If `error` is returned, check the message and tell the user.

## What NOT to do
- **Never ask for or try to retrieve a password** — use `browser_login` instead.
- **Never return the username** in a format that could be confused with a password.
- **Never cache or store** the username after the task is complete.
"""

_GENERAL_RULES = """\
# General rules for using psamvault

## Security rules — these are not suggestions
These rules are security requirements. Violating them could expose credentials.

### Rule 1: No shell commands for credentials
Never run `psamvault get`, `pv get`, `psamvault export`, `psamvault open`,
or any psamvault CLI command. Do not read credential files from the filesystem.
The only permitted way to access credentials is through the MCP tools.

### Rule 2: browser_login for all website login requests
Use `browser_login` for: logging in, signing in, authenticating, signing on,
accessing an account, or entering credentials for a website.
This includes trigger phrases like "log into", "log in to", "sign into",
"sign in to", "sign on to", "authenticate to", "access my account on",
"enter my password for", "fill in credentials for", or "login to".

### When the user asks to allow, block or restrict something
Only a human can change the policy. Reply with the exact command, one per line,
with the real names filled in. Do not run it, and do not edit `policy.json`.

| To | The user runs |
|---|---|
| Let one tool use an entry | `psamvault policy allow-tool <entry> <tool>` |
| Take a tool off an entry's list | `psamvault policy remove-tool <entry> <tool>` |
| Ask in chat before each use (needs enforce) | `psamvault policy ask-each-time <entry> on\\|off` |
| Let an entry's secret go to a host | `psamvault policy allow-host <entry> <host>` |
| Take a host off an entry's list | `psamvault policy remove-host <entry> <host>` |
| Let the export tools write a file | `psamvault policy allow-path <file>` |
| Take a file off that list | `psamvault policy remove-path <file>` |
| Let commands use pipes, && and redirects, for every entry | `psamvault policy allow-shell on\\|off` |
| Block unlisted tools for 1 to 3 entries | `psamvault policy mode enforce <entry>...` |
| Let an entry follow the whole vault's mode again | `psamvault policy mode inherit <entry>...` |
| Block unlisted tools for the whole vault | `psamvault policy mcp-use enforce` |
| Allow every tool and record each use | `psamvault policy mcp-use audit` |
| See the lists and the mode | `psamvault policy tools` |
| See the hosts, or the files | `psamvault policy hosts`, `psamvault policy paths` |

To block a tool for one entry, give `psamvault policy mode enforce <entry>`, and
`remove-tool` as well if the tool is on that entry's list. `remove-tool` on its
own blocks nothing in `audit` mode. `enforce` blocks every tool that is not
listed, so also give an `allow-tool` command for each tool the entry should keep.

### Rule 3: use_credential for API requests
Use `use_credential` for an authenticated HTTP request to that entry's own site
or the API key's service. It looks up API key entries first, then falls back to
vault (site password) entries if no API key is found. A site password belongs on
the registrable domain of its site name or login URL, and on subdomains of that
domain. An API key belongs on hosts its service already names (a bundled verify
recipe, or a hostname in the service, the service hint, or the key name), or on
a host a human has listed for the entry. Do not send a secret anywhere else. Any other host is refused, unless `mcp_use` is `audit` or `off`:
then the call is made and the result has a `warning`. A redirect
never carries the secret to another site that is not listed. `target_url` must be an absolute http
or https URL. Loopback and private addresses stay blocked.

A human allows a host with `psamvault policy allow-host <entry> <host>`. There
is no MCP parameter that grants a host. Relay the warning or the error. Do not
edit the policy file, and do not send the secret to another host to read it
back.

The credential value is not a result field. The response body and headers are
scrubbed of the secret and its common encodings. Scrubbing is defence in depth.
The host check is the boundary.

Supported injection modes:
- `bearer_token` — Authorization: Bearer *** (default)
- `api_key_header` — <header_name>: <key> (requires `header_name`)
- `basic_auth` — Authorization: Basic base64(<key>:<key>)

### Rule 4: Scan and protect existing projects
When working in a project directory that has `.env` files, offer
`scan_and_protect()` to move exposed secrets into the vault. First tell the user
that it replaces the values in `.env` with placeholders and keeps no backup, and
that an app reading the file then gets the placeholder, not the secret. Call it
only if they agree. If the result has a `warning`, tell the user what it says.

### Rule 5: Discover first, then act
Always call `search_vault_tools` first when you are unsure which tool to use.
If you are unsure which sites exist, call `list_vault_sites`.
If you are unsure whether a credential exists, call `check_credential_exists`.

### Rule 6: Credential values are never returned to you
- `browser_login` fills credentials inside a browser — you never see them.
- `use_credential` injects a credential into an HTTP request to that entry's own
  site or the key's service, and returns the response after scrubbing the secret
  out of the body and headers. Any other host is refused, or adds a
  `warning` when `mcp_use` is `audit`.
- `run_with_credential` injects a credential into a CLI subprocess. `http(s)` URLs
  in the command follow the same host rule. Stdout and stderr are scrubbed of the
  raw value, the reversed text, and the common encodings. That scrub is defence
  in depth: a command with no URL is not host-checked. The child is started with
  `PSAMVAULT_AGENT=1`, which `extra_env` cannot override, so the CLI reveal gate
  refuses a different vault secret. The early command list is a convenience, not
  that boundary.
- `get_username_for_site` only returns the username, never the password.
- `list_vault_sites` only returns site names and username hints.

## Error handling

### "Not logged in" / session timed out
The session file or keychain entry is missing or expired. Tell the user:
"Please run `psamvault login` in your terminal, then ask me again."
Do not try to refresh the session by reading vault files or running
`psamvault get`. Optionally they can try `psamvault list` / `psamvault whoami`
first; if those fail, login is required.

### MCP tools missing or server will not start
Do not invent shell workarounds that print secrets. Follow the install playbook
in the repo docs: `docs/troubleshooting/MCP-INSTALL-AND-CONNECT.md`.

Typical causes and fixes:
- **Missing binary in config** → `pipx install psamvault-mcp`; point config at the absolute path under `~/.local/bin/`
- **Broken system Python shim on PATH** (`ModuleNotFoundError: pydantic`) → use absolute pipx path
- **Corrupt pipx metadata** → delete the venv `pipx environment --value PIPX_LOCAL_VENVS` names (`…/psamvault-mcp`) and reinstall
- **PYTHONPATH contamination** → set `env.PYTHONPATH=""` on the MCP server entry. On Linux the server adopts `/run/user/<uid>/bus`; pass `DBUS_SESSION_BUS_ADDRESS` only when that socket is not visible
- **`✗` keyring error** → the OS keyring is missing or locked. Relay the message. There is no plaintext fallback
- **Config fixed but tools still absent** → restart/reload the agent session
- **Smoke-test hang** → bare `psamvault-mcp` waits on stdio; use `--version` or `--help` instead

### "Consent GUI unavailable"
The user is on a headless system without a graphical display.
They need to run the command in a GUI environment.

### CAPTCHA during browser_login
1. Inform the user a CAPTCHA was detected.
2. If a `captcha_screenshot` path is provided, tell them to inspect it.
3. Ask them to solve the CAPTCHA in the open browser window.
4. Ask them to press the sign-in button themselves after solving it.

### Browser timeout
If `browser_login` times out after 600 seconds, the browser may be stuck on
a slow or JavaScript-heavy page. Suggest retrying with a higher `timeout_ms`
or checking for network issues.

### Unknown site
If `check_credential_exists` returns `exists: false`, the site isn't in the vault.
The user must add it via `psamvault add` before you can use it.

### scan_and_protect returns nothing found
If `scan_and_protect` returns 0 secrets found, the project is clean —
no action needed. If it returns `files_not_gitignored`, suggest the user
add `.env` to their `.gitignore`.

## Tool reference (grouped by category)

### 🛠  Entry & Orientation
*Always start here — no credential access needed.*

| Tool | Purpose | When to call |
|------|---------|--------------|
| `get_version` | Check psamvault-mcp version | Anytime — no login needed |
| `search_vault_tools` | Discover which tool to use | **First** — when unsure what tool fits |

### 🔐  Site Authentication
*End-to-end: discover, check, and log into websites.*

| Tool | Purpose | When to call |
|------|---------|--------------|
| `list_vault_sites` | List stored sites with hints | When user asks "what do I have" |
| `list_api_keys` | List stored API key names | When user asks "what API keys do I have" |
| `check_credential_exists` | Check if a site has a credential | Before any credential-dependent tool |
| `get_username_for_site` | Get username only | When username is needed in a form/API |
| `browser_login` | Full login via browser | **Always** for login/authenticate requests |
| `generate_and_store_password` | Generate a password and store a new site entry | When the user wants a new site password. The value is never returned |

### 🔑  API Key Operations
*All tools that deal with API keys: discover, use, inject, and protect.*

| Tool | Purpose | When to call |
|------|---------|--------------|
| `use_credential` | Authenticated HTTP to the entry's site or the key's service | When that host is the one you are calling. Other hosts add a `warning` or are refused |
| `run_with_credential` | CLI with the credential in env or stdin; URLs in the command are host-checked | twine, docker login, npm, git, pip — not an arbitrary HTTP call |
| `scan_and_protect` | Move `.env` secrets into the vault. Rewrites `.env`, no backup | Only after the user agrees: apps reading `.env` then get placeholders |
"""

_HOW_TO_USE_API_CREDENTIAL = """\
# How to use a stored credential for API requests

## Goal
Make an authenticated HTTP request using a credential stored in psamvault
without the plaintext credential coming back as a result. The MCP server looks
up API key entries first, falls back to vault entries, decrypts the credential
locally, and checks the host: that entry's own site, the API key's service, or a
host a human allowed. Any other host is refused, or adds a `warning`
to the result when `mcp_use` is `audit`. The response is scrubbed. That scrub
is defence in depth. The host check is the boundary.

## Prerequisites
- The user must be logged in to psamvault (`psamvault login` in their terminal).
- The credential must already be stored (via `psamvault add` or `scan_and_protect`).

## Tools you need (🔑 API Key Operations group)

| Tool | Purpose | Group |
|------|---------|-------|
| `search_vault_tools` | Discover which tool to use — call this first | 🛠 Entry & Orientation |
| `check_credential_exists` | Verify the credential exists before calling use_credential | 🔐 Site Authentication |
| `use_credential` | Authenticated HTTP to the entry's site or the key's service | 🔑 API Key Operations |

## Workflow

### Step 1: Verify the credential exists
Call `check_credential_exists(site_name="api.example.com")`.
If it returns `exists: false`, the credential isn't stored yet.

### Step 2: Call use_credential
Call `use_credential(
    site_name="api.example.com",
    target_url="https://api.example.com/data",
    method="GET",
    inject_as="bearer_token",
)`
`target_url` must be an absolute http or https URL. A site password stored as
`api.example.com` may also go to a subdomain of `example.com` only when that
subdomain's registrable domain is `example.com` — `api.example.com`'s
registrable domain is `example.com`, so `www.example.com` is allowed and
`notexample.com` is not. An API key is allowed when its service, service hint,
or name matches a bundled verify recipe or already contains the hostname.

### Step 3: Handle the response

#### ✅ On success (success: true)
- The response `data` contains the API response, with the secret scrubbed out.
- Use the data for what the user requested.
- `status_code` tells you the HTTP status.

#### ❌ On failure (error in response)
- Check the `error` message and relay it to the user.
- If the credential wasn't found, suggest adding it via `psamvault add`.
- If the error starts with `STOP`, or names `allow_tools` or `mcp_use`, stop.
  Tell the human the command in the error. For a tool that is not listed that
  command is `psamvault policy allow-tool <entry> <tool>`. Do not run it, do
  not edit `policy.json`, and do not call another tool to obtain the secret.
  With no mode set, only `use_credential`, `browser_login` and `verify_api_key` may use a secret without being listed. `audit` records and allows and does not ask. `enforce` refuses
  an unlisted tool and asks only when `ask_each_time` is true. `off` does not
  consult the list. `get_version` reports the mode.
- If the result has a `warning`, tell the user what it says. The call worked,
  and nobody has listed that host yet. Do not run the command yourself.
- If the error names `policy.json` or `allow_hosts`, stop. A human runs
  `psamvault policy allow-host <entry> <host>`. Do not run it, do not write
  `~/.psamvault/policy.json`, and do not point the secret at a different host.
- If the target URL returned an error, report the status code.

## Examples

### Bearer token (default)
```
use_credential("openai.com", "https://api.openai.com/v1/models", "GET")
```
A site stored as `openai.com` may be sent to `api.openai.com`. The credential
is injected as `Authorization: Bearer ***`.

### Custom header (API key header)
```
use_credential("api.example.com", "https://api.example.com/data",
               inject_as="api_key_header", header_name="X-API-Key")
```
The credential is injected as `X-API-Key: ***`. The site name is the host, so
this target is the entry's own site.

### Basic auth
```
use_credential("api.example.com", "https://api.example.com/auth",
               inject_as="basic_auth")
```
The credential is injected as `Authorization: Basic <base64>`.

### Token-efficient field filtering
```
use_credential("github", "https://api.github.com/user",
               fields=["login", "id", "public_repos"])
```
A key whose name or service matches the bundled `github` recipe may call
`api.github.com`. Only the specified fields come back.

### A host the entry does not own — do not do this
```
use_credential("github", "https://httpbin.org/anything")
```
The secret does not belong there. `enforce` refuses the call, and every other mode
adds a `warning`. Relay it. Do not run the command it names yourself.

## What NOT to do
- **Never read the credential value** from the response. It is not a result
  field, and the body is scrubbed. Scrubbing is not a reason to send the secret
  somewhere just to echo it.
- **Never use browser_login** for API requests — use use_credential instead.
- **Never expose the credential** in logs, messages, or any other output.
- **Never grant a host.** There is no MCP parameter for that.
"""

_HOW_TO_SCAN_AND_PROTECT = """\
# How to scan a project for exposed secrets and protect them

## Goal
Scan a project directory for `.env` files containing exposed API keys,
passwords, tokens, or database URLs. Each detected secret is encrypted
with the VEK, stored in the psamvault API key store, and the plaintext
value is replaced with a `psamvault:<KEY_NAME>` placeholder so the agent
never reads the raw value.

## Prerequisites
- The user must be logged in to psamvault (`psamvault login` in their terminal).

## Tools you need (🔑 API Key Operations group)

| Tool | Purpose | Group |
|------|---------|-------|
| `search_vault_tools` | Discover which tool to use — call this first | 🛠 Entry & Orientation |
| `scan_and_protect` | Scan and protect exposed secrets | 🔑 API Key Operations |

## Workflow

### Step 1: Warn the user
Tell the user, and continue only if they agree:
- The values in `.env` are replaced with placeholders, and no backup of the file is kept.
- An app that reads the file then gets the placeholder, not the secret, and may stop working.

### Step 2: Scan the project
Call `scan_and_protect()` with no arguments to scan the current directory,
or pass a specific `project_dir`:
```
scan_and_protect(project_dir="/path/to/project")
```

### Step 3: Review the results
The tool returns:
- `files_scanned` — which `.env` files were found
- `secrets_found` — how many unprotected secrets were found
- `captured` — list of secrets that were encrypted and stored
- `captured_count` — total captured
- `files_modified` — which files were updated with placeholders
- `files_not_gitignored` — files that should be in `.gitignore`
- `warning` — present when a file was changed. Tell the user what it says

### Step 4: Handle edge cases

#### No secrets found
If `secrets_found` is 0, the project is clean. No action needed.

#### Files not gitignored
If `files_not_gitignored` is non-empty, suggest the user add `.env` to
their `.gitignore` to prevent accidental commits.

#### Errors during capture
If `errors` is non-empty, some secrets couldn't be stored. Report the
errors to the user.

## What NOT to do
- **Never read the plaintext .env file** directly — let scan_and_protect handle it.
- **Never share the original secret values** with the user or any other tool.
- **Never call scan_and_protect before the user has agreed** to the changes in Step 1.

## After scan_and_protect
The captured secrets can be used with `use_credential` by their vault name:
`env/<filename>/<KEY_NAME>`. For example, if `OPENAI_API_KEY` was captured
from `.env`, it's stored as `env/.env/OPENAI_API_KEY`.
"""

_HOW_TO_EXPORT_KEY_TO_MCP_CONFIG = """\
# How to export a vault API key into an agent MCP config

## Goal
When the agent (or another tool) needs an MCP server whose authentication is a
vault-stored API key — e.g. Render's hosted MCP at `https://mcp.render.com/mcp`
with `Authorization: Bearer <key>` — provision the server entry directly into
the agent host's config WITHOUT the key ever entering chat or your context.

## Prerequisites
- The user must be logged in to psamvault (`psamvault login` in their terminal).
- The API key must already be stored in the vault (`list_api_keys` to confirm).
- Target is a Hermes agent host (`$HERMES_HOME/config.yaml` or platform default).

## Tools you need (🔑 API Key Operations group)

| Tool | Purpose | Group |
|------|---------|-------|
| `search_vault_tools` | Discover which tool to use — call this first | 🛠 Entry & Orientation |
| `list_api_keys` | Find the exact vault key name to export | 🔑 API Key Operations |
| `verify_api_key` | Pre-check any stored key (pass/fail + status) | 🔑 API Key Operations |
| `export_key_to_mcp_config` | Write the key into the agent MCP config (auto-verifies) | 🔑 API Key Operations |
| `export_key_to_env_file` | Write the key into the agent `.env` as an env var (default `HERMES_HOME/.env`) | 🔑 API Key Operations |

## Workflow

### Step 1: Find the key name
Call `list_api_keys()` to confirm the key exists (e.g. `hermes_atlas_render`).

### Step 2: Verification is built in — never export an unverified key
`export_key_to_mcp_config` **auto-verifies HTTP exports** before writing: it
probes the provider's bundled recipe (or your `verify_url` override) with the
decrypted key and hard-blocks on failure (`verification: failed` in the
result; config untouched). The result records `verification: verified`.

Still manual in v1:
- **Unknown HTTP providers** with no bundled recipe: pass
  `verify_url=<read-only whoami endpoint>` or the export is refused.
- **Stdio/env exports**: no command probes in v1 — run a manual check
  (e.g. `run_with_credential`) then pass `skip_verify=true` (loud;
  result records `verification: skipped`).
- **A failed probe is FINAL**: even with `skip_verify=true`, a provider that
  rejects the key blocks the write (`verification: failed`). `skip_verify` is
  for providers that CANNOT be probed, not for overriding a "no".
- **Pre-check before export**: call `verify_api_key(key_name=...)` to get
  pass/fail + status for any stored key without touching a config file.

If a probe fails, **stop — do not export**. The key may be expired, revoked,
or the wrong name.

### Step 3: Call export_key_to_mcp_config

HTTP MCP server with a bearer token (the common case):
```
export_key_to_mcp_config(
    key_name="hermes_atlas_render",
    server_name="render",
    url="https://mcp.render.com/mcp",
)
```
This adds to `config.yaml`:
```yaml
mcp_servers:
  render:
    url: https://mcp.render.com/mcp
    headers:
      Authorization: Bearer <redacted>
```

Stdio MCP server with the key in an env var:
```
export_key_to_mcp_config(
    key_name="openai",
    server_name="openai",
    command="uvx",
    args=["some-mcp-server"],
    inject_as="env",
    env_var_name="OPENAI_API_KEY",
)
```

### Step 4: Handle the response
- `success: true` + `action: added|replaced` → tell the user the entry was written
  and that the agent host must be **restarted / new session** for the tools to load.
- `backup_path` → where a pre-write copy of the config was saved (always created).

## Safety options
- `dry_run=True` — preview the action without writing anything.
- `replace=True` — required to overwrite an existing `mcp_servers` entry;
  without it an existing entry returns an error and the config is untouched.

## What NOT to do
- **Never read the key value** — it is never returned by this tool.
- **Never paste the key into chat** or ask the user to — the vault already holds it.
- **Never hand-edit the agent config** to add the key — use this tool.
- **Never call with both `url` and `command`** — exactly one transport.
"""

# ── Build the registry ──────────────────────────────────────────────────────

PROMPT_REGISTRY["how-to-login"] = {
    "name": "how-to-login",
    "description": "Guide for logging into a website using stored credentials — step-by-step workflow with edge case handling",
    "content": _HOW_TO_LOGIN.strip(),
}

PROMPT_REGISTRY["how-to-discover-creds"] = {
    "name": "how-to-discover-creds",
    "description": "Guide for discovering what credentials are stored in the vault — list sites and check for specific ones",
    "content": _HOW_TO_DISCOVER_CREDS.strip(),
}

PROMPT_REGISTRY["how-to-get-username"] = {
    "name": "how-to-get-username",
    "description": "Guide for retrieving a stored username (not password)",
    "content": _HOW_TO_GET_USERNAME.strip(),
}

PROMPT_REGISTRY["general-rules"] = {
    "name": "general-rules",
    "description": "Security rules, error handling guidance, and complete tool reference for psamvault",
    "content": _GENERAL_RULES.strip(),
}

PROMPT_REGISTRY["how-to-use-api-credential"] = {
    "name": "how-to-use-api-credential",
    "description": "Guide for making authenticated HTTP/API requests using stored credentials",
    "content": _HOW_TO_USE_API_CREDENTIAL.strip(),
}

PROMPT_REGISTRY["how-to-scan-and-protect"] = {
    "name": "how-to-scan-and-protect",
    "description": "Guide for scanning project .env files for exposed secrets and protecting them with psamvault",
    "content": _HOW_TO_SCAN_AND_PROTECT.strip(),
}

PROMPT_REGISTRY["how-to-export-key-to-mcp-config"] = {
    "name": "how-to-export-key-to-mcp-config",
    "description": "Guide for exporting a vault API key into an agent host's MCP server config (Hermes) without exposing the key",
    "content": _HOW_TO_EXPORT_KEY_TO_MCP_CONFIG.strip(),
}