"""Starting the browser: Chrome, then Edge, then Playwright's Chromium."""

import asyncio
from unittest.mock import MagicMock

import pytest

from mcp_server import browser_launch

_MISSING = "Executable doesn't exist at /x"


@pytest.fixture(autouse=True)
def _no_browser_choice(monkeypatch):
    monkeypatch.delenv(browser_launch.ENV, raising=False)


class FakePlaywright:
    def __init__(self, results):
        self.results = results
        self.calls = []
        self.chromium = MagicMock()
        self.chromium.launch = self._launch

    async def _launch(self, **kwargs):
        self.calls.append(kwargs)
        channel = kwargs.get("channel", "chromium")
        outcome = self.results.get(channel, RuntimeError(_MISSING))
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _run(playwright, **kwargs):
    return asyncio.run(browser_launch.launch(playwright, **kwargs))


def test_chrome_only():
    playwright = FakePlaywright({"chrome": "chrome-browser"})
    assert _run(playwright) == ("chrome-browser", "chrome")
    assert playwright.calls == [{"headless": False, "channel": "chrome", "timeout": 15000}]


def test_edge_only():
    playwright = FakePlaywright({
        "chrome": RuntimeError("is not found"),
        "msedge": "edge-browser",
    })
    assert _run(playwright) == ("edge-browser", "msedge")
    assert [call.get("channel") for call in playwright.calls] == ["chrome", "msedge"]
    assert [call.get("timeout") for call in playwright.calls] == [15000, 15000]


def test_chrome_timeout_leads_to_edge():
    playwright = FakePlaywright({
        "chrome": TimeoutError("Timeout 15000ms exceeded"),
        "msedge": "edge-browser",
    })
    assert _run(playwright) == ("edge-browser", "msedge")
    assert playwright.calls[0]["timeout"] == 15000
    assert playwright.calls[1]["timeout"] == 15000


def test_explicit_timeout_is_not_overridden():
    playwright = FakePlaywright({"chrome": "chrome-browser"})
    assert _run(playwright, timeout=1234) == ("chrome-browser", "chrome")
    assert playwright.calls == [{"headless": False, "channel": "chrome", "timeout": 1234}]


def test_both_prefers_chrome():
    playwright = FakePlaywright({"chrome": "chrome-browser", "msedge": "edge-browser"})
    assert _run(playwright) == ("chrome-browser", "chrome")
    assert len(playwright.calls) == 1


def test_none_raises_missing():
    playwright = FakePlaywright({})
    with pytest.raises(browser_launch.BrowserUnavailable) as caught:
        _run(playwright)
    assert caught.value.missing is True
    assert caught.value.tried == [
        ("chrome", "not installed"),
        ("msedge", "not installed"),
        ("chromium", "not installed"),
    ]
    assert [call.get("channel", "chromium") for call in playwright.calls] == ["chrome", "msedge", "chromium"]


def test_chrome_blocked_falls_through_to_edge():
    playwright = FakePlaywright({
        "chrome": RuntimeError("Failed to launch: blocked by policy"),
        "msedge": "edge-browser",
    })
    assert _run(playwright) == ("edge-browser", "msedge")


def test_blocked_browser_is_visible_in_the_error():
    playwright = FakePlaywright({
        "chrome": RuntimeError("Failed to launch: blocked by policy"),
        "msedge": RuntimeError("Failed to launch: blocked by policy"),
    })
    with pytest.raises(browser_launch.BrowserUnavailable) as caught:
        _run(playwright)
    assert "blocked by policy" in str(caught.value)
    assert caught.value.missing is True


def test_explicit_choice_tries_only_that_browser():
    playwright = FakePlaywright({"msedge": "edge-browser"})
    assert _run(playwright, choice="msedge") == ("edge-browser", "msedge")
    assert playwright.calls == [{"headless": False, "channel": "msedge"}]


def test_explicit_missing_chrome_is_not_fixed_by_installing_chromium():
    playwright = FakePlaywright({})
    with pytest.raises(browser_launch.BrowserUnavailable) as caught:
        _run(playwright, choice="chrome")
    assert caught.value.missing is False
    assert caught.value.tried == [("chrome", "not installed")]


def test_unknown_choice():
    playwright = FakePlaywright({})
    with pytest.raises(ValueError, match="PSAMVAULT_BROWSER must be one of"):
        _run(playwright, choice="firefox")


def test_env_choice_is_used_and_argument_wins(monkeypatch):
    monkeypatch.setenv(browser_launch.ENV, "msedge")
    playwright = FakePlaywright({"msedge": "edge-browser", "chrome": "chrome-browser"})
    assert _run(playwright) == ("edge-browser", "msedge")
    assert _run(playwright, choice="chrome") == ("chrome-browser", "chrome")


def test_launch_passes_headless_and_options():
    playwright = FakePlaywright({"chrome": "chrome-browser"})
    assert _run(playwright, headless=True, args=["--no-sandbox"]) == ("chrome-browser", "chrome")
    assert playwright.calls == [{
        "headless": True, "channel": "chrome", "args": ["--no-sandbox"], "timeout": 15000,
    }]


@pytest.mark.parametrize("text", [
    "Executable doesn't exist at /x",
    "The browser is not found",
    "channel is not supported on this platform",
])
def test_missing_indicators(text):
    assert browser_launch._is_missing(RuntimeError(text)) is True


def test_a_policy_error_is_not_missing():
    assert browser_launch._is_missing(RuntimeError("blocked by policy")) is False


def test_install_uses_the_gc_guard_and_given_interpreter(monkeypatch):
    seen = {}

    def fake_run(argv, **kwargs):
        seen.update(argv=argv, **kwargs)
        return MagicMock(returncode=0)

    monkeypatch.setattr(browser_launch.subprocess, "run", fake_run)
    assert browser_launch.install(python="/x/python", output="out") == 0
    assert seen["argv"] == ["/x/python", "-m", "playwright", "install", "chromium"]
    assert seen["env"]["PLAYWRIGHT_SKIP_BROWSER_GC"] == "1"
    assert seen["stdout"] == "out"
