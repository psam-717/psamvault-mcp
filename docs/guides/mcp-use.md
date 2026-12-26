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
| not set | `use_credential`, `browser_login` and `verify_api_key`: allowed, reason `starter`. The others: refused, reason `not-listed` | Allowed, reason `listed` | Only when `ask_each_time` is true |
| `enforce` | Refused, reason `not-listed` | Allowed, reason `listed` | Only when `ask_each_time` is true |
| `audit` | Allowed, reason `not-listed` | Allowed, reason `listed` | Never, even if `ask_each_time` is true |
| `off` | Allowed, reason `mcp-use-off` | Allowed, same reason | Never |

The first row is what a new install gets. Those three tools send a secret only to a host that is
checked. The other three hand it to a program or a file, so a human lists them per entry. It also
applies when the key is JSON `null` or not one of the three modes, and when the file is missing,
unreadable, not UTF-8, or not a JSON object. Nothing in a broken file applies, so a refusal says that the
file was not read. `get_version` shows which tools are allowed when the key is absent.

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

### A mode for one entry

`entries.<name>.mcp_use` in `policy.json` replaces the mode for that entry, so the vault can stay on
`audit` while a few keys refuse what nobody listed. A human sets it for 1 to 3 entries at a time
(psamvault 0.8.3 or later):

```
psamvault policy mode enforce ledger-key pypi
psamvault policy mode inherit ledger-key
```

It covers tools, `ask_each_time`, hosts and export files. `enforce` on an entry allows only its own list,
without the three tools an unset mode allows. An unknown value counts as `enforce`, with a warning.

The entry's own name wins over a policy key that is only its leaf. When a tool is called with a bare
`KEY`, a mode on `project/.env/KEY` counts only if it is `enforce`: leaving the project out does not get
around it, and does not loosen anything. To use a key whose own mode is looser, pass its full name.

## What else is refused, and how to allow it

| The call | What a human runs to allow it | With `mcp_use` `audit` or `off` |
|---|---|---|
| Uses `run_with_credential`, `export_key_to_env_file` or `export_key_to_mcp_config` on an entry that does not list it | `psamvault policy allow-tool <entry> <tool>` | Allowed |
| Sends a secret to a host it does not belong to | `psamvault policy allow-host <entry> <host>` | Allowed with a `warning` |
| Exports a key to a file the agent chose (`env_path`, `config_path`) | `psamvault policy allow-path <file>` | Allowed with a `warning` |
| Runs a command that needs a shell: a pipe, `&&`, `;`, a redirect, `$(...)`, `sh -c`, or a variable the call does not set | `psamvault policy allow-shell on`, for every entry | Still refused |

The host rule covers `use_credential`, URLs in a `run_with_credential` command, a host given to `curl`,
`wget`, HTTPie or netcat without `http(s)://`, the `verify_url` of the verify and export tools, and the
`url` of `export_key_to_mcp_config` unless it is on this machine. An internal address is refused in every
mode.

### Upgrading from 0.5.x or 0.6.0

Everything in the table used to be allowed. 0.6.0 adds a `warning` to each such call, so running it for a
while shows what your agents need. To keep the old behaviour, run `psamvault policy mcp-use audit`, and
`psamvault policy allow-shell on` if your agents chain commands. `allow-path` and `allow-shell` need
psamvault 0.8.2 or later.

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

### Every command, by what you want

Ask your agent to allow or block something, and it should answer with one of these, filled in and ready to
paste. It cannot run them for you. The server gives it this list in its instructions, and
`search_vault_tools("allow")` returns it.

| To | Run |
|---|---|
| Let one tool use an entry | `psamvault policy allow-tool <entry> <tool>` |
| Take a tool off an entry's list | `psamvault policy remove-tool <entry> <tool>` |
| Ask in chat before each use (needs enforce) | `psamvault policy ask-each-time <entry> on\|off` |
| Let an entry's secret go to a host | `psamvault policy allow-host <entry> <host>` |
| Take a host off an entry's list | `psamvault policy remove-host <entry> <host>` |
| Let the export tools write a file | `psamvault policy allow-path <file>` |
| Take a file off that list | `psamvault policy remove-path <file>` |
| Let commands use pipes, && and redirects, for every entry | `psamvault policy allow-shell on\|off` |
| Block unlisted tools for 1 to 3 entries | `psamvault policy mode enforce <entry>...` |
| Let an entry follow the whole vault's mode again | `psamvault policy mode inherit <entry>...` |
| Block unlisted tools for the whole vault | `psamvault policy mcp-use enforce` |
| Allow every tool and record each use | `psamvault policy mcp-use audit` |
| See the lists and the mode | `psamvault policy tools` |
| See the hosts, or the files | `psamvault policy hosts`, `psamvault policy paths` |

To block a tool for one entry, run `psamvault policy mode enforce <entry>`, and `remove-tool` as well if the
tool is on that entry's list. `remove-tool` on its own blocks nothing in `audit` mode. `enforce` blocks every
tool that is not listed, so list the ones the entry should keep.

`psamvault policy mcp-use` with no mode prints the current mode, or what an unset one means. Granting a tool does not change `mcp_use`. `allow_hosts` answers a
different question: where a secret may be sent, after this check has allowed the tool to use it. The
mode decides what a host outside that list does. It is refused, unless the mode is `audit` or `off`: those let the call
through and add a `warning` to the result with the `psamvault policy allow-host` command to run.

Every gated call appends one row to `~/.psamvault/audit.jsonl` before decryption. The shape is in
[Configuration](../reference/configuration.md#audit-trail). A failure to write the row does not fail
the tool.
