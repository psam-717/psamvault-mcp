"""What psamvault-mcp 0.7.0 will refuse, said one release early.

0.6.0 runs every call as 0.5.6 did. When a call would be refused by 0.7.0, its
result carries a ``warning`` that says why and names the command that allows it,
so nobody meets a new refusal without having seen it coming.
"""

from __future__ import annotations

import os
import shlex
from pathlib import Path

from mcp_server import command_line, mcp_use, policy

REFUSED_FROM = "0.7.0"
# The psamvault release that has the commands named below.
CLI_NEEDED = "0.8.2"


def _notice(why: str, fix: str) -> str:
    return f"Warning: psamvault-mcp {REFUSED_FROM} will refuse this call, because {why}. {fix} Tell the user."


def tool(loaded: policy.Policy, name: str, entry: str | None) -> str | None:
    """A tool outside the starter list, for an entry that does not list it.

    Only when ``mcp_use`` is not set. A human who wrote ``audit`` or ``off`` keeps it.
    """
    if loaded.mcp_use_chosen or name in mcp_use.STARTER_TOOLS:
        return None
    if policy.tool_listed(loaded, entry or "", name):
        return None
    command = f"psamvault policy allow-tool {shlex.quote(entry or '')} {name}"
    return _notice(
        f"nobody has listed {name} for {entry!r}",
        f"To keep it working, a human runs `{command}`. "
        "`psamvault policy mcp-use audit` keeps today's behaviour for every entry.",
    )


def shell(loaded: policy.Policy, parsed: command_line.Parsed) -> str | None:
    """A command that only works because a shell reads it."""
    if parsed.plain or loaded.allow_shell:
        return None
    return _notice(
        f"the command uses {command_line.describe(parsed)}, and {REFUSED_FROM} runs programs without a shell",
        f"{command_line.advice(parsed)} "
        f"Or a human runs `psamvault policy allow-shell on` (psamvault {CLI_NEEDED} or later).",
    )


def export_path(loaded: policy.Policy, given: str | None, own: Path | None, argument: str) -> str | None:
    """A file chosen by the agent that is neither the host's own nor listed."""
    if not given or policy.export_path_listed(loaded, given):
        return None
    if own is not None and policy.real_path(given) == policy.real_path(own):
        return None
    if loaded.mcp_use_chosen and loaded.mcp_use != mcp_use.MODE_ENFORCE:
        return None
    shown = os.path.abspath(os.path.expanduser(given))
    return _notice(
        f"{argument} names {shown!r}, a file nobody has listed for exports",
        f"To keep it working, a human runs `psamvault policy allow-path {shlex.quote(shown)}` "
        f"(psamvault {CLI_NEEDED} or later).",
    )


def unknown_host(program: str, shown: str) -> str:
    """A network command that does not say which host it contacts."""
    return _notice(
        f"it cannot tell which host {program} would contact ({shown!r})",
        "Write the full https:// address in the command.",
    )


def internal_host(where: str, why: str) -> str:
    """An address no mode sends a key to, in a place that was not checked before."""
    return _notice(f"{where} does not point at a public host", f"{why.rstrip('.')}.")
