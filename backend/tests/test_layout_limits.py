"""Layout constraints have exactly one source of truth, and it is this one.

The defect these tests exist for is not a crash: the same width range was written
in four places that disagreed (backend validator 200–420, drag handle 224–440,
Appearance tab `<input max>` 420, `tokens.css` 224/440 which nothing read). A
user dragging the sidebar to 430 got a `400` from `PUT /api/system/config`; the
save mutation had no `onError`, so the error vanished and the layout was silently
lost on restart.

So there are two properties to pin:

1. `GET /api/system/layout-limits` serves the numbers `validate_config` actually
   enforces — an endpoint that reports 440 while validation rejects 440 would be
   the same defect with an extra hop.
2. `ui_scale` / `nav_order` are validated strictly at runtime but **repaired** on
   load. `validate_config(repair=True)` runs during `get_config()`, which `main`
   calls at *import* time, so a raise there is exit 3 before uvicorn and before
   any log line — the user only sees "backend failed to start" (AGENTS §2.12,
   the 2026-11-02 sidebar-width incident).
"""
from __future__ import annotations

import json
import secrets

import pytest


@pytest.fixture()
def client(monkeypatch, tmp_path):
    """Authenticated client for the pure handler.

    The route reads no `main` globals, but the auth middleware does, so the token
    and the dev-mode flag still have to be patched here — otherwise the request
    is rejected by `session_token_is_valid` before it reaches the handler.
    """
    import config
    import main as backend_main
    from fastapi.testclient import TestClient

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    token = f"layout-{secrets.token_hex(8)}"
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "CONFIG_FILE", data_dir / "config.json")
    monkeypatch.setattr(backend_main, "DATA_DIR", data_dir)
    monkeypatch.setattr(backend_main, "SESSION_TOKEN", token)
    monkeypatch.setattr(backend_main, "SESSION_ID", "layout-limits-session")
    monkeypatch.setattr(backend_main, "INSECURE_DEV_MODE", False)
    return TestClient(
        backend_main.app, headers={"X-LunarShroud-Token": token}
    )


def test_layout_limits_endpoint_reports_the_validated_range(client):
    """The served bounds must be the ones the validator enforces — no second copy.

    Both directions are checked against `validate_config` rather than against the
    constants alone: asserting `payload == constants` only proves the route is
    wired to the constants, while asserting *acceptance at max* proves the UI can
    actually save what the UI is told to allow.
    """
    import config

    response = client.get("/api/system/layout-limits")
    assert response.status_code == 200
    payload = response.json()

    assert payload["sidebar"]["min"] == config.CHAT_SIDEBAR_WIDTH_RANGE[0]
    assert payload["sidebar"]["max"] == config.CHAT_SIDEBAR_WIDTH_RANGE[1]
    assert payload["sidebar"]["default"] == config.CHAT_SIDEBAR_WIDTH_DEFAULT
    assert payload["panel"]["min"] == config.CHAT_PANEL_WIDTH_RANGE[0]
    assert payload["panel"]["max"] == config.CHAT_PANEL_WIDTH_RANGE[1]
    assert payload["panel"]["default"] == config.CHAT_PANEL_WIDTH_DEFAULT
    assert payload["scale"]["min"] == config.UI_SCALE_RANGE[0]
    assert payload["scale"]["max"] == config.UI_SCALE_RANGE[1]
    assert payload["scale"]["step"] == config.UI_SCALE_STEP
    assert payload["scale"]["default"] == config.UI_SCALE_DEFAULT

    # The default must itself be inside the range, otherwise a fresh install
    # starts outside its own contract.
    for key in ("sidebar", "panel"):
        assert payload[key]["min"] <= payload[key]["default"] <= payload[key]["max"]
    assert payload["scale"]["min"] <= payload["scale"]["default"] <= payload["scale"]["max"]

    for field, key in (
        ("chat_sidebar_width", "sidebar"),
        ("chat_panel_width", "panel"),
    ):
        low, high = payload[key]["min"], payload[key]["max"]
        # What the endpoint advertises as the maximum must be saveable.
        assert (
            config.validate_config({**config.DEFAULT_CONFIG, field: high})[field] == high
        )
        assert (
            config.validate_config({**config.DEFAULT_CONFIG, field: low})[field] == low
        )
        for out_of_range in (low - 1, high + 1):
            with pytest.raises(ValueError, match=field):
                config.validate_config(
                    {**config.DEFAULT_CONFIG, field: out_of_range}
                )


def test_ui_scale_accepts_only_numbers_in_range():
    """`ui_scale` is a finite number in the declared range — never a bool, never a string.

    `True` has to be rejected explicitly: `True == 1`, so accepting bools would
    turn a hand-edited `"ui_scale": true` into "100 %", which is indistinguishable
    from the default and therefore invisible. `NaN`/`inf` would be written back to
    `config.json` as invalid JSON and break the next load.
    """
    import config

    low, high = config.UI_SCALE_RANGE
    for value in (low, high, 1.0, 1.1, 0.85):
        assert (
            config.validate_config({**config.DEFAULT_CONFIG, "ui_scale": value})[
                "ui_scale"
            ]
            == value
        )

    for bad in (low - 0.01, high + 0.01, "1.1", True, None, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="ui_scale"):
            config.validate_config({**config.DEFAULT_CONFIG, "ui_scale": bad})


