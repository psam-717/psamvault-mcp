"""Vault entries as they are stored: version 1, and version 2 that is bound to its place.

A version 2 entry is encrypted together with the account, its kind and its id. Its name, and the login
URL of a site, are sealed inside. A server that answers with another entry, or puts one entry's contents
in another's row, is caught here.

The CLI (0.9 and later) has the same code in ``crypto_v2.py``. ``tests/vectors/crypto_v2.json`` is the
same file in both repositories. Change neither side without the other.
"""

from __future__ import annotations

import base64
import json
import os
import uuid

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from mcp_server import crypto

VAULT, API_KEY = "vault", "api_key"
_NAME_FIELD = {VAULT: "site_name", API_KEY: "name"}
_OLD_OPEN = {VAULT: crypto.decrypt_credentials, API_KEY: crypto.decrypt_api_key}


class EntryMismatch(Exception):
    """The entry could not be opened as the one that was asked for."""


def user_id(access_token: str) -> str:
    """The account a session belongs to, from its access token."""
    payload = access_token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    return claims["sub"]


def is_bound(row: dict) -> bool:
    """True for version 2, where only what is sealed inside can be believed."""
    return row.get("format_version", 1) == 2


def stored_name(kind: str, row: dict, asked: str | None = None) -> str:
    """The name to check: the stored one an API key lookup resolved, or else what was asked for."""
    return getattr(row, "resolved_name", None) or asked or row[_NAME_FIELD[kind]]


def open_row(vek: bytes, access_token: str, kind: str, row: dict, asked: str | None = None) -> dict:
    """The contents of one entry. ``asked`` is the name the caller wanted.

    Raises :class:`EntryMismatch` for a version 2 entry that is not the one asked for, and InvalidTag for
    any other row that does not open.
    """
    if not is_bound(row):
        try:
            return _OLD_OPEN[kind](vek=vek, encrypted_blob=row["encrypted_blob"], iv=row["iv"])
        except (KeyError, TypeError, ValueError) as exc:
            # Not hex, not JSON or a missing field: no more readable than a wrong key.
            raise InvalidTag from exc
    name = stored_name(kind, row, asked)
    try:
        return open_entry(
            vek, user_id(access_token), kind, row["id"], name, row["encrypted_blob"], row["iv"]
        )
    except (InvalidTag, KeyError, TypeError, ValueError, IndexError) as exc:
        raise EntryMismatch(
            f"The server's answer for '{name}' is not that entry, or it was changed. Nothing was used. "
            "If you just logged in to another account, try again. Otherwise tell the user."
        ) from exc


def seal(vek: bytes, access_token: str, auth_version: int, kind: str, name: str, data: dict) -> dict:
    """The encrypted fields for a new entry, in the version this account uses."""
    if auth_version != 2:
        if kind == VAULT:
            blob, iv = crypto.encrypt_credentials(vek, data["username"], data["password"], data["notes"])
        else:
            blob, iv = crypto.encrypt_api_key(vek, data["service"], data["api_key"], data["notes"])
        return {"encrypted_blob": blob, "iv": iv}
    entry_id = str(uuid.uuid4())
    if kind == VAULT:
        data = {"login_url": None, **data}
    blob, iv = seal_entry(vek, user_id(access_token), kind, entry_id, name, data)
    return {"encrypted_blob": blob, "iv": iv, "id": entry_id, "format_version": 2}


# ── version 2 ─────────────────────────────────────────────────────────────────


def _bound_to(user: str, kind: str, entry_id: str) -> bytes:
    return f"psamvault/v2|{user}|{kind}|{entry_id}".encode()


def _normalised(name: str) -> str:
    """As the server stores names."""
    return name.strip().lower()


def seal_entry(vek: bytes, user: str, kind: str, entry_id: str, name: str, data: dict) -> tuple[str, str]:
    """``(encrypted_blob_hex, iv_hex)``"""
    plaintext = json.dumps({**data, "name": _normalised(name)}).encode("utf-8")
    iv = os.urandom(12)
    return AESGCM(vek).encrypt(iv, plaintext, _bound_to(user, kind, entry_id)).hex(), iv.hex()


def open_entry(vek: bytes, user: str, kind: str, entry_id: str, name: str, encrypted_blob: str, iv: str) -> dict:
    """Raises InvalidTag when the entry was moved, renamed or changed, or the key is not the right one."""
    plaintext = AESGCM(vek).decrypt(
        bytes.fromhex(iv), bytes.fromhex(encrypted_blob), _bound_to(user, kind, entry_id)
    )
    data = json.loads(plaintext.decode("utf-8"))
    if data.pop("name", None) != _normalised(name):
        raise InvalidTag
    return data
