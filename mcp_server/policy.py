"""MCP-use policy loaded from ``~/.psamvault/policy.json``.

This is the read path that matches psamvault-cli ``policy.load`` and
``policy.mcp_plan`` for ``mcp_use``, ``allow_tools`` and ``ask_each_time``.
The server does not import the CLI and does not write the file.

A missing, unreadable, or non-object file is the default: ``enforce``, with the
starter tools allowed for every entry and nothing else listed. Destination hosts
are a different read of the same file (``mcp_server.egress``): a broken file
allows no extra host.
"""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path

from mcp_server import mcp_use

_GROUP_OR_WORLD_BITS = stat.S_IRWXG | stat.S_IRWXO


def policy_path() -> Path:
    """The CLI policy file. Resolved at call time so tests can redirect home."""
    return Path.home() / ".psamvault" / "policy.json"


@dataclass
class Policy:
    """Effective MCP-use values. The file itself is never rewritten."""

    mcp_use: str = mcp_use.DEFAULT_MODE
    mcp_use_implicit: bool = True
    # True only when the file holds a mode this server knows. A missing file, a
    # broken one and a typo are all the default, which allows the starter tools.
    mcp_use_chosen: bool = False
    entry_tools: dict[str, list[str]] = field(default_factory=dict)
    entry_ask: dict[str, bool] = field(default_factory=dict)
    # ``entries.<name>.mcp_use``: a mode for one entry, instead of ``mcp_use``.
    # An unknown value is enforce: a human meant to treat this entry differently.
    entry_modes: dict[str, str] = field(default_factory=dict)
    # Files the export tools may write besides an agent host's own (``export_paths``).
    export_paths: list[str] = field(default_factory=list)
    # ``run_with_credential.allow_shell``. Only JSON ``true`` counts.
    allow_shell: bool = False
    warnings: list[str] = field(default_factory=list)
    source: str = "default"


def load(path: Path | None = None) -> Policy:
    """Load MCP-use fields. Never raises. A bad file is the default and no entries."""
    target = Path(path) if path is not None else policy_path()
    loaded = Policy()
    try:
        if not target.exists():
            return loaded
        raw = target.read_text(encoding="utf-8")
    except Exception as exc:
        # A file that cannot be read, including one that is not UTF-8, is the
        # default. What a human listed in it does not apply until it is fixed.
        loaded.warnings.append(f"could not read {target}: {exc}")
        return loaded

    try:
        data = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError as exc:
        loaded.warnings.append(f"{target} is not valid JSON ({exc.msg}) — using safe defaults")
        return loaded

    if not isinstance(data, dict):
        loaded.warnings.append(f"{target} must contain a JSON object — using safe defaults")
        return loaded

    loaded.source = "file"
    _load_mcp_use(loaded, data)
    _load_entries(loaded, data)
    _load_export_paths(loaded, data)
    _load_allow_shell(loaded, data)

    if os.name == "posix":
        try:
            mode_bits = target.stat().st_mode
            if mode_bits & _GROUP_OR_WORLD_BITS:
                loaded.warnings.append(f"{target} is readable by other users — run: chmod 600 {target}")
        except OSError:
            pass
    return loaded


def _load_mcp_use(loaded: Policy, data: dict) -> None:
    """Absent or JSON null is the default, and implicit. So is a bad value, with a warning."""
    if "mcp_use" not in data or data.get("mcp_use") is None:
        loaded.mcp_use_implicit = True
        return
    mode = data.get("mcp_use")
    if isinstance(mode, str) and mode in mcp_use.MODES:
        loaded.mcp_use = mode
        loaded.mcp_use_implicit = False
        loaded.mcp_use_chosen = True
        return
    loaded.mcp_use_implicit = False
    loaded.warnings.append(f"unknown mcp_use {mode!r} — using {mcp_use.DEFAULT_MODE}")


def _load_entries(loaded: Policy, data: dict) -> None:
    if "entries" not in data or data.get("entries") is None:
        return
    entries = data.get("entries")
    if not isinstance(entries, dict):
        loaded.warnings.append("entries must be an object — ignored")
        return
    for name, spec in entries.items():
        if not isinstance(name, str) or not name.strip():
            continue
        if not isinstance(spec, dict):
            loaded.warnings.append(f"entries[{name!r}] must be an object — ignored")
            continue
        _load_entry_tools(loaded, name, spec)


def _load_entry_tools(loaded: Policy, name: str, spec: dict) -> None:
    """Fill tool and ask maps. Does not rewrite the file."""
    if "allow_tools" in spec:
        tools = spec.get("allow_tools")
        if tools is None:
            loaded.entry_tools[name] = []
        elif not isinstance(tools, list):
            loaded.warnings.append(f"entries[{name!r}].allow_tools must be a list — ignored")
            loaded.entry_tools[name] = []
        else:
            accepted: list[str] = []
            for item in tools:
                verdict = mcp_use.judge(str(item), strict=False)
                if not verdict.normalized:
                    detail = verdict.problem or f"{item!r} is not a tool name"
                    loaded.warnings.append(f"entries[{name!r}].allow_tools: {detail}")
                    continue
                if verdict.problem:
                    loaded.warnings.append(f"entries[{name!r}].allow_tools: {verdict.problem}")
                if verdict.normalized not in accepted:
                    accepted.append(verdict.normalized)
            loaded.entry_tools[name] = accepted

    if spec.get("mcp_use") is not None:
        mode = spec["mcp_use"]
        if not isinstance(mode, str) or mode not in mcp_use.MODES:
            loaded.warnings.append(f"entries[{name!r}].mcp_use: unknown mode {mode!r} — using enforce")
            mode = mcp_use.MODE_ENFORCE
        loaded.entry_modes[name] = mode

    if "ask_each_time" not in spec or spec.get("ask_each_time") is None:
        return
    flag = spec.get("ask_each_time")
    if isinstance(flag, bool):
        loaded.entry_ask[name] = flag
        return
    loaded.warnings.append(
        f"entries[{name!r}].ask_each_time must be true or false — treated as false"
    )
    loaded.entry_ask[name] = False


