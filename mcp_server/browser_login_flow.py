"""Sign in to a website in a Playwright browser, the way a person would.

The psamvault CLI has the same file as ``login_flow.py``; only the import of ``public_suffix``
differs. Change both.

The page is looked at again and again (``_LOOK``) instead of once, because most sign-in pages are
drawn by scripts after the page has loaded. Each look says what is on the page now: a sign-in form,
a link to one, a box for a code, a CAPTCHA, an error message. The steps below only act on that.

Two rules hold everywhere:
  - The username and password are typed on the entry's own site, or on the site of the login URL
    saved with the entry. A link on a page cannot send them somewhere else.
  - The password is never part of a result. Playwright writes the text it typed into its own error
    messages, so those are not passed on, and ``_clean`` looks at every result once more.
"""

import asyncio
import ipaddress
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import urlparse

from mcp_server import public_suffix

STORAGE_DIR = Path.home() / ".psamvault" / "browser_sessions"

# Sites whose sign-in page is known to be on another domain of the same company.
_SIGN_IN_ELSEWHERE = {
    "youtube.com": ("google.com",),
    "gmail.com": ("google.com",),
    "outlook.com": ("live.com", "microsoftonline.com", "microsoft.com"),
    "hotmail.com": ("live.com",),
    "live.com": ("microsoftonline.com",),
    "microsoft.com": ("live.com", "microsoftonline.com"),
    "office.com": ("live.com", "microsoftonline.com", "microsoft.com"),
    "azure.com": ("live.com", "microsoftonline.com", "microsoft.com"),
    "xbox.com": ("live.com",),
    "skype.com": ("live.com",),
    "twitter.com": ("x.com",),
    "trello.com": ("atlassian.com",),
    "bitbucket.org": ("atlassian.com",),
}

_CAPTCHA_FRAMES = re.compile(r"recaptcha|hcaptcha|challenges\.cloudflare\.com|turnstile|arkoselabs|funcaptcha", re.I)

_SETTLE = 3.0  # seconds a page gets to draw a sign-in form before a saved session counts as working
_ANSWER = 15.0  # seconds a site gets to answer after the form is sent
_CLICK_MS = 4000

