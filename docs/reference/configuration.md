---
title: Configuration
description: MCP host config, PYTHONPATH, vault endpoints and env vars, the policy.json destination allow-list and MCP-use policy, the audit trail, vault state locations, and the version-lockstep contract.
order: 70
---

# Configuration

How the server is configured: what goes in the host config, what the server reads from the
environment, where vault state lives, and how the version contract works.

## Host config entries

The server is a console script — `psamvault-mcp`, registered in `pyproject.toml` as
`psamvault-mcp = "mcp_server.main:main"`. Every host config is therefore three things: the **command**
(absolute path preferred), optional **args**, and an **env** map used to clear `PYTHONPATH`.

| Key | Meaning |
|---|---|
| `command` | The executable to launch. Prefer the absolute pipx path (`%USERPROFILE%\.local\bin\psamvault-mcp.exe` on Windows, `~/.local/bin/psamvault-mcp` on Linux/macOS) when more than one copy is on PATH. |
| `args` | Optional. Empty for a normal install — with no arguments the server serves stdio. |
| `env` | Environment overrides for the subprocess. The one that matters is `PYTHONPATH: ""`. |

JSON-style clients (Claude Desktop, Cursor, Cline, `.mcp.json`):

```json
{
  "mcpServers": {
    "psamvault": {
      "command": "C:\\Users\\YOU\\.local\\bin\\psamvault-mcp.exe",
      "args": [],
      "env": { "PYTHONPATH": "" }
    }
  }
}
```

Hermes (`~/.hermes/config.yaml`):

```yaml
mcp_servers:
  psamvault:
    command: C:\Users\YOU\.local\bin\psamvault-mcp.exe
    enabled: true
    env:
      PYTHONPATH: ""
```

Grok Build (`~/.grok/config.toml`):

```toml
[mcp_servers.psamvault]
command = "C:\\Users\\YOU\\.local\\bin\\psamvault-mcp.exe"
args = []
enabled = true
startup_timeout_sec = 30
tool_timeout_sec = 300

[mcp_servers.psamvault.env]
PYTHONPATH = ""
```

Goose (`~/.config/goose/config.yaml`):

```yaml
extensions:
  psamvault:
    name: psamVault
    cmd: psamvault-mcp
    args: []
    enabled: true
    type: stdio
    timeout: 300
```

Goose, Grok, and Hermes accept host-specific timeout keys (`timeout`,
`startup_timeout_sec`, `tool_timeout_sec`); these are the **host's** keys, not the server's — the
server reads no timeout from its own environment.

> Host configs in the wild sometimes carry a `connect_timeout` key. Nothing in this repository
> defines or reads it, and the server does not look for it. Use your host's documented timeout keys.

## `PYTHONPATH=""` and why

A system-level `PYTHONPATH` — for example one added by a Hermes install — is inherited by every Python
process on the machine, including the MCP server subprocess launched by the host. `PYTHONPATH` entries
take priority over the process's own `site-packages`, so a pipx-installed server can load another
application's `pydantic` and then fail to load that venv's native module:

```
ModuleNotFoundError: No module named 'pydantic_core._pydantic_core'
```

Setting `PYTHONPATH` to the empty string for the server subprocess tells the host to launch it with
`PYTHONPATH` explicitly emptied, so it uses only its own venv. The full root-cause chain, and how to
confirm you are affected, is in
[PYTHONPATH conflict](./../troubleshooting/PYTHONPATH-CONFLICT.md).

## OS keyring

The pepper and the vault session live in the OS keyring. `--version`, `--help`, and `selfcheck` do
not touch it. Startup does not crash, and does not open a desktop prompt, when the keyring is
missing, locked, or has no default collection yet. A vault tool returns
`✗ <what failed> — <what to do next>`. A failure is checked again on the next vault tool call,
so unlocking the keyring takes effect without restarting the host. The server never falls back
to a file or to plaintext.

