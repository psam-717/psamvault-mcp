"""Signing in to websites, in a real browser, on the test sites of ``login_sites``.

Skipped where Playwright has no browser. CI sets PSAMVAULT_BROWSER_TESTS=1, and then a missing
browser is a failure.
"""

import asyncio
import json
import os
import stat

import pytest
from login_sites import PASSWORD, SITES, USER, Sites

from mcp_server import browser_launch
from mcp_server import browser_login_flow as login_flow

BROWSER = os.environ.get("PSAMVAULT_TEST_BROWSER")  # another Chromium than Playwright's own
VISIBLE = bool(os.environ.get("PSAMVAULT_TEST_VISIBLE"))  # real windows, as a person sees them
AT_ONCE = 6


async def _all_runs(sites) -> dict:
    """Every sign-in of this file, several at a time. The tests below read the results."""
    from playwright.async_api import async_playwright

    done: dict = {}
    room = asyncio.Semaphore(AT_ONCE)
    async with async_playwright() as playwright:
        options = {"args": sites.browser_args}
        if BROWSER:
            options["executable_path"] = BROWSER
        browser, _name = await browser_launch.launch(
            playwright, headless=not VISIBLE, choice="chromium" if BROWSER else None, **options)

        async def run(key: str, site: str | None = None, saved_url=None, password=PASSWORD, by_hand=None, **options):
            credentials = {"username": USER, "password": password, "login_url": saved_url}
            before = set(browser.contexts)
            result = await login_flow.run_login_flow(browser, site or f"{key}.test", credentials, **options)
            if by_hand:
                context = next(c for c in browser.contexts if c not in before and c.pages
                               and "two-factor" in c.pages[-1].url)
                finishing = asyncio.create_task(login_flow.finish_by_hand(context, site or f"{key}.test", 20))
                await by_hand(context.pages[-1])
                result["finished"] = await finishing
            done[key] = result

        async def one(*args, **kwargs):
            async with room:
                await run(*args, **kwargs)

        async def with_a_session():
            path = login_flow.storage_file("link.test")
            async with room:
                await run("link")
                done["mode"] = (path.stat().st_mode, path.parent.stat().st_mode)
                await run("session", "link.test")
                await run("session-and-url", "link.test", login_url="https://link.test/login")
                state = json.loads(path.read_text())
                for cookie in state["cookies"]:
                    cookie["value"] = "expired"
                path.write_text(json.dumps(state))
                await run("session-expired", "link.test")
                path.write_text("{ not json")
                await run("session-unreadable", "link.test")

        async def home_moves():
            async with room:
                await run("home-moves")
                await run("home-moves-session", "home-moves.test")

        async def enter_code(page):
            await page.fill("#c", "123456")
            await page.click("button")

        alone = {"link", "home-moves", "code", "accounts.own-subdomain", "elsewhere"}
        await asyncio.gather(
            with_a_session(), home_moves(), one("code", by_hand=enter_code),
            *(one(key, password="wrong-password" if key.startswith("wrong") else PASSWORD)
              for key in SITES if key not in alone),
            one("saved-url", "leads-away-2.test", saved_url="https://elsewhere.test/login"),
            one("no-submit", "same-address-2.test", login_url="https://same-address.test/login", no_submit=True),
            one("selectors", "a.form-on-home.test", login_url="https://form-on-home.test/", username_selector="#u",
                password_selector="#p", submit_selector="button"),
            one("bad-selector", "b.form-on-home.test", login_url="https://form-on-home.test/", username_selector="#nothing",
                timeout_ms=1000),
            one("not-an-address", "My shop"),
            one("unreachable", "unreachable.invalid"),
        )
        await browser.close()
    return done


@pytest.fixture(scope="module")
def sites(tmp_path_factory):
    running = Sites(tmp_path_factory.mktemp("certificate"))
    yield running
    running.close()


@pytest.fixture(scope="module")
def runs(sites, tmp_path_factory):
    original = login_flow.STORAGE_DIR
    login_flow.STORAGE_DIR = tmp_path_factory.mktemp("home") / "browser_sessions"
    try:
        yield asyncio.run(_all_runs(sites))
    except Exception as exc:
        if "playwright install" in str(exc) and not os.environ.get("PSAMVAULT_BROWSER_TESTS"):
            pytest.skip("Playwright has no browser here")
        raise
    finally:
        login_flow.STORAGE_DIR = original


SIGNS_IN = [
    "link", "form-on-home", "two-steps", "two-pages", "single-page", "same-address", "pop-up", "new-tab", "shadow",
    "frame", "google-first", "google-link-first", "link-over-form", "join-or-login", "show-password", "newsletter",
    "no-button", "cookie-notice", "slow", "home-moves",
]