# What one frame shows. Elements are marked with a data attribute, so that Playwright can act on them.
_LOOK = r"""
() => {
  const MARK = 'data-psamvault';
  const all = [];
  (function walk(root) {
    for (const e of root.querySelectorAll('*')) { all.push(e); if (e.shadowRoot) walk(e.shadowRoot); }
  })(document);
  for (const e of all) if (e.hasAttribute(MARK)) e.removeAttribute(MARK);
  const mark = (e, as) => { if (e) e.setAttribute(MARK, as); return !!e; };

  const seen = e => {
    const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    if (r.width < 2 || r.height < 2 || s.visibility !== 'visible' || s.display === 'none') return false;
    if (r.right + scrollX <= 0 || r.bottom + scrollY <= 0) return false;
    for (let p = e; p; p = p.parentElement || (p.getRootNode().host ?? null)) {
      if (parseFloat(getComputedStyle(p).opacity) === 0) return false;
    }
    return true;
  };
  // "Join/Login" and "Sign in or register" are sign-in links too.
  const alone = w => w.replace(/(sign[\s-]?up|register|join|create (an )?account)\s*(\/|\||&|or|and)\s*(?=(sign|log))/i, '')
                      .replace(/((sign|log)[\s-]?in)\s*(\/|\||&|or|and)\s*(sign[\s-]?up|register|join|create (an )?account)/i, '$1');
  const words = e => {
    const by = (e.getAttribute('aria-labelledby') || '').split(/\s+/).map(i => i && document.getElementById(i)?.innerText);
    return [e.innerText || '', e.tagName === 'INPUT' && /submit|button|image/.test(e.type) ? e.value || e.alt || '' : '',
            e.getAttribute('aria-label') || '', e.title || '', ...by].join(' ').replace(/\s+/g, ' ').trim();
  };
  const field = e => [...(e.labels || [])].map(l => l.innerText).concat(
    words(e), e.placeholder || '', e.name || '', e.id || '', e.autocomplete || '').join(' ');

  const SIGN = /\b(sign|log)[\s-]?(in|on)\b|\blogin\b|anmelden|einloggen|connexion|se connecter|iniciar sesi|acceder|entrar|accedi|inloggen|logga in|войти|登录|ログイン|로그인/i;
  const OTHER = /\b(with|via|using|through)\s+(?!e-?mail|your|(a\s+)?password|(a\s+)?username)|google|facebook|passkey|\bsso\b|single sign|saml|qr code|security key|magic link|one-time|sign[\s-]?up|register|create|join|forgot|reset|trouble|help|show|hide|cancel|back\b|close|clear|remember|subscribe|newsletter|search|language|cookie/i;
  const NEXT = /^(next|continue|weiter|suivant|continuer|siguiente|continuar|avanti|volgende|verder|submit|go)\b/i;
  const EMAIL_WAY = /(continue|sign[\s-]?in|log[\s-]?in|use).{0,12}\b(e-?mail|username)\b/i;
  const PASSWORD_WAY = /\b(use|with|enter|try|sign in with)\b.{0,14}\bpassword\b/i;
  const CODE = /one-time-code|\b(otp|2fa|mfa|totp)\b|(verification|security|authentication|authenticator|login|access|sms|6-digit|six-digit)[\s_-]*(code|pin)|two-?(factor|step)/i;
  const NOT_USER = /search|newsletter|subscri|coupon|promo|captcha|quantity|\bzip\b|postcode/i;

  const inputs = all.filter(e => e.tagName === 'INPUT' && !e.disabled && seen(e));
  const clickable = all.filter(e => (e.matches('button, a[href], [role=button], [role=link], [onclick], input[type=submit], input[type=button], input[type=image]'))
                                    && seen(e));
  const passwords = inputs.filter(e => e.type === 'password' && !CODE.test(field(e)));
  const alike = p => passwords.filter(o => o.form === p.form).length;
  const password = passwords.filter(p => p.autocomplete !== 'new-password' && (!p.form || alike(p) === 1))
    .sort((a, b) => (b.autocomplete === 'current-password') - (a.autocomplete === 'current-password'))[0];

  const group = e => {  // the form, or else the smallest box around the field that has a button
    if (e.form) return e.form;
    for (let p = e.parentElement; p; p = p.parentElement) if (clickable.some(c => p.contains(c) && send(c) > 0)) return p;
    return document.body;
  };
  const send = c => {
    const w = words(c);
    if (OTHER.test(w) || (c.tagName === 'A' && !SIGN.test(w) && !NEXT.test(w))) return 0;
    return (SIGN.test(w) || NEXT.test(w) ? 4 : 0) + (c.type === 'submit' || c.type === 'image' ? 3 : 0)
         + (c.tagName === 'A' ? -2 : 0) + (c.hasAttribute('onclick') || c.getAttribute('role') === 'button' ? 1 : 0);
  };
  const button = box => clickable.filter(c => box.contains(c)).map(c => [send(c), c]).filter(x => x[0] > 0)
    .sort((a, b) => b[0] - a[0])[0]?.[1];
  const user = (box, before) => {
    const kinds = ['text', 'email', 'tel', ''];
    return inputs.filter(e => box.contains(e) && kinds.includes(e.type) && !e.readOnly).map(e => {
      const f = field(e);
      if (NOT_USER.test(f) || CODE.test(f)) return [0, e];
      return [(/\b(username|email)\b/.test(e.autocomplete) ? 5 : 0) + (e.type === 'email' ? 3 : 0)
        + (/user|e-?mail|log[\s_-]?in|account|identifier|phone|mobile|benutzer|usuario|correo/i.test(f) ? 3 : 0)
        + (before && e.compareDocumentPosition(before) & Node.DOCUMENT_POSITION_FOLLOWING ? 1 : 0), e];
    }).filter(x => x[0] > 0).sort((a, b) => b[0] - a[0])[0]?.[1];
  };

  const out = {password: false, user: false, userOnly: false, send: false, link: null, emailWay: false, passwordWay: false,
               code: false, signOut: false, errors: [], ready: document.readyState !== 'loading', unsolved: false, fresh: !document.documentElement.hasAttribute('data-psamvault-sent')};
  if (password) {
    const box = group(password);
    out.password = mark(password, 'password');
    out.user = mark(user(box, password), 'user');
    out.send = mark(button(box), 'send');
  } else {
    for (const box of new Set(inputs.map(group))) {   // the first page of a two-step sign-in
      const u = user(box, null), b = u && button(box);
      if (!u || passwords.some(p => box.contains(p)) || /subscribe|newsletter|sign[\s-]?up/i.test(box === document.body ? '' : box.innerText.slice(0, 400)) && !SIGN.test(box.innerText)) continue;
      out.userOnly = mark(u, 'user');
      out.sure = /\busername\b/.test(u.autocomplete) || SIGN.test(words(b || box)) || /log[\s_-]?in|sign[\s_-]?in|auth/i.test(location.pathname);
      out.send = mark(b, 'send');
      break;
    }
  }
  const links = clickable.filter(c => !(password && group(password).contains(c))).map(c => {
    const w = alone(words(c)), h = c.getAttribute('href') || '';
    if (w.length > 60 || OTHER.test(w)) return [0, c];
    const plain = /^(sign|log)[\s-]?(in|on)$|^login$/i.test(w);
    const s = (plain ? 6 : SIGN.test(w) ? 4 : 0) + (/log-?_?in|sign-?_?in|\/auth\b|\/session/i.test(h) ? 2 : 0);
    return [s, c];
  }).filter(x => x[0] > 1).sort((a, b) => b[0] - a[0]);
  if (links[0]) out.link = mark(links[0][1], 'link') && {score: links[0][0]};
  if (!links[0]) {  // in a closed menu on a narrow page
    const a = all.find(e => e.tagName === 'A' && e.href && /^(sign|log)[\s-]?(in|on)$|^login$/i.test((e.textContent || '').trim()));
    if (a) out.href = a.href;
  }
  out.emailWay = mark(clickable.find(c => EMAIL_WAY.test(words(c)) && words(c).length < 50 && !c.hasAttribute(MARK)), 'emailWay');
  out.passwordWay = mark(clickable.find(c => PASSWORD_WAY.test(words(c)) && words(c).length < 50 && !/forgot|reset|show|hide/i.test(words(c)) && !c.hasAttribute(MARK)), 'passwordWay');
  out.code = !password && inputs.some(e => CODE.test(field(e)) || (e.maxLength === 1 && inputs.filter(o => o.maxLength === 1).length >= 4));
  out.signOut = clickable.some(c => /\b(sign|log)[\s-]?out\b|\blogout\b|abmelden|déconnexion|cerrar sesi/i.test(words(c)));
  for (const e of all) {
    if (!e.matches("[role=alert], [aria-live=assertive], .error, .errors, .flash-error, #error, .alert-danger, .alert-error, .error-message, .invalid-feedback") || !seen(e)) continue;
    const t = (e.innerText || '').replace(/\s+/g, ' ').trim();
    if (t.length > 5 && !out.errors.includes(t)) out.errors.push(t.slice(0, 300));
  }
  const answers = all.filter(e => /^(g-recaptcha-response|h-captcha-response|cf-turnstile-response)/.test(e.name || ''));
  const shown = all.some(e => (e.matches('.g-recaptcha:not([data-size=invisible]), .h-captcha:not([data-size=invisible]), .cf-turnstile, #hcaptcha')
      || (e.tagName === 'IFRAME' && /recaptcha|hcaptcha|turnstile/i.test(e.src) && !/size=invisible/.test(e.src))) && seen(e)
      && !e.closest('.grecaptcha-badge'));
  out.captcha = shown;
  out.unsolved = shown && answers.length > 0 && answers.every(e => !e.value);
  return out;
}
"""


