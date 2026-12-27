---
title: MCP install and connect
description: Install psamvault-mcp and wire it into an MCP host, with the repair playbook.
order: 100
---

# MCP Install & Connect: Agent Playbook

**Audience:** AI agents (and humans) installing or repairing **psamvault-mcp** for any MCP host  
(Grok Build, Hermes, Goose, Claude Desktop, Cursor, Cline, etc.)

**Package:** `psamvault-mcp` (PyPI)  
**Related:** [PYTHONPATH-CONFLICT.md](./PYTHONPATH-CONFLICT.md) for Hermes + global `PYTHONPATH` issues

---

## Goal

A healthy setup means **all** of the following:

1. A working `psamvault-mcp` binary (prefer **pipx**, not system `pip`)
2. MCP client config points at that binary (prefer **absolute path**)
3. User is logged in: `psamvault login`
4. Host has **restarted / reloaded MCP** after config changes
5. Agent can call `get_version` or `list_vault_sites` successfully

---

## Mandatory agent rules while installing

| Do | Don't |
|----|--------|
| Install with **`pipx install psamvault-mcp`** | `pip install` into system Python (fragile deps, PATH collisions) |
| Put the **absolute path** to the pipx binary in MCP config | Rely on bare `psamvault-mcp` if multiple copies exist on PATH |
| Verify with a **host doctor / restart**, then `get_version` | Assume config file edits alone reload tools mid-session |
| Tell the user to run **`psamvault login`** if vault tools fail auth | Run `psamvault get` / read `~/.psamvault/` to “test” secrets |
| Clear **`PYTHONPATH`** for the MCP subprocess if contaminated | Ignore `ModuleNotFoundError: pydantic` / `pydantic_core` without checking env |

---

## Recommended install (all platforms)

### 1. Prerequisites

```bash
# CLI vault (separate package)
pipx install psamvault
psamvault configure
psamvault login

# MCP server
pipx install psamvault-mcp

# Browser for browser_login. `playwright` is NOT on PATH after pipx install.
# Ask pipx for the venv. Current defaults: Linux ~/.local/share/pipx,
# macOS ~/Library/Application Support/pipx, Windows %LOCALAPPDATA%\pipx\pipx.
# Legacy, only if that directory already exists: ~/.local/pipx or %USERPROFILE%\pipx.
VENVS="$(pipx environment --value PIPX_LOCAL_VENVS)"
"$VENVS/psamvault-mcp/bin/python" -m playwright install chromium   # Linux / macOS
# Windows PowerShell:
#   $venvs = (pipx environment --value PIPX_LOCAL_VENVS).Trim()
#   & "$venvs\psamvault-mcp\Scripts\python.exe" -m playwright install chromium
```

**Upgrading an existing install (0.4.4 → 0.4.5+): never install the wheel with `--no-deps`.**

0.4.5 adds a runtime dependency, `ruamel-yaml>=0.19.1`. If the new wheel is installed into an existing uv-managed pipx venv without deps (e.g. `uv pip install --no-deps ...whl` because that venv has no pip), the dep is skipped and the server crashes at import — `ModuleNotFoundError: No module named 'ruamel'` — so the host discovers **zero** psamvault tools. Symptoms: `psamvault-mcp --version` tracebacks; MCP tools absent from new agent sessions.

Fix — reinstall the wheel **with** deps against the venv's own Python (path varies by OS/pipx home):

```bash
# Linux / macOS
uv pip install --python "$(pipx environment --value PIPX_LOCAL_VENVS)/psamvault-mcp/bin/python" \
  --force-reinstall dist/psamvault_mcp-0.4.5-py3-none-any.whl
```

```powershell
# Windows
$py = "$((pipx environment --value PIPX_LOCAL_VENVS).Trim())\psamvault-mcp\Scripts\python.exe"
uv pip install --python $py --force-reinstall dist/psamvault_mcp-0.4.5-py3-none-any.whl
```

Or, where pip is available, a plain `pipx reinstall psamvault-mcp` / fresh `pipx install psamvault-mcp` also restores the dep. Verify afterwards: `psamvault-mcp --version` prints `0.4.5` and exits cleanly (no traceback), then restart the agent host session.

### 2. Resolve the real binary path

