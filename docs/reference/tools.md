---
title: Tool reference
description: Every tool psamvault-mcp registers: purpose, parameters, what it returns.
order: 60
---

# Tool reference

**14 tools.** The list below is the server's registered tool surface, taken from the tool registry in
`mcp_server/main.py` (the `TOOL_DEFINITIONS` list). The descriptions and parameter documentation are
the registry's own text.

Tools are grouped into three categories:

| Group | Tools |
|---|---|
| Entry & Orientation | `get_version`, `search_vault_tools` |
| Site Authentication | `list_vault_sites`, `check_credential_exists`, `get_username_for_site`, `browser_login`, `generate_and_store_password` |
| API Key Operations | `list_api_keys`, `use_credential`, `run_with_credential`, `scan_and_protect`, `export_key_to_mcp_config`, `export_key_to_env_file`, `verify_api_key` |

A tool count is **not** a version check: v0.5.0 removed `capture_stripe_credentials` and added
`export_key_to_env_file`, leaving the count at 13 — only the tool **fingerprint** reveals that. The
matching fingerprint ships in `mcp_server/compatibility.json` (see
[Configuration](./configuration.md#version-lockstep-and-compatibilityjson)).

## Discovering tools at runtime

Do not hard-code this page into a prompt — ask the server:

- **`search_vault_tools(query)`** — call this **first** when you are unsure which tool to use. Pass a
  keyword (`'login'`, `'api'`, `'check'`) or an empty string for all tools. It returns tool names with
  one-line descriptions.
  A search such as `'allow'`, `'block'` or `'policy'` also returns the commands the user runs to change
  access, under a key that says it is not a tool.
- **`get_version()`** — returns the installed version and the compatibility block (paired skill
  version, newest release, whether the tool surface matches, expected tool count). It needs no
  session or login, so it is also the first call when confirming a host is connected.

Neither touches a credential. `get_version` is also where the server reports its MCP-use mode. See
[Which tools may use a secret](#which-tools-may-use-a-secret).

---

## Which tools may use a secret

`~/.psamvault/policy.json` gates the tools that decrypt a secret. The check runs before `get_vek()`
and before the destination (`allow_hosts`) check. A refusal never decrypts and never sends the secret.
The destination check still runs after an allow, because it needs the decrypted service identity.

| `mcp_use` | What a gated tool does |
|---|---|
| not set, or the value or the file is unusable | `use_credential`, `browser_login` and `verify_api_key` are allowed for every entry, reason `starter`. The other three are refused unless listed. `ask_each_time` applies. |
| `audit` | Allowed. One audit row, reason `listed` or `not-listed`. Never asks. |
| `enforce` | Unlisted is refused, reason `not-listed`, with no ask. Listed is allowed, reason `listed`, and the server asks in chat only when `ask_each_time` is JSON `true`. |
| `off` | Allowed. Reason `mcp-use-off`. The tool list is not consulted. Never asks. |

An entry can have its own mode, which replaces this one for that entry:
[A mode for one entry](../guides/mcp-use.md#a-mode-for-one-entry).

Gated tools: `use_credential`, `run_with_credential`, `browser_login`, `export_key_to_mcp_config`,
`export_key_to_env_file`, `verify_api_key`.

Not gated, and no audit row: `get_version`, `search_vault_tools`, `list_vault_sites`,
`check_credential_exists`, `get_username_for_site`, `list_api_keys`, `scan_and_protect`.

`generate_and_store_password` is not gated either — it creates a password and does not reveal a
stored one — but it does append one audit row, with decision `allow`, before the password is
generated. `ask` is false. The reason is `not-listed` under `audit` and `enforce` (the allow-list is
not consulted) and `mcp-use-off` under `off`. The row names the tool and the site. It has no field
for the password.

`get_version` returns `mcp_use.mode`, `mcp_use.notice`, and `mcp_use.warnings`. `notice` says
which tools an unset `mcp_use` allows, and is null when the mode was set explicitly. A file
that cannot be read as UTF-8 counts as absent: the mode is `enforce`, the notice is present, and a
warning names the read error. The same call's audit row uses that mode. It is not
copied onto other tool results.

A refusal is decided before the OS keyring is read. After an allow, a locked or unreachable
keyring returns `✗ <what failed> — <what to do next>` from the tool and from the dispatcher.
That is the moment to unlock the keyring and retry. It is not the "not logged in" sentence.

A refusal starts with `STOP`. For an unlisted tool the human command is
`psamvault policy allow-tool <entry> <tool>`. An agent stops. It does not edit `policy.json`, run
`psamvault`, or call another tool to obtain the secret. Yes on an ask keeps the allow. No is
`ask-declined`. A host with no form elicitation, or a prompt that errors, times out, or is cancelled,
is `ask-unanswered`. The audit field `ask` is true only when that form request was
sent. A client that cannot be prompted, and a server with no session to send on,
still deny with `ask-unanswered` and record `ask` false. `"audit"` and `"off"` do not ask.

The full file shape, the audit row, and the human commands are in
[Configuration](./configuration.md#mcp-use-policy).

---

## `get_version`

**Group:** Entry & Orientation.

**Purpose.** Return the installed psamvault-mcp version. No session or login required.

**Parameters.** None.

**Returns.** A dict with `version`, the version that is running. When another version was installed while
this session runs, it also has:

| Field | Meaning |
|---|---|
| `installed_version` | The version on disk now. |
| `restart_required` | `true`. Only a new server process runs the installed version. |
| `warning` | What to tell the user: start a new agent session, or turn the psamvault MCP server off and on in the agent's settings. |

These three are absent when the versions match. The next result of any other tool carries the same `warning`
once for each installed version, as a second text block after the result.

Plus a `compatibility` block, which describes the running version:

| Field | Meaning |
|---|---|
| `paired_skill_version` | The skill version that documents the effective release. |
| `effective_release` | The contract release this install is treated as (fingerprint-aware — a git/pre-release install can carry an older version label while already exposing the newest tool surface). |
| `newest_release` | The newest release recorded in the contract. |
| `newest_release_skill_version` | The skill version recorded for the newest release. |
| `tool_surface_matches_newest` | Whether this install's tools equal the newest release's tools. |
| `breaking_pending` | Whether the newest contract entry is marked breaking and this install is not that release. |
| `expected_tool_count` | The tool count the effective release expects. |
| `check_command` | The exact command to check the pairing (`psamvault-mcp compat --check`). |

Plus `mcp_use`:

| Field | Meaning |
|---|---|
| `mode` | `audit`, `enforce`, or `off`. Absent or invalid is `enforce`. |
| `notice` | Which tools an unset `mcp_use` allows. `null` when the mode is explicit. |
| `entries` | Entries with their own mode, by name. Only present when there are any. |
| `warnings` | Loader warnings (unknown mode, bad `allow_tools`, a file that is not an object). Empty when there are none. |

If the contract cannot be read, `compatibility` degrades to `{"error": "<type>: <message>"}` — a
broken contract never breaks `get_version`. A policy file that cannot be read does not break it
either: `mcp_use.mode` is `enforce` and `notice` is the absent-key sentence.

**When to use it.** Anytime, with or without a vault session. First call after wiring a host; also how
an agent self-checks the server/skill pairing without extra tooling.

**Secrets.** No credential is involved.

---

## `search_vault_tools`

**Group:** Entry & Orientation.

**Purpose**, verbatim: Discover available psamvault tools. Call this FIRST to find the right tool for
your task. Returns tool names and one-line descriptions. Pass an empty string to list all tools.

Examples from the tool description:

```
search_vault_tools('')          → all tools
search_vault_tools('login')     → browser_login
search_vault_tools('api')       → use_credential
search_vault_tools('check')     → check_credential_exists
```

**Parameters.**

| Name | Type | Required | Meaning |
|---|---|---|---|
| `query` | string | no (default `""`) | Keyword to filter tools by. Pass an empty string to return all tools. |

**Returns.** A JSON object of tool name → one-line description. Matching is case-insensitive against
the tool name and its description; **if nothing matches, the full registry is returned** rather than
an empty result.

**When to use it.** First, whenever you are unsure which tool fits the task.

**Secrets.** No credential is involved.

---

## `list_vault_sites`

**Group:** Site Authentication.

**Purpose**, verbatim: List all sites stored in the psamvault vault. Returns site names and username
hints only — never passwords. Call this before browser_login to discover what sites are available.

**Parameters.** None.

**Returns.** `{"sites": [{"site_name": ..., "username_hint": ...}, ...], "total": <n>}` — or
`{"error": ...}` when the session is missing or the request fails. The username is read from the encrypted
entry on this machine. It is `null` when there is none or the entry does not decrypt.

**When to use it.** When the user asks "what credentials do I have?", and before any credential-
dependent tool to discover the exact site name.

**Never returns the password.**

---

## `check_credential_exists`

**Group:** Site Authentication.

**Purpose**, verbatim: Check whether a credential is stored for a given site. Returns the username
hint if available. Never returns the password. Use this before browser_login to avoid errors.

**Parameters.**

| Name | Type | Required | Meaning |
|---|---|---|---|
| `site_name` | string | **yes** | The site to check e.g. 'github.com' |

**Returns.** The backend's check result with `exists`, plus `username_hint` when the entry has a username,
read from the encrypted entry on this machine. Returns
`{"error": ...}` if the session is missing or the call fails.

**When to use it.** Before calling any credential-dependent tool. If it returns `exists: false`, the
site isn't in the vault — the user must add it via `psamvault add` before you can use it.

**Never returns the password.**

---

## `get_username_for_site`

**Group:** Site Authentication.

**Purpose**, verbatim: Return the username (not the password) stored for a site. Use this when you
need the username for a form or request body but not the password.

**Parameters.**

| Name | Type | Required | Meaning |
|---|---|---|---|
| `site_name` | string | **yes** | The site to get the username for. |

**Returns.** `{"site_name": ..., "username": ...}`, or `{"error": ...}` when the session is missing,
the site is unknown, or decryption fails.

**When to use it.** When a form or request body needs the username alone. This is the only tool that
returns part of a credential, and it returns **only the username — never the password**.

---

## `browser_login`

**Group:** Site Authentication. Gated by [MCP use policy](#which-tools-may-use-a-secret) before the credential is decrypted.

**Purpose**, verbatim: Open a visible browser and securely log into a site using a stored psamvault
credential. Works on sites that need several steps, that open the form in place, in a new tab or in
a frame, and on pages drawn by scripts. It types only on the site of the entry, or of the login URL
the user saved with it. Saves the browser session after a successful login so it can be reused on
subsequent calls. The credential is NEVER returned to you — psamvault fills the fields directly
inside its own browser. Returns a concise summary: success, message, captcha_detected, code_needed,
captcha_screenshot, url, steps_count, failed_at, hint and error_text. When success is true, the
response includes a message field — always relay it to the user. When captcha_detected or
code_needed is true, the tool stops there; tell the user to finish in the open browser window, and
do not call the tool again meanwhile. When captcha_screenshot is not null, tell the user a
screenshot of the CAPTCHA was saved to that path so they can inspect it. Otherwise, when success is
false, relay the hint. After failed_at login_rejected do not try again: the site refused the
password, and repeated tries can lock the account. Only site_name is required. All other parameters
are optional.

**Parameters.**

| Name | Type | Required | Meaning (registry text) |
|---|---|---|---|
| `site_name` | string | **yes** | The vault site whose credential to use, e.g. 'github.com' or 'z.ai'. psamvault will navigate from the homepage and find the login page automatically. |
| `login_url` | string | no | Optional full URL of the login page. Auto-discovered from the homepage if not provided. |
| `username_selector` | string | no | Optional CSS selector for the username/email field. Auto-detected if not provided. |
| `password_selector` | string | no | Optional CSS selector for the password field. Auto-detected if not provided. |
| `submit_selector` | string | no | Optional CSS selector for the submit button. Auto-detected if not provided. |
| `timeout_ms` | integer | no (default `8000`) | Per-step detection timeout in milliseconds. Default is 8000. Increase for slow or JS-heavy sites. |

**Returns.** `success`, `message`, `captcha_detected`, `code_needed`, `captcha_screenshot`, `steps_count`,
`failed_at`, `url`, `title`, `error_text`, `hint`, `login_page_screenshot`. When no browser starts and
Playwright's Chromium is missing, `failed_at` is `browser_not_installed`, `install` is
`psamvault-mcp doctor --install-browser`, and `hint` has the same command. The other values are in the
[Browser login guide](../guides/browser-login.md#what-it-returns).

**When to use it.** **Always** for login/authenticate requests — logging in, signing in,
authenticating, signing on, accessing an account, or entering credentials for a website.

**Never returns the credential** — psamvault types it into the browser's own fields. See the
[Browser login guide](../guides/browser-login.md) for the visible-browser model, CAPTCHA handling, and
limits.

---

## Naming an API key

`use_credential`, `run_with_credential`, `export_key_to_mcp_config`, `export_key_to_env_file` and
`verify_api_key` all take a name and resolve it to exactly one stored API key before reading anything.
Two spellings work.

The vault **normalises every name on write** (stripped and lower-cased), so matching is
case-insensitive and the **stored spelling** is what is sent: `atlas054probe/.env/MY_CUSTOM_KEY` and
`atlas054probe/.env/my_custom_key` are the same lookup, and the request always carries
`atlas054probe/.env/my_custom_key`. A key stored as `pypi` answers to `PYPI`.

| Spelling | Example | How it is resolved |
|---|---|---|
| Full stored name | `atlas054probe/.env/my_custom_key` | Contains a slash, so it must match a stored name whole (apart from case) and is sent with its slashes intact. This is the shape `scan_and_protect` writes — `project/.env/KEY`, or `env/.env/KEY` when no `project_name` was given — and the casing it *reports* can differ from the casing the vault *stored*. |
| Leaf | `my_custom_key` | No slash, so it is matched against the key list on the **last** segment of each stored name. A key stored flat under its own name (`pypi`, `testpypi`) matches itself. |

A slashed name is a claim about the whole path and gets **no** leaf fallback: `other/.env/my_custom_key`
is `not found` even when `atlas054probe/.env/my_custom_key` exists, so a wrong project can never
silently read another project's key.

A leaf that matches **several** stored keys is an error, never a guess — and never a `not found`:

```
API key name 'token' is ambiguous — it matches 2 stored keys: 'alpha/.env/token', 'beta/.env/token'.
Pass the full stored name exactly as list_api_keys returns it.
```

A name that matches nothing stays `not found`.

**When to use which.** If you have the record from `list_api_keys`, pass its `name` field verbatim —
that is always unambiguous. Pass the leaf only when you are typing the name by hand and it is unique in
the vault; on `ambiguous`, re-run `list_api_keys` and pass the full name. `not found` from a leaf means
no stored key ends in that segment, so `list_api_keys` is also how you tell a typo from a key that is
genuinely absent. Copying a name out of a `scan_and_protect` result works even when its casing differs
from the stored one — that difference is expected, not a mistake.

**Scope.** This is the API key store only. The site tools (`list_vault_sites`,
`check_credential_exists`, `get_username_for_site`, `browser_login`, `generate_and_store_password`)
take a site name such as `github.com` and are unaffected — a vault site password is not an API key
entry.

**Cost.** Every lookup reads `GET /apikeys` first — that read is what supplies the stored spelling and
makes the ambiguity check possible — then reads the entry by its resolved name. Nothing is sent to the
provider and no key value is returned by the resolution step.

---

## `generate_and_store_password`

**Group:** Site Authentication. Not gated by [MCP use policy](#which-tools-may-use-a-secret). An
audit row is written before the password is generated. The row does not contain the password.

**Purpose.** Generate a password with the `secrets` module and store it as a new vault site entry.
The value is encrypted locally with the vault encryption key and sent only as ciphertext
(`POST /vault`). The tool returns a confirmation and nothing else.

**Parameters.**

| Name | Type | Required | Meaning (registry text) |
|---|---|---|---|
| `site_name` | string | **yes** | Vault site name to create, e.g. 'github.com'. The same characters the psamvault CLI refuses in a site name are refused here. |
| `username` | string | no | Optional username stored with the entry. Never returned. |
| `notes` | string | no | Optional notes stored with the entry. Never returned. |
| `length` | integer | no (default `20`) | Password length. Default 20, the same default as `psamvault generate`. Minimum 8, or the number of enabled classes when that is higher. Maximum 128. |
| `upper` | boolean | no (default `true`) | Include uppercase A-Z. |
| `lower` | boolean | no (default `true`) | Include lowercase a-z. |
| `digits` | boolean | no (default `true`) | Include digits 0-9. |
| `symbols` | boolean | no (default `true`) | Include the safe symbol set. Default true. |

**Symbols.** The symbol set is exactly `!@^*()-_=+[]{}:,.`, the safe set from
[psamvault-cli pull request 109](https://github.com/psam-717/psamvault-cli/pull/109). Left out are
quotes, backtick, backslash, `$`, `%`, `&`, `|`, `;`, `<`, `>`, `#`, `?`, `/`, `~`, and space.
The CLI's `--all-symbols` flag selects `string.punctuation`. This tool does not offer that option.
Symbols are always the safe set.

**Generation.** At least one character comes from each enabled class. The result is shuffled with
`secrets.SystemRandom`. Every class turned off is an error. Length must be from 8 to 128. The
floor is the higher of 8 and the number of enabled classes, the same rule as `psamvault generate`.

**Returns.** On success, exactly `site`, `length`, `classes` (the four booleans), and `created` set
to true. The password is not a field. On conflict, `created` is false and `error` tells the human to
run `psamvault update` themselves. Nothing is overwritten: the tool never calls the vault update
endpoint.

**When to use it.** When the user wants a new site password created and stored, and the site is not
already in the vault. An existing site is left unchanged.

**Secrets.** The password is not returned, not logged, and not written into the audit row. A refusal
for a bad site name, a bad length, or every class being off happens before the password is generated.

---

## `list_api_keys`

**Group:** API Key Operations.

**Purpose**, verbatim: List all stored API key names with service hints. Never returns the actual key
values. Use this to discover what API keys are available. Optionally pass project_name to filter keys
for a specific project (stored via scan_and_protect as 'project/.env/KEY').

**Parameters.**

| Name | Type | Required | Meaning (registry text) |
|---|---|---|---|
| `project_name` | string | no | Optional project name to filter by. Keys stored via scan_and_protect(project_name=...) use the format 'project/.env/KEY'. |

**Returns.** `api_keys` (a flat list of `{name, service_hint, notes, created_at, project, key_name}`),
`total`, `projects` (the keys grouped by project namespace), and `standalone` (keys with no project) —
or `{"error": ...}`.

`notes` is read from the encrypted entry, which is decrypted on this machine. It is `null` when the key
has no note and `(could not decrypt)` when the entry does not open. If the key itself was pasted into its
note, `[REDACTED]` is shown in its place. Anything else in a note is shown to the agent, so do not keep
other secrets there.

**When to use it.** When the user asks "what API keys do I have", and before `use_credential` or
`run_with_credential` to find the exact key name to pass as `site_name`.

**Name resolution.** The `name` field is the exact string the API key tools accept. `project` and
`key_name` are display fields — pass `name`. See [Naming an API key](#naming-an-api-key).

**Never returns key values.**

---

## `use_credential`

**Group:** API Key Operations. Gated by [MCP use policy](#which-tools-may-use-a-secret) before decryption and before the host check.

**Purpose**, verbatim: Make an authenticated HTTP request using a credential stored in psamvault.
The lookup checks API key entries first, then vault (site password) entries — so you can use both
API keys and site passwords. Use it when target_url is that entry's own site, or the API key's
service. A site password belongs on the registrable domain of its site name or login URL, and on
subdomains of that domain. An API key belongs on hosts its service already names — a bundled verify
recipe matched from the service, the service hint, or the key name, or a hostname written in those
fields — including that host's registrable domain and subdomains, or on hosts a human has listed for
the entry. Do not send a secret anywhere else. Any other host is refused, unless mcp_use is audit or off:
then the call is made and the result has a warning. Tell the user
what the warning says. A redirect never carries the secret to another site that is not listed. Loopback and private
addresses stay blocked, and allow_hosts cannot override that block. target_url must be an absolute
http or https URL.

A human allows a host with `psamvault policy allow-host <entry> <host>`, or in
~/.psamvault/policy.json under entries["<entry>"].allow_hosts. Example: {"entries": {"ledger-key":
{"allow_hosts": ["api.ledger.example"]}}}. A leading "*." allows that domain and its subdomains; any
other value is one host. There is no MCP parameter that grants a host.

The credential value is not returned. Response bodies and headers are scrubbed of the secret in its
raw form, reversed text, 8-character prefix, and common encodings (base64 and urlsafe base64, with
and without padding, URL-encoding, hex, and the basic-auth user:pass blob). Scrubbing is defence in
depth. The host check is the boundary.

Supported injection modes: bearer_token, api_key_header, basic_auth.

TOKEN EFFICIENCY: Use the `fields` parameter to return only the response keys you need. Example:
fields=['login','public_repos'] instead of the full GitHub user object (~40 fields). Works on both
dict responses and lists-of-dicts.

**Parameters.**

| Name | Type | Required | Meaning (registry text) |
|---|---|---|---|
| `site_name` | string | **yes** | The vault site whose credential to use, e.g.'github.com' |
| `target_url` | string | **yes** | Absolute http or https URL, on this entry's own site, its API service hosts, or a host a human allowed in ~/.psamvault/policy.json. |
| `method` | string, enum `GET` `POST` `PUT` `PATCH` `DELETE` | no (default `GET`) | HTTP method |
| `inject_as` | string, enum `bearer_token` `api_key_header` `basic_auth` | no (default `bearer_token`) | How to inject the credential: bearer_token = Authorization: Bearer ***; api_key_header = <header_name>: <password>; basic_auth = Authorization: Basic *** |
| `header_name` | string | required when `inject_as='api_key_header'` | The header name. |
| `body` | object | no | Optional JSON body for POST/PUT/PATCH |
| `fields` | array of string | no | Optional list of JSON keys to return from the response. Use this to reduce token usage — only the listed keys are returned. Works on both dict and list-of-dict responses. Example: `["login", "id", "public_repos"]` omits the other ~37 fields in a GitHub user response. |
| `extra_headers` | object | no | Optional additional headers to include in the request. |

**Returns.** `{"success": true, "status_code": ..., "headers": {...}, "data": ...}`. The body is
parsed as JSON where possible and falls back to text; `data` is filtered by `fields` when given. A
`warning` is added when a host is not on the entry's list, and when a redirect left the secret
behind. Before that, the body and the remaining headers are scrubbed of the secret (raw, reversed,
the 8-character prefix, and the encodings named above). Sensitive response headers (`set-cookie`,
`authorization`, `www-authenticate`, `proxy-authenticate`, `set-cookie2`) are stripped. Errors
return `{"error": ...}` — including `header_name is required when inject_as='api_key_header'.`, an
unknown `inject_as` mode, an unknown credential, a rejected internal-address target, a target that
is not an absolute http(s) URL, and, under `enforce`, a host the entry is not allowed to receive or
a redirect to one. The refusal names `~/.psamvault/policy.json` and `allow_hosts` so a human can add
the host. Under `audit` and `off` a redirect to another site is followed without the secret. The server
does not follow more than 5 redirects.

**When to use it.** When the request goes to that entry's own site, or to the API key's service.
GitHub is the usual case: a site named `github.com`, or a key whose service or name matches the
bundled `github` recipe, may call `https://api.github.com/...`. Do not use it to send a stored secret
to an unrelated host (an echo service, a webhook, a pastebin). For a CLI that
reads a token from the environment or stdin, use `run_with_credential`.

**Name resolution.** `site_name` accepts a vault site name (`github.com`), an API key's stored name
(`project/.env/KEY`), or a unique leaf. See [Naming an API key](#naming-an-api-key).

**The credential value is not a result field.** What comes back is the HTTP response, after the scrub
above. Scrubbing is defence in depth. The host check is what says where the secret belongs.

---

## `run_with_credential`

**Group:** API Key Operations. Gated by [MCP use policy](#which-tools-may-use-a-secret) before decryption and before the host check.

**Purpose**, verbatim: Run a program with a credential injected as an environment variable or
stdin pipe. Use this for a CLI that reads a token from the environment or stdin (twine upload, docker
login, npm publish, git push, pip install), not for an HTTP API — that is use_credential.

The credential is decrypted locally and injected into the subprocess. Stdout and stderr are scrubbed
of the raw value, its 8-character prefix, the reversed text, and the common encodings (base64 and
urlsafe base64, with and without padding, URL-encoding, hex, and the basic-auth user:pass blob).
Scrubbing is defence in depth, not a boundary: a form the scrubber does not know, or a program that
contacts a host never written in the command, can still move the value.

Every http(s) URL written in the command is checked the same way as use_credential. A site password
may only be used when those URLs stay on that site. An API key may only be used when they stay on
its service hosts, or on hosts a human allowed for that entry in ~/.psamvault/policy.json under
entries["<entry>"].allow_hosts. Any other URL is refused before the command runs, or
adds a warning when mcp_use is audit. Loopback and private URLs stay blocked. A command with no URL is
not host-checked, because the destination is not in the command.

Run one program per call, without shell features: no pipe, &&, ;, redirect or $(...). Use workdir
instead of cd, and extra_env for variables. A glob such as dist/* is fine. A command that needs a shell is
refused unless a human turned allow_shell on.

The child is always started with PSAMVAULT_AGENT=1. extra_env cannot override it, including with 0 or
an empty value, and neither can naming that variable as env_var_name. The psamvault CLI reveal gate
then refuses a reveal. Obvious spellings that would print or dump another vault secret are refused
before the process starts: get, vault get, ak-get, ak get, note-get, note get, export (encrypted and
--plaintext), dashboard, generate, vault generate, generate-codes, recovery generate-codes, backup
create, backup rotate, list, vault list, search, and vault search, invoked as psamvault or pv (a
quoted name, a .exe, a path, global flags such as --agent, an env assignment or env prefix, bash/sh
-c, cmd /c, powershell -Command/-c, or python -m main). cat and type of a .psamvault path are refused
too. list and search stay refused even though they print no secret. site-list, ak-list, note-list,
ak list, and note list are not in that set. The list is a convenience, not the security boundary. A
spelling it does not recognise still runs, and still sees PSAMVAULT_AGENT=1. Full isolation needs a
separate OS user.

Use cases:

- twine upload: inject_as='env', env_var_name='TWINE_PASSWORD'
- docker login: inject_as='stdin' (password piped to stdin)
- npm publish: inject_as='env', env_var_name='NPM_TOKEN'
- git push: inject_as='env', env_var_name='GITHUB_TOKEN'
- pip install (private repo): inject_as='env', env_var_name='PIP_TOKEN'

Only site_name and command are required. When inject_as='env', env_var_name is required.

**Parameters.**

| Name | Type | Required | Meaning (registry text) |
|---|---|---|---|
| `site_name` | string | **yes** | The credential to use. This can be an API key name (e.g. 'pypi', 'testpypi', 'github-api') or a vault site name (e.g. 'github.com', 'dockerhub'). Check with list_api_keys or list_vault_sites first. |
| `command` | string | **yes** | Program and arguments to run with the credential injected. Example: 'twine upload dist/*' or 'git push origin main' |
| `inject_as` | string, enum `env` `stdin` | no (default `env`) | 'env' — set credential as an environment variable (requires env_var_name). 'stdin' — pipe credential as stdin to the process. |
| `env_var_name` | string | required when `inject_as='env'` | The environment variable name to set the credential as. Examples: 'TWINE_PASSWORD', 'GITHUB_TOKEN', 'DOCKER_PASSWORD', 'NPM_TOKEN'. When 'TWINE_PASSWORD' is used, TWINE_USERNAME is automatically set to '__token__'. |
| `extra_env` | object | no | Optional additional environment variables to pass to the subprocess. These are non-sensitive values merged into the subprocess environment alongside the credential. `PSAMVAULT_AGENT` is forced to `1` after this and cannot be overridden. Example: `{'TWINE_REPOSITORY_URL': 'https://upload.pypi.org/legacy/'}` |
| `workdir` | string | no | Optional working directory for the command. Defaults to the MCP server's current working directory. |
| `timeout` | integer | no (default `120`) | Max seconds to wait for the command (default: 120). |

**Returns.** `exit_code` (int; `-1` for errors), `stdout`, `stderr`. Both streams replace the secret
with `[REDACTED]` in the forms named above. `error` is added when the command could not run. A
timeout returns `exit_code: -1`, `error: "timeout"`, `timed_out: true`, and whatever output the
command had already produced (already scrubbed). A blocked command, a loopback or private URL, or an
http(s) URL the entry may not use returns `exit_code: -1` plus the reason in `error` and `stderr`,
and the command does not run.

**When to use it.** For `twine upload`, `git push`, `docker login`, `npm publish`, `pip install`
against a private repo, or any CLI that reads an API key or password from the environment or stdin.
Do not use it to call an HTTP API — that is `use_credential` — and do not put a foreign host's URL
in the command to carry the secret there. A command with no URL (the publish and push cases) is not
host-checked. For the timeout pitfall and the retry rules, read the
[Credential injection guide](../guides/credential-injection.md).

**Name resolution.** `site_name` accepts a vault site name (`github.com`), an API key's stored name
(`project/.env/KEY`), or a unique leaf. See [Naming an API key](#naming-an-api-key).

**The credential value is scrubbed from stdout and stderr before they reach the agent.** That scrub
is defence in depth, not a guarantee: an encoding the scrubber does not know can still appear, and a
program can contact a host that was never written in the command. The child is always started with
`PSAMVAULT_AGENT=1`, which `extra_env` cannot override, and the psamvault CLI reveal gate refuses a
reveal. Obvious spellings are also refused first (`get` / `vault get`, `ak-get` / `ak get`,
`note-get` / `note get`, `export` including `--plaintext`, `dashboard`, `generate` / `vault
generate`, `generate-codes` / `recovery generate-codes`, `backup create`, `backup rotate`, `list` /
`vault list`, `search` / `vault search`, as `psamvault` or `pv`, plus `cat` or `type` of a
`.psamvault` path). That list is a convenience, not the boundary. `site-list`, `ak-list`,
`note-list`, `ak list`, and `note list` are not on it. URLs in the command that target loopback,
private, or link-local addresses are rejected in every mode. An http(s) URL outside the entry's
site, its service hosts, or `allow_hosts` adds a `warning`, or is rejected under `enforce`.

---

## `scan_and_protect`

**Group:** API Key Operations.

**Purpose**, verbatim: Scan a project directory for exposed secrets in .env files and protect them.
Finds .env files, detects API keys and passwords using pattern matching, encrypts them into the
psamvault vault, and replaces the plaintext values with 'psamvault:<KEY_NAME>' placeholders. WARNING:
this replaces the values in .env and keeps no backup of the file. An app that reads the file then gets
the placeholder, not the secret, and may stop working. Tell the user this first, and call the tool only
if they agree. The captured secrets can then be used with use_credential.

**Parameters.**

| Name | Type | Required | Meaning (registry text) |
|---|---|---|---|
| `project_dir` | string | no | Path to the project directory. Defaults to current working directory. |
| `patterns` | array of string | no | Optional custom key name patterns to scan for (e.g. ['MY_CUSTOM_KEY']). |
| `project_name` | string | no | Optional project name for grouping. Keys stored as 'project_name/.env/KEY_NAME' instead of 'env/.env/KEY_NAME'. Use this for cleaner per-project organisation. |

> **Note on `project_name`.** The parameter is forwarded by the server's request router
> (`handle_call_tool` in `mcp_server/main.py`) from **0.5.4** onward. On 0.5.3 and earlier the router
> dropped it, so keys were stored as `env/.env/KEY_NAME` even when the argument was passed and a
> later `list_api_keys(project_name=...)` found nothing. Upgrade first
> (`psamvault-mcp compat --apply`) if you need the per-project namespace.
>
> Backup copies (`.env.bak-*`, `.env.old`, `.env.save`, `.env.<digits>`) are not scanned.
> `.env.local` and `.env.production` still are.

**Returns.** A dict with `scanned_dir`, `files_scanned`, `secrets_found`, `captured`, `files_modified`,
`errors` — or `{"error": ...}` when not logged in or the scan fails. When no secrets are found the
project is clean and there is nothing to do; `files_not_gitignored` in the result means the user
should add `.env` to their `.gitignore`. When a file was changed, `warning` says that its values are now
placeholders, that no backup was kept, and how the user gets a value back.

**When to use it.** When the agent works in a project directory that has `.env` files, and the user has
agreed to the change.

The placeholders are not resolved for you: an app that reads the `.env` file gets
`psamvault:KEY_NAME`, not the secret. The tool keeps no backup of the file, so run it only where that is
acceptable. To give one stored key to one command, use [`run_with_credential`](#run_with_credential).

**Never returns the secret values** — the plaintext is replaced with `psamvault:<KEY_NAME>`
placeholders.

---

## `export_key_to_mcp_config`

**Group:** API Key Operations. Gated by [MCP use policy](#which-tools-may-use-a-secret) before the key is decrypted.

**Purpose**, verbatim: Export a vault API key directly into an agent host's MCP server config (Hermes
config.yaml → mcp_servers.<server_name>). The key is decrypted locally and written into the config
file as an HTTP server (url + Authorization/custom header) or stdio server (command + env var). The
key value is NEVER returned to you — only a summary with config path and backup path. HTTP exports
auto-verify the key against the provider before writing (verification: verified|skipped|failed in the
result); failed verification blocks the export. Use when the agent needs an MCP server whose auth is
a vault key (e.g. Render's hosted MCP) and the config must be provisioned without the key ever
entering chat.

**Parameters.**

| Name | Type | Required | Meaning (registry text) |
|---|---|---|---|
| `key_name` | string | **yes** | Name of the vault API key to export (see list_api_keys). |
| `server_name` | string | **yes** | Name of the mcp_servers entry to add/replace, e.g. 'render'. |
| `agent` | string, enum `hermes` | no (default `hermes`) | Target agent host whose config to write. v1 supports 'hermes'. |
| `url` | string | one of `url` / `command` | HTTP transport: MCP server URL, e.g. https://mcp.render.com/mcp. Provide url (HTTP) XOR command (stdio). |
| `inject_as` | string, enum `bearer_token` `api_key_header` `env` | no (default `bearer_token`) | bearer_token → headers.Authorization: Bearer ***; api_key_header → headers.<header_name>: <key> (header_name required); env → env.<env_var_name>: <key> (env_var_name required, stdio only). |
| `header_name` | string | required when `inject_as='api_key_header'` | Header to put the key in. |
| `command` | string | one of `url` / `command` | Stdio transport: executable for the MCP server, e.g. 'uvx', 'npx'. Provide url (HTTP) XOR command (stdio). |
| `args` | array of string | no | Optional args for a stdio MCP server command. |
| `env_var_name` | string | required when `inject_as='env'` | Env var to set the key as. |
| `config_path` | string | no | Optional explicit path to the Hermes config.yaml. Defaults to $HERMES_HOME/config.yaml or the platform default. Any other file is refused until a human lists it with `psamvault policy allow-path`. |
| `replace` | boolean | no (default `false`) | If the mcp_servers entry already exists, error unless replace=true. |
| `dry_run` | boolean | no (default `false`) | Preview the change and write nothing. Returns the action that would occur. |
| `verify_url` | string | no | Optional read-only provider endpoint to probe with the key (whoami). Overrides the bundled recipe for providers that have one; required for HTTP providers without a recipe unless skip_verify=true. It must be on a host the key may be sent to. |
| `skip_verify` | boolean | no (default `false`) | Loud escape hatch for providers that CANNOT be probed (or stdio/env exports where you ran a manual check). It never overrides a failed probe: a key the provider rejects is definitively invalid and the write is blocked. The result records verification: skipped when it applies. |

**Returns.** On success: `success`, `verification` (`verified` | `skipped` | `failed`), `action`,
`agent`, `server_name`, `config_path`, `backup_path`, `dry_run`, `credential` (literally
`vault key '<key_name>' (redacted)`), and a `note` to restart the agent host. A failed verification
returns `success: false`, `verification: "failed"`, `detail`, `error`, and `server_name` — with the
config untouched.

**When to use it.** When an agent host needs an MCP server authenticated by a vault key and the config
must be provisioned without the key entering chat. Never hand-edit the config, never ask the user to
paste the key, and never run the host's own `mcp add` CLI — psamvault owns the write (with backup and
`dry_run`).

**Name resolution.** `key_name` accepts the stored name (`project/.env/KEY`) or a unique leaf. See
[Naming an API key](#naming-an-api-key).

**Never returns the key value** — only the summary above. A failed probe is final:
`skip_verify=true` never overrides a provider rejecting the key.

---

## `export_key_to_env_file`

**Group:** API Key Operations. Gated by [MCP use policy](#which-tools-may-use-a-secret) before the key is decrypted.

**Purpose**, verbatim: Export a vault API key into an agent host's .env file as an environment
variable (default: $HERMES_HOME/.env for agent='hermes'). Use this when an agent TOOL reads its
credential from a dotenv file rather than from MCP config — e.g. Hermes' web tools read
HERMES_HOME/.env. The key value is NEVER returned to you — only a summary with the path, line, action
and backup path. The existing variable is updated in place (idempotent re-runs, no duplicate keys) and
a timestamped backup is written before any change. The key is auto-verified against the provider first
(verification: verified|skipped|failed); a key that cannot be probed requires skip_verify=true. Pass
env_path to target a host without a verified default location.

**Parameters.**

| Name | Type | Required | Meaning (registry text) |
|---|---|---|---|
| `key_name` | string | **yes** | Name of the vault API key to export (see list_api_keys). |
| `env_var_name` | string | **yes** | Environment variable to set, e.g. 'TAVILY_API_KEY'. |
| `agent` | string, enum `hermes` | no (default `hermes`) | Target agent host whose .env to write. v1 has a verified location for 'hermes' only; other hosts need env_path. |
| `env_path` | string | no | Optional explicit path to the .env file. Overrides the per-agent default. Any other file is refused until a human lists it with `psamvault policy allow-path`. |
| `dry_run` | boolean | no (default `false`) | Preview the change and write nothing. Returns the action that would occur. |
| `verify_url` | string | no | Optional read-only provider endpoint to probe with the key (whoami). Overrides the bundled recipe; required for providers without one unless skip_verify=true. It must be on a host the key may be sent to. |
| `skip_verify` | boolean | no (default `false`) | Loud escape hatch for providers with no probe endpoint. It never overrides a failed probe: a key the provider rejects is definitively invalid and the write is blocked. The result records verification: skipped when it applies. |

**Returns.** On success: `success`, `verification`, `agent`, `variable`, `action`, `env_path`, `line`,
`backup_path`, `dry_run`, `credential` (literally `vault key '<key_name>' (redacted)`), and a `note`
to restart the agent host. A failed verification returns `success: false`,
`verification: "failed"`, `detail`, `error`, `agent`, and `variable`. A write failure returns
`{"error": "could not write <target>: <reason>"}`.

`env_path` must be the agent host's own file or one a human listed with
`psamvault policy allow-path <file>`. `verify_url` must be on a host the key may be sent to. Otherwise
the call returns `{"error": ...}` and nothing is written.

**When to use it.** When an agent **tool** (not an MCP server) reads its credential from a dotenv
file. Only `agent="hermes"` has a verified `.env` location — never invent a path; an unknown host is
rejected on purpose and must be targeted with `env_path`. Restart the host session afterwards (the
`.env` is read at startup) and verify with the consumer, not the file.

**Name resolution.** `key_name` accepts the stored name (`project/.env/KEY`) or a unique leaf. See
[Naming an API key](#naming-an-api-key).

**Never returns the key value** — only the summary above.

---

## `verify_api_key`

**Group:** API Key Operations. Gated by [MCP use policy](#which-tools-may-use-a-secret) before the key is decrypted.

**Purpose**, verbatim: Verify a vault API key is valid by probing the provider's read-only endpoint
(whoami) with the decrypted key. Provider is resolved from the vault entry's service hint; pass
verify_url to override for providers without a bundled recipe. Returns
success/verification/status/error_class — the key value is NEVER returned. Use BEFORE
export_key_to_mcp_config or whenever you need to prove a stored key still works.

**Parameters.**

| Name | Type | Required | Meaning (registry text) |
|---|---|---|---|
| `key_name` | string | **yes** | Name of the vault API key to verify (see list_api_keys). |
| `verify_url` | string | no | Optional read-only provider endpoint to probe with the key (whoami). Overrides the bundled recipe; required for providers without a recipe. It must be on a host the key may be sent to. |

**Returns.** `success`, `verification` (`verified` | `failed`), `key_name`, `provider`, `status`,
`error_class`, `detail`. When no recipe exists for the provider and no `verify_url` was given, it
returns `success: false`, `verification: "failed"` and a `detail` saying so.

**When to use it.** **Before** `export_key_to_mcp_config`, or whenever you need to prove a stored key
still works.

**Name resolution.** `key_name` accepts the stored name (`project/.env/KEY`) or a unique leaf. See
[Naming an API key](#naming-an-api-key).

**Never returns the key value.**

**Bundled recipes.** The store ships recipes only for providers whose read-only endpoint has been
verified against the live service: `openrouter`, `render`, `tavily`, and `github`. Deliberately
absent are `pypi` / `testpypi` — an upload token cannot be validated without attempting an upload, so
those need `verify_url` or `skip_verify=true`. Recipes are non-secret transport metadata only
(`{url, method, expect, auth_kind}`); no provider is added without a 200-for-valid / non-200-for-bad
probe, because an endpoint that answers 200 anonymously would "verify" an invalid key.

---

## Not in this build

`capture_stripe_credentials` existed in v0.4.6 and earlier and was **removed** in v0.5.0 — the Stripe
Projects capture flow is gone. Use `scan_and_protect` for project `.env` secrets.

## See also

- [Configuration](./configuration.md) — how the server is configured and how the version contract
  works.
- [Credential injection guide](../guides/credential-injection.md) — the two injection tools in depth.
- [Browser login guide](../guides/browser-login.md) — `browser_login` in depth.
- [SKILL.md](../../SKILL.md) — the agent-facing usage skill.
