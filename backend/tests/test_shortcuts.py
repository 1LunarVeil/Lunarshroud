"""Keyboard shortcut bindings: one parser, one catalogue, no silent fallback.

The settings page and the window handlers both read the catalogue from
`GET /api/system/config`, so these tests pin the three properties that make that
possible:

* every action has exactly one config key and one default,
* the parser accepts the spellings a hand-edited file may contain but always
  returns one canonical form,
* a malformed or conflicting binding is refused with a readable message — it
  never falls back to a value the UI cannot match.
"""
from __future__ import annotations

import config
import pytest
from core import shortcuts as sc


def test_the_catalogue_and_default_config_agree():
    """A default that exists in one place and not the other is a dead setting."""
    keys = [item.config_key for item in sc.SHORTCUTS]
    assert len(keys) == len(set(keys))
    assert len({item.action for item in sc.SHORTCUTS}) == len(sc.SHORTCUTS)
    for item in sc.SHORTCUTS:
        assert config.DEFAULT_CONFIG[item.config_key] == item.default
        assert sc.DEFAULT_SHORTCUTS[item.config_key] == item.default


def test_the_four_known_actions_are_the_ones_the_handlers_implement():
    """No invented actions: this is the list the UI renders and AppShell matches."""
    assert {item.action for item in sc.SHORTCUTS} == {
        "command_palette",
        "toggle_sidebar",
        "model_picker",
        "launch_params",
    }


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("mod+k", "mod+k"),
        ("Ctrl+K", "mod+k"),
        ("CMD+k", "mod+k"),
        ("command+k", "mod+k"),
        ("meta+k", "mod+k"),
        ("mod+shift+p", "mod+shift+p"),
        ("shift+mod+p", "mod+shift+p"),
        ("mod+alt+shift+f12", "mod+alt+shift+f12"),
        ("option+space", "alt+space"),
        ("alt+up", "alt+arrowup"),
        ("mod+esc", "mod+escape"),
        ("mod+return", "mod+enter"),
        ("mod+,", "mod+comma"),
        ("alt+1", "alt+1"),
        ("  MOD + SHIFT + K  ", "mod+shift+k"),
    ],
)
def test_normalize_returns_one_canonical_form(raw, expected):
    assert sc.normalize_binding(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",  # empty
        "   ",  # whitespace only
        123,  # not a string
        None,
        "mod",  # no key
        "k",  # no modifier: would hijack typing
        "shift+k",  # shift alone is not a chord
        "mod+k+j",  # two keys
        "mod+ctrl+k",  # ctrl is an alias of mod -> repeat
        "mod+hyper+k",  # unknown key
        "mod++k",  # empty segment
        "mod+" + "k" * 100,  # absurd length
        "mod+\x00+k",  # control character
    ],
)
def test_malformed_bindings_are_refused_with_a_reason(raw):
    with pytest.raises(sc.ShortcutError):
        sc.normalize_binding(raw)


def test_validate_config_canonicalizes_a_valid_binding():
    candidate = dict(config.DEFAULT_CONFIG)
    candidate["shortcut_command_palette"] = "Ctrl+Shift+K"
    validated = config.validate_config(candidate)
    assert validated["shortcut_command_palette"] == "mod+shift+k"


def test_validate_config_refuses_a_malformed_binding_with_the_key_name():
    candidate = dict(config.DEFAULT_CONFIG)
    candidate["shortcut_command_palette"] = "k"
    with pytest.raises(ValueError) as caught:
        config.validate_config(candidate)
    message = str(caught.value)
    assert "shortcut_command_palette" in message
    assert "Ctrl/Cmd" in message


def test_validate_config_refuses_two_actions_on_the_same_chord():
    """A clash is refused at save time, not resolved by "last one wins"."""
    candidate = dict(config.DEFAULT_CONFIG)
    candidate["shortcut_toggle_sidebar"] = "mod+k"
    with pytest.raises(ValueError) as caught:
        config.validate_config(candidate)
    message = str(caught.value)
    assert "shortcut_toggle_sidebar" in message
    assert "shortcut_command_palette" in message
    assert "conflicts" in message


def test_repair_resets_a_malformed_binding_instead_of_blocking_startup():
    candidate = dict(config.DEFAULT_CONFIG)
    candidate["shortcut_command_palette"] = "not a binding"
    repaired = config.validate_config(candidate, repair=True)
    assert repaired["shortcut_command_palette"] == config.DEFAULT_CONFIG["shortcut_command_palette"]


def test_repair_resets_every_binding_when_a_conflict_survives():
    """A hand-edited file with a clash must start, with factory chords."""
    candidate = dict(config.DEFAULT_CONFIG)
    candidate["shortcut_command_palette"] = "mod+alt+k"
    candidate["shortcut_toggle_sidebar"] = "mod+alt+k"
    repaired = config.validate_config(candidate, repair=True)
    assert repaired["shortcut_command_palette"] == sc.DEFAULT_SHORTCUTS["shortcut_command_palette"]
    assert repaired["shortcut_toggle_sidebar"] == sc.DEFAULT_SHORTCUTS["shortcut_toggle_sidebar"]


def test_describe_carries_action_key_default_and_value():
    candidate = dict(config.DEFAULT_CONFIG)
    candidate["shortcut_model_picker"] = "Ctrl+Alt+M"
    rows = sc.describe(candidate)
    assert [row["action"] for row in rows] == [item.action for item in sc.SHORTCUTS]
    picker = next(row for row in rows if row["action"] == "model_picker")
    assert picker == {
        "action": "model_picker",
        "config_key": "shortcut_model_picker",
        "default": "mod+l",
        "value": "mod+alt+m",
    }


def test_describe_never_returns_an_unmatchable_value():
    rows = sc.describe({"shortcut_command_palette": "garbage"})
    palette = next(row for row in rows if row["action"] == "command_palette")
    assert palette["value"] == "mod+k"


def test_find_conflict_reports_both_sides():
    assert sc.find_conflict(
        {
            "shortcut_command_palette": "mod+k",
            "shortcut_toggle_sidebar": "mod+k",
        }
    ) == ("shortcut_toggle_sidebar", "shortcut_command_palette", "mod+k")
    assert sc.find_conflict({"shortcut_command_palette": "mod+k"}) is None
