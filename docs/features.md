---
title: Features
description: The psamvault-mcp capability map — what each capability is and when an agent or user reaches for it.
order: 30
---

# Features

Tools are grouped by purpose so AI agents can find the right tool faster. Always start in **Entry &
Orientation**. Every tool below is documented in full — parameters, returns, and when to call it — in
the [Tool reference](./reference/tools.md).

## Entry & orientation

### Discovery (`search_vault_tools`)

**What it is.** The one tool an agent needs to know about upfront: it returns tool names and
one-line descriptions, optionally filtered by a keyword. `search_vault_tools('login')` returns
`browser_login`, `search_vault_tools('api')` returns `use_credential`, `search_vault_tools('check')`
returns `check_credential_exists`, and an empty string returns all of them.

**When to reach for it.** First, whenever you are unsure which tool fits the task.

See [`search_vault_tools`](./reference/tools.md#search_vault_tools).

## Site credentials

### Vault discovery (`list_vault_sites`, `check_credential_exists`, `get_username_for_site`)

**What it is.** The read-only half of site authentication: list the stored site names with username
hints, check whether a credential exists for one site, and get the stored username for a site. None
of these ever returns a password.

**When to reach for them.** When the user asks "what credentials do I have?", before calling
`browser_login` (so you do not attempt a login for a site that is not stored), and when a form or
request body needs the username but not the password.

See [`list_vault_sites`](./reference/tools.md#list_vault_sites),
[`check_credential_exists`](./reference/tools.md#check_credential_exists), and
[`get_username_for_site`](./reference/tools.md#get_username_for_site).

## Browser login and autofill

### `browser_login`

**What it is.** Opens a visible browser and securely logs into a site using a stored psamvault
credential. It finds the sign-in form or the link to it, also when the sign-in has several steps, and says
whether the site accepted it. It types only on the entry's own site or the site of its saved login URL. It
saves the browser session after a successful login so it can be reused on subsequent calls. A CAPTCHA or a
code is left to the user, in the open window.

**When to reach for it.** **Always** for login/authenticate requests — "log into", "sign in to",
"authenticate to", "access my account on", or any request that involves entering credentials for a
website. Pass only `site_name` unless the user supplies a specific login URL or exact CSS selectors.

Guide: [Browser login](./guides/browser-login.md). Tool:
[`browser_login`](./reference/tools.md#browser_login).

## API key operations

### API key discovery (`list_api_keys`)

**What it is.** Lists all stored API key names with service hints, notes, project grouping, and creation
dates — never the actual key values. The optional `project_name` filter narrows the list to keys
stored under a project namespace.

**When to reach for it.** Before `use_credential`, to find the exact key name to pass as `site_name`.

See [`list_api_keys`](./reference/tools.md#list_api_keys).

### HTTP calls with credentials (`use_credential`)

**What it is.** Makes an authenticated HTTP request using a credential stored in psamvault. The
lookup checks API key entries first, then vault (site password) entries. A site password belongs on
that site's registrable domain and its subdomains. An API key belongs on its service's hosts (a
bundled verify recipe, or a hostname in the service, the service hint, or the key name) or on a host
a human listed for that entry in `~/.psamvault/policy.json`. For any other host, `enforce` refuses
the call. `audit` and `off` make the request and add a
`warning` that names the command to allow the host. A redirect never carries the secret to another site that is not listed.
Loopback and private addresses stay blocked. The response is what comes back, with the secret
scrubbed out of the body and headers. That scrub is defence in depth; the host check
is the boundary. Supported injection modes: `bearer_token`, `api_key_header`, and `basic_auth`. The
`fields` parameter returns only the response keys you need.

**When to reach for it.** When the API host is that entry's own site or the key's service — "check
my GitHub profile", "get my top 10 starred repos". Do not use it to send a stored secret to an
unrelated host. The result tells the user how to allow a host that is really theirs. There is no MCP
parameter that grants a host.

Guide: [Credential injection](./guides/credential-injection.md). Tool:
[`use_credential`](./reference/tools.md#use_credential).

### Credential injection into commands (`run_with_credential`)

**What it is.** Runs a program with a credential injected as an environment variable or stdin
pipe. Use it for a CLI that reads a token from the environment or stdin. Every `http(s)` URL written
in the command is checked the same way as `use_credential`; a URL on any other host is refused before the command runs, or
gets a warning when `mcp_use` is `audit`. A command with no URL is not host-checked,
because the destination is not in the command. Stdout and stderr are scrubbed of the raw secret, its
reversed text, its 8-character prefix, and the common encodings (base64, urlsafe base64,
URL-encoding, hex, and the basic-auth blob). Scrubbing is defence in depth, not a boundary. The
child is always started with `PSAMVAULT_AGENT=1`, which `extra_env` cannot override, so the
psamvault CLI reveal gate refuses a reveal of a different secret. Obvious dump spellings are refused
first. That list is a convenience, not the boundary. Full isolation needs a separate OS user.

**When to reach for it.** For `twine upload`, `git push`, `docker login`, `npm publish`, `pip install`
against a private repo, or any CLI that needs an API key or password and that you would otherwise have
to feed a secret from chat. Do not use it as a way to POST a secret to an arbitrary URL — put that
request in `use_credential`, and only when the host is allowed.

Guide: [Credential injection](./guides/credential-injection.md). Tool:
[`run_with_credential`](./reference/tools.md#run_with_credential).

### Generate and store a password (`generate_and_store_password`)

**What it is.** Generates a password with the `secrets` module and stores it as a new vault site
entry. The password is encrypted locally and sent only as ciphertext. The result is `site`,
`length`, `classes`, and `created`. The password is not returned, logged, or written to the audit
row. Symbols are the CLI safe set `!@^*()-_=+[]{}:,.` only. The CLI's `--all-symbols`
option is not offered. Length is 8 to 128; the floor is the higher of 8 and the number of enabled
classes. If the site already exists, the call is refused and nothing is
overwritten. The human runs `psamvault update` to change an existing entry.

**When to reach for it.** When the user wants a new site password created and stored. It is not
gated by `mcp_use`, because no stored secret is revealed, and it does write one audit row.

See [`generate_and_store_password`](./reference/tools.md#generate_and_store_password).

### Secret scanning and protection (`scan_and_protect`)

**What it is.** Scans a project directory for exposed secrets in `.env` files, detects API keys and
passwords using pattern matching, encrypts them into the psamvault vault, and replaces the plaintext
values with `psamvault:<KEY_NAME>` placeholders. Passing `project_name` groups the keys as
`project_name/.env/KEY_NAME`; without it they are stored as `env/.env/KEY_NAME`
(backwards-compatible). Backup copies (`.env.bak-*`, `.env.old`, `.env.save`, a dated
`.env.<digits>`) are skipped so they are not stored as a second live key. `.env.local` and
`.env.production` are still scanned. The captured secrets can then be used with `use_credential`.

**When to reach for it.** When the agent works in a project directory that has `.env` files, and the
user has agreed to the change. The tool tells the agent to ask first, and its result has a `warning`
when a file was changed.

The placeholders are not resolved for you: an app that reads the `.env` file gets
`psamvault:KEY_NAME`, not the secret. The tool keeps no backup of the file, so run it only where that is
acceptable. To give one stored key to one command, use [`run_with_credential`](./reference/tools.md#run_with_credential).

See [`scan_and_protect`](./reference/tools.md#scan_and_protect).

### Key verification (`verify_api_key`)

**What it is.** Verifies a vault API key is valid by probing the provider's read-only endpoint
(whoami) with the decrypted key. The provider is resolved from the vault entry's service hint;
`verify_url` overrides it for providers without a bundled recipe. It returns
`success/verification/status/error_class` — the key value is never returned.

**When to reach for it.** **Before** `export_key_to_mcp_config`, or whenever you need to prove a
stored key still works.

See [`verify_api_key`](./reference/tools.md#verify_api_key).

### Export to an MCP config (`export_key_to_mcp_config`)

**What it is.** Exports a vault API key directly into an agent host's MCP server config (Hermes
`config.yaml` → `mcp_servers.<server_name>`), writing an HTTP server (url + Authorization/custom
header) or a stdio server (command + env var). It backs up the config first, supports `dry_run` and
`replace`, and auto-verifies HTTP exports against the provider before writing — a failed verification
blocks the export. Only a summary with the config path and backup path comes back to you.

**When to reach for it.** When an agent host needs an MCP server whose auth is a vault key (for
example Render's hosted MCP) and the config must be provisioned without the key ever entering chat.
Never hand-edit the config or run the host's own `mcp add` CLI for this — psamvault owns the write.

See [`export_key_to_mcp_config`](./reference/tools.md#export_key_to_mcp_config).

### Export to an env file (`export_key_to_env_file`)

**What it is.** Exports a vault API key into an agent host's `.env` file as an environment variable
(default: `$HERMES_HOME/.env` for `agent='hermes'`). The variable is updated in place (idempotent
re-runs, no duplicate keys), a timestamped backup is written before any change, and the key is
auto-verified against the provider first.

**When to reach for it.** When an agent **tool** (not an MCP server) reads its credential from a
dotenv file — for example Hermes' web tools read `TAVILY_API_KEY` from `HERMES_HOME/.env`. Pass
`env_path` for a host without a verified default location; only `agent="hermes"` has a verified
`.env`, and an unknown host is rejected on purpose.

See [`export_key_to_env_file`](./reference/tools.md#export_key_to_env_file).

## MCP use policy

**What it is.** Before a tool decrypts a secret, the server reads `mcp_use` and
`entries.<name>.allow_tools` from `~/.psamvault/policy.json`. With no mode set, only `use_credential`, `browser_login` and `verify_api_key`
may use a secret without being listed. `audit` records the use and allows it, and does not ask. `enforce` refuses a tool that is not listed,
and asks in chat only when that entry's `ask_each_time` is true and the use would otherwise be
allowed. `off` records the use and does not consult the list. A refusal happens before the VEK is
read and before the destination check. `get_version` reports the mode, and which tools that allows
when the key is absent. Other tool results do not carry that notice.

**When it applies.** On `use_credential`, `run_with_credential`, `browser_login`,
`export_key_to_mcp_config`, `export_key_to_env_file`, and `verify_api_key`. Discovery tools,
including `get_username_for_site` and `scan_and_protect`, are not gated and write no audit row.
`generate_and_store_password` is not gated and does write one `allow` row. The password is not on
the row.

A human changes it with `psamvault policy allow-tool`, `psamvault policy ask-each-time`, and
`psamvault policy mcp-use`. This server does not write the file.

Guide: [MCP use policy](./guides/mcp-use.md). Reference:
[Configuration](./reference/configuration.md#mcp-use-policy).

## Version and compatibility reporting

### `get_version`

**What it is.** Returns the installed psamvault-mcp version plus a `compatibility` block: the paired
skill version, effective and newest release, whether the tool surface matches the newest release,
whether a breaking release is pending, the expected tool count, and the exact check command. It also
returns `mcp_use`: the mode, load warnings, and `notice` when the key is absent. It needs
no session or login. If the contract cannot be read, the block degrades to an `error` field rather
than failing the call.

**When to reach for it.** Anytime — it is the first call when confirming a host is connected, and it
is how an agent self-checks the server/skill pairing without extra tooling.

See [`get_version`](./reference/tools.md#get_version) and
[Configuration](./reference/configuration.md#version-lockstep-and-compatibilityjson).

## Related capabilities

- **Version lockstep and maintenance subcommands** (`compat`, `selfcheck`, `doctor`) —
  see [Configuration](./reference/configuration.md#maintenance-subcommands).
- **The pinned usage skill** — [SKILL.md](../SKILL.md).
- **Agent security rules and workflows** — [AGENTS.md](../AGENTS.md).
