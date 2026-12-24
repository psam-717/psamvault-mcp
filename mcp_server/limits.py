"""Rules a call can break before any secret is read or sent, and how to fix each one.

* A command that needs a shell is refused unless a human turned ``allow_shell`` on.
* An export to a file the agent chose is refused unless a human listed the file.
* A network command must say which public host it contacts.

Which tool may use a secret is :mod:`mcp_server.mcp_gate`, and which host may
receive one is :mod:`mcp_server.egress`. 0.6.0 warned about everything here.
"""

from __future__ import annotations

import os
import shlex
from pathlib import Path

from mcp_server import command_line, mcp_use, policy

# The psamvault release that has allow-path and allow-shell.
CLI_NEEDED = "0.8.2"


def refuses(loaded: policy.Policy) -> bool:
    """True when something nobody listed is refused. False makes it a warning."""
    return loaded.mcp_use == mcp_use.MODE_ENFORCE


def shell(loaded: policy.Policy, parsed: command_line.Parsed) -> str | None:
    """Why this command cannot run without a shell. None when it can, or may use one."""
    if parsed.plain or loaded.allow_shell:
        return None
    return (
        f"Refused to run this command: it uses {command_line.describe(parsed)}, "
        "and programs are started without a shell. "
        f"{command_line.advice(parsed)} "
        "If it cannot be written that way, a human can run `psamvault policy allow-shell on` "
        f"(psamvault {CLI_NEEDED} or later). Do not wrap it in a script to get around this."
    )


def export_path(loaded: policy.Policy, given: str | None, own: Path | None, argument: str) -> str | None:
    """Why a key does not belong in this file. None for the host's own, or a listed one."""
    if not given or policy.export_path_listed(loaded, given):
        return None
    if own is not None and policy.real_path(given) == policy.real_path(own):
        return None
    shown = os.path.abspath(os.path.expanduser(given))
    note = f" policy.json was not fully applied: {'; '.join(loaded.warnings)}." if loaded.warnings else ""
    return (
        f"{argument} names {shown!r}, a file nobody has listed for exports. "
        f"A human allows it with `psamvault policy allow-path {shlex.quote(shown)}` "
        f"(psamvault {CLI_NEEDED} or later), or leave {argument} out to use the agent host's own file.{note}"
    )


def unknown_host(program: str, shown: str) -> str:
    """A network command that does not say which host it contacts."""
    return (
        f"The command does not say which host {program} would contact ({shown!r}). "
        "Write the full https:// address in the command."
    )
