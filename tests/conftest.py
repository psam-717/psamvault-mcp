"""Conftest shared fixtures — fixes import path for pytest on systems 
where another `tests` package shadows the local one."""

import os
import sys

# Ensure project root is first on sys.path so the local tests/ package
# is found before any installed `tests` packages (e.g. hermes-agent).
_project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _project_root in sys.path:
    sys.path.remove(_project_root)
sys.path.insert(0, _project_root)


import json
from pathlib import Path

import keyring
import pytest

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# ── In-memory keyring mock ────────────────────────────────────────────────────
_KEYRING_STORE: dict[str, str] = {}


def _mock_set_password(service: str, key: str, password: str) -> None:
    _KEYRING_STORE[f"{service}:{key}"] = password


def _mock_get_password(service: str, key: str) -> str | None:
    return _KEYRING_STORE.get(f"{service}:{key}")


def _mock_delete_password(service: str, key: str) -> None:
    _KEYRING_STORE.pop(f"{service}:{key}", None)


# Apply patches at module level (before any test or fixture runs).
keyring.set_password = _mock_set_password
keyring.get_password = _mock_get_password
keyring.delete_password = _mock_delete_password

# The in-memory functions above replace get/set/delete, but _prompt_risk() asks
# keyring.get_keyring() which backend is active. On a desktop that is Secret
# Service, so a bare pytest would talk to the real keyring (and one test
# asserted that it was not). CI sets PYTHON_KEYRING_BACKEND; pin the same null
# backend here so the suite does not depend on the machine.
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"
from keyring.backends.null import Keyring as _NullKeyring

keyring.set_keyring(_NullKeyring())

# Redirect ~/.psamvault to a temp directory so module-level _migrate_legacy_session()
# in session.py never touches the real user config.
import tempfile as _tempfile
_TEMP_HOME = Path(_tempfile.mkdtemp(prefix="psamvault_test_"))
_TEMP_PSAMVAULT = _TEMP_HOME / ".psamvault"
_TEMP_PSAMVAULT.mkdir(parents=True, exist_ok=True)
(_TEMP_PSAMVAULT / "session.json").write_text("{}")
Path.home = lambda: _TEMP_HOME


# ── Shared test constants ──────────────────────────────────────────────────────

TEST_VEK = bytes(range(32))  # deterministic 32-byte VEK
TEST_ACCESS_TOKEN = "test_access_token_abc123"
TEST_REFRESH_TOKEN = "test_refresh_token_xyz789"
TEST_KDF_SALT = "ab" * 16  # 32 hex bytes
TEST_SITE = "github.com"
TEST_USERNAME = "testuser"
TEST_PASSWORD = "testpass123"
TEST_CREDS = {"username": TEST_USERNAME, "password": TEST_PASSWORD, "notes": "test notes"}

_SERVICE = "psamvault"
_SESSION_KEYS = [
    "session.access_token",
    "session.refresh_token",
    "session.kdf_salt",
    "session.vek",
    "session.encrypted_vek",
    "session.vek_iv",
]


# ── Helpers ────────────────────────────────────────────────────────────────────

def encrypt_test_creds() -> tuple[str, str]:
    """Encrypt TEST_CREDS with TEST_VEK for use in API responses.

    Returns (encrypted_blob_hex, iv_hex).
    """
    iv = os.urandom(12)
    aesgcm = AESGCM(TEST_VEK)
    payload = json.dumps(TEST_CREDS).encode("utf-8")
    ciphertext = aesgcm.encrypt(iv, payload, None)
    return ciphertext.hex(), iv.hex()


def write_keychain_entries() -> None:
    """Write all test session keys into the null keyring backend."""
    entries = {
        "session.access_token": TEST_ACCESS_TOKEN,
        "session.refresh_token": TEST_REFRESH_TOKEN,
        "session.kdf_salt": TEST_KDF_SALT,
        "session.vek": TEST_VEK.hex(),
        "session.encrypted_vek": "deadbeef",
        "session.vek_iv": "cafebabe",
    }
    for key, value in entries.items():
        keyring.set_password(_SERVICE, key, value)


