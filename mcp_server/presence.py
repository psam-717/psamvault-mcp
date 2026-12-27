"""Say on this computer which agent this server belongs to, and that it is still running.

Every agent session starts its own server, so there is no list of connected agents anywhere. Each
server keeps one small file in ``~/.psamvault/agents``, and the psamvault dashboard reads them. The
file has the name the agent gave itself, versions and times. It never has a secret or an entry name.

The name is only what the agent says it is. No permission may depend on it.

A failure to write is ignored: this must not fail a tool or stop the server.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mcp_server import running, session

FOLDER = "agents"
#: Seconds between two check-ins. The dashboard calls a server late after three missed ones.
BEAT = 30
#: Seconds between two looks at the keyring.
VAULT_CHECK = 300
KEEP_DAYS = 30
#: Clients that are our own diagnostics.
IGNORED = frozenset({"psamvault-mcp-selfcheck"})

VAULT_OK = "ok"
VAULT_LOCKED = "locked"
VAULT_SIGNED_OUT = "signed-out"
VAULT_EXPIRED = "expired"

_UNPRINTABLE = re.compile(r"[^\w .,:()/@+-]", re.UNICODE)


def folder() -> Path:
    """Resolved at call time so tests can redirect home."""
    return Path.home() / ".psamvault" / FOLDER


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _label(value: object, limit: int = 64) -> str:
    """A name from outside, short and on one line."""
    return " ".join(_UNPRINTABLE.sub(" ", str(value or "")).split())[:limit]


#: The refresh token the server refused. Kept in memory only. A new login replaces it.
_REFUSED: str | None = None


def vault_state() -> str:
    """Whether this server could open the vault now. Opens no keyring prompt."""
    if session.probe_keyring():
        return VAULT_LOCKED
    if session.is_logged_in():
        if _REFUSED is not None and session.get_refresh_token() == _REFUSED:
            return VAULT_EXPIRED
        return VAULT_OK
    return VAULT_LOCKED if session.keyring_problem() else VAULT_SIGNED_OUT


class Presence:
    """The file of this server. Nothing is written until an agent has said its name."""

    def __init__(self, version: str) -> None:
        self._version = version
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._row: dict[str, Any] | None = None
        self._path: Path | None = None
        self._vault_checked = 0.0

    def client(self, info: Any) -> None:
        """Called with the client's ``clientInfo`` on every request. Only the first one counts."""
        if self._row is not None or info is None:
            return
        name = _label(getattr(info, "name", ""))
        if not name or name in IGNORED:
            return
        with self._lock:
            if self._row is not None:
                return
            started = datetime.now(timezone.utc)
            self._row = {
                "schema": 1,
                "pid": os.getpid(),
                "name": name,
                "title": _label(getattr(info, "title", "")),
                "client_version": _label(getattr(info, "version", ""), 32),
                "version": self._version,
                "installed_version": None,
                "started_at": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "seen_at": None,
                "ended_at": None,
                "vault": None,
            }
            self._path = folder() / f"{started.strftime('%Y%m%dT%H%M%S')}-{os.getpid()}.json"
        # The first look at the keyring can be slow, so it is not made on the request.
        threading.Thread(target=self._run, name="psamvault-presence", daemon=True).start()

    def look_again(self) -> None:
        """Check the vault at the next check-in."""
        self._vault_checked = 0.0

    def beat(self) -> None:
        if self._row is None or self._stop.is_set():
            return
        due = not self._vault_checked or time.monotonic() - self._vault_checked >= VAULT_CHECK
        if due or self._row["vault"] != VAULT_OK:
            try:
                self._row["vault"] = vault_state()
            except Exception:  # pylint: disable=broad-exception-caught
                self._row["vault"] = None
            self._vault_checked = time.monotonic()
        self._row["installed_version"] = running.replaced_by(self._version) or self._version
        self._row["seen_at"] = _now()
        self._write()

    def end(self) -> None:
        """The agent closed the connection."""
        self._stop.set()
        if self._row is not None:
            self._row["ended_at"] = _now()
            self._write()

    def _run(self) -> None:
        self._forget_old()
        self.beat()
        while not self._stop.wait(BEAT):
            self.beat()

    def _write(self) -> None:
        with self._lock:
            assert self._path is not None and self._row is not None
            temporary = self._path.with_suffix(".tmp")
            try:
                # Without ~/.psamvault nobody has set psamvault up here, so there is nothing to show.
                self._path.parent.mkdir(mode=0o700, exist_ok=True)
                fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(self._row, handle)
                os.replace(temporary, self._path)
            except OSError:
                pass

    @staticmethod
    def _forget_old() -> None:
        oldest = time.time() - KEEP_DAYS * 86400
        try:
            for path in folder().iterdir():
                if path.suffix in (".json", ".tmp") and path.stat().st_mtime < oldest:
                    path.unlink()
        except OSError:
            pass


_CURRENT: Presence | None = None


def start(version: str) -> None:
    global _CURRENT  # pylint: disable=global-statement
    _CURRENT = Presence(version)


def client(request_context: Any) -> None:
    """Note the agent behind this request. Before :func:`start` this does nothing."""
    if _CURRENT is None:
        return
    params = getattr(getattr(request_context, "session", None), "client_params", None)
    _CURRENT.client(getattr(params, "client_info", None))


def login_refused(refresh_token: str) -> None:
    """The server refused this login, and renewing it failed."""
    global _REFUSED  # pylint: disable=global-statement
    _REFUSED = refresh_token
    if _CURRENT is not None:
        _CURRENT.look_again()


def end() -> None:
    if _CURRENT is not None:
        _CURRENT.end()