```bash
# Prefer the pipx-managed binary under the user local bin dir
# Linux/macOS:
which -a psamvault-mcp
ls -la ~/.local/bin/psamvault-mcp

# Windows (PowerShell):
where.exe psamvault-mcp
Get-Command psamvault-mcp -All | Format-Table Source
Test-Path "$env:USERPROFILE\.local\bin\psamvault-mcp.exe"
```

**If more than one path appears**, always configure the one under:

| OS | Typical good path |
|----|-------------------|
| Windows | `%USERPROFILE%\.local\bin\psamvault-mcp.exe` |
| Linux/macOS | `~/.local/bin/psamvault-mcp` |

Avoid bare names that resolve to `...\Python3xx\Scripts\psamvault-mcp.exe` (global pip install) when a pipx copy exists.

### 3. Verify the binary without hanging the agent

`psamvault-mcp` is a **stdio MCP server**. Running it with no flags starts the protocol loop and waits on stdin — that can look like a hang.

```bash
# Safe checks (print and exit — do not leave the process running):
psamvault-mcp --version
psamvault-mcp --help
```

Do **not** use a long-running bare `psamvault-mcp` invocation as a “smoke test” inside an agent shell unless you are ready to kill the process.

### 4. Configure the MCP host with absolute path + clean env

**JSON-style clients** (Claude Desktop, many Cursor/`.mcp.json` setups):

```json
{
  "mcpServers": {
    "psamvault": {
      "command": "C:\\Users\\YOU\\.local\\bin\\psamvault-mcp.exe",
      "args": [],
      "env": {
        "PYTHONPATH": ""
      }
    }
  }
}
```

**Grok Build** (`~/.grok/config.toml`):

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

**Hermes** (`~/.hermes/config.yaml`):

```yaml
mcp_servers:
  psamvault:
    command: C:\Users\YOU\.local\bin\psamvault-mcp.exe
    enabled: true
    env:
      PYTHONPATH: ""
```

Linux/macOS: use `/home/YOU/.local/bin/psamvault-mcp` (no `.exe`).

Setting `PYTHONPATH: ""` prevents another app’s venv (e.g. Hermes) from contaminating imports. See [PYTHONPATH-CONFLICT.md](./PYTHONPATH-CONFLICT.md).

