"""Approval gates for agent tool calls.

The core rule: **a pending approval parks the run, it never proceeds.** Skipping it
would mean the model executes work the user has not seen, which is the entire
failure mode this module exists to prevent.

Semantics, chosen to be predictable rather than clever:

* ``allow_once``    — this call only.
* ``allow_session`` — this exact tool **for this run**, so later calls skip the
  prompt. Scoped by tool name *and* by the resolved target: approving "write
  notes.txt" does not approve "write autoexec.bat", which is what a name-only
  scope would have done. The UI labels it "this tool" and shows the target.
* ``deny``          — the call does not run, and the refusal is fed back to the
  model as the tool result so it can choose another path instead of retrying.

Naming the tool alone was the original design, and the argument against it was
"approving `npm test` should not approve every later command". The same argument
applies with more force to `write_file` and `run_command`: a session-wide pass on
`write_file` is a pass on every target in the folder, including a `.bat`. The
scope is therefore **tool + resolved target**, and when a call has no single
target (a search over many files) it is scoped to the tool + the search root.

Timeouts deny. A run whose user walked away must not accumulate permissions by
defaulting to yes.
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

Decision = Literal["allow_once", "allow_session", "deny"]

#: Directory-local routine file writes that a conversation-level ``allow_session``
#: grant may cover across runs in the same conversation. Never includes commands,
#: memory/KB mutations, network egress, MCP or sub-agents.
CONVERSATION_WRITE_TOOLS = frozenset({"write_file", "edit_file", "create_directory"})

# A pending decision older than this is denied automatically. Long enough for a
# user to read a diff, short enough that an abandoned run does not hold a worker
# thread indefinitely.
APPROVAL_TIMEOUT_SECONDS = 600


def approval_scope(preview: dict[str, Any]) -> str:
    """The identity a session-wide allowance covers.

    Built from the **resolved** values in the preview, never from raw model text:
    `notes.txt` and `./notes.txt` are the same target, and `NOTES.TXT` is the same
    file on Windows. Using the sandbox's own resolution means the scope key cannot
    be made to look different (or the same) by spelling.

    **A tool with no `path` must not degrade to an empty scope** (audit M15,
    2026-11-29). `memory_add_note`, `move_path` and every `mcp__*` call have no
    `path` key, so this returned `""` — and `""` is the same key for every call.
    One "always allow this session" click then granted the whole *tool*, for any
    arguments: unlimited persistent memory writes (which the model then receives on
    every later request) and unlimited moves. `api/tools.py` advertises those very
    tools as "approve every call", so the code contradicted its own catalogue.

    The fix derives identity from **everything the preview resolved**: the path, the
    argv, the source/destination pair, the MCP server + tool, and finally the raw
    arguments when nothing more specific exists. A scope that differs per call is
    the honest outcome — a tool whose target cannot be named has no stable identity
    to grant.
    """
    parts: list[str] = []
    for key in ("path", "source", "destination"):
        value = str(preview.get(key) or "").strip().lower()
        if value:
            parts.append(f"{key}={value}")
    argv = preview.get("argv")
    if isinstance(argv, list) and argv:
        # A command's identity includes its arguments: `npm test` and
        # `npm publish` are different commands. Preserve case: `--Config` and
        # `--config` or case-sensitive script paths are not interchangeable.
        parts.append("argv=" + "\u0001".join(str(item) for item in argv))
    server = str(preview.get("server") or "").strip().lower()
    mcp_tool = str(preview.get("mcp_tool") or "").strip().lower()
    if server or mcp_tool:
        parts.append(f"mcp={server}/{mcp_tool}")
    scope = str(preview.get("scope") or "").strip().lower()
    if scope:
        parts.append(f"scope={scope}")
    # Free-text payloads that the preview already resolved. `memory_add_note`
    # carries the note body here, so two different notes must be two scopes —
    # otherwise one "always allow" grants unlimited persistent memory writes, and
    # every later request receives them (`audit M15`).
    body = str(preview.get("text") or "").strip().lower()
    if body:
        parts.append("text=" + body)
    arguments = preview.get("arguments")
    if isinstance(arguments, dict) and arguments:
        # Last resort, and deliberately **included** rather than omitted: without it
        # every argument-free identity collapses into the same key again.
        try:
            rendered = json.dumps(arguments, sort_keys=True, ensure_ascii=False)
        except (TypeError, ValueError):
            rendered = repr(arguments)
        parts.append("args=" + rendered)
    if not parts:
        # Nothing resolved: refuse to produce a shared, empty identity. Callers treat
        # an empty scope as "always ask" (see `register`), which is the safe default.
        return ""
    return "\u0000".join(parts)


@dataclass
class ApprovalRequest:
    id: str
    run_id: str
    tool: str
    arguments: dict[str, Any]
    preview: dict[str, Any]
    created_at: float
    decision: Decision | None = None
    decided_at: float | None = None
    conversation_id: str | None = None
    timed_out: bool = False
    _event: threading.Event = field(default_factory=threading.Event, repr=False)

    def to_dict(self) -> dict[str, Any]:
        """Payload for the event stream. Never includes the decision event itself.

        ``arguments`` is always the real tool arguments at the top level (never
        `preview.arguments`, which most previews do not carry).
        """
        return {
            "approval_id": self.id,
            "run_id": self.run_id,
            "tool": self.tool,
            "arguments": dict(self.arguments),
            "preview": self.preview,
            "created_at": self.created_at,
            "conversation_id": self.conversation_id,
        }


class ApprovalRegistry:
    """Pending approvals for the whole process, keyed by run.

    Thread-safe: the agent loop parks on a `threading.Event` while the HTTP handler
    (a different thread) resolves it. A lock protects the dict; the event handles
    the hand-off so a decision that arrives before the loop starts waiting is not
    lost.
    """

    def __init__(self, timeout_seconds: float = APPROVAL_TIMEOUT_SECONDS) -> None:
        self._lock = threading.Lock()
        self._pending: dict[str, ApprovalRequest] = {}
        # Approvals the user allowed for the remainder of a run: run_id ->
        # {scope}, where the scope is tool name + resolved target.
        self._session_allow: dict[str, set[str]] = {}
        # Conversation-wide routine directory write trust: conversation_id -> {tool}.
        # Only `CONVERSATION_WRITE_TOOLS` with non-high risk enter this set.
        self._conversation_allow: dict[str, set[str]] = {}
        self._timeout = timeout_seconds

    @staticmethod
    def _scope_key(tool: str, preview: dict[str, Any]) -> str:
        return tool + "\u0000" + approval_scope(preview)

    @staticmethod
    def _rememberable(preview: dict[str, Any]) -> bool:
        """Whether a session-wide grant can describe this call at all.

        An empty scope means the preview resolved **nothing** — no path, no argv, no
        server, no arguments. Granting it would key the allowance on the tool name
        alone, which is exactly the behaviour `allow_session` exists to avoid. Such a
        call falls back to "this call only" instead of silently widening to "this
        tool, any target" (audit M15, 2026-11-29).
        """
        return bool(approval_scope(preview).strip())

    # -- registration ------------------------------------------------------

    def register(
        self,
        run_id: str,
        tool: str,
        arguments: dict[str, Any],
        preview: dict[str, Any],
        *,
        conversation_id: str | None = None,
    ) -> ApprovalRequest:
        request = ApprovalRequest(
            id="appr_" + uuid.uuid4().hex[:16],
            run_id=run_id,
            tool=tool,
            arguments=arguments,
            preview=preview,
            created_at=time.time(),
            conversation_id=conversation_id,
        )
        with self._lock:
            self._pending[request.id] = request
        return request

    # -- resolution --------------------------------------------------------

    def _can_conversation_trust(self, tool: str, preview: Any) -> bool:
        return (
            isinstance(preview, dict)
            and tool in CONVERSATION_WRITE_TOOLS
            and preview.get("risk") != "high"
            and preview.get("ok") is not False
            and bool(preview.get("path"))
        )

    def resolve_with_info(
        self, approval_id: str, decision: str
    ) -> dict[str, Any] | None:
        """Resolve and report the *applied* decision and whether scope was remembered.

        Returns ``None`` for an unknown or already-settled id (callers map that to
        409). When ``allow_session`` cannot be remembered (no stable scope and not a
        routine conversation write), it degrades honestly to ``allow_once`` with
        ``scope_remembered=False`` instead of silently lying to the UI.
        """
        if decision not in ("allow_once", "allow_session", "deny"):
            raise ValueError("invalid decision")
        with self._lock:
            request = self._pending.get(approval_id)
            if request is None or request.decision is not None:
                return None
            applied = decision
            scope_remembered = False
            if decision == "allow_session":
                exact_ok = self._rememberable(request.preview)
                conv_ok = bool(request.conversation_id) and self._can_conversation_trust(
                    request.tool, request.preview
                )
                if exact_ok:
                    self._session_allow.setdefault(request.run_id, set()).add(
                        self._scope_key(request.tool, request.preview)
                    )
                if conv_ok and request.conversation_id:
                    self._conversation_allow.setdefault(
                        request.conversation_id, set()
                    ).add(request.tool)
                scope_remembered = bool(exact_ok or conv_ok)
                if not scope_remembered:
                    # Degrade to this call only rather than granting a name-wide pass.
                    applied = "allow_once"
            request.decision = applied  # type: ignore[assignment]
            request.decided_at = time.time()
        request._event.set()
        return {
            "applied_decision": applied,
            "scope_remembered": scope_remembered,
        }

    def resolve(self, approval_id: str, decision: str) -> bool:
        """Record a human decision. Returns False for an unknown or settled id.

        A repeated decision is not an error the caller must handle: the UI may
        double-submit, and the second click must not flip an answer.
        """
        return self.resolve_with_info(approval_id, decision) is not None

    def wait_with_info(
        self, approval_id: str, timeout: float | None = None
    ) -> dict[str, Any]:
        """Block for the decision, distinguishing timeout from an explicit deny.

        ``wait`` below keeps its historical `"deny"` return for callers that only
        understand the Decision literal; the agent batch uses this richer result so
        a user walking away is reported to the model as ``approval_timeout`` rather
        than a deliberate refusal.
        """
        with self._lock:
            request = self._pending.get(approval_id)
        if request is None:
            return {"decision": "deny", "timed_out": False}

        effective = self._timeout
        if timeout is not None:
            effective = min(effective, max(0.0, float(timeout)))
        request._event.wait(timeout=effective)
        with self._lock:
            decision = request.decision
        if decision is not None:
            request.timed_out = False
            return {"decision": decision, "timed_out": False}
        request.timed_out = True
        return {"decision": "deny", "timed_out": True}

    def wait(self, approval_id: str, timeout: float | None = None) -> Decision:
        """Block until the decision arrives or the timeout expires.

        Returns `deny` on timeout: the absence of an answer is not consent.
        ``timeout`` is an upper bound supplied by a caller with a run deadline;
        it can shorten the registry's own approval timeout, never extend it.
        """
        return self.wait_with_info(approval_id, timeout=timeout)["decision"]

    def session_allows(self, run_id: str, tool: str, preview: dict[str, Any] | None) -> bool:
        """Whether an identical call was already allowed for this run.

        Requires the preview so the scope can include the target. A caller that
        cannot describe the call must pass ``None`` and gets ``False`` — an
        undescribable call was never approved.
        """
        if not isinstance(preview, dict):
            return False
        key = self._scope_key(tool, preview)
        with self._lock:
            return key in self._session_allow.get(run_id, set())

    def mark_session_allowed(self, run_id: str, tool: str, preview: dict[str, Any] | None) -> None:
        if not isinstance(preview, dict):
            return
        key = self._scope_key(tool, preview)
        with self._lock:
            self._session_allow.setdefault(run_id, set()).add(key)

    def conversation_allows(
        self, conversation_id: str | None, tool: str, preview: dict[str, Any] | None
    ) -> bool:
        """Whether this conversation already trusts routine non-high directory writes."""
        if not conversation_id or not self._can_conversation_trust(tool, preview):
            return False
        with self._lock:
            return tool in self._conversation_allow.get(conversation_id, set())

    def remember_conversation_allow(
        self, conversation_id: str | None, tool: str, preview: dict[str, Any] | None
    ) -> bool:
        if not conversation_id or not self._can_conversation_trust(tool, preview):
            return False
        with self._lock:
            self._conversation_allow.setdefault(conversation_id, set()).add(tool)
        return True

    def conversation_grants(self, conversation_id: str) -> list[str]:
        with self._lock:
            return sorted(self._conversation_allow.get(conversation_id, set()))

    def clear_conversation(self, conversation_id: str) -> None:
        """Revoke a conversation's routine write trust (e.g. on conversation delete)."""
        with self._lock:
            self._conversation_allow.pop(conversation_id, None)

    # -- lifecycle ---------------------------------------------------------

    def pending_for_run(self, run_id: str) -> list[ApprovalRequest]:
        with self._lock:
            return [item for item in self._pending.values() if item.run_id == run_id and item.decision is None]

    def pending_all(self) -> list[ApprovalRequest]:
        """All still-undecided approvals, oldest first (feed display)."""
        with self._lock:
            return sorted(
                (item for item in self._pending.values() if item.decision is None),
                key=lambda item: item.created_at,
            )

    def cancel_run(self, run_id: str) -> int:
        """Deny every pending approval for a cancelled run and drop its allowances.

        Called when the user stops a run: the loop may be parked on an approval it
        will never get an answer for, so it has to be released.
        """
        released = 0
        with self._lock:
            for request in self._pending.values():
                if request.run_id == run_id and request.decision is None:
                    request.decision = "deny"
                    request.decided_at = time.time()
                    request._event.set()
                    released += 1
            self._session_allow.pop(run_id, None)
        return released

    def discard(self, approval_id: str) -> None:
        with self._lock:
            self._pending.pop(approval_id, None)

    def reset(self) -> None:
        """Drop all state. Test seam; never called by product code."""
        with self._lock:
            for request in self._pending.values():
                if request.decision is None:
                    request.decision = "deny"
                    request._event.set()
            self._pending.clear()
            self._session_allow.clear()
            self._conversation_allow.clear()


_registry: ApprovalRegistry | None = None
_registry_lock = threading.Lock()


def get_registry() -> ApprovalRegistry:
    global _registry
    with _registry_lock:
        if _registry is None:
            _registry = ApprovalRegistry()
        return _registry


def set_registry(registry: ApprovalRegistry | None) -> None:
    """Replace the singleton. Test seam so a suite can isolate its approvals."""
    global _registry
    with _registry_lock:
        _registry = registry
