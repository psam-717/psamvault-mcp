"""Small websites for the sign-in tests, one per host name under ``.test``.

They run on this computer, and the browser is told to look for ``*.test`` here. Each one has a way
of signing in that real sites use. Everything that is posted to them is kept in ``Sites.posts``.
"""

import datetime
import ipaddress
import json
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

USER = "ada@example.test"
PASSWORD = 'S3cret-pw"x'  # the quote is there because an error message writes it differently

HOME = "<h1>Welcome back</h1><a href=/logout>Sign out</a>"
LINK = "<h1>Shop</h1><a href=/login>Sign in</a>"
BUTTON = "<button type=submit>Log in</button>"
SEND = """<script>
function send(event, then) {
  event.preventDefault();
  fetch('/api', {method: 'POST', body: new URLSearchParams(new FormData(event.target))})
    .then(answer => answer.json()).then(then);
}
</script>"""


def form(button=BUTTON, before="", between="", password="type=password"):
    return f"""{before}<form method=post action=/login>
      <label for=u>Email</label><input id=u name=username type=text>{between}
      <label for=p>Password</label><input id=p name=password {password}>{button}</form>"""


TWO_STEPS = SEND + """<form onsubmit="send(event, r => { if (r.ok) location = '/home' })">
  <div id=one><label for=u>Email</label><input id=u name=username type=email>
    <button type=button onclick="one.style.display='none'; two.style.display='block'">Next</button></div>
  <div id=two style="display:none"><label for=p>Password</label><input id=p name=password type=password>
    <button>Sign in</button></div></form>"""

SINGLE_PAGE = "<div id=root>Loading</div>" + SEND + """<script>
  const signedIn = r => { if (r.ok) { history.pushState({}, '', '/app'); root.innerHTML = '<h1>App</h1>'; } };
  const FORM = `<form onsubmit="send(event, signedIn)"><input name=username placeholder=Email>
    <input name=password type=password placeholder=Password><button>Log in</button></form>`;
  const open_ = () => { history.pushState({}, '', '/login'); root.innerHTML = '...';
                        setTimeout(() => root.innerHTML = FORM, 1200); };
  setTimeout(() => root.innerHTML = '<a href="#" onclick="event.preventDefault(); open_()">Log in</a>', 1500);
</script>"""

SHADOW = """<sign-in></sign-in><script>
  customElements.define('sign-in', class extends HTMLElement { connectedCallback() {
    this.attachShadow({mode: 'open'}).innerHTML = `%s`; } });
</script>""" % form()

ROBOT = "<iframe src=/recaptcha/box width=300 height=80></iframe>"

# host name (without .test) -> {path: page}. "wrong" is the answer to a wrong password, "right" the
# page after the right one; a page that starts with "/" is a redirect.
SITES = {
    "link": {"/": LINK, "/login": form()},
    "form-on-home": {"/": form()},
    "two-steps": {"/": LINK, "/login": TWO_STEPS},
    "two-pages": {
        "/": LINK,
        "/login": "<form action=/login/password><label for=u>Email</label><input id=u name=u type=email>"
                  "<button>Continue</button></form>",
        "/login/password": f"<form method=post action=/login><input type=hidden name=username value='{USER}'>"
                           "<label for=p>Password</label><input id=p name=password type=password>"
                           "<button>Log in</button></form>",
    },
    "single-page": {"/": SINGLE_PAGE},
    "same-address": {"/": LINK, "/login": SEND + "<div id=root><form onsubmit=\"send(event, r => { if (r.ok) "
                     "root.innerHTML = '<h1>Hello</h1>' })\"><input name=username placeholder=Email>"
                     "<input name=password type=password><button>Log in</button></form></div>"},
    "pop-up": {"/": "<button onclick=\"box.style.display='block'\">Sign in</button>"
                    f"<div id=box style='display:none'>{form()}</div>"},
    "new-tab": {"/": "<a href=/login target=_blank>Log in</a>", "/login": form()},
    "shadow": {"/": LINK, "/login": SHADOW},
    "frame": {"/": LINK, "/login": "<iframe src=/inner width=400 height=300></iframe>", "/inner": form()},
    "google-first": {"/": LINK, "/login": form(before="<button onclick=\"location='/oauth'\">Sign in with Google"
                                                      "</button>"), "/oauth": "Google"},
    "google-link-first": {"/": "<a href='https://elsewhere.test/login'>Sign in with Google</a> "
                               "<a href=/login>Sign in</a>", "/login": form()},
    "link-over-form": {"/": LINK, "/login": form(before="<nav><a href=/other>Sign in</a></nav>"), "/other": "Other"},
    "join-or-login": {"/": "<a href=/login>Join/Login</a>", "/login": form()},
    "show-password": {"/": LINK, "/login": form(between="<button type=button aria-label='Show password'>o</button>"
                                                        "<a href=/forgot aria-label='Forgot password'>?</a>")},
    "newsletter": {"/": LINK, "/login": "<form action=/news><label for=n>Email newsletter</label>"
                                        "<input id=n type=email name=n><button>Subscribe</button></form>" + form()},
    "no-button": {"/": LINK, "/login": form(button="<div onclick='this.parentNode.submit()'>&rarr;</div>")},
    "cookie-notice": {"/": LINK, "/login": form() + "<div style='position:fixed;inset:0;background:#0008'>"
                                                    "<button>Accept all</button></div>"},
    "slow": {"/": LINK, "/login": form(), "delay": 5},
    "home-moves": {"/": "/dash", "/login": form(), "/dash": HOME},
    "wrong-alert": {"/": LINK, "/login": form(), "wrong": "<div role=alert>Incorrect username or password.</div>" + form()},
    "wrong-moves": {"/": LINK, "/login": form(), "wrong": "/login/failed",
                    "/login/failed": "<p>Those details did not match.</p>" + form()},
    "wrong-repeats": {"/": LINK, "/login": form(), "wrong": "<div role=alert>[posted] is not right</div>" + form()},
    "code": {"/": LINK, "/login": form(), "right": "/two-factor",
             "/two-factor": "<form method=post action=/code><label for=c>Authentication code</label>"
                            "<input id=c name=otp autocomplete=one-time-code><button>Verify</button></form>"},
    "robot-after": {"/": LINK, "/login": form(), "/recaptcha/box": "I am not a robot", "refuse": True,
                    "wrong": ROBOT + form()},
    "robot-before": {"/": LINK, "/login": ROBOT + form(between="<textarea name=g-recaptcha-response "
                                                               "style='display:none'></textarea>"),
                     "/recaptcha/box": "I am not a robot"},
    "own-subdomain": {"/": "<a href='https://accounts.own-subdomain.test/login'>Log in</a>"},
    "accounts.own-subdomain": {"/login": form()},
    "leads-away": {"/": "<a href='https://elsewhere.test/login'>Log in</a>"},
    "elsewhere": {"/": LINK, "/login": form()},
    "not-encrypted": {"/": "<a href='http://not-encrypted.test/login'>Log in</a>", "/login": form()},
    "locked-field": {"/": LINK, "/login": form(password="type=password readonly")},
    "nothing": {"/": "<h1>Nothing here</h1>"},
}


