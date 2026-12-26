"""Decide, ask, and audit before a gated tool reads the VEK.

Order, for one call of a tool that decrypts a secret:

1. Read ``policy.json`` and compute the plan (no keychain, no network).
2. When the plan says to ask, elicit. Nothing is sent when the client has
   no form elicitation or there is no session. A sent prompt that errors,
   times out, or is cancelled is still unanswered, and the audit ``ask``
   bit records that the request was sent.
3. Append one audit row. A write failure is ignored.
4. Return a refusal, or ``None`` so the tool may continue.

The destination check stays inside the tool, after this returns ``None`` and
after ``get_vek()``. It needs the decrypted service identity. A tool that is
not allowed never reaches it and never reads the VEK.
"""

from __future__ import annotations

import asyncio
import shlex
from dataclasses import dataclass
from typing import Any

from mcp_server import audit, mcp_use, policy
from mcp_server.log import get_logger

logger = get_logger()

# The SDK's elicit_form does not take a timeout, and the stdio session's read
# timeout is unset, so a host that never answers would wait forever. Bound it.
ELICIT_TIMEOUT_SECONDS = 300

_ASK_SCHEMA = {
    "type": "object",
    "properties": {
        "allow": {
            "type": "boolean",
            "title": "Allow",
            "description": "Yes allows this tool to use the stored secret once. No refuses it.",
        }
    },
    "required": ["allow"],
}


class AskRequired(Exception):
    """Modern-era ask: the handler must return InputRequiredResult instead of calling back.

    Raised by ``elicit`` on a 2026-07-28 connection before anything is decrypted or audited.
    ``main._sdk_call_tool`` catches it, stores the pending question and returns it to the client;
    the client retries the same tool call with the answer in ``input_responses``.
    """

    def __init__(self, tool: str, entry: str) -> None:
        self.tool = tool
        self.entry = entry or ""
        self.message = f"Allow {tool} to use {self.entry}?"
        self.schema = _ASK_SCHEMA
        super().__init__(self.message)


def form_supported(session: Any) -> bool:
    """True when this client can answer a yes/no form.

    No session and no elicitation capability are unsupported. A client that
    advertises only URL elicitation cannot answer the form. An empty
    elicitation capability is the older form-mode advertisement.
    """
    if session is None:
        return False
    params = getattr(session, "client_params", None)
    if params is None:
        return False
    capabilities = getattr(params, "capabilities", None)
    elicitation = getattr(capabilities, "elicitation", None)
    if elicitation is None:
        return False
    form = getattr(elicitation, "form", None)
    url = getattr(elicitation, "url", None)
    if form is None and url is not None:
        return False
    return True


def accepted_from_action(action: str | None, content: Any) -> bool | None:
    """Map an elicitation result onto finalize's ``accepted`` flag.

    ``True`` keeps the allow. ``False`` is a no (``ask-declined``). ``None``
    is a prompt that did not complete (``ask-unanswered``).
    """
    if action == "decline":
        return False
    if action != "accept":
        return None
    if not isinstance(content, dict):
        return None
    allow = content.get("allow")
    if allow is True:
        return True
    if allow is False:
        return False
    return None


def _current_session() -> Any:
    try:
        from mcp_server.main import current_session
    except Exception:
        return None
    try:
        return current_session()
    except Exception:
        return None


# Protocol 2026-07-28 retires server-initiated requests (the back-channel), so
# ServerSession.elicit_form cannot ask a human on such a connection.
_FIRST_NO_BACKCHANNEL_PROTOCOL = "2026-07-28"


def _back_channel_supported() -> bool:
    """False on a 2026-07-28-or-newer session, where elicitation must be returned as input_required."""
    try:
        from mcp_server.main import current_protocol_version
        version = current_protocol_version()
    except Exception:
        return True
    if not version:
        return True
    return str(version) < _FIRST_NO_BACKCHANNEL_PROTOCOL


@dataclass(frozen=True)
class ElicitOutcome:
    """Whether ``elicitation/create`` was sent, and the human's answer.

    ``sent`` is false when there is no session or the client cannot take a
    form, so nothing is written to the wire. It is true once ``elicit_form``
    (or ``elicit``) is invoked: that method sends the request and then waits.
    A decline, cancel, empty accept, timeout, or error after that send stays
    ``sent`` true. ``accepted`` is true, false, or None (no usable answer).
    """

    sent: bool
    accepted: bool | None