@pytest.mark.parametrize("site", SIGNS_IN)
def test_signs_in(runs, sites, site):
    result = runs[site]
    assert result["success"], result
    assert result["message"] == f"Successfully logged into {site}.test."
    good = {"username": USER, "password": PASSWORD}
    sent = [{k: v for k, v in fields.items() if k in good} for fields in sites.posted_to(site)]
    assert good in sent
    if site not in ("link", "home-moves", "form-on-home"):  # those are signed in to more than once
        assert sent == [good], "sent once, and never half filled in"
    assert {"username": "", "password": ""} not in sent


def test_a_sign_in_page_on_a_subdomain_is_the_same_site(runs, sites):
    assert runs["own-subdomain"]["success"]
    assert len(sites.posted_to("accounts.own-subdomain")) == 1


def test_nothing_is_typed_on_another_site(runs, sites):
    result = runs["leads-away"]
    assert result["failed_at"] == "other_site"
    assert "elsewhere.test, which is not leads-away.test" in result["hint"]
    assert len(sites.posted_to("elsewhere")) == 1, "only the run with a saved login URL"


def test_a_saved_login_url_may_be_on_another_site(runs):
    assert runs["saved-url"]["success"], runs["saved-url"]


def test_nothing_is_typed_on_a_page_without_encryption(runs, sites):
    assert runs["not-encrypted"]["failed_at"] == "not_encrypted"
    assert sites.posted_to("not-encrypted") == []


@pytest.mark.parametrize(("site", "said"), [
    ("wrong-alert", "Incorrect username or password."),
    ("wrong-moves", None),
    ("wrong-repeats", "[password] is not right"),
])
def test_a_refused_password_is_not_a_success(runs, site, said):
    result = runs[site]
    assert (result["success"], result["failed_at"], result["error_text"]) == (False, "login_rejected", said)


def test_a_code_is_asked_for_and_the_session_is_kept_after_it(runs):
    result = runs["code"]
    assert (result["success"], result["code_needed"], result["finished"]) == (False, True, True)


@pytest.mark.parametrize(("site", "sent"), [("robot-before", 0), ("robot-after", 1)])
def test_a_captcha_is_left_to_the_person(runs, sites, site, sent):
    assert runs[site]["captcha_detected"] and not runs[site]["success"]
    assert runs[site]["captcha_screenshot"]
    assert len(sites.posted_to(site)) == sent


@pytest.mark.parametrize("run", ["session", "session-and-url", "home-moves-session"])
def test_a_saved_session_needs_no_password(runs, run):
    assert runs[run]["success"], runs[run]


def test_an_unusable_session_is_replaced(runs, sites):
    assert runs["session-expired"]["success"] and runs["session-unreadable"]["success"]
    assert len(sites.posted_to("link")) == 3


@pytest.mark.skipif(os.name == "nt", reason="Windows keeps the profile private with its own rules")
def test_only_the_user_can_read_a_saved_session(runs):
    assert [stat.S_IMODE(mode) for mode in runs["mode"]] == [0o600, 0o700]


@pytest.mark.parametrize(("run", "failed_at"), [
    ("nothing", "login_link_not_found"),
    ("locked-field", "password_not_typed"),
    ("bad-selector", "username_selector_not_found"),
    ("not-an-address", "not_a_web_address"),
    ("unreachable", "site_not_reached"),
    ("no-submit", None),
])
def test_what_is_wrong_is_said(runs, run, failed_at):
    assert not runs[run]["success"]
    assert runs[run]["failed_at"] == failed_at
    assert runs[run]["hint"]


def test_selectors_are_used(runs):
    assert runs["selectors"]["success"], runs["selectors"]


def test_no_result_has_the_password(runs):
    text = json.dumps([r for r in runs.values() if isinstance(r, dict)])
    assert "S3cret" not in text and "wrong-password" not in text


@pytest.mark.parametrize(("host", "site", "same"), [
    ("accounts.google.com", "google.com", True),
    ("accounts.google.com", "youtube.com", True),
    ("login.example.co.uk", "www.example.co.uk", True),
    ("other.co.uk", "example.co.uk", False),
    ("other.github.io", "mine.github.io", False),
    ("example.com.evil.test", "example.com", False),
    ("notexample.com", "example.com", False),
    ("192.168.0.1", "192.168.0.1", True),
    ("192.168.0.2", "192.168.0.1", False),
    ("", "example.com", False),
])
def test_what_counts_as_the_same_site(host, site, same):
    assert login_flow._belongs(host, site) is same
