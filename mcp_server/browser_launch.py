"""Start the browser that signs in: the one the person already has, or else Playwright's own.

The psamvault CLI has the same file as ``browser_launch.py``; only the docstring differs. Change both.
"""

import os
import subprocess
import sys

CHOICES = ("auto", "chrome", "msedge", "chromium")
ENV = "PSAMVAULT_BROWSER"

_NAMES = {"chrome": "Chrome", "msedge": "Edge", "chromium": "Playwright's Chromium"}


class BrowserUnavailable(Exception):
    """No browser could be started. ``tried`` has (name, reason) for each attempt."""

    def __init__(self, tried: list[tuple[str, str]], missing: bool):
        super().__init__("; ".join(f"{_NAMES[name]}: {reason}" for name, reason in tried))
        self.tried = tried
        self.missing = missing  # True: installing Playwright's Chromium solves it


def _is_missing(exc: Exception) -> bool:
    text = str(exc)
    return "Executable doesn't exist" in text or "is not found" in text or "is not supported on" in text


async def launch(playwright, *, headless: bool = False, choice: str | None = None, **options):
    """(browser, name). Tries to start each browser: only a start shows that one works."""
    choice = (choice or os.environ.get(ENV) or "auto").strip().lower()
    if choice not in CHOICES:
        raise ValueError(f"{ENV} must be one of {', '.join(CHOICES)}, not {choice!r}.")
    names = CHOICES[1:] if choice == "auto" else (choice,)
    tried, missing = [], False
    for name in names:
        channel = {} if name == "chromium" else {"channel": name}
        try:
            return await playwright.chromium.launch(headless=headless, **channel, **options), name
        except Exception as exc:
            missing = _is_missing(exc)
            tried.append((name, "not installed" if missing else (str(exc).splitlines() or [""])[0][:200]))
    raise BrowserUnavailable(tried, missing and names[-1] == "chromium")


def install(*, python: str | None = None, output=None) -> int:
    """Download Playwright's Chromium without removing browsers other programs use."""
    env = {**os.environ, "PLAYWRIGHT_SKIP_BROWSER_GC": "1"}
    return subprocess.run(
        [python or sys.executable, "-m", "playwright", "install", "chromium"],
        env=env, stdout=output,
    ).returncode


def install_command() -> str:
    python = sys.executable
    if " " in python:
        python = f'& "{python}"' if os.name == "nt" else f'"{python}"'
    return f"{python} -m playwright install chromium"