On Linux that same minimal environment (what the Python and TypeScript MCP SDKs pass through) does
not include `DBUS_SESSION_BUS_ADDRESS`, which is the only variable Secret Service's client library
reads. The server adopts `/run/user/<uid>/bus` when the socket exists and belongs to this user.
When it does not (a container, a different user namespace), add the real values to `env` — see
[OS keyring](../reference/configuration.md#os-keyring). macOS and Windows need no extra variable.
A missing keyring does not crash `--version` / `--help`; vault tools return an `✗ … — …` error and
the server does not store secrets in a file instead.

### 5. Reload the host session

Editing config **does not** always inject tools into an already-running agent session.

| Host | How to reload |
|------|----------------|
| Grok Build | Restart the session, or open `/mcps` and press `r` |
| Hermes | Restart/reload gateway or session |
| Claude Desktop | Fully quit and reopen |
| Goose | Reload extensions / restart session |
| OpenCode | Deactivate and activate psamvault in the MCP list, or start a new session |

Then verify:

1. Host reports the server **healthy** / tools discovered (14 tools)
2. Call `get_version`
3. Call `list_vault_sites` (needs `psamvault login`)

---

## Failure modes agents actually hit

### A. Config points to a missing executable

**Symptom:** Host doctor: `command not found` for `...\psamvault-mcp.exe`

**Cause:** Config was written for a path that was never installed, or a broken pipx install left no shim.

**Fix:**

```bash
pipx uninstall psamvault-mcp   # if metadata is corrupt, also delete the venv dir
pipx install psamvault-mcp
# Confirm the path in config matches the real file
```

### B. Corrupt / legacy pipx metadata

**Symptom:**

```text
package psamvault-mcp has missing internal pipx metadata
Not upgrading psamvault-mcp. It has missing internal pipx metadata.
```

or uninstall crashes (`pyvenv.cfg` missing, JSON decode errors).

**Fix (Windows example):**

```powershell
pipx uninstall psamvault-mcp
# If uninstall fails, remove the broken venv manually:
# Legacy pipx only. Current pipx: (pipx environment --value PIPX_LOCAL_VENVS)
Remove-Item -Recurse -Force "$env:USERPROFILE\pipx\venvs\psamvault-mcp" -ErrorAction SilentlyContinue
pipx install psamvault-mcp
pipx list   # should show a healthy package version
```

### C. PATH shadowing — broken system install wins

**Symptom:**

```text
ModuleNotFoundError: No module named 'pydantic'
# or
ModuleNotFoundError: No module named 'pydantic_core._pydantic_core'
```

when running the first `psamvault-mcp` on PATH, while a pipx install also exists.

**Cause:** Global install under e.g. `C:\Python314\Scripts\psamvault-mcp.exe` is incomplete or contaminated; it appears **before** `~\.local\bin` on PATH.

**Fix:**

1. Configure MCP with the **absolute pipx path** (do not rely on PATH order).
2. Optionally remove the broken global package:
   ```bash
   python -m pip uninstall psamvault-mcp
   ```
3. If errors mention `pydantic_core` and Hermes is installed, clear `PYTHONPATH` (section above + [PYTHONPATH-CONFLICT.md](./PYTHONPATH-CONFLICT.md)).

### D. Vault session expired / not logged in

**Symptom:** MCP server starts and tools appear, but vault calls fail with session timeout / not logged in. CLI:

```text
Session timed out after inactivity.
 -> Run  psamvault list  to refresh your session, then try again.
```

**Fix (user interactive — agents cannot supply the password):**

```bash
psamvault login
# or sometimes:
psamvault list
psamvault whoami
```

Tell the user to run this in their terminal, then retry the MCP tool.

### E. Tools missing in the current chat after a successful install

**Symptom:** `grok mcp doctor psamvault` (or host equivalent) is healthy, but the agent’s tool list has no `psamvault__*` tools.

**Cause:** MCP servers are usually attached at **session start**. Mid-session config fixes are invisible until reload.

**Fix:** Restart the agent session / refresh MCP list, then call `get_version`.

### F. Agent treats bare `psamvault-mcp` as a hang

**Symptom:** Shell tool times out after launching `psamvault-mcp` with no args.

**Cause:** Process is correctly waiting for MCP stdio JSON-RPC.

**Fix:** Use `--version` / `--help` for smoke tests. Let the **MCP host** spawn the process for real use.

### G. pipx records a version that is not installed (stale record)

**Symptom:** `pipx list` reports an older version than the code that actually runs, and `doctor` marks
the record:

```text
  pipx records     : 0.4.4   [stale]
```

Nothing is broken — which is why this can sit there for weeks.

**Cause:** pipx writes the version into its own `pipx_metadata.json` when *pipx* performs the install.
An upgrade that writes into the existing venv instead of recreating it — the normal
`uv pip install --python <pipx venv python> …` path — leaves that note behind. The venv holds the
right code; only the note beside it is wrong.

**Fix:**

```bash
psamvault-mcp doctor --fix
```

When the stale record is the only drift, it is corrected **in place** (**0.5.4 and later**): no venv
recreation, so it works with sessions live and MCP servers running — and the venv is nearly always held,
which is why this used to be effectively unfixable. On 0.5.3 and earlier `--fix` refuses while the venv
is held, so every session **and** the desktop app has to be stopped before it will touch anything. Only the `package_version` value in pipx's JSON is rewritten; the original
is kept once as `pipx_metadata.json.bak-<date>`, and if pipx's file stops looking the way it expects it
reports rather than guessing. Then confirm:

```bash
psamvault-mcp doctor     # the stale finding is gone
pipx list                # shows the version that is really installed
```

**When `--fix` will not repair in place (by design):** if entry points also need relinking (`missing` /
`stale` links on PATH, or a failed fresh import). Relinking means pipx recreating the venv, so `--fix`
still refuses while the venv is held, and names every holder:

```bash
psamvault-mcp doctor --json    # .venv_holders lists each holder's pid and image name
```

Stop the gateways and quit the desktop app — each open session owns an MCP server, and the app respawns
one after you kill it — then run `--fix` again. (**0.5.4 and later** counts the holders correctly; on
0.5.3 and earlier `doctor` also counted its own launcher shim, so a genuinely idle venv could read as
held and `--fix` refused on every machine. If that is what you are seeing, upgrade rather than killing
more processes.)

**Not for:** changing which version is installed. The record is bookkeeping, not code. To move versions,
use the upgrade path (`compat --apply`, or an install from the index).

### H. `--version` used to traceback, or a vault tool says the keyring is unreachable

**Symptom:** `psamvault-mcp --version` or `--help` printed a `NoKeyringError` traceback, or a vault
tool returns a line starting with `✗` about the OS keyring. `compat --apply` then rolled a good
upgrade back, because its smoke import hit the same crash.

**Cause:** the server used to touch the OS keyring while importing, before it looked at the flags.
On Linux the Secret Service client (jeepney) reads **only** `DBUS_SESSION_BUS_ADDRESS`. The Python
and TypeScript MCP SDKs do not pass that variable, so `env: {PYTHONPATH: ""}` hid a working keyring.

**Fix:** `--version`, `--help`, and `selfcheck` no longer touch the keyring. The server still
starts. On Linux it adopts `/run/user/<uid>/bus` when that socket exists and is owned by this user.
When the socket is not visible, put the real bus address in the host `env` — see
[OS keyring](../reference/configuration.md#os-keyring). A vault tool that cannot reach a keyring
returns `✗ <what failed> — <what to do next>` (locked keyring, unset bus, or a bus that does not
answer). It does not store the secret in a file. This server does not read `PSAMVAULT_VEK` or
`PSAMVAULT_TOKEN`.

For `use_credential`, `run_with_credential`, `browser_login`, `export_key_to_mcp_config`,
`export_key_to_env_file`, and `verify_api_key`, that `✗` line is what you get when the MCP-use
policy has already allowed the call and the keyring then cannot be read. Unlock the keyring and
call the tool again. Do not run `psamvault login` for a locked keyring unless the text says the
session is missing. A result that starts with `STOP` was decided before the keyring was read.
Unlocking the keyring does not turn that refusal into an allow.

`doctor` and `compat --check` exit 0 on a fresh install that has no Hermes usage skill. That skill
is optional. A skill file that is present but below the floor is still drift. `--sync-skill` only
works from a local checkout you already have; without one it points at
[docs/skills/](../skills/README.md) in this repository.

### I. `get_version` still shows the old version after an upgrade

**Symptom:** The upgrade worked, and `get_version` in an open session reports the old `version`. From 0.7.1 it
also returns `installed_version` and `restart_required: true`.

**Cause:** The host starts the server once per session. An upgrade replaces the files, not the running process.

**Fix:** Start a new agent session, or turn the psamvault MCP server off and on in the host (see the table in
step 5). An agent should tell the user this and not stop the process itself.

---

## Agent decision tree (copy this)

```
User wants psamvault MCP connected
│
├─ Is the host already listing healthy psamvault tools?
│    YES → get_version → list_vault_sites
│           ├─ works → done
│           └─ auth error → ask user: psamvault login
│
└─ NO → install/repair path:
     1. pipx install psamvault-mcp  (force clean reinstall if metadata broken)
     2. Resolve absolute path to pipx binary (ignore broken system Scripts copy)
     3. Write host config with that absolute path + PYTHONPATH=""
        On Linux the server adopts /run/user/<uid>/bus when that socket is this user's.
        If it is not visible, also pass DBUS_SESSION_BUS_ADDRESS (see OS keyring).
     4. Ask user to reload/restart host MCP
     5. Verify doctor/handshake + get_version
     6. If tools fail auth → psamvault login
```

---

## Quick host verification commands

**Grok Build:**

```bash
grok mcp doctor psamvault
# Expect: command found, handshake OK, 14 tools discovered
```

**Any host after connect:**

- `get_version` → version string (no login required)
- `search_vault_tools("")` → tool list
- `list_vault_sites` → needs active vault session

---

## Security reminder (install does not change this)

Even while debugging installs:

- Never run `psamvault get` / `pv get` / `psamvault export` to “verify” keys
- Never read vault files under `~/.psamvault/` for secret values
- Never print API keys into the chat
- Use only MCP tools once the server is connected

---

## See also

- [PYTHONPATH-CONFLICT.md](./PYTHONPATH-CONFLICT.md) — Hermes global `PYTHONPATH` breaking pipx imports
- [README.md](../../README.md) — installation and client config examples
- [AGENTS.md](../../AGENTS.md) — agent security rules and tool workflows
