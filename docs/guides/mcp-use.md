---
title: MCP use policy
description: When a tool may use a stored secret, when the server asks, and what a refusal tells the human to run.
order: 45
---

# MCP use policy

`use_credential`, `run_with_credential`, `browser_login`, `export_key_to_mcp_config`,
`export_key_to_env_file`, and `verify_api_key` decrypt a stored secret. Before that decryption, and
before the destination check, the server reads `~/.psamvault/policy.json`.

Discovery tools do not decrypt for this check and are not gated. That includes `get_version`,
`search_vault_tools`, `list_vault_sites`, `check_credential_exists`, `get_username_for_site`,
`list_api_keys`, and `scan_and_protect`. They write no MCP-use audit row. `list_api_keys` does open each
API key entry on this machine to read its note, and never returns the key.

`generate_and_store_password` is not gated either. It does not reveal a stored secret, so `enforce`
does not refuse it and the server does not ask. It does write one audit row, decision `allow`,
before the password exists. The password is not on that row.

## When each mode applies

| `mcp_use` | Unlisted tool | Listed tool | Ask |
|---|---|---|---|
| `audit` | Allowed, reason `not-listed` | Allowed, reason `listed` | Never, even if `ask_each_time` is true |
| `enforce` | Refused, reason `not-listed` | Allowed, reason `listed` | Only when `ask_each_time` is true |
| `off` | Allowed, reason `mcp-use-off` | Allowed, same reason | Never |

`audit` is the mode when the key is absent, when it is JSON `null`, when the value is not one of the
three modes, and when the file is missing, unreadable, not UTF-8, or not a JSON object. A broken
file is not treated as `enforce`. `get_version` and the audit row use that same `audit` mode, and
the absent-key notice is shown from `get_version`. An explicit `"audit"` does not carry the notice.
A missing key does, and `get_version` is where that sentence is shown.

After an allow, a locked or unreachable OS keyring returns the `✗` keyring message. Unlock it and
retry. A `STOP` refusal is decided before that read, so unlocking the keyring does not allow the call.

`ask_each_time` is true only for JSON `true`. The server asks with MCP form elicitation: "Allow
\<tool\> to use \<entry\>?". Yes keeps the allow. No is `ask-declined`. If the host has no form
elicitation, or the prompt errors, times out, or is cancelled, the use is `ask-unanswered`. The
server does not turn a denial into an allow by asking.

On protocol versions up to `2025-11-25` the server asks with a server-initiated MCP form request
(`elicitation/create`). On `2026-07-28` connections, where that back-channel does not exist, it returns
the same question as an MCP `input_required` result and the client retries the tool call with the
answer; no answer, cancel, decline, or anything other than yes is a refusal (`ask-unanswered` or
`ask-declined`) and the audit row records `ask: true`. A client that cannot show a form gets
`ask-unanswered` with `ask: false`.

## What 0.7.0 will refuse

This release refuses nothing new. It adds a `warning` to the result of a call that 0.7.0 will refuse, so
you can allow what your agents use first. Tell the user what it says.

| What the call does | Why it changes | What keeps it working |
|---|---|---|
| Uses `run_with_credential`, `export_key_to_env_file` or `export_key_to_mcp_config` on an entry that does not list it, with `mcp_use` not set | 0.7.0 treats a missing `mcp_use` as `enforce`, and allows only `use_credential`, `browser_login` and `verify_api_key` without a list | `psamvault policy allow-tool <entry> <tool>` |
| Sends a secret to a host it does not belong to, with `mcp_use` not set | `enforce` refuses unknown hosts | `psamvault policy allow-host <entry> <host>` |
| Runs a command that needs a shell: a pipe, `&&`, `;`, a redirect, `$(...)`, `sh -c`, or a variable the call does not set | 0.7.0 starts the program directly | Write it without the shell, or `psamvault policy allow-shell on` |
| Exports a key to a file the agent chose (`env_path`, `config_path`) | A key belongs in the agent host's own file, or in one a human listed | `psamvault policy allow-path <file>` |

`psamvault policy mcp-use audit` keeps today's behaviour for tools, hosts and files. It does not turn the
shell back on; `allow-shell` does. `allow-path` and `allow-shell` need psamvault 0.8.2 or later.

A glob (`dist/*`), a leading `~`, a `NAME=value` prefix and `$NAME` for a variable the call sets are not
shell features here. They work the same in 0.7.0.

Three more places are compared with the entry's hosts from this release on: a host given to `curl`, `wget`,
HTTPie or netcat without `http(s)://`, the `verify_url` of the verify and export tools, and the `url` of
`export_key_to_mcp_config` unless it is on this machine.

## What a refusal looks like

The result starts with `STOP`. For a tool that is not listed, it names
`psamvault policy allow-tool <entry> <tool>`. That command is for a human at a terminal. The agent
stops. It does not edit `policy.json`, it does not run `psamvault`, and it does not call another
tool to get the secret.

A no, or a prompt that did not complete, also says `STOP` and does not offer a second command that
would let the same call through.

## What a human runs

```
psamvault policy tools
psamvault policy allow-tool ledger-key use_credential
psamvault policy ask-each-time ledger-key on
psamvault policy mcp-use enforce
```

`psamvault policy mcp-use` with no mode prints the current mode, and the planned-flip sentence when
the key is absent. Granting a tool does not change `mcp_use`. `allow_hosts` answers a
different question: where a secret may be sent, after this check has allowed the tool to use it. The
mode decides what a host outside that list does. `enforce` refuses it. `audit` and `off` let the call
through and add a `warning` to the result with the `psamvault policy allow-host` command to run, so
allow the hosts your agents use before you turn `enforce` on.

Every gated call appends one row to `~/.psamvault/audit.jsonl` before decryption. The shape is in
[Configuration](../reference/configuration.md#audit-trail). A failure to write the row does not fail
the tool.
