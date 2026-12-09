"""Keyboard shortcut catalogue, parser and conflict check.

**One catalogue.** The settings page does not keep its own binding table: it
renders the list this module returns through ``GET /api/system/config``, and the
window-level handlers compare events against the values the backend stored. A
second table in the UI is the defect class this module exists to remove — the
Shortcuts tab used to print four fixed key labels while the handlers hardcoded
different ones, so the page and the behaviour could drift without any signal.

**One notation.** A binding is a lowercase string such as ``mod+shift+k``. The
``mod`` token means "Ctrl on Windows/Linux, Cmd on macOS", exactly the pair the
old handlers treated as one modifier (``event.ctrlKey || event.metaKey``). The
canonical form has at most one non-modifier key, modifiers in the fixed order
``mod, alt, shift``, and at least one of ``mod``/``alt`` — a bare letter would
otherwise hijack typing in every text field.

``chat_send_key`` is deliberately **not** part of this catalogue. It is a
context-scoped preference (Enter vs Ctrl+Enter *inside the composer*), not a
global chord, and its two values are already a closed set. Folding it in here
would make ``ctrl-enter`` collide with the parameter editor's launch chord even
though the two never listen on the same surface.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class ShortcutError(ValueError):
    """A binding the UI cannot match or the config cannot persist."""


@dataclass(frozen=True)
class ShortcutAction:
    """One remappable action and the config key that stores its binding."""

    action: str
    config_key: str
    default: str


#: Ordered catalogue. The order is the settings page's order, so adding an
#: action here is enough to make it appear (the UI iterates the delivered list).
SHORTCUTS: tuple[ShortcutAction, ...] = (
    ShortcutAction("command_palette", "shortcut_command_palette", "mod+k"),
    ShortcutAction("toggle_sidebar", "shortcut_toggle_sidebar", "mod+b"),
    ShortcutAction("model_picker", "shortcut_model_picker", "mod+l"),
    ShortcutAction("launch_params", "shortcut_launch_params", "mod+enter"),
)

#: Defaults keyed by config key. `DEFAULT_CONFIG` imports this so the shipped
#: value and the fallback cannot disagree.
DEFAULT_SHORTCUTS: dict[str, str] = {
    item.config_key: item.default for item in SHORTCUTS
}

# Single primary modifier. Aliases collapse into ``mod`` on purpose: a stored
# ``ctrl+k`` on macOS would never fire because the handler reads ``metaKey``
# there, and the reference apps expose one cross-platform chord.
_MODIFIER_ALIASES = {
    "mod": "mod",
    "ctrl": "mod",
    "control": "mod",
    "cmd": "mod",
    "command": "mod",
    "meta": "mod",
    "win": "mod",
    "super": "mod",
    "alt": "alt",
    "option": "alt",
    "shift": "shift",
}

# Modifier display order in the canonical string.
_MODIFIER_ORDER = ("mod", "alt", "shift")

# Key names produced by `event.code` in the UI (see `ui/src/lib/shortcuts.ts`).
_NAMED_KEYS = frozenset(
    {
        "enter",
        "numpadenter",
        "escape",
        "space",
        "tab",
        "backspace",
        "delete",
        "insert",
        "arrowup",
        "arrowdown",
        "arrowleft",
        "arrowright",
        "home",
        "end",
        "pageup",
        "pagedown",
        "comma",
        "period",
        "slash",
        "semicolon",
        "quote",
        "bracketleft",
        "bracketright",
        "backslash",
        "minus",
        "equal",
        "backquote",
    }
)

# Human spellings a hand-edited config may use, and physical-key names.
_KEY_ALIASES = {
    "esc": "escape",
    "return": "enter",
    "spacebar": "space",
    "del": "delete",
    "ins": "insert",
    "up": "arrowup",
    "down": "arrowdown",
    "left": "arrowleft",
    "right": "arrowright",
    ",": "comma",
    ".": "period",
    "/": "slash",
    ";": "semicolon",
    "'": "quote",
    "[": "bracketleft",
    "]": "bracketright",
    "\\": "backslash",
    "-": "minus",
    "=": "equal",
    "`": "backquote",
}

_SINGLE_KEYS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789")
_FUNCTION_KEYS = frozenset(f"f{number}" for number in range(1, 25))

_MAX_BINDING_LENGTH = 64


def normalize_binding(value: Any) -> str:
    """Return the canonical form of ``value`` or raise :class:`ShortcutError`.

    Errors name the offending token instead of falling back to a default: a
    silent fallback is how "I rebound it" and "the old key still fires" coexist
    with no visible reason.
    """
    if not isinstance(value, str):
        raise ShortcutError("must be a string such as 'mod+k'")
    raw = value.strip().lower()
    if not raw:
        raise ShortcutError("must not be empty")
    if len(raw) > _MAX_BINDING_LENGTH:
        raise ShortcutError(f"must be at most {_MAX_BINDING_LENGTH} characters")
    if any(character in raw for character in ("\x00", "\r", "\n", "\t")):
        raise ShortcutError("must not contain control characters")

    parts = [part.strip() for part in raw.split("+")]
    if any(not part for part in parts):
        raise ShortcutError("has an empty segment; use a form like 'mod+shift+k'")

    modifiers: set[str] = set()
    key: str | None = None
    for part in parts:
        modifier = _MODIFIER_ALIASES.get(part)
        if modifier is not None:
            if modifier in modifiers:
                raise ShortcutError(f"repeats the {modifier} modifier")
            modifiers.add(modifier)
            continue
        candidate = _KEY_ALIASES.get(part, part)
        if (
            candidate in _SINGLE_KEYS
            or candidate in _FUNCTION_KEYS
            or candidate in _NAMED_KEYS
        ):
            if key is not None:
                raise ShortcutError("names more than one non-modifier key")
            key = candidate
            continue
        raise ShortcutError(f"unknown key '{part}'")

    if key is None:
        raise ShortcutError("has no non-modifier key")
    if not modifiers & {"mod", "alt"}:
        raise ShortcutError(
            "must include Ctrl/Cmd or Alt so a shortcut cannot hijack typing"
        )

    ordered = [modifier for modifier in _MODIFIER_ORDER if modifier in modifiers]
    return "+".join([*ordered, key])


def describe(config: dict[str, Any]) -> list[dict[str, str]]:
    """The catalogue the settings page renders, with the stored value.

    ``value`` is normalized for display/matching. A stored value that fails to
    parse can only come from a hand-edited file that skipped validation, so it
    falls back to the default rather than rendering an unmatchable token.
    """
    rows: list[dict[str, str]] = []
    for item in SHORTCUTS:
        try:
            value = normalize_binding(config.get(item.config_key, item.default))
        except ShortcutError:
            value = item.default
        rows.append(
            {
                "action": item.action,
                "config_key": item.config_key,
                "default": item.default,
                "value": value,
            }
        )
    return rows


def find_conflict(bindings: dict[str, str]) -> tuple[str, str, str] | None:
    """Return ``(config_key, other_config_key, binding)`` for the first clash.

    Only the four global chords are compared. ``chat_send_key`` is scoped to the
    composer and never shares a listener with them (see the module docstring).
    """
    seen: dict[str, str] = {}
    for item in SHORTCUTS:
        binding = bindings.get(item.config_key)
        if binding is None:
            continue
        other = seen.get(binding)
        if other is not None:
            return item.config_key, other, binding
        seen[binding] = item.config_key
    return None
