"""Notice that a newer or older package was installed while this server runs.

The agent's host starts the server once per session and keeps it. An upgrade
replaces the files on disk and not the code in memory, and only the host can
start the server again. So the server says that it is behind, in ``get_version``
and once with the next tool result.
"""
from __future__ import annotations

import importlib
import importlib.metadata

#: Modules the tools import on first use. After an upgrade, that first use would
#: load the new file into the old server, so they are all loaded at startup.
LATE_IMPORTS = (
    "api_client", "audit", "browser_login_flow", "cmd_runner", "compat", "crypto", "env_scanner",
    "mcp_gate", "mcp_use", "password_gen", "policy", "redact", "session",
)


def load_all() -> None:
    for name in LATE_IMPORTS:
        importlib.import_module(f"mcp_server.{name}")


def installed_version() -> str | None:
    """The version on disk now. None while an install is replacing it, or in a source tree."""
    try:
        return importlib.metadata.version("psamvault-mcp") or None
    except Exception:
        return None


def replaced_by(running: str) -> str | None:
    """The installed version, when it is not the one that is running."""
    installed = installed_version()
    if installed is None or running == "unknown" or installed == running:
        return None
    return installed


def message(running: str, installed: str) -> str:
    return (
        f"psamvault-mcp {installed} is installed, but this session still runs {running}. "
        "Tell the user to start a new agent session, or to turn the psamvault MCP server off and on "
        "in the agent's settings. Until then this session follows the rules of "
        f"{running}. Do not stop the server process yourself."
    )