def test_the_ui_scale_slider_top_step_is_saveable():
    """The value an `<input type=range>` produces at max must pass validation.

    A range slider computes `min + step * n` in binary floating point. With
    `min=0.8, step=0.05` the top position is `1.4000000000000001` — one ULP above
    the advertised maximum. If the validator compared exactly, the endpoint would
    advertise 1.4 and the UI's own slider would then produce a value the backend
    rejects with 400: the identical "unsaveable at max" defect, relocated from
    drifted literals into floating point.

    The tolerance must stay tight enough not to swallow a real off-grid value, so
    the neighbour one full step beyond the range is asserted rejected.
    """
    import config

    low, high = config.UI_SCALE_RANGE
    step = config.UI_SCALE_STEP

    # Every grid position, computed the way the browser computes it.
    positions = [
        low + step * index for index in range(round((high - low) / step) + 1)
    ]
    assert positions[-1] > high, (
        "the top grid position no longer overshoots the maximum; this test's "
        "premise changed and it would no longer cover the float-boundary case"
    )
    for value in positions:
        assert (
            config.validate_config({**config.DEFAULT_CONFIG, "ui_scale": value})[
                "ui_scale"
            ]
            == value
        ), f"grid position {value!r} from the UI slider was rejected"

    # A value a whole step outside is still refused: the tolerance is not a
    # backdoor that widens the accepted range.
    for bad in (low - step, high + step):
        with pytest.raises(ValueError, match="ui_scale"):
            config.validate_config({**config.DEFAULT_CONFIG, "ui_scale": bad})


def test_nav_order_rejects_duplicates_and_bad_ids():
    """`nav_order` is a bounded list of unique lowercase-kebab nav ids.

    Duplicates are their own rule, not a shape rule: `["chat", "chat"]` passes
    every per-item check and still makes the sidebar render (or skip) the same
    entry twice, a state the UI has no way to repair — the user would have to
    hand-edit `config.json`.
    """
    import config

    for value in ([], ["chat", "models"], ["scheduled-tasks", "chat"]):
        assert (
            config.validate_config({**config.DEFAULT_CONFIG, "nav_order": value})[
                "nav_order"
            ]
            == value
        )

    too_long_id = "a" + "b" * 32  # 33 characters: one past the limit
    assert len(too_long_id) == 33
    too_many = [f"nav{i}" for i in range(33)]

    for bad in (
        ["chat", "chat"],  # duplicate
        "chat",  # a bare string is iterable but is not an order list
        ["chat", 7],  # non-string element
        ["Chat"],  # uppercase
        ["chat ", "models"],  # trailing whitespace is not a nav id
        ["-chat"],  # must start with a letter
        [too_long_id],
        too_many,
    ):
        with pytest.raises(ValueError, match="nav_order"):
            config.validate_config({**config.DEFAULT_CONFIG, "nav_order": bad})


def test_a_corrupt_nav_order_in_an_old_config_is_repaired_not_fatal(monkeypatch, tmp_path):
    """A hand-edited/hostile config.json must load, not kill the backend.

    This goes through `_load_config_from_file` (the real load path) rather than
    `validate_config(repair=True)` alone: `main` calls `get_config()` at import
    time, so an exception here is exit 3 before uvicorn — the packaged backend
    dies and the launcher only says "backend failed to start", with no log line
    and no `.corrupt` quarantine (the JSON parses fine).

    `ui_scale: 99` is clamped to the maximum rather than reset to 1.0: "your zoom
    is now a bit smaller" is closer to the user's intent than "your zoom setting
    disappeared". `nav_order: "chat"` has no sane repair, so it falls back to the
    empty list (= default order).
    """
    import config

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    config_file = data_dir / "config.json"
    hostile = dict(config.DEFAULT_CONFIG)
    hostile["nav_order"] = "chat"  # wrong type: a string, not a list
    hostile["ui_scale"] = 99
    config_file.write_text(json.dumps(hostile), encoding="utf-8")

    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "CONFIG_FILE", config_file)
    monkeypatch.setattr(config, "_config", None)
    monkeypatch.setattr(config, "_config_load_failed", False)

    loaded = config._load_config_from_file()

    assert loaded["nav_order"] == []
    assert loaded["ui_scale"] == config.UI_SCALE_RANGE[1]
    # The repaired values were written back, so the next start is already clean.
    persisted = json.loads(config_file.read_text(encoding="utf-8"))
    assert persisted["nav_order"] == []
    assert persisted["ui_scale"] == config.UI_SCALE_RANGE[1]


def test_a_duplicate_nav_order_is_repaired_to_the_default_order():
    """A duplicate is a *valid* JSON list, so it reaches the second branch.

    Covered separately from the wrong-type case because it is the branch a
    plausible-looking file hits: someone reorders by hand and copies a line.
    """
    import config

    repaired = config.validate_config(
        {**config.DEFAULT_CONFIG, "nav_order": ["chat", "models", "chat"]},
        repair=True,
    )
    assert repaired["nav_order"] == []


def test_nav_order_does_not_alias_the_default_config_list():
    """The repaired/validated value must be a fresh list.

    `validate_config` fills missing keys from `DEFAULT_CONFIG`, so without a copy
    the returned config would share `DEFAULT_CONFIG["nav_order"]` by identity and
    a single in-place append anywhere would silently redefine the default for the
    whole process. Every other default is an immutable scalar; this is the only
    key with that failure mode.
    """
    import config

    validated = config.validate_config(dict(config.DEFAULT_CONFIG))
    assert validated["nav_order"] == []
    assert validated["nav_order"] is not config.DEFAULT_CONFIG["nav_order"]