# ── Which sites may see the credentials ───────────────────────────────────────


def _is_local(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_private


def _belongs(host: str, site: str) -> bool:
    """True when both names are one site: ``accounts.example.com`` and ``www.example.com``."""
    if not host or not site:
        return False
    if host == site:
        return True
    mine = public_suffix.registrable_domain(site)
    theirs = public_suffix.registrable_domain(host)
    return bool(theirs) and (theirs == mine or theirs in _SIGN_IN_ELSEWHERE.get(mine or "", ()))


def _address(site: str) -> str | None:
    """The page to start on for an entry's name, or None when the name is not a web address."""
    site = site.strip()
    url = site if re.match(r"https?://", site, re.I) else f"https://{site}"
    try:
        host = urlparse(url).hostname or ""
    except ValueError:
        return None
    if not re.fullmatch(r"[^\s/@]+", host) or ("." not in host and ":" not in host and host != "localhost"):
        return None
    return url


def _host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""


def _plain(url: str | None) -> str | None:
    """The address without query and fragment, which can hold tokens or what a form sent."""
    if not url:
        return url
    parts = urlparse(url)
    return f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}{parts.path}" if parts.netloc else url.partition("?")[0]


def _same_page(first: str, second: str) -> bool:
    strip = lambda url: re.sub(r"^https?://(www\.)?", "", _plain(url) or "").rstrip("/")  # noqa: E731
    return strip(first) == strip(second)