That `✗` line is the recovery when a tool is allowed to use a secret and the keyring then
cannot be read. It applies to `use_credential`, `run_with_credential`, `browser_login`,
`export_key_to_mcp_config`, `export_key_to_env_file`, and `verify_api_key`, whether the call
comes through the MCP dispatcher or the tool function. Unlock the keyring and retry. Do not
treat that line as "run `psamvault login`" unless the message itself says the session is
missing. A policy refusal is different: it is returned before the keyring is read, so a locked
keyring does not change a `STOP` result and the keyring is not probed on that path.

Which variables matter was checked against the libraries this package installs (keyring 25's Secret
Service backend → secretstorage → jeepney 0.9) and against the stdio clients that strip the
environment (the Python MCP SDK 2.x `get_default_environment`, and the same allow-list in the
TypeScript SDK):

| Platform | Backend | Variables the backend reads | SDK default environment |
|---|---|---|---|
| Linux | Secret Service | **`DBUS_SESSION_BUS_ADDRESS` only.** jeepney 0.9 does not read `XDG_RUNTIME_DIR` (that fallback is still a TODO in jeepney). | POSIX allow-list: `HOME`, `LOGNAME`, `PATH`, `SHELL`, `TERM`, `USER`. The bus address is not in it. Your `env` block is merged on top, so `PYTHONPATH=""` does not add the bus address. |
| macOS | Login keychain | Nothing beyond `HOME`, which is already on the allow-list. `KEYCHAIN_PATH` is an optional override. | Same POSIX allow-list. |
| Windows | Credential Manager | Nothing beyond the Windows allow-list (`USERPROFILE`, `APPDATA`, `LOCALAPPDATA`, `SYSTEMROOT`, and the rest the SDK already copies). | Windows allow-list. The TypeScript SDK also copies `PROGRAMFILES`; the Python SDK also copies `PATHEXT`. Neither is required for Credential Manager. |

On Linux, before the first keyring call, the server adopts the per-user bus when
`DBUS_SESSION_BUS_ADDRESS` is unset and `/run/user/<uid>/bus` is a socket owned by this user. It
also sets `XDG_RUNTIME_DIR` to `/run/user/<uid>` when that directory exists and the variable is
unset, because dbus activation of Secret Service uses the runtime directory even though jeepney
does not read it. An explicit value is never replaced. A container that cannot see the socket
must pass the real values (the SDK does not expand `${...}`):

```json
"env": {
  "PYTHONPATH": "",
  "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
  "XDG_RUNTIME_DIR": "/run/user/1000"
}
```

Replace `1000` with the output of `id -u`. `run_with_credential` removes
`DBUS_SESSION_BUS_ADDRESS`, `XDG_RUNTIME_DIR`, `GNOME_KEYRING_CONTROL`, and
`DBUS_STARTER_ADDRESS` from the command, then sets
`DBUS_SESSION_BUS_ADDRESS=disabled:` so an unset address cannot autolaunch a
bus (`dbus-launch --autolaunch` when `DISPLAY` is set). `DISPLAY` itself stays,
so a command can still open a window. The same child does not inherit
`PSAMVAULT_PEPPER` or any other `PSAMVAULT_*` name that carries pepper, vek,
token, secret, password, session, or kdf material. `load_config` puts the
pepper in this process's environment for the API client; it is not a value a
command should see. Pass a variable back through `extra_env` when the command
itself needs the bus or that value.

`PSAMVAULT_AGENT` is not one of those secrets, and it is not optional on a
`run_with_credential` child. The runner sets it to `1` after `extra_env` and
after the credential assignment, so a caller cannot pass `0`, an empty string,
or the credential itself under that name. The psamvault CLI treats a truthy
value as an agent. Under the default `human-only` reveal mode that refuses the
reveal. This server does not read the variable for itself.

KWallet is not the backend this package installs: it
needs `dbus-python`, which is not a dependency. On KDE, Secret Service is still what keyring
selects unless that extra package is installed.

A host with no Secret Service, no login keychain, and no Credential Manager can run the smoke
tests. Vault tools cannot run there. This server does not read `PSAMVAULT_VEK` or `PSAMVAULT_TOKEN`.

## Environment variables the server reads