class Sites:
    def __init__(self, folder):
        self.posts: list[tuple[str, str, dict]] = []
        self._servers = [self._server(), self._server()]
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(_certificate(folder))
        self._servers[0].socket = context.wrap_socket(self._servers[0].socket, server_side=True)
        for server in self._servers:
            threading.Thread(target=server.serve_forever, daemon=True).start()
        secure, plain = (server.server_address[1] for server in self._servers)
        self.browser_args = [
            f"--host-resolver-rules=MAP *.test:443 127.0.0.1:{secure}, MAP *.test:80 127.0.0.1:{plain}",
            "--ignore-certificate-errors", "--no-proxy-server",
        ]

    def posted_to(self, site: str) -> list[dict]:
        return [fields for host, _path, fields in self.posts if host == f"{site}.test"]

    def close(self) -> None:
        for server in self._servers:
            server.shutdown()
            server.server_close()

    def _server(self) -> ThreadingHTTPServer:
        handler = type("Handler", (_Handler,), {"posts": self.posts})
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        server.daemon_threads = True
        return server


class _Handler(BaseHTTPRequestHandler):
    posts: list

    def log_message(self, *_args):
        pass

    def _send(self, page: str, status=200, cookie=None, kind="text/html; charset=utf-8"):
        moved = page.startswith("/") and kind.startswith("text/html")
        body = b"" if moved else (page if kind != "text/html; charset=utf-8" else f"<!doctype html><title>Test</title>{page}").encode()
        self.send_response(303 if moved else status)
        if moved:
            self.send_header("Location", page)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _site(self) -> dict:
        self.host = self.headers["Host"].split(":")[0]
        return SITES.get(self.host.removesuffix(".test"), {})

    def do_GET(self):  # noqa: N802
        site, path = self._site(), urlparse(self.path).path
        signed_in = "session=good" in (self.headers.get("Cookie") or "")
        if path == "/home" or (path == "/" and signed_in and site.get("/") != "/dash"):
            return self._send(HOME)
        if (path == "/login" and signed_in) or (path == "/dash" and not signed_in):
            return self._send("/" if signed_in else "/login")
        page = site.get(path)
        return self._send(page or "Not found", 200 if page else 404)

    def do_POST(self):  # noqa: N802
        site, path = self._site(), urlparse(self.path).path
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        fields = {name: values[0] for name, values in parse_qs(body).items()}
        self.posts.append((self.host, path, fields))
        time.sleep(site.get("delay", 0))
        right = fields.get("username") == USER and fields.get("password") == PASSWORD and not site.get("refuse")
        cookie = "session=good; Path=/; Max-Age=9999"
        if path == "/code":
            return self._send("/home", cookie=cookie)
        if path == "/api":
            return self._send(json.dumps({"ok": right}), cookie=cookie if right else None, kind="application/json")
        if right:
            return self._send(site.get("right", "/home"), cookie=None if "right" in site else cookie)
        wrong = site.get("wrong", "<div role=alert>Fill in both fields.</div>" + form())
        return self._send(wrong.replace("[posted]", fields.get("password", "")))


def _certificate(folder) -> str:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(1).not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=2))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
        .sign(key, hashes.SHA256())
    )
    path = folder / "test-site.pem"
    path.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        + certificate.public_bytes(serialization.Encoding.PEM)
    )
    return str(path)