# ── Files ─────────────────────────────────────────────────────────────────────


def _private_dir() -> None:
    STORAGE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    STORAGE_DIR.chmod(0o700)


async def _picture(page, name: str) -> str | None:
    path = STORAGE_DIR / name
    try:
        _private_dir()
        await page.screenshot(path=str(path), full_page=False, timeout=5000)
        path.chmod(0o600)
        return str(path)
    except Exception:
        return None


async def save_session(context, storage_path: Path) -> None:
    """The cookies sign in without a password, so only this user may read them."""
    state = await context.storage_state()
    _private_dir()
    with open(os.open(storage_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as out:
        json.dump(state, out)
    storage_path.chmod(0o600)


def _saved_session(storage_path: Path) -> dict | None:
    try:
        state = json.loads(storage_path.read_text(encoding="utf-8"))
        return state if isinstance(state, dict) and state.get("cookies") is not None else None
    except (OSError, ValueError):
        return None


def storage_file(site: str) -> Path:
    return STORAGE_DIR / f"{_safe(site)}.json"


def _safe(site: str) -> str:
    return re.sub(r'[<>:"/\\|?*\s]', "_", site)


# ── Results ───────────────────────────────────────────────────────────────────


def build_result(*, success: bool, site: str, steps: list[str], **more) -> dict:
    return {
        "success": success,
        "message": f"Successfully logged into {site}." if success else None,
        "captcha_detected": False,
        "code_needed": False,
        "steps_count": len(steps),
        "failed_at": None,
        "url": None,
        "title": None,
        "error_text": None,
        "hint": None,
        "login_page_screenshot": None,
        "captcha_screenshot": None,
        **more,
    }


def _clean(result: dict, password: str) -> dict:
    """Take the password out of every text, also where a page or an error repeated it."""
    if not password:
        return result
    forms = {password, json.dumps(password)[1:-1], json.dumps(password, ensure_ascii=False)[1:-1]}
    forms = sorted((f for f in forms if len(f) > 3), key=len, reverse=True)
    for key in ("error_text", "hint", "title", "url"):
        for form in forms:
            if isinstance(result.get(key), str):
                result[key] = result[key].replace(form, "[password]")
    return result


def _first_line(exc: Exception) -> str:
    """Playwright's later lines are its call log, and that has the typed text in it."""
    return (str(exc).splitlines() or [type(exc).__name__])[0][:200]


# ── Looking at the page ───────────────────────────────────────────────────────


class _View:
    """What the page shows now, and the frame it is in."""

    def __init__(self, page, frames: list):
        self.page = page
        first = lambda key: next(((f, s) for f, s in frames if s.get(key)), (None, None))  # noqa: E731
        self.frame, self.form = first("password")
        self.step_frame, self.step = first("userOnly")
        self.main = frames[0][1] if frames else {}
        self.frames = frames
        self.errors = [text for _f, s in frames for text in s["errors"]]
        self.code = any(s["code"] for _f, s in frames)
        self.captcha = any(s["captcha"] for _f, s in frames)
        self.unsolved = any(s["unsolved"] for _f, s in frames)
        self.fresh = self.main.get("fresh", False)
        self.ready = bool(frames) and self.main.get("ready", False)

    def way(self, key: str):
        return next((f for f, s in self.frames if s.get(key)), None)


async def _look(page) -> _View:
    frames = []
    for frame in list(page.frames):
        if _CAPTCHA_FRAMES.search(frame.url or "") or frame.is_detached():
            continue
        try:
            frames.append((frame, await asyncio.wait_for(frame.evaluate(_LOOK), 3)))
        except Exception:
            if frame == page.main_frame:
                return _View(page, [])  # between two pages
    return _View(page, frames)


def _at(frame, name: str):
    return frame.locator(f'[data-psamvault="{name}"]').first


async def _click(locator) -> bool:
    """Click, also when something such as a cookie notice lies over the page."""
    try:
        await locator.click(timeout=_CLICK_MS, no_wait_after=True)
        return True
    except Exception as exc:
        if "performing click action" in str(exc):
            return True  # clicked, and only the next page is slow: a second click would send the form twice
        if "intercepts pointer events" not in str(exc):
            return False
    try:
        await locator.evaluate("e => e.click()")
        return True
    except Exception:
        return False


async def _fill(locator, value: str) -> bool:
    """Type into a field. False when the field did not take it."""
    try:
        await locator.focus(timeout=_CLICK_MS)
        await locator.fill(value, timeout=_CLICK_MS)
        if await locator.input_value(timeout=_CLICK_MS) == value:
            return True
        await locator.clear(timeout=_CLICK_MS)
        await locator.press_sequentially(value, delay=40, timeout=30_000)
        return True
    except Exception:
        return False


# ── The sign-in itself ────────────────────────────────────────────────────────


class _Stop(Exception):
    def __init__(self, failed_at: str | None, hint: str, **more):
        super().__init__(hint)
        self.result = {"failed_at": failed_at, "hint": hint, **more}


class _Login:
    def __init__(self, context, site: str, credentials: dict, saved_url: str | None, given_url: str | None,
                 selectors: dict, timeout_ms: int, steps: list[str]):
        self.context = context
        self.page = None
        self.site = site
        self.username = credentials.get("username") or ""
        self.password = credentials.get("password") or ""
        self.login_url = given_url or saved_url
        self.selectors = selectors
        self.wait = max(timeout_ms, 1000) / 1000
        self.steps = steps
        self.shots: dict = {}
        self.site_url = _address(site)
        self.trusted = [_host(u) for u in (self.site_url, saved_url, given_url) if u]
        self.plain_http = any(u.lower().startswith("http://") for u in (site, saved_url or "", given_url or ""))

    # Opening ----------------------------------------------------------------

    async def open(self) -> None:
        target = self.login_url or self.site_url
        if not target:
            raise _Stop("not_a_web_address", f"'{self.site}' is not a web address, so there is no page to open. "
                        "Save the address of the sign-in page as this entry's login URL.")
        self.page = await self.context.new_page()
        self.steps.append("browser_launched")
        try:
            await self._goto(target)
        except Exception as exc:
            host = _host(target)
            if self.login_url or host.startswith("www.") or "ERR_NAME_NOT_RESOLVED" not in str(exc):
                raise self._unreachable(target, exc) from None
            try:
                await self._goto(target.replace("://", "://www.", 1))
            except Exception:
                raise self._unreachable(target, exc) from None
        self.steps.append("navigated_to_site")

    async def _goto(self, url: str) -> None:
        await self.page.goto(url, wait_until="domcontentloaded", timeout=30_000)

    @staticmethod
    def _unreachable(url: str, exc: Exception) -> _Stop:
        reason = re.search(r"net::(ERR_\w+)|Timeout", str(exc))
        return _Stop("site_not_reached", f"{_plain(url)} could not be opened"
                     f"{' (' + (reason[1] or 'it took too long') + ')' if reason else ''}. "
                     "Check the address and the internet connection.", error_text=_first_line(exc))

    # Finding the form ---------------------------------------------------------

    async def find_form(self, had_session: bool) -> _View | None:
        """The page with the form. None when the saved session is still signed in."""
        start, clicked, tried_href = time.monotonic(), 0, False
        limit = start + self.wait
        while True:
            view = await _look(self.page)
            now = time.monotonic()
            if self.selectors.get("username_selector") or self.selectors.get("password_selector"):
                if await self._selector_visible():
                    return view
            elif view.form or (view.step and (view.step.get("sure") or clicked or self.login_url)):
                return view
            signed_in = any(s["signOut"] for _f, s in view.frames)
            if had_session and view.ready and self._trusts(self.page.url):
                if signed_in or (now - start > _SETTLE and not view.way("link")):
                    return None
            if view.ready and not signed_in and clicked < 2 and now - start > 0.3 + clicked * 3:
                if frame := view.way("link"):
                    clicked += 1
                    await self._follow(_at(frame, "link"))
                    limit = time.monotonic() + self.wait
                    continue
                if frame := (clicked or self.login_url) and view.way("emailWay"):
                    clicked += 1
                    await _click(_at(frame, "emailWay"))
                    limit = time.monotonic() + self.wait
                    continue
            if view.ready and not tried_href and now - start > 2 and view.main.get("href") and not clicked:
                tried_href = True
                if self._trusts(view.main["href"]):
                    await self._goto(view.main["href"])
                    limit = time.monotonic() + self.wait
                    continue
            if now > limit:
                break
            await asyncio.sleep(0.25)
        self._not_blocked(view)
        for name in ("username_selector", "password_selector"):
            if self.selectors.get(name):
                raise _Stop(f"{name}_not_found", f"Nothing on the page matches the {name} '{self.selectors[name]}'.")
        if self.login_url or clicked or tried_href:
            raise _Stop("username_field_not_found", "No sign-in form was found on this page. "
                        "You can sign in by hand in the browser window.")
        raise _Stop("login_link_not_found", f"No sign-in link was found on {_plain(self.page.url)}. "
                    "Save the address of the sign-in page as this entry's login URL.")

    async def _selector_visible(self) -> bool:
        for name in ("username_selector", "password_selector"):
            if self.selectors.get(name):
                try:
                    return await self.page.locator(self.selectors[name]).first.is_visible()
                except Exception:
                    return False
        return False

    async def _follow(self, link) -> None:
        """Click a sign-in link. It can open the form in place, on a new page or in a new tab."""
        before = set(self.context.pages)
        await _click(link)
        self.steps.append("followed_sign_in_link")
        for _ in range(4):
            await asyncio.sleep(0.25)
            new = [p for p in self.context.pages if p not in before]
            if new:
                self.page = new[-1]
                break
        try:
            await self.page.wait_for_load_state("domcontentloaded", timeout=15_000)
        except Exception:
            pass

    @staticmethod
    def _not_blocked(view: _View) -> None:
        if view.captcha:
            raise _Stop("captcha", "The site asks for a CAPTCHA. Solve it in the browser window and sign in there.",
                        captcha_detected=True)

    # Filling it in ------------------------------------------------------------

    def _trusts(self, url: str) -> bool:
        return any(_belongs(_host(url), own) for own in self.trusted)

    def _check_site(self, frame) -> None:
        url = frame.url if urlparse(frame.url).netloc else self.page.url
        for address in (url, self.page.url):
            if not self._trusts(address):
                raise _Stop("other_site", f"The sign-in page is on {_host(address)}, which is not {self.site}, so "
                            "nothing was typed there. If that is where you sign in, save "
                            f"{_plain(address)} as this entry's login URL and try again.")
        if urlparse(url).scheme != "https" and not self.plain_http and not _is_local(_host(url)):
            raise _Stop("not_encrypted", f"{_plain(url)} is not encrypted (http), so nothing was typed there. "
                        "If that is right, save this address as the entry's login URL.")

    async def _type(self, frame, name: str, value: str) -> None:
        selector = self.selectors.get(f"{name}_selector")
        field = self.page.locator(selector).first if selector else _at(frame, "user" if name == "username" else name)
        self._check_site(self.page.main_frame if selector else frame)
        if not await _fill(field, value):
            raise _Stop(f"{name}_not_typed", f"The {name} field on this page did not accept typing. "
                        "You can sign in by hand in the browser window.")
        self.steps.append(f"filled_{name}")

    async def _press(self, frame, field: str) -> None:
        if selector := self.selectors.get("submit_selector"):
            if not await _click(self.page.locator(selector).first):
                raise _Stop("submit_selector_not_found", f"Nothing on the page matches the submit_selector '{selector}'.")
            return
        # The page can have changed while typing, for example a button that was switched on.
        await _look(self.page)
        if await _at(frame, "send").count() and await _click(_at(frame, "send")):
            return
        try:
            await _at(frame, field).press("Enter", timeout=_CLICK_MS)
        except Exception:
            raise _Stop("submit_button_not_found", "The username and password are filled in, but no sign-in button "
                        "was found. Press it in the browser window.") from None

    async def fill(self, view: _View) -> _View:
        """Type both. Afterwards the password is in its field and nothing has been sent yet."""
        if self.selectors.get("username_selector") or self.selectors.get("password_selector"):
            frame = self.page.main_frame
            await self._type(frame, "username", self.username)
            if not self.selectors.get("password_selector"):
                view = await self._password_step(await _look(self.page), frame)
                frame = view.frame
            await self._type(frame, "password", self.password)
            return await _look(self.page)
        if view.form:
            if view.form["user"]:
                await self._type(view.frame, "username", self.username)
        else:
            await self._type(view.step_frame, "username", self.username)
            view = await self._password_step(view, view.step_frame)
        # Typing the username can redraw the form, so look again before the password goes in.
        view = await _look(self.page)
        if not view.form:
            view = await self._password_step(view, None)
        await self._type(view.frame, "password", self.password)
        return view

    async def _password_step(self, view: _View, frame) -> _View:
        """Get from the username to the page or box that asks for the password."""
        if view.form:
            return view
        before = set(view.errors)
        if frame:
            await self._press(frame, "user")
            self.steps.append("sent_username")
        limit, asked = time.monotonic() + max(self.wait, 8), False
        while time.monotonic() < limit:
            await asyncio.sleep(0.25)
            view = await _look(self.page)
            if view.form:
                return view
            if new := [text for text in view.errors if text not in before]:
                raise _Stop("login_rejected", "The site did not accept the username.", error_text=new[0])
            if not asked and (way := view.way("passwordWay")):
                asked = True
                await _click(_at(way, "passwordWay"))
        self._not_blocked(view)
        if view.code:
            raise _Stop("code_needed", "The site asks for a code instead of the password. "
                        "Enter it in the browser window.", code_needed=True)
        raise _Stop("password_field_not_found", "The username is filled in, but the site did not ask for a password. "
                    "You can go on by hand in the browser window.")

    # Sending it, and what the site says ----------------------------------------

    async def send(self, view: _View) -> None:
        for _ in range(20):  # some CAPTCHAs solve themselves within a few seconds
            view = await _look(self.page)
            if not view.unsolved:
                break
            await asyncio.sleep(0.25)
        else:
            raise _Stop("captcha", "The site asks for a CAPTCHA. The username and password are filled in: "
                        "solve it in the browser window and press the sign-in button.", captcha_detected=True)
        self.before = set(view.errors)
        try:
            await self.page.main_frame.evaluate("document.documentElement.setAttribute('data-psamvault-sent', '')")
        except Exception:
            pass
        await self._press(view.frame or self.page.main_frame, "password")
        self.steps.append("submitted_form")

    async def outcome(self) -> None:
        """Wait for the site's answer. Returns when signed in, raises _Stop otherwise."""
        limit = time.monotonic() + max(self.wait, _ANSWER)
        gone = again = 0
        while time.monotonic() < limit:
            await asyncio.sleep(0.25)
            if self.page.is_closed():
                raise _Stop("window_closed", "The browser window was closed before the site answered.")
            view = await _look(self.page)
            if not view.ready:
                gone = again = 0
                continue
            if view.form:
                gone = 0
                new = [text for text in view.errors if view.fresh or text not in self.before]
                again += view.fresh or bool(new)
                if again >= 3:
                    if view.captcha:
                        self._not_blocked(view)
                    raise _Stop("login_rejected", "The site did not accept the username and password.",
                                error_text=new[0] if new else None)
                continue
            gone += 1
            if gone < 4:
                continue
            if view.code:
                raise _Stop("code_needed", "The site accepted the password and asks for a code. "
                            "Enter it in the browser window.", code_needed=True)
            if view.captcha:
                self._not_blocked(view)
            return
        view = await _look(self.page)
        self._not_blocked(view)
        raise _Stop("no_answer", "The form was sent, but the page did not change. Look at the browser window.")


async def run_login_flow(
    browser,
    site_name: str,
    credentials: dict,
    login_url: str | None = None,
    username_selector: str | None = None,
    password_selector: str | None = None,
    submit_selector: str | None = None,
    timeout_ms: int = 8000,
    no_submit: bool = False,
) -> dict:
    """Sign in to ``site_name`` in a new window of ``browser`` and say how it went.

    ``credentials`` has username, password and perhaps the login_url saved with the entry;
    ``login_url`` is one given for this call. The window stays open whatever happens, so that a
    person can go on in it. ``finish_by_hand`` keeps the session if they do.
    """
    steps: list[str] = []
    storage_path = storage_file(site_name)
    saved = _saved_session(storage_path)
    try:
        context = await browser.new_context(storage_state=saved) if saved else await browser.new_context()
    except Exception:
        if not saved or not browser.is_connected():
            raise
        saved, context = None, await browser.new_context()  # an unusable session file
    if saved:
        steps.append("loaded_saved_session")
    login = _Login(
        context, site_name, credentials, credentials.get("login_url"), login_url,
        {"username_selector": username_selector, "password_selector": password_selector, "submit_selector": submit_selector},
        timeout_ms, steps,
    )
    outcome: dict = {}
    success = False
    try:
        await login.open()
        view = await login.find_form(bool(saved))
        if view is None:
            steps.append("session_reused_already_logged_in")
            success = True
        else:
            login.shots["login_page_screenshot"] = await _picture(login.page, f"{_safe(site_name)}_login_preview.png")
            view = await login.fill(view)
            if no_submit:
                outcome = {"hint": "The username and password are filled in, and the form was not sent."}
            else:
                await login.send(view)
                await login.outcome()
                success = True
                steps.append("signed_in")
    except _Stop as stop:
        outcome = stop.result
    except Exception as exc:
        closed = login.page is not None and login.page.is_closed()
        outcome = {
            "failed_at": "window_closed" if closed else "unexpected_error",
            "hint": "The browser window was closed." if closed else "Something unexpected happened on the page.",
            "error_text": _first_line(exc),
        }

    if success:
        try:
            await save_session(context, storage_path)
            steps.append("session_state_saved")
        except Exception:
            pass
        picture = await _picture(login.page, f"{_safe(site_name)}_logged_in.png")
        login.shots["login_page_screenshot"] = picture or login.shots.get("login_page_screenshot")
    elif outcome.get("captcha_detected"):
        # The password field shows dots, but a site can show the username.
        login.shots["captcha_screenshot"] = await _picture(login.page, f"{_safe(site_name)}_captcha.png")

    url = title = None
    if login.page is not None and not login.page.is_closed():
        url = _plain(login.page.url) if login.page.url.startswith("http") else None
        try:
            title = await asyncio.wait_for(login.page.title(), 3)
        except Exception:
            pass
    return _clean(
        build_result(success=success, site=site_name, steps=steps, url=url, title=title, **login.shots, **outcome),
        login.password,
    )


async def finish_by_hand(context, site_name: str, limit: float | None = None) -> bool:
    """After a CAPTCHA or a code: wait until the person is signed in, then keep the session.

    True when signed in, False when the window was closed first or ``limit`` seconds passed.
    """
    end = time.monotonic() + limit if limit else None
    done = 0
    while context.pages and context.browser.is_connected() and (end is None or time.monotonic() < end):
        await asyncio.sleep(1)
        try:
            page = context.pages[-1]
            view = await _look(page)
            waiting = not view.ready or view.form or view.step or view.code or view.captcha or view.way("link")
            done = 0 if waiting or not _belongs(_host(page.url), _host(_address(site_name) or "")) else done + 1
            if done >= 3:
                await save_session(context, storage_file(site_name))
                return True
        except Exception:
            done = 0
    return False
