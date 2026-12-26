"""The commands a human runs to allow or block something, ready to hand over.

An agent cannot change the policy itself: the psamvault CLI refuses it. So when
the user asks to allow, block or restrict something, the agent's answer is one
of these commands with the names filled in. The server instructions and
``search_vault_tools`` carry this text, because those are what an agent sees.

The names must match ``psamvault policy`` in the CLI.
"""
from __future__ import annotations

#: (what the user wants, the command), grouped as the CLI's own help is.
COMMANDS: tuple[tuple[str, str], ...] = (
    ("let one tool use an entry", "psamvault policy allow-tool <entry> <tool>"),
    ("take a tool off an entry's list", "psamvault policy remove-tool <entry> <tool>"),
    ("ask in chat before each use (needs enforce)", "psamvault policy ask-each-time <entry> on|off"),
    ("let an entry's secret go to a host", "psamvault policy allow-host <entry> <host>"),
    ("take a host off an entry's list", "psamvault policy remove-host <entry> <host>"),
    ("let the export tools write a file", "psamvault policy allow-path <file>"),
    ("take a file off that list", "psamvault policy remove-path <file>"),
    ("let commands use pipes, && and redirects, for every entry", "psamvault policy allow-shell on|off"),
    ("block unlisted tools for 1 to 3 entries", "psamvault policy mode enforce <entry>..."),
    ("let an entry follow the whole vault's mode again", "psamvault policy mode inherit <entry>..."),
    ("block unlisted tools for the whole vault", "psamvault policy mcp-use enforce"),
    ("allow every tool and record each use", "psamvault policy mcp-use audit"),
    ("see the lists and the mode", "psamvault policy tools"),
    ("see the hosts, or the files", "psamvault policy hosts, psamvault policy paths"),
)

RULES = (
    "When the user asks to allow, block or restrict something, reply with the exact command from this list, "
    "one per line, with the real entry, tool, host or file filled in and quoted if it has a space. "
    "Where the list shows a choice such as on|off, write the one that fits. "
    "The user runs it in their own terminal. Do not run it, and do not edit policy.json. "
    "To block a tool for one entry, give `psamvault policy mode enforce <entry>`, "
    "and `remove-tool` as well if the tool is on that entry's list: "
    "remove-tool on its own blocks nothing in audit mode. "
    "enforce blocks every tool that is not listed, so also give an allow-tool command for each tool the entry should keep. "
    "`mode` needs psamvault 0.8.3 or later, `allow-path` and `allow-shell` 0.8.2 or later. "
    "Do not make up other policy commands."
)

#: A search for one of these is about access, not about a tool.
SEARCH_WORDS = (
    "access", "allow", "block", "deny", "enforce", "forbid", "grant", "host", "mode",
    "permission", "permit", "policy", "refus", "restrict", "revoke", "stop",
)


def as_text() -> str:
    """The rules, then one line for each command."""
    return RULES + "\n" + "\n".join(f"- {goal}: {command}" for goal, command in COMMANDS)


def matches(query: str) -> bool:
    return any(word in query.lower() for word in SEARCH_WORDS)