| Variable | Default | Meaning |
|---|---|---|
| `PSAMVAULT_API_URL` | `https://psam-vault-backend.onrender.com` | The psamvault backend endpoint. Read from `~/.psamvault/config.env` (written by `psamvault configure`) and/or the process environment, whichever is present first. **Only HTTPS URLs are accepted.** A non-HTTPS or malformed value is silently ignored during config loading, and the API client refuses to start with a non-HTTPS base URL — so a compromised config file cannot redirect credential-bearing requests to a plain-HTTP server. |
| `PSAMVAULT_LOG_LEVEL` | `INFO` | Log verbosity; any standard Python level (`DEBUG`, `INFO`, `WARNING`, `ERROR`). All log output goes to **stderr** — stdout is reserved for the MCP JSON-RPC transport. |
| `PSAMVAULT_PEPPER` | — (keychain) | The pepper used by the CLI's key derivation. Read from the OS keychain under the `psamvault` service (`config.pepper`), loaded into the process environment at config-load time. A legacy value found in `config.env` is migrated to the keychain and removed from the file. |
| `PSAMVAULT_MCP_SKIP_UPDATE_CHECK` | unset | When set, the startup "update available" check is skipped and the PyPI index is not contacted. `psamvault-mcp selfcheck` sets this for the diagnostic child it spawns, so a check cannot consume the one-shot notice meant for the next real session. |
| `PSAMVAULT_MCP_VENV` | - | Overrides the venv path used by the install/upgrade helper when it needs to act on a specific environment. |
| `PSAMVAULT_BROWSER` | `auto` | Which browser `browser_login` starts: `auto` (Chrome, then Edge, then Playwright's Chromium), `chrome`, `msedge`, or `chromium`. Put it in the host's `env` map — an MCP host may not pass the variable on otherwise. |
| `PSAMVAULT_SKILL_CLONE` | — | Optional. Where `--sync-skill` reads a local skill checkout you already have. Without it, compat looks for a `private-skills` directory beside the discovered psamvault-mcp checkout. Point it at the root of the checkout; the skill is read from `skills/psamvault/psamvault-mcp/SKILL.md` there, or from `psamvault-mcp/SKILL.md` (the older layout). That directory is a maintainer mirror, not a public install step. A missing skill is not drift; see below. |
| `PSAMVAULT_MCP_REPO` | — | Overrides the checkout `compat --from-git` installs from and whose git state `--apply` reports. Without it the checkout is **discovered**: the one this process runs from, else the one the current directory is inside — so `--from-git` in the repo you are standing in works with no configuration. Nothing found raises, naming this variable. |
| `HERMES_HOME` | `~/.hermes` | Base directory for the Hermes export targets: `config.yaml` (`export_key_to_mcp_config`) and `.env` (`export_key_to_env_file`), and the base for the installed skill path the compatibility check reads. On Windows the platform default is `%LOCALAPPDATA%\hermes`. |
| `PSAMVAULT_AGENT` | `1` on every `run_with_credential` child | Not read by this server. Forced to `1` on that child after `extra_env` and after the credential is assigned, so neither can clear it. The psamvault CLI's reveal gate treats a truthy value as an agent. |

Platform variables (`LOCALAPPDATA`, `USERPROFILE`, `VIRTUAL_ENV`) are used only for path resolution on
Windows and for venv detection; they are not settings.

To point at a self-hosted backend, set the variable in `~/.psamvault/config.env`:

```
PSAMVAULT_API_URL=https://your-backend.example.com
```

## Destination allow list

`use_credential` and `run_with_credential` check each host against the ones that entry already owns,
plus hosts a human has allowed for it. A call to any other host is refused, unless
`mcp_use` is `audit` or `off`: then it goes through with a `warning`. The allow-list is not an MCP argument. It is a key in the CLI
policy file, which this server only reads:

```json
{
  "entries": {
    "ledger-key": {
      "allow_hosts": ["api.ledger.example"]
    },
    "github.com": {
      "allow_hosts": ["*.ghcr.io"]
    }
  }
}
```

| Piece | Meaning |
|---|---|
| File | `~/.psamvault/policy.json`, mode `0600`. The same file the psamvault CLI uses for reveal policy. |
| `entries` | Map of entry name → object. Matched against the name the caller passed, the stored name, and the leaf (the last `/` segment). |
| `allow_hosts` | Hosts that entry may also receive the secret. One host, or a leading `*.` meaning that domain and its subdomains (`*.ghcr.io` allows `ghcr.io` and `uploads.ghcr.io`). A URL is accepted and the hostname is used. |
| Who writes it | A human, with `psamvault policy allow-host` or an editor, outside the agent. No MCP tool writes this file, and no tool parameter grants a host. |
| What it does not do | It does not override the loopback / private-address block. `allow_commands` and `allow_inject` from the agent-safe vault plan are not enforced. |

What is allowed without this file:

- A **site password** may go to the registrable domain of its site name or login URL, and to subdomains of that domain. A name that is not a hostname and has no login URL has no implicit host.
- An **API key** may go to hosts its service already names: a bundled verify recipe (`github`, `render`, `openrouter`, `tavily`) matched from the service, the service hint, or the key name, or a hostname written in those fields, including that host's registrable domain and subdomains.
- An API key with no recipe and no hostname has **no known service host**. Every target is refused until a human adds one here, or gets a warning when `mcp_use` is `audit`.

A missing file allows nothing extra. A file that is not valid JSON allows nothing extra, and the warning says the file was not applied. `allow_entries` in that file is the reveal allow-list, not a list of destination hosts.

A human edits the host list with `psamvault policy allow-host`, `psamvault policy remove-host`, and `psamvault policy hosts`. Those commands are human-only. This server still only reads the file. There is no MCP parameter that grants a host.

## MCP use policy

The same file says which MCP tools may use a stored secret. This server reads it and does not write it. With an explicit mode the decision matches psamvault-cli `policy.mcp_plan`.

```json
{
  "mcp_use": "audit",
  "entries": {
    "ledger-key": {
      "allow_hosts": ["api.ledger.example"],
      "allow_tools": ["use_credential", "run_with_credential"],
      "ask_each_time": false
    }
  }
}
```

| Key | Meaning |
|---|---|
| `mcp_use` | `"audit"`, `"enforce"`, or `"off"`. Absent, JSON `null`, or any other value is `"enforce"` with three tools allowed for every entry: `use_credential`, `browser_login` and `verify_api_key`. So is a missing file, a file that cannot be read (including one that is not UTF-8), and JSON that is not an object. Those have no entries, so nothing a human listed applies until the file is fixed, and a refusal says so. An explicit `"enforce"` allows only what is listed. |
| `entries.<name>.allow_tools` | Tool names that may use that entry once `mcp_use` is `"enforce"`. Compared after trim and casefold. A token that is not a tool name (`^[a-z][a-z0-9_]*$`) is ignored. A name that is a tool name but does not decrypt a secret is kept, so a hand-edited future name still matches. |
| `entries.<name>.ask_each_time` | JSON `true` only. Anything else, including a missing key, is false. |
| `entries.<name>.mcp_use` | `"audit"`, `"enforce"`, or `"off"` for this entry only, instead of the top-level mode. Absent or JSON `null` follows the top-level mode. Any other value is `"enforce"` with a warning. An `"enforce"` here allows only what is listed. See [A mode for one entry](../guides/mcp-use.md#a-mode-for-one-entry). A human sets it with `psamvault policy mode` (psamvault 0.8.3 or later). |
| `export_paths` | A list of absolute file paths the export tools may write, besides the agent host's own file. One file each: a folder does not cover what is in it. `~` is the home directory. A file that is not listed is refused, or written with a `warning` when `mcp_use` is `audit` or `off`. A human adds one with `psamvault policy allow-path <file>` (psamvault 0.8.2 or later). |
| `run_with_credential.allow_shell` | JSON `true` lets commands use shell features such as a pipe or `&&`. Absent is false. Without it such a command is refused, whatever `mcp_use` is. A human sets it with `psamvault policy allow-shell on` (psamvault 0.8.2 or later). |

Entry lookup is the same rule as `allow_hosts`: the tool argument and the leaf after the last `/`, matched casefolded against trimmed keys. Several matches union their tool lists, and `ask_each_time` is true when any match is JSON `true`.

| `mcp_use` | Unlisted tool | Listed tool | `ask_each_time` |
|---|---|---|---|
| not set | `use_credential`, `browser_login` and `verify_api_key` are allowed, reason `starter`. The others are refused, reason `not-listed`. | Allowed. Reason `listed`. | Same as `"enforce"`. |
| `"audit"` | Allowed. Reason `not-listed`. Never asks. | Allowed. Reason `listed`. Never asks. | Stored, not consulted. |
| `"enforce"` | Refused. Reason `not-listed`. No ask. | Allowed. Reason `listed`. | Asked only when the use would be allowed and the flag is true. |
| `"off"` | Allowed. Reason `mcp-use-off`. The list is not consulted. Never asks. | Same. | Not consulted. |

When the key is absent, `get_version` includes this `notice` and other tool results do not. A missing file counts. So does a file that raises while it is being read, including a UTF-16 file saved by an editor. The mode, the notice, and the audit row then agree on `enforce`:

> mcp_use is not set, so only use_credential, browser_login and verify_api_key may use a secret; list another tool for one entry with `psamvault policy allow-tool <entry> <tool>`, or run `psamvault policy mcp-use audit` to allow every tool.

An explicit `"audit"`, `"enforce"`, or `"off"` sets `notice` to null. An unknown value is the default with a warning and no notice.

Tools that decrypt a secret are gated: `use_credential`, `run_with_credential`, `browser_login`, `export_key_to_mcp_config`, `export_key_to_env_file`, `verify_api_key`. Discovery tools are not gated and write no MCP-use row: `get_version`, `search_vault_tools`, `list_vault_sites`, `check_credential_exists`, `get_username_for_site`, `list_api_keys`, `scan_and_protect`.

`generate_and_store_password` is not gated. It creates a password and does not reveal a stored one, so `enforce` does not refuse it and `ask_each_time` is not consulted. It does append one row before the password is generated. The decision is `allow`. The reason is `not-listed` when the mode is `audit` or `enforce`, and `mcp-use-off` when the mode is `off`. `ask` is false. The row's `entry` is the site name. The password is not a field on the row.

The check runs at the start of the gated tool, before `get_vek()` and before the destination check. The destination check still needs the decrypted service identity, so it stays after an allow. A refusal never reads the VEK and never sends the secret.

Under `enforce` with `ask_each_time` true, the server asks with MCP elicitation (`session.elicit_form` in the installed MCP SDK, a boolean `allow` field, message `Allow <tool> to use <entry>?`). Yes keeps the allow. No is deny, reason `ask-declined`. No elicitation capability, a URL-only capability, an error, a timeout (300 seconds), or cancel is deny, reason `ask-unanswered`. `"audit"` and `"off"` do not ask, even when the flag is true. A denial is not asked back into an allow. Elicitation works on every supported protocol: up to `2025-11-25` the server sends a server-initiated form request; on `2026-07-28` it returns an `input_required` result and the client retries with the answer. Either way an answer other than yes is a refusal, and the audit `ask` bit is true once a prompt was requested (a client with no form capability gets `ask-unanswered` with `ask` false).

A refusal starts with `STOP` and tells the human the command. For an unlisted tool that command is `psamvault policy allow-tool <entry> <tool>`. The agent does not run it, does not edit `policy.json`, and does not switch tools to obtain the secret. A declined or unanswered ask does not offer another command that would let the same call through.

Human commands, all of them terminal-only when they write: `psamvault policy allow-tool`, `psamvault policy remove-tool`, `psamvault policy ask-each-time <entry> on|off`, `psamvault policy mcp-use [audit|enforce|off]`, `psamvault policy mode <mode> <entry>...`, `psamvault policy tools`. Granting a tool does not set `mcp_use`.

## Audit trail

Every gated call appends one row to `~/.psamvault/audit.jsonl` before decryption, whether the decision was allow or deny. Discovery calls do not, except `generate_and_store_password`, which appends one `allow` row before it generates the password. A write failure does not fail the tool. The password is never a field on the row.

The row is one compact JSON object per line (no space after `:` or `,`), UTF-8, file mode `0600`, directory mode `0700`. The directory mode is applied when the filesystem accepts `chmod`. A failure to change the directory mode does not drop the row and does not fail the tool. The file mode is applied after the append, and a failure of that `chmod` leaves the row in place. At 1,000,000 bytes the file is renamed to `audit.jsonl.1` (an existing `.1` is replaced). `command` is `mcp <tool>`, `caller` is `mcp`, `policy` is null, `signals` is `[]`, `tty` is false, and `reason` is one of `listed`, `not-listed`, `starter`, `mcp-use-off`, `ask-declined`, `ask-unanswered`. `ask` is true only when an `elicitation/create` request was sent. It is false when the client has no form elicitation or there is no session to send on, under `audit` and `off`, and when `enforce` refused the tool before a prompt. A prompt that was sent and then declined, cancelled, timed out, or answered with an empty form stays `ask` true. The decision is still `ask-unanswered` when no usable yes arrived, including when nothing was sent. The CLI's `McpPlan.ask` is the earlier flag, "should a prompt be attempted". This row records whether that attempt reached the client. The row has no field for a secret.

A `run_with_credential` row also has `program`, the name of the program without its folder or arguments, and `shell`, true when the command only works through a shell. The arguments are never recorded. A program name with characters outside `A-Z a-z 0-9 . _ + -`, or longer than 64, is null.

## Where vault state lives

The server itself stores **no credentials**. The psamvault CLI writes and owns this state, and the
server reads it. The server writes only the audit rows and its own file in `agents/`:

| Location | Holds |
|---|---|
| `~/.psamvault/config.env` | Non-sensitive configuration: `PSAMVAULT_API_URL`, log level. Written by `psamvault configure`. Plaintext, contains no secrets. |
| `~/.psamvault/session.json` | A **presence marker** only. A live session is confirmed by the keychain entry, not this file: the file holds `{}` after migration, and a mere file creation by another process cannot fake a session because the keychain entry must also exist. |
| OS keychain, service name `psamvault` | Every sensitive session value: `config.pepper`, `session.access_token`, `session.refresh_token`, `session.kdf_salt`, `session.vek`, `session.encrypted_vek`, `session.vek_iv`, and `session.auth_version`, the encryption version of the account. On macOS Keychain, Windows Credential Manager, or Linux Secret Service. |
| The psamvault backend | Encrypted vault entries and API key entries (encrypted blobs + IVs). The server decrypts them locally with the VEK; the plaintext never goes back to the backend. |
| `~/.psamvault/policy.json` | CLI policy file. This server reads `entries.<name>.allow_hosts` for extra destinations and `mcp_use` / `entries.<name>.allow_tools` / `ask_each_time` for which tools may use a secret. It does not write the file. See [Destination allow list](#destination-allow-list) and [MCP use policy](#mcp-use-policy). |
| `~/.psamvault/audit.jsonl` | One JSONL row per gated MCP use, allowed or denied, plus the CLI's own reveal and policy rows. Mode `0600`, rotated to `audit.jsonl.1` at 1,000,000 bytes. Never contains a secret. See [Audit trail](#audit-trail). |
| `~/.psamvault/agents/` | One small JSON file per running server, written by this server and read by the psamvault dashboard to list connected agents: the name the agent gave itself, versions, process id, start and last check-in times, and whether the vault can be opened. Updated every 30 seconds, mode `0600`, deleted after 30 days. No secret and no entry name. The name is not proof of who the agent is, and no permission depends on it. |

The VEK is the direct AES-256 key used to decrypt every vault entry. It is stored in the keychain
after being decrypted locally at login time by the psamvault CLI.
No key derivation happens in the MCP server.

An entry saved by psamvault 0.9 or later is encrypted together with the account, its kind and its id, with its
name and login URL sealed inside. This server checks all of that before it uses a secret. An entry from an
older version has no such protection until it is saved again.

Clearing the session (the CLI's logout) deletes all keychain entries and removes the presence marker.
When a required keychain value is missing, the server raises: `Session value '<key>' not found in
keychain. Run psamvault login in your terminal to restore your session.`

## Transport

**stdio is the transport.** Running `psamvault-mcp` with no arguments starts the MCP protocol loop on
stdin/stdout, which is the mode every host config above uses. The entry point's own usage text lists
only:

```
psamvault-mcp              Start MCP server on stdin/stdout (host-managed)
psamvault-mcp --version    Print version and exit
psamvault-mcp --help       Show this help and exit
```

> An HTTP/SSE mode (`psamvault-mcp --http --port 8433`, with `--host` defaulting to `127.0.0.1`, and an
> SSE endpoint at `http://127.0.0.1:8433/sse`) used to be documented in the README and in the usage
> skill. **It does not exist**: the entry point defines no `--http`, `--port` or `--host` flag — it
> accepts `--version`/`-V`, `--help`/`-h` and the maintenance subcommands only — and nothing in the
> package serves HTTP. Stdio is the only transport this server speaks, and the config
> above reflects that.

Because the server is a stdio process, a bare launch that appears to sit there is **not** a hang — it
is waiting for JSON-RPC on stdin. Use `--version` / `--help` for smoke tests.

## Maintenance subcommands

Three subcommands hang off the same entry point (they do not start the server):

```bash
psamvault-mcp compat       # server <-> skill version lockstep (--check, --apply, --apply --latest)
psamvault-mcp selfcheck    # which version is installed AND which one a new session gets
psamvault-mcp doctor       # diagnose PATH/entry-point and pipx drift (--fix to repair)
```

| Command | Purpose |
|---|---|
| `psamvault-mcp compat --check` | Report drift. Exit 0 in sync, 1 on drift. Advisory: a newer *published* release never changes this. An available update is news, not breakage. |
| `psamvault-mcp compat --apply` | Install the target release and bring the skill up to date. When `~/.psamvault/browser_sessions/` exists it also checks for a browser and downloads Playwright's Chromium if none starts; `--no-browser` skips that, and a failed download never fails the upgrade. Exit codes: **0** ok, **1** install failed, **2** refused (needs `--allow-breaking`), **3** the contract's release is not on PyPI yet (publish it, or use `--from-git`). |
| `psamvault-mcp compat --apply --latest` | Target the newest release published on PyPI — the only way **out** of an install that is already behind. Needs `--allow-breaking` when the target is newer than the install's contract or removes a tool. |
| `psamvault-mcp compat --sync-skill` | Skill-only update: install the clone's newest skill, MCP untouched. |
| `psamvault-mcp compat --apply --from-git` | Install the local repo (merged but not yet released). `--pull` stashes local changes, pulls `--ff-only origin main`, and restores first. |
| `psamvault-mcp compat --check --json` | Machine-readable report. `--no-index` skips the PyPI probe entirely. |
| `psamvault-mcp selfcheck` | Installed vs what a **new session** actually serves. Exit 1 on mismatch — the only way to catch a stale long-lived session. |
| `psamvault-mcp doctor` | Why an install looks broken: entry points pipx never linked, pipx records that disagree with reality, processes holding the venv, and which browser `browser_login` can start (probed headless). `--install-browser` downloads Playwright's Chromium. `--fix` repairs installation drift — a stale **record** is corrected in place, so sessions can stay up, while relinking entry points still needs a free venv. |

Both subcommands are subcommands of the server's own entry point on purpose, so they need no separate
install and no venv path. On Windows the shim is `psamvault-mcp.exe`. The pre-0.5.3 standalone
`psamvault-compat` console script was **removed** in 0.5.3, because `pipx` never linked it onto `PATH`
— it answered `command not found`.

### Upgrade safety (`--apply`)

The same model as the psamvault CLI's upgrade path: **local work is never lost, and a failed upgrade is
never left installed.**

| Step | What it does |
|---|---|
| Snapshot | Copies the installed skill aside (`backups/backup-<stamp>/`, keeps the newest 5) before overwriting it. |
| `--pull` | Stashes uncommitted work (untracked included), `git pull --ff-only origin main`, then restores it. A failed pull restores immediately and stops; a *conflicting* restore leaves the work parked in a labelled stash and prints the recovery commands. |
| Repo report | `--from-git` prints branch, HEAD, dirtiness and position vs `origin/main` (fetched, or marked "as of the last fetch"), and warns when the venv is an editable/source install that a released wheel would detach. |
| Smoke test | Imports the freshly installed server in a **fresh** interpreter from a neutral cwd — so the repo tree cannot masquerade as the install — and reports its version + tool count. |
| Rollback | If the install fails or the smoke test fails, the previously installed release is put back automatically. |

A release marked **breaking** is never applied without `--allow-breaking` — a silently disappearing
tool is exactly the change a human should see. And the installed server wins: the skill is pulled to
match it, never the reverse, and never rolled back.

## Version lockstep and `compatibility.json`

The server and its usage skill are a **pinned pair**, and the pairing ships *inside the wheel* as
`mcp_server/compatibility.json`. Each release entry records:

| Field | Meaning |
|---|---|
| `mcp` | The release version. |
| `skill` | The skill version that documents it — a **floor**, not a pin (see below). |
| `breaking` | Whether the release is breaking. |
| `added` / `removed` | Tools added and removed in that release. |
| `notes` | A one-line summary of the release. |
| `tools` | The release's tool **fingerprint** — the sorted list of tool names. |

The newest entry in the contract is **0.9.3** (skill floor 1.9.1). The 14 tools are the
same. `compat --sync-skill` finds the skill in its new folder. The
skill floor stays 1.9.1 for these releases: it records the minimum, not the current skill. The private
skill (1.13.0) and the public usage skill in this repository (1.11.0) both document
`generate_and_store_password`. Older entries are kept, so an
install can be told what it is missing without reaching the network. The contract's own schema, skill repo/path, and
`installed_path` (`skills/psam-custom/psamvault-mcp/SKILL.md` under `HERMES_HOME`) head the file.

**The recorded skill version is a floor, not a pin.** Each release says the *minimum* skill version
that documents it, and any skill at or above that floor is healthy:

| State | Meaning |
|---|---|
| skill ≥ floor | fine — the skill may legitimately move **ahead** of the MCP |
| skill < floor | drift — the skill is older than the server it documents; `--sync-skill` repairs it when a local checkout exists |
| skill missing | not drift — the Hermes skill is optional. Public procedures are in [docs/skills/](../skills/README.md). `doctor` and `compat --check` exit 0 for this on an otherwise healthy install |

### The compatibility block returned by `get_version`

`get_version` reports the pairing inline, so an agent can self-check without extra tooling:
`paired_skill_version`, `effective_release`, `newest_release`, `newest_release_skill_version`,
`tool_surface_matches_newest`, `breaking_pending`, `expected_tool_count`, and `check_command`.

The version label alone is not decisive: a git or pre-release install can carry an older label while
already exposing the newest tool surface, so the block compares the **tool fingerprint** before
deciding which contract release the install is treated as. That is also why a tool count cannot
substitute for the check — v0.5.0 removed one tool and added another, leaving the count at 13.

The contract is enforced in both directions:

- `tests/test_compat.py` fails when the newest contract entry disagrees with the code's actual tool
  surface, so a release that forgets to record itself cannot ship quietly.
- `scripts/docs-sync-check.py` is the release-time **docs gate**: it fails when any tracked doc still
  names a tool the code dropped, claims a stale tool count, omits a tool, or disagrees with the
  contract.

## See also

- [Installation](./../installation.md) — host wiring and upgrading.
- [Tool reference](./tools.md) — the 14 tools.
- [MCP install & connect](./../troubleshooting/MCP-INSTALL-AND-CONNECT.md) — the repair playbook.
- [PYTHONPATH conflict](./../troubleshooting/PYTHONPATH-CONFLICT.md) — import contamination.