def clear_keychain_entries() -> None:
    """Remove all test session keys from the null keyring backend."""
    for key in _SESSION_KEYS:
        try:
            keyring.delete_password(_SERVICE, key)
        except keyring.errors.PasswordDeleteError:
            pass


# ── Fixtures ───────────────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def _reset_pypi_index_cache():
    """Clear version_check's per-process PyPI payload cache around every test.

    The cache is what makes `--apply` cost one index round-trip instead of two; in a test session it
    would let one test's fake response answer the next test's question.
    """
    from mcp_server import version_check

    version_check._INDEX_CACHE = None
    yield
    version_check._INDEX_CACHE = None


@pytest.fixture
def vek() -> bytes:
    """Return the deterministic test VEK."""
    return TEST_VEK


@pytest.fixture
def sample_creds() -> dict:
    """Return sample decrypted credential data."""
    return dict(TEST_CREDS)


@pytest.fixture
def encrypted_entry() -> tuple[str, str]:
    """Return a pre-encrypted vault entry (blob_hex, iv_hex)."""
    return encrypt_test_creds()


@pytest.fixture
def session_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a temporary session.json presence marker and return its path.

    Also writes session keys into the in-memory keyring, and patches
    mcp_server.session.SESSION_FILE to point at the temp file.
    Cleans up keychain entries after the test.
    """
    import mcp_server.session

    session_dir = tmp_path / ".psamvault"
    session_dir.mkdir(parents=True)
    sf = session_dir / "session.json"
    sf.write_text("{}")

    write_keychain_entries()

    monkeypatch.setattr(mcp_server.session, "SESSION_FILE", sf)

    yield sf

    clear_keychain_entries()


@pytest.fixture
def mock_session(session_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Set up a fully mocked session environment.

    Overrides SESSION_FILE and Path.home() so tests don't touch the real
    ~/.psamvault directory. Writes keychain entries so session functions
    work naturally.
    """
    monkeypatch.setattr("mcp_server.session.SESSION_FILE", session_file)
    monkeypatch.setattr(Path, "home", lambda: session_file.parent.parent)

    yield

    clear_keychain_entries()


@pytest.fixture
def mock_tool_deps(mock_session, monkeypatch: pytest.MonkeyPatch) -> None:
    """Set up all dependencies needed by tools.py tests."""
    import mcp_server.tools

    monkeypatch.setattr(mcp_server.tools, "is_logged_in", lambda: True)
    monkeypatch.setattr(mcp_server.tools, "get_access_token", lambda: TEST_ACCESS_TOKEN)
    monkeypatch.setattr(mcp_server.tools, "get_vek", lambda: TEST_VEK)

    # Async mocks — the real functions are async def, so lambdas would fail when awaited
    async def _mock_decrypt(site):
        return dict(TEST_CREDS)

    monkeypatch.setattr(
        mcp_server.tools, "_decrypt_site_credential",
        _mock_decrypt,
    )

    yield


@pytest.fixture
def audit_policy(request):
    """``mcp_use: audit``, for tests about what a tool does once it may run.

    With no policy file only the starter tools may use a secret, which
    ``test_default_policy.py`` covers.
    """
    # mock_tool_deps moves the home directory, so it has to go first.
    if "mock_tool_deps" in request.fixturenames:
        request.getfixturevalue("mock_tool_deps")
    target = Path.home() / ".psamvault" / "policy.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    before = target.read_bytes() if target.exists() else None
    target.write_text('{"mcp_use": "audit"}', encoding="utf-8")
    target.chmod(0o600)
    yield target
    if before is None:
        target.unlink(missing_ok=True)
    else:
        target.write_bytes(before)