def _load_export_paths(loaded: Policy, data: dict) -> None:
    """Absolute file paths a human listed. A relative one names no fixed file."""
    paths = data.get("export_paths")
    if paths is None:
        return
    if not isinstance(paths, list):
        loaded.warnings.append("export_paths must be a list — ignored")
        return
    for item in paths:
        text = item.strip() if isinstance(item, str) else ""
        if not text or not os.path.isabs(os.path.expanduser(text)):
            loaded.warnings.append(f"export_paths: {item!r} is not an absolute path — ignored")
            continue
        if text not in loaded.export_paths:
            loaded.export_paths.append(text)


def _load_allow_shell(loaded: Policy, data: dict) -> None:
    spec = data.get("run_with_credential")
    if spec is None:
        return
    if not isinstance(spec, dict):
        loaded.warnings.append("run_with_credential must be an object — ignored")
        return
    flag = spec.get("allow_shell")
    if flag is None:
        return
    if isinstance(flag, bool):
        loaded.allow_shell = flag
        return
    loaded.warnings.append("run_with_credential.allow_shell must be true or false — treated as false")


def real_path(path: str | Path) -> str:
    """One spelling per file: absolute, links followed, case folded on Windows."""
    return os.path.normcase(os.path.realpath(os.path.expanduser(str(path))))


def export_path_listed(loaded: Policy, path: str | Path) -> bool:
    """True when a human listed this exact file in ``export_paths``."""
    wanted = real_path(path)
    return any(real_path(item) == wanted for item in loaded.export_paths)


def mcp_use_notice(loaded: Policy) -> str | None:
    """What an unset mode means, when ``mcp_use`` was not in the file."""
    return mcp_use.absent_default_notice(implicit=loaded.mcp_use_implicit)


def entry_mode(loaded: Policy, entry: str) -> str | None:
    """The mode a human set for this entry alone, or None when it follows ``mcp_use``.

    A policy key with the entry's own name wins over one that is only its leaf. A bare
    name can also be looked up as ``project/.env/KEY``, so a policy key ending in it
    counts too, but only to refuse more: otherwise leaving the project out of the name
    would get around ``enforce``.
    """
    text = (entry or "").strip().casefold()
    leaf = text.rsplit("/", 1)[-1].strip()
    own, by_leaf, longer = [], [], []
    for name, mode in loaded.entry_modes.items():
        key = name.strip().casefold()
        if key == text:
            own.append(mode)
        elif key == leaf:
            by_leaf.append(mode)
        elif key.rsplit("/", 1)[-1].strip() == text:
            longer.append(mode)
    found = own or by_leaf
    if mcp_use.MODE_ENFORCE in found + longer:
        return mcp_use.MODE_ENFORCE
    if mcp_use.MODE_AUDIT in found:
        return mcp_use.MODE_AUDIT
    return mcp_use.MODE_OFF if found else None


def refuses_unlisted(loaded: Policy, entry: str) -> bool:
    """True when a tool, host or file nobody listed is refused for this entry."""
    return (entry_mode(loaded, entry) or loaded.mcp_use) == mcp_use.MODE_ENFORCE


def mcp_plan(loaded: Policy, entry: str, tool: str) -> mcp_use.McpPlan:
    """The decision for one use of one entry, before elicitation.

    Every policy key whose trimmed name casefolds to the argument or its leaf
    contributes. Tool lists are unioned. ``ask`` is true only under
    ``enforce`` when a match has ``ask_each_time`` and the use is allowed.
    :func:`entry_mode` replaces ``mcp_use`` when it has one.
    """
    own_mode = entry_mode(loaded, entry)
    mode = own_mode or loaded.mcp_use
    wanted = _entry_names(entry)
    tools: list[str] = []
    flag = False
    for name, listed in loaded.entry_tools.items():
        if name.strip().casefold() in wanted:
            for item in listed:
                if item not in tools:
                    tools.append(item)
    for name, enabled in loaded.entry_ask.items():
        if name.strip().casefold() in wanted and enabled:
            flag = True
    decision, reason = mcp_use.decide(
        mode, tools, tool, starter=own_mode is None and not loaded.mcp_use_chosen
    )
    ask = mcp_use.should_ask(mode, decision, ask_each_time=flag)
    return mcp_use.McpPlan(
        decision=decision,
        reason=reason,
        ask=ask,
        mcp_use=mode,
        notice=None if own_mode else mcp_use_notice(loaded),
    )


def _entry_names(entry: str) -> set[str]:
    """The argument and the leaf after the last ``/``, casefolded and trimmed."""
    text = (entry or "").strip()
    if not text:
        return set()
    names = {text.casefold()}
    leaf = text.rsplit("/", 1)[-1].strip()
    if leaf:
        names.add(leaf.casefold())
    return names


def mode_status(path: Path | None = None) -> dict:
    """What ``get_version`` reports. The notice is not added to tool results."""
    loaded = load(path)
    status = {
        "mode": loaded.mcp_use,
        "notice": mcp_use_notice(loaded),
        "warnings": list(loaded.warnings),
    }
    if loaded.entry_modes:
        status["entries"] = dict(loaded.entry_modes)
    return status
