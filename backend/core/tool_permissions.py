"""Tool permission tiers.

Four levels, matching the shape every agent workbench converges on. Read this
before changing a level, because the levels are **not** a single dial: each one
changes two independent things (who approves, and what may be touched), and the
guards that are *not* part of this dial are listed at the bottom.

The tiers
---------

``request``      Every write and every command asks. The default, and the only
                 level that existed before 2026-11-27. Read-only tools and the
                 network retrieval pair never ask by default (see below).
``delegate``     The launcher approves routine calls on the user's behalf and asks
                 only when the call looks risky (``preview.risk == "high"``). This
                 is what "approve for me" means in the reference workbenches.
``auto``         Nothing asks. Every call still runs **inside the authorized root**
                 and still goes through path validation, so the model can only
                 touch what the user already pointed it at.
``full``         Nothing asks *and* the root restriction is lifted: the model may
                 name paths anywhere the user's account can reach.

What this dial deliberately does **not** control
------------------------------------------------
Four guards sit outside it, because they are not about "how much do I trust this
run" but about the integrity of the system running the model:

1. **Absolute / UNC paths are still resolved and refused when they escape the root
   in ``request``/``delegate``/``auto``.** In ``full`` the root check is skipped by
   design, which is the whole point of the level.
2. **`argv[0]` is still resolved to an absolute path via `which_on_path`** — a bare
   name must never reach `CreateProcess`, which searches the *parent's* cwd first.
   Approving "pytest" must not mean "whoever planted `pytest.exe` in the launcher's
   cwd". This is AGENTS §2.37④ and it has nothing to do with trust level.
3. **The child environment is still sanitized.** A tool that inherits
   `LUNARSHROUD_*` hands the session token to whatever it runs.
4. **No shell.** `shell=True` turns a list into a command string, which is a
   different execution model rather than a stronger permission.

An unknown level is refused rather than coerced, for the same reason an unknown
tool is: silently falling back to a *more permissive* level would be the worst
possible default, and falling back to a stricter one hides a configuration error.
"""

from __future__ import annotations

from typing import Any

#: Closed set, ordered from strictest to loosest. Order matters: `at_least` uses it.
LEVELS: tuple[str, ...] = ("request", "delegate", "auto", "full")

DEFAULT_LEVEL = "request"

#: Risk levels that still prompt at ``delegate``. `preview.risk` is produced by
#: `agent_writes.target_risk` (an executable/write-through target) and
#: `agent_commands.command_risk` (interpreters, script extensions, destructive
#: fragments) — both already conservative, so "high" is a meaningful signal rather
#: than a coin flip.
DELEGATE_PROMPT_RISK = frozenset({"high"})

#: Tools whose every invocation asks **when per-call approval is enabled**.
#:
#: These are the product's outbound network channel (AGENTS §2.48). Since
#: 2026-12-30 the product default is to run read-only retrieval silently: web
#: search/fetch cannot modify the conversation, the machine or a file, every call
#: is still recorded in the transcript, and `web_fetch` still rejects SSRF /
#: link-local targets. Requiring a human click for each query made ordinary
#: fact-checking unusable (users reported repeated searches being blocked).
#:
#: The strict contract remains available: `web_tools_auto_approve=false` restores
#: "ask every call at every level" for the pair. Session/conversation standing
#: grants are still refused in that strict mode, so one approval cannot turn into
#: a blanket egress permission. MCP tools keep their own `disabled_auto_approve`
#: forced-ask list and are not affected by this flag.
NETWORK_TOOLS = frozenset({"web_search", "web_fetch"})

#: Tools that do not mutate anything but must stop for the user at `request`.
#:
#: `plan_write` is the case this exists for: a plan is a **contract**, and the whole
#: point of plan mode is that the human sees it before the agent executes against it.
#: It touches nothing, so `WRITE_TOOLS` is the wrong bucket (that would also make
#: `delegate` interrupt on every revision); but leaving it as a plain read made the
#: contract meaningless — the model could publish a plan and start executing in the
#: same turn, which is exactly the "did seven things I did not ask for" behaviour the
#: feature was added to prevent.
#:
#: Only `request` stops. `delegate`/`auto`/`full` are the user saying "don't ask me
#: about the how", and a plan is part of the how.
CONTRACT_TOOLS = frozenset({"plan_write"})


class UnknownLevel(ValueError):
    """Raised for a level outside `LEVELS`. Never coerced."""


def normalize(level: Any) -> str:
    """Validate a level, or raise.

    Missing/empty means the stricter default rather than an error: an old config
    file predates this key, and "no preference" must not silently grant trust.

    Whitespace and case are folded because this value also arrives from a
    hand-editable `config.json`, and ` Full ` names the same level as `full`.

    **`config.validate_config` is deliberately stricter** — it accepts only the
    four exact literals. That asymmetry is in the safe direction (a hand-edited
    ` Full ` is refused at save time rather than silently normalised), and the
    four values the UI offers are accepted by both. Asserted in
    `test_the_config_key_is_a_closed_set` and `test_case_and_surrounding_space_are_normalised`
    so the two cannot drift into "selectable but rejected".
    """
    text = "" if level is None else str(level).strip().lower()
    if not text:
        return DEFAULT_LEVEL
    if text not in LEVELS:
        raise UnknownLevel(
            "unknown tool permission level: "
            + repr(text)
            + "; expected one of "
            + ", ".join(LEVELS)
        )
    return text


def at_least(level: str, minimum: str) -> bool:
    """Whether ``level`` is at least as permissive as ``minimum``."""
    return LEVELS.index(normalize(level)) >= LEVELS.index(normalize(minimum))


def requires_approval(
    level: str,
    *,
    tool: str,
    risk: str,
    is_write: bool,
    auto_approve_web: bool = True,
) -> bool:
    """Whether one call must stop and ask the user.

    ``tool`` and ``is_write`` are taken rather than derived so the caller keeps the
    single source of truth for which tools are write/command tools
    (`agent_tools.WRITE_TOOLS` / `COMMAND_TOOLS`). This function only maps the level
    onto a decision.

    Reads never ask at any level: they cannot change anything, and they are still
    fully validated and emitted as events, so the transcript shows every file
    touched.

    **The network pair defaults to silent execution** — see `NETWORK_TOOLS`. It is
    checked first, before `is_write`, because `web_search`/`web_fetch` are not write
    tools and would otherwise fall through to the read branch. With
    ``auto_approve_web=False`` (the `web_tools_auto_approve` setting) both ask at
    every level, including `auto` and `full`; session/conversation standing grants
    are refused in that mode by `agent_batch._needs_consent`.

    **Contract tools stop at `request` only** — see `CONTRACT_TOOLS`. A plan touches
    nothing, so it is not a write tool, but at `request` the user has asked to see
    what the agent intends before it acts; returning False there made plan mode a
    formality the model could satisfy and ignore in the same turn.
    """
    level = normalize(level)
    if tool in NETWORK_TOOLS:
        return not auto_approve_web
    if tool in CONTRACT_TOOLS:
        return level == "request"
    if not is_write:
        return False
    if level == "request":
        return True
    if level == "delegate":
        return risk in DELEGATE_PROMPT_RISK
    # `auto` and `full`: no prompts. They differ in *scope*, not in consent.
    return False


def confines_to_root(level: str) -> bool:
    """Whether paths must stay inside the authorized root.

    Only ``full`` lifts it. Every level below keeps the root, so "nothing asks" and
    "anything on disk" stay separable — that separation is the reason `auto` is a
    defensible setting and `full` is a deliberate one.
    """
    return normalize(level) != "full"