async def elicit(tool: str, entry: str) -> ElicitOutcome:
    """Ask the human.

    Two eras, one rule (nothing is decrypted before a yes):

    * Legacy (2025-11-25 and earlier): ``session.elicit_form`` with
      ``requested_schema`` sends a server-initiated form request and waits.
    * Modern (2026-07-28+): there is no back-channel. The first call raises
      :class:`AskRequired`; the SDK adapter returns ``InputRequiredResult`` and
      the client retries with the answer. On the retry the adapter exposes the
      answer through ``current_modern_ask_reply()`` and this function maps it
      exactly like the legacy result (yes keeps the allow; everything else is
      a refusal, with ``sent=True`` because a prompt was requested).
    * A missing session or a client without form elicitation returns
      ``sent=False`` and sends nothing.
    """
    session = _current_session()
    if not form_supported(session):
        return ElicitOutcome(False, None)
    if not _back_channel_supported():
        try:
            from mcp_server.main import current_modern_ask_reply
            reply = current_modern_ask_reply()
        except Exception:
            reply = None
        if reply is None:
            raise AskRequired(tool, entry or "")
        if not reply.get("valid"):
            return ElicitOutcome(False, None)
        if reply.get("tool") != tool or reply.get("entry") != (entry or ""):
            return ElicitOutcome(True, None)
        answer = reply.get("answer")
        action = getattr(answer, "action", None)
        content = getattr(answer, "content", None)
        if action is None and isinstance(answer, dict):
            action = answer.get("action")
            content = answer.get("content")
        return ElicitOutcome(True, accepted_from_action(action, content))
    method = getattr(session, "elicit_form", None) or getattr(session, "elicit", None)
    if method is None:
        return ElicitOutcome(False, None)
    try:
        result = await asyncio.wait_for(
            method(
                message=f"Allow {tool} to use {entry}?",
                requested_schema=_ASK_SCHEMA,
            ),
            timeout=ELICIT_TIMEOUT_SECONDS,
        )
    except Exception:
        return ElicitOutcome(True, None)
    return ElicitOutcome(
        True,
        accepted_from_action(getattr(result, "action", None), getattr(result, "content", None)),
    )


def _coerce_outcome(result: ElicitOutcome | bool | None) -> ElicitOutcome:
    """Normalise ``elicit`` and a test double that still returns yes/no/None."""
    if isinstance(result, ElicitOutcome):
        return result
    if result is True or result is False:
        return ElicitOutcome(True, result)
    return ElicitOutcome(True, None)


def _refusal(tool: str, entry: str | None, reason: str, mode: str, loaded: policy.Policy | None) -> dict:
    shown = entry if entry else ""
    if reason == mcp_use.REASON_NOT_LISTED:
        command = f"psamvault policy allow-tool {shlex.quote(shown)} {shlex.quote(tool)}"
        if loaded is not None and policy.entry_mode(loaded, shown):
            why = f"mcp_use is {mode} for this entry. "
        elif loaded is not None and not loaded.mcp_use_chosen:
            why = "mcp_use is not set, so a human has to list this tool for the entry. "
        else:
            why = f"mcp_use is {mode}. "
        if loaded is not None and loaded.warnings:
            why += "policy.json was not fully applied: " + "; ".join(loaded.warnings) + ". "
        text = (
            f"STOP. {tool} is not allowed to use {shown!r}. "
            f"{why}"
            f"A human allows it by running this in a terminal: {command}. "
            "Do not retry this call. Do not edit ~/.psamvault/policy.json. "
            "Do not run psamvault yourself. Do not use another tool to obtain the secret."
        )
    elif reason == mcp_use.REASON_ASK_DECLINED:
        text = (
            f"STOP. The human said no to {tool} using {shown!r}. "
            "Do not retry this call. Do not ask again. "
            "Do not use another tool to obtain the secret."
        )
    else:
        text = (
            f"STOP. {tool} needed a yes before using {shown!r}, and no answer was received "
            "(the host has no elicitation form, or the prompt failed, timed out, or was cancelled). "
            "Do not retry this call. Do not use another tool to obtain the secret."
        )
    return {
        "error": text,
        "decision": mcp_use.DENY,
        "reason": reason,
        "mcp_use": mode,
    }


async def before_use(
    tool: str,
    entry: str | None,
    *,
    program: str | None = None,
    shell: bool | None = None,
) -> dict | None:
    """Audit the decision and return a refusal, or ``None`` to continue.

    ``program`` and ``shell`` go on the audit row of ``run_with_credential``.

    ``None`` means the tool may read the VEK. A refusal is returned instead
    of that read. This never raises.
    """
    loaded: policy.Policy | None = None
    try:
        loaded = policy.load()
        plan = policy.mcp_plan(loaded, entry or "", tool)
        accepted: bool | None = None
        sent = False
        if plan.ask:
            try:
                outcome = _coerce_outcome(await elicit(tool, entry or ""))
            except AskRequired:
                raise
            except Exception:
                # The ask was entered and then failed. Count it as sent so a
                # timeout or client error is not recorded like "never asked".
                outcome = ElicitOutcome(True, None)
            sent = outcome.sent
            accepted = outcome.accepted
        decision, reason = mcp_use.finalize(
            plan.decision,
            plan.reason,
            ask=plan.ask,
            accepted=accepted,
        )
        mode = plan.mcp_use
        asked = sent
    except AskRequired:
        raise
    except Exception as exc:
        # A bug in the checker must not decrypt. not-listed is the closed reason
        # a human can answer with allow-tool; the real mode could not be read.
        logger.warning("mcp-use decision failed closed: %s", type(exc).__name__)
        decision, reason, mode, asked = (
            mcp_use.DENY,
            mcp_use.REASON_NOT_LISTED,
            mcp_use.MODE_ENFORCE,
            False,
        )

    try:
        audit.record_mcp_use(
            tool=tool,
            entry=entry if entry else None,
            decision=decision,
            reason=reason,
            mcp_use=mode,
            ask=asked,
            program=program,
            shell=shell,
        )
    except Exception as exc:
        logger.warning("mcp-use audit was not written: %s", type(exc).__name__)

    if decision != mcp_use.ALLOW:
        return _refusal(tool, entry, reason, mode, loaded)
    return None
