"""The four tool permission tiers, and the guards that stay outside them.

The tiers exist because "every write asks" and "nothing asks" are not the only two
useful policies: an agent workbench needs a middle setting (approve the routine
calls, ask about the risky ones) and an explicit high-trust setting. What must not
happen is a level that quietly loosens something it was never meant to.

So these tests are in two groups:

* `TestTierDecisions` — the mapping from (level, risk, is_write) to "ask or not",
  and the root-confinement question.
* `TestGuardsAreNotPartOfTheDial` — the four properties that hold at **every**
  level, including `full`. These are the ones a future edit is most likely to
  break while "making full actually full".
"""

from __future__ import annotations

import pytest
from core import tool_permissions as tp


class TestTierDecisions:
    def test_the_four_levels_are_a_closed_ordered_set(self):
        assert tp.LEVELS == ("request", "delegate", "auto", "full")
        # Ordering is what `at_least` depends on; asserting it explicitly means a
        # reorder cannot silently invert a comparison.
        assert tp.at_least("full", "request")
        assert tp.at_least("auto", "delegate")
        assert not tp.at_least("request", "delegate")
        assert not tp.at_least("delegate", "auto")

    def test_an_unknown_level_is_refused_rather_than_coerced(self):
        """A typo must never fall back to a *more permissive* level.

        Coercing to the nearest known value would mean `agent_tool_permission =
        "ful"` either silently grants nothing (harmless) or, worse, a future
        "clamp to the last matching entry" would grant everything.
        """
        with pytest.raises(tp.UnknownLevel):
            tp.normalize("everything")
        with pytest.raises(tp.UnknownLevel):
            tp.normalize("ful")  # not a prefix match

    def test_case_and_surrounding_space_are_normalised(self):
        """The value comes from a hand-edited config file, so ` Full ` is acceptable.

        Case folding is not coercion: `Full` names the same level. Refusing it would
        make a config that a user hand-edited to read naturally fail at startup.
        """
        assert tp.normalize(" Full ") == "full"
        assert tp.normalize("AUTO") == "auto"

    def test_a_missing_level_is_the_strict_default(self):
        """An old config predates this key; absent must mean "ask", not "trust"."""
        assert tp.normalize(None) == "request"
        assert tp.normalize("") == "request"
        assert tp.normalize("  ") == "request"

    def test_reads_never_ask_at_any_level(self):
        for level in tp.LEVELS:
            assert not tp.requires_approval(
                level, tool="read_file", risk="normal", is_write=False
            ), level

    @pytest.mark.parametrize("level, risk, expected", [
        # `request`: every write or command asks, whatever its risk.
        ("request", "normal", True),
        ("request", "write", True),
        ("request", "high", True),
        # `delegate`: routine calls pass, risky ones still ask. `write` (a normal
        # file edit) is routine; `high` (an executable target, an interpreter, a
        # destructive fragment) is not.
        ("delegate", "normal", False),
        ("delegate", "write", False),
        ("delegate", "high", True),
        # `auto` and `full`: nothing asks. They differ in scope, not consent.
        ("auto", "high", False),
        ("full", "high", False),
    ])
    def test_write_gating_by_level_and_risk(self, level, risk, expected):
        assert (
            tp.requires_approval(level, tool="write_file", risk=risk, is_write=True)
            is expected
        )

    def test_only_full_lifts_root_confinement(self):
        """The reason `auto` is defensible and `full` is a deliberate choice.

        `auto` means "stop asking me about calls inside the folder I authorized".
        `full` means "and I no longer care which folder". If `auto` also lifted the
        root there would be no level at which a user gets no prompts *and* a bounded
        blast radius.
        """
        assert tp.confines_to_root("request")
        assert tp.confines_to_root("delegate")
        assert tp.confines_to_root("auto")
        assert not tp.confines_to_root("full")


class TestGuardsAreNotPartOfTheDial:
    """Four boundaries that must hold at every level, `full` included."""

    def test_a_plan_stops_for_the_user_at_request_but_not_above_it(self):
        """Plan mode is a contract, so `request` must stop for it.

        `plan_write` touches nothing, so it is not a write tool — and leaving it as a
        plain read made the feature a formality: the model could publish a plan and
        start executing in the same turn, which is exactly the "did seven things I did
        not ask for" behaviour plan mode was added to prevent.

        Only `request` stops. `delegate`/`auto`/`full` are the user saying "don't ask
        me about the how", and a plan is part of the how — interrupting every plan
        revision there would train users to click through the card.

        Both directions asserted: the guard exists where it should, and it does not
        leak into the permissive levels (a rule that stopped everywhere would pass a
        one-sided test while making `auto` unusable).
        """
        assert tp.requires_approval(
            "request", tool="plan_write", risk="normal", is_write=False
        ), "plan_write must stop at `request`; otherwise plan mode is advisory only"
        for level in ("delegate", "auto", "full"):
            assert not tp.requires_approval(
                level, tool="plan_write", risk="normal", is_write=False
            ), level
        # The closed set is explicit, not a prefix rule.
        assert tp.CONTRACT_TOOLS == frozenset({"plan_write"})

    def test_network_tools_are_silent_by_default_and_strict_when_disabled(self):
        """Read-only retrieval runs silently; the strict switch restores consent.

        `web_search` / `web_fetch` are the product's only outbound channel
        (AGENTS §2.48). Since 2026-12-30 the default is silent: they cannot touch
        files, commands or the conversation, and every call is still recorded.
        With `auto_approve_web=False` the old contract holds exactly: both ask at
        every level, including `auto`/`full`, and `agent_batch._needs_consent`
        refuses the session/conversation shortcut for them.
        """
        for level in tp.LEVELS:
            for tool in ("web_search", "web_fetch"):
                assert not tp.requires_approval(
                    level, tool=tool, risk="normal", is_write=False
                ), (level, tool, "default must be silent")
                assert tp.requires_approval(
                    level,
                    tool=tool,
                    risk="normal",
                    is_write=False,
                    auto_approve_web=False,
                ), (level, tool, "strict mode must ask at every level")
        # Not a blanket True: a read tool with no write stays unauthorised at every
        # level, including the permissive ones.
        for level in tp.LEVELS:
            assert not tp.requires_approval(
                level, tool="read_file", risk="normal", is_write=False
            ), level
        # And the closed set is the pair, not a prefix rule: a tool merely named
        # like them must not inherit the exception.
        assert tp.NETWORK_TOOLS == frozenset({"web_search", "web_fetch"})
        assert not tp.requires_approval(
            "full", tool="web_search_log", risk="normal", is_write=False
        )

    def test_unc_paths_are_refused_even_at_full(self, tmp_path):
        """A share is an outbound connection, not "elsewhere on this disk".

        `full` widens *which local files* the model may name. Reaching a UNC path
        would be a network request made on the model's behalf, which is a different
        contract (`docs/OFFLINE.md`), so it stays refused.
        """
        from core import chat_tools

        for level in tp.LEVELS:
            confined = tp.confines_to_root(level)
            verdict = chat_tools.path_verdict(
                tmp_path, r"\\server\share\secret.txt", confined=confined
            )
            assert verdict["ok"] is False, level
            assert verdict["reason"] == "unc-path", level

    def test_full_accepts_an_absolute_path_outside_the_root(self, tmp_path, monkeypatch):
        """The one behaviour `full` exists to provide — asserted positively.

        A test suite that only checks refusals cannot tell `full` apart from a
        broken build where every path is refused.
        """
        from core import chat_tools

        root = tmp_path / "authorized"
        root.mkdir()
        outside = tmp_path / "elsewhere" / "notes.txt"
        outside.parent.mkdir()
        outside.write_text("hello", encoding="utf-8")

        confined = chat_tools.path_verdict(root, str(outside), confined=True)
        assert confined["ok"] is False
        # The reason is "it escapes the folder", not "it was spelled absolutely":
        # a model asked about `D:\work\src` answers with exactly that string, and
        # refusing the *spelling* made the whole file-tool family look broken while
        # the folder was the authorized one (measured 2026-11-29).
        assert confined["reason"] == "outside-root"

        free = chat_tools.path_verdict(root, str(outside), confined=False)
        assert free["ok"] is True
        assert free["path"] == str(outside.resolve())

    def test_full_reports_the_path_it_actually_read(self, tmp_path):
        """The tool result must name the file it read, not just its file name.

        `read_file` reports a path **relative to the root it was given**. At `full`
        the root is rebased to the target's parent, so the raw handler returns
        `note.txt` — a name that exists nowhere the user can look. Measured while
        building this level: `{'path': 'note.txt', 'content': 'payload'}` for a file
        several directories away. The transcript and the log both showed a path that
        was not the one touched, which is worse than showing none.

        Asserted on the value, not on key presence: a hard-coded absolute path would
        satisfy "the key exists" while still lying.
        """
        from core import agent_tools

        root = tmp_path / "authorized"
        root.mkdir()
        outside = tmp_path / "elsewhere" / "nested" / "notes.txt"
        outside.parent.mkdir(parents=True)
        outside.write_text("payload", encoding="utf-8")

        result = agent_tools.run(
            "read_file", {"path": str(outside)}, str(root), permission_level="full"
        )

        assert result["content"] == "payload"
        assert result["path"] == str(outside.resolve()), (
            "the result must name the absolute path that was read"
        )

    def test_below_full_a_relative_path_still_reports_root_relative(self, tmp_path):
        """The rebase must not change the reporting contract for the other levels."""
        from core import agent_tools

        root = tmp_path / "authorized"
        root.mkdir()
        (root / "inside.txt").write_text("hi", encoding="utf-8")

        result = agent_tools.run(
            "read_file", {"path": "inside.txt"}, str(root), permission_level="auto"
        )
        assert result["path"] == "inside.txt"

    def test_the_bare_executable_guard_is_independent_of_the_level(self):
        """`argv[0]` is still resolved to an absolute path; the level is irrelevant.

        This is AGENTS §2.37④: `CreateProcess` searches the *parent's* current
        directory for a bare name, so approving "pytest" must not mean "whoever
        planted pytest.exe in the launcher's cwd". Nothing about trust between the
        user and the model changes that, so no level may bypass it.
        """
        import inspect

        from core import agent_commands

        source = inspect.getsource(agent_commands)
        # The guard is a *call*, not a comment: assert the resolver is still used.
        assert "which_on_path" in source, (
            "agent_commands must resolve argv[0] through which_on_path; without it "
            "a bare name is handed to CreateProcess and the parent's cwd decides"
        )
        # And the resolver must not take a permission level: the guard is
        # unconditional. Asserted on the **signature**, not on the file text — the
        # first version checked `"permission" not in source` and went red as soon as
        # a docstring used the word, which measures prose rather than behaviour.
        assert "permission" not in inspect.signature(
            agent_commands.resolve_program
        ).parameters, "resolve_program must not be permission-dependent"

    def test_the_child_environment_guard_is_independent_of_the_level(self):
        """Subprocesses still get a sanitized env at every level."""
        import inspect

        from core import agent_commands

        source = inspect.getsource(agent_commands)
        assert "sanitized_child_env" in source, (
            "agent_commands must build its child env through sanitized_child_env "
            "or a tool inherits LUNARSHROUD_* and hands out the session token"
        )
        # Every spawn helper's signature is free of a permission level, so no level
        # can skip the env. Signature-based for the same reason as above.
        for name in ("run_command", "resolve_program"):
            fn = getattr(agent_commands, name, None)
            if fn is None:
                continue
            assert "permission" not in inspect.signature(fn).parameters, name

    def test_no_level_introduces_a_shell(self):
        """`shell=True` is a different execution model, not a stronger permission."""
        import inspect

        from core import agent_commands

        source = inspect.getsource(agent_commands)
        assert "shell=True" not in source
        # `shell=False` is passed explicitly so the default cannot change under us.
        assert "shell=False" in source


class TestWiring:
    """The level must actually reach the decision points, not just exist."""

    def test_the_batch_loop_passes_the_level_to_the_preview_and_the_tool(self):
        """A level that is stored but never forwarded changes nothing.

        This is the defect shape the project has hit repeatedly: a config key that
        is written, validated, persisted — and read by nobody. Both the gating
        decision and the execution call take the level, and both are asserted here
        because forwarding it to only one of them would make the approval card and
        the actual write disagree.
        """
        import inspect

        from core import agent_batch

        source = inspect.getsource(agent_batch.run_batch)
        assert "permission_level=level" in source, (
            "the preview must receive the level, or `full` cannot accept "
            "an absolute path"
        )
        assert "permission_level=level" in source
        assert "tool_permissions.requires_approval" in source

    def test_the_run_state_default_is_the_strict_level(self):
        from core.agent_state import RunState

        field_names = {f.name: f for f in RunState.__dataclass_fields__.values()}
        assert "permission_level" in field_names
        assert field_names["permission_level"].default == "request"

    def test_the_config_key_is_a_closed_set(self):
        """A value the backend rejects with 400 must not be offered by the UI.

        The UI renders a fixed four-option list; this asserts the backend accepts
        exactly those four, so the two cannot drift into "selectable but rejected".

        It also asserts the two validators agree on the four values while being
        allowed to differ elsewhere: `tool_permissions.normalize` folds case and
        whitespace (it reads a hand-editable file), while `config.validate_config`
        does not (it is the save-time gate). That asymmetry is only safe while
        every value the UI offers is accepted by both — which is what this pins.
        """
        import config

        for level in tp.LEVELS:
            candidate = dict(config.DEFAULT_CONFIG)
            candidate["agent_tool_permission"] = level
            assert config.validate_config(candidate)["agent_tool_permission"] == level
            assert tp.normalize(level) == level

        bad = dict(config.DEFAULT_CONFIG)
        bad["agent_tool_permission"] = "everything"
        with pytest.raises(ValueError):
            config.validate_config(bad)
        with pytest.raises(tp.UnknownLevel):
            tp.normalize("everything")

    def test_the_key_defaults_to_the_strict_level(self):
        """Upgrading must not grant anything: absent key → `request`."""
        import config

        assert config.DEFAULT_CONFIG["agent_tool_permission"] == "request"
        assert tp.DEFAULT_LEVEL == "request"


class TestRiskCannotBeDowngraded:
    """The classification must survive the names Windows actually creates.

    Every case below was a real bypass measured on 2026-11-27. Windows strips
    trailing dots and spaces from the last path component, so `cmd.exe.` becomes
    `cmd.exe` and `evil.bat.` becomes `evil.bat` — but risk was computed from the
    *requested* string, which had no suffix at all. At the `delegate` level that
    meant **zero approval prompts** for arbitrary code execution.
    """

    @pytest.mark.parametrize(
        "name",
        [
            "cmd.exe.",
            "powershell.exe.",
            "pwsh.exe.",
            "wscript.exe.",
            "mshta.exe.",
            "rundll32.exe.",
            "certutil.exe.",
            "forfiles.exe.",
        ],
    )
    def test_a_trailing_dot_does_not_downgrade_a_command(self, name):
        from core import agent_commands

        assert agent_commands.command_risk([name, "/c", "echo hi"]) == "high"

    @pytest.mark.parametrize(
        "name", ["evil.bat.", "evil.ps1.", "evil.exe.", "evil.bat ", "dir./a.bat."]
    )
    def test_a_trailing_dot_does_not_downgrade_a_write_target(self, name):
        from core import agent_writes

        assert agent_writes.target_risk(name) == "high"

    @pytest.mark.parametrize(
        "name",
        [
            "wscript.exe",
            "cscript.exe",
            "mshta.exe",
            "rundll32.exe",
            "regsvr32.exe",
            "certutil.exe",
            "bitsadmin.exe",
            "forfiles.exe",
            "installutil.exe",
            "msbuild.exe",
            "odbcconf.exe",
        ],
    )
    def test_lolbins_are_high_risk_even_without_a_trick(self, name):
        """Signed Windows binaries that run attacker code or fetch URLs."""
        from core import agent_commands

        assert agent_commands.command_risk([name, "arg"]) == "high"

    def test_ordinary_commands_are_not_over_escalated(self):
        """The guard must not make *everything* high, or `delegate` becomes
        `request` and the level loses its meaning."""
        from core import agent_commands

        assert agent_commands.command_risk(["notepad.exe", "notes.txt"]) == "normal"
        assert agent_commands.command_risk(["git.exe", "status"]) == "normal"

    def test_an_absolute_argument_outside_the_root_escalates(self, tmp_path):
        """`delegate` must ask when a command names a path outside the folder.

        Command argv cannot be path-confined in general (a resolver like
        `which_on_path` returns System32 paths), so the honest control is
        escalation: at `delegate` an outside-path argument prompts.
        """
        from core import agent_commands

        root = tmp_path / "authorized"
        root.mkdir()
        outside = tmp_path / "elsewhere"
        outside.mkdir()

        assert agent_commands.command_risk(["git.exe", "status", str(root / "repo")], root) == "normal"
        assert agent_commands.command_risk(["git.exe", "status", str(outside / "repo")], root) == "high"


class TestUncIsRefusedAtEverySpelling:
    """A share is an outbound connection: no level and no spelling may allow it.

    Measured 2026-11-27: a prefix check for the two canonical forms let the
    **mixed** spellings through at `full`, and both normalize to a real UNC path.
    `argv[0]` accepted a UNC path too.
    """

    @pytest.mark.parametrize(
        "raw",
        [
            "/" + chr(92) + "server" + chr(92) + "share" + chr(92) + "x.txt",
            chr(92) + "/server/share/x.txt",
        ],
    )
    def test_a_mixed_separator_unc_is_refused_even_at_full(self, tmp_path, raw):
        from core import chat_tools

        verdict = chat_tools.path_verdict(tmp_path, raw, confined=False)
        assert verdict["ok"] is False
        assert verdict["reason"] == "unc-path"

    def test_a_single_leading_separator_is_not_treated_as_a_share(self):
        """`\\foo` is a rooted path on the current drive, not a share."""
        from core import chat_tools

        assert chat_tools.is_unc_spelling(chr(92) + "foo") is False
        assert chat_tools.is_unc_spelling("/foo") is False
        assert chat_tools.is_unc_spelling(chr(92) * 2 + "server" + chr(92) + "share") is True
        assert chat_tools.is_unc_spelling("//server/share") is True

    def test_run_command_refuses_a_unc_program(self, tmp_path):
        from core import agent_commands

        with pytest.raises(agent_commands.AgentToolError, match="UNC"):
            agent_commands.resolve_program(chr(92) * 2 + "server" + chr(92) + "p.exe", tmp_path)


class TestRelativePathsStayAnchoredToTheAuthorizedFolder:
    """`full` loosens *which* absolute path, not what a relative one means.

    Measured 2026-11-27: at `full`, `write_file("note.txt")` created the file in the
    backend's own directory (the user-writable install folder in a packaged build)
    instead of the authorized folder — the exact hijack surface §2.1 protects.
    """

    def test_a_relative_path_at_full_resolves_inside_the_root(self, tmp_path):
        from core import agent_tools, chat_tools

        root = tmp_path / "authorized"
        root.mkdir()

        verdict = chat_tools.path_verdict(root, "note.txt", confined=False)
        assert verdict["ok"] is True
        assert str(verdict["path"]).startswith(str(root.resolve())), verdict["path"]

        result = agent_tools.run(
            "write_file",
            {"path": "note.txt", "content": "hi"},
            str(root),
            permission_level="full",
        )
        assert (root / "note.txt").is_file()
        assert not (root.parent / "note.txt").exists()
        assert result.get("ok", True)

    def test_an_absolute_path_at_full_is_still_taken_as_is(self, tmp_path):
        from core import chat_tools

        root = tmp_path / "authorized"
        root.mkdir()
        outside = tmp_path / "elsewhere.txt"

        verdict = chat_tools.path_verdict(root, str(outside), confined=False)
        assert verdict["ok"] is True
        assert verdict["path"] == str(outside.resolve())


class TestPreviewAndExecutionAgree:
    """The approval card and the process must name the same path or cwd.

    Measured 2026-11-27: at `full`, a relative `cwd` resolved against the backend's
    directory in the preview and the authorized folder in execution, and an
    absolute `cwd` was accepted by the preview but refused by execution — so the
    card offered "ok" for a call that could not run.
    """

    @pytest.mark.parametrize("cwd", ["sub", None])
    def test_a_relative_cwd_agrees_between_preview_and_execution(self, tmp_path, cwd):
        from core import agent_commands, agent_preview

        root = tmp_path / "authorized"
        root.mkdir()
        (root / "sub").mkdir()

        plan = agent_preview.describe(
            "run_command", {"argv": ["git", "status"], "cwd": cwd}, str(root),
            permission_level="full",
        )
        executed = agent_commands._workdir(str(root), cwd, confined=False)
        assert plan.get("ok") is True, plan
        assert plan["cwd"] == str(executed)

    def test_an_absolute_cwd_agrees_between_preview_and_execution(self, tmp_path):
        from core import agent_commands, agent_preview

        root = tmp_path / "authorized"
        root.mkdir()
        outside = tmp_path / "elsewhere"
        outside.mkdir()

        plan = agent_preview.describe(
            "run_command", {"argv": ["git", "status"], "cwd": str(outside)}, str(root),
            permission_level="full",
        )
        executed = agent_commands._workdir(str(root), str(outside), confined=False)
        assert plan.get("ok") is True, plan
        assert plan["cwd"] == str(executed)


class TestFullLiftsEverySinglePathTool:
    """`full` is defined as "anywhere the account can reach" — for every path tool.

    Measured 2026-12-08 (security audit): the rebase in `agent_tools.run` only
    covered `read_file`/`write_file`/`edit_file`, so at `full` these five still
    answered "path escapes the authorized root":

        list_directory, get_file_info, file_glob_search, grep_search,
        create_directory

    Fail-closed rather than exploitable — but a user who picked `full` to
    reorganise a folder got a model that could read and write individual files
    anywhere while being unable to list, search or create anything.

    Both directions again: the confined levels must STILL refuse, or this suite
    would not notice the fix turning `auto` into `full`.
    """

    TOOLS: dict[str, dict[str, object]] = {
        "read_file": {"path": "TARGET_FILE"},
        "list_directory": {"path": "TARGET_DIR"},
        "get_file_info": {"path": "TARGET_FILE"},
        "file_glob_search": {"path": "TARGET_DIR", "pattern": "*.txt"},
        "grep_search": {"path": "TARGET_DIR", "query": "payload"},
        "create_directory": {"path": "TARGET_NEW_DIR"},
    }

    def _paths(self, tmp_path):
        root = tmp_path / "authorized"
        root.mkdir()
        outside = tmp_path / "elsewhere"
        outside.mkdir()
        (outside / "f.txt").write_text("payload", encoding="utf-8")
        replacements = {
            "TARGET_FILE": str(outside / "f.txt"),
            "TARGET_DIR": str(outside),
            "TARGET_NEW_DIR": str(outside / "created"),
        }
        return root, replacements

    def _args(self, replacements):
        return {
            tool: {key: replacements.get(str(value), value) for key, value in args.items()}
            for tool, args in self.TOOLS.items()
        }

    def test_full_reaches_every_one(self, tmp_path):
        from core import agent_tools

        root, replacements = self._paths(tmp_path)
        for tool, args in self._args(replacements).items():
            result = agent_tools.run(tool, args, str(root), "full")
            assert isinstance(result, dict), f"{tool} returned {type(result)}"

    def test_confined_levels_still_refuse_every_one(self, tmp_path):
        from core import agent_tools

        root, replacements = self._paths(tmp_path)
        for tool, args in self._args(replacements).items():
            with pytest.raises(agent_tools.AgentToolError) as caught:
                agent_tools.run(tool, args, str(root), "auto")
            assert "outside-root" in str(caught.value) or "escapes" in str(caught.value), (
                f"{tool} at auto must refuse with a readable reason, got: {caught.value}"
            )

    def test_move_path_follows_the_same_full_vs_confined_boundary(self, tmp_path):
        from core import agent_preview, agent_tools

        root = tmp_path / "authorized"
        root.mkdir()
        outside = tmp_path / "elsewhere"
        outside.mkdir()
        source = outside / "source.txt"
        source.write_text("payload", encoding="utf-8")
        destination = outside / "nested" / "moved.txt"
        args = {
            "source": str(source),
            "destination": str(destination),
        }

        # Preview and execution both refuse outside the root below `full`.
        plan_auto = agent_preview.describe("move_path", args, str(root), "auto")
        assert plan_auto["ok"] is False
        with pytest.raises(agent_tools.AgentToolError):
            agent_tools.run("move_path", args, str(root), "auto")
        assert source.exists() and not destination.exists()

        # At `full` both endpoints may live outside the authorized folder.
        plan_full = agent_preview.describe("move_path", args, str(root), "full")
        assert plan_full["ok"] is True, plan_full
        assert plan_full["destination"] == str(destination.resolve())
        result = agent_tools.run("move_path", args, str(root), "full")
        assert destination.is_file()
        assert not source.exists()
        assert str(result["destination"]).endswith("moved.txt")
        assert str(result["source"]).endswith("source.txt")

    def test_full_move_path_still_refuses_unc_and_existing_destinations(self, tmp_path):
        from core import agent_preview, agent_tools

        root = tmp_path / "authorized"
        root.mkdir()
        outside = tmp_path / "elsewhere"
        outside.mkdir()
        source = outside / "source.txt"
        source.write_text("payload", encoding="utf-8")
        existing = outside / "existing.txt"
        existing.write_text("keep", encoding="utf-8")

        for raw in (
            "\\\\server\\share\\x.txt",
            "/\\server/share/x.txt",
            "\\/server/share/x.txt",
        ):
            unc_args = {"source": str(source), "destination": raw}
            assert agent_preview.describe("move_path", unc_args, str(root), "full")["ok"] is False
            with pytest.raises(agent_tools.AgentToolError):
                agent_tools.run("move_path", unc_args, str(root), "full")

        with pytest.raises(agent_tools.AgentToolError, match="already exists"):
            agent_tools.run(
                "move_path",
                {"source": str(source), "destination": str(existing)},
                str(root),
                "full",
            )
        assert source.exists() and existing.read_text(encoding="utf-8") == "keep"


class TestHardlinksAreRefusedOnEveryRead:
    """A hard link inside the root can point at a file outside it, and `resolve()`
    cannot see it. Read tools refused `st_nlink > 1`; `edit_file` did not, so it
    would read the outside file to test the exact match (measured 2026-11-27)."""

    def test_edit_file_refuses_a_hardlinked_target(self, tmp_path):
        import os

        from core import agent_writes

        root = tmp_path / "authorized"
        root.mkdir()
        outside = tmp_path / "secret.txt"
        outside.write_text("TOPSECRET", encoding="utf-8")
        try:
            os.link(outside, root / "linked.txt")
        except (OSError, NotImplementedError) as error:  # pragma: no cover
            pytest.skip(f"hard links unavailable: {error}")

        with pytest.raises(Exception, match="hard link"):
            agent_writes.edit_file(str(root), "linked.txt", "TOPSECRET", "X")

        # A normal file in the same root must still be editable.
        (root / "ok.txt").write_text("hello world", encoding="utf-8")
        assert agent_writes.edit_file(str(root), "ok.txt", "hello", "goodbye")["replacements"] == 1


class TestTheConfiguredLevelIsActuallyRead:
    """`_configured_permission_level` imported a module that does not exist.

    `from core import config` raised `ImportError` (`config` is top-level
    `backend/config.py`), and a bare `except Exception` swallowed it and returned
    the strict default — so the function *looked* correct while every run was
    gated at `request` no matter what `config.json` said. The Settings radio group
    silently did nothing.
    """

    def test_the_configured_value_is_returned(self, monkeypatch):
        import config
        from core import agent_registry

        monkeypatch.setattr(
            config, "get_config", lambda: {"agent_tool_permission": "auto"}
        )
        assert agent_registry._configured_permission_level() == "auto"

    def test_a_bad_value_falls_back_to_the_strict_level(self, monkeypatch):
        import config
        from core import agent_registry

        monkeypatch.setattr(
            config, "get_config", lambda: {"agent_tool_permission": "everything"}
        )
        assert agent_registry._configured_permission_level() == "request"

    def test_a_missing_key_falls_back_to_the_strict_level(self, monkeypatch):
        import config
        from core import agent_registry

        monkeypatch.setattr(config, "get_config", lambda: {})
        assert agent_registry._configured_permission_level() == "request"

    def test_the_function_would_fail_loudly_on_a_missing_module(self):
        """An `ImportError` must not be swallowed: it is a programming error.

        This is the shape that hid the bug — a blanket `except` turned "the module
        is not there" into "the user chose the default level".

        Checked on the **AST**, not on the source text: the docstring above explains
        the old blanket `except`, so a substring search matches the explanation of
        the bug rather than the bug.
        """
        import ast
        import inspect

        from core import agent_registry

        tree = ast.parse(inspect.getsource(agent_registry._configured_permission_level))
        handlers = [node for node in ast.walk(tree) if isinstance(node, ast.ExceptHandler)]
        assert handlers, "the function must handle a broken config file"
        for handler in handlers:
            name = ast.unparse(handler.type) if handler.type else "<bare>"
            assert name != "Exception", (
                "a blanket `except Exception` here turns a broken import into a "
                "silently weakened permission level"
            )


class TestCommandRiskCoversGitPackagesAndNetworkEgress:
    """Audit D6-2: `delegate` only prompts for `high`, so these must be high.

    At `delegate` the `normal` class runs with no approval card. The old table
    graded destructive git commands, package-manager installs/exec and `curl`
    egress as `normal`. Routine read-only commands must stay `normal` so the
    level keeps its meaning, and loopback-only read-only HTTP stays normal.
    """

    @pytest.mark.parametrize(
        "argv",
        [
            ["git", "reset", "--hard"],
            ["git", "reset", "HEAD~1"],
            ["git", "clean", "-fdx"],
            ["git", "clean", "-fd"],
            ["git", "push", "--force", "origin", "main"],
            ["git", "push", "--force-with-lease"],
            ["git", "checkout", "--", "."],
            ["git", "checkout", "main"],
            ["git", "restore", "."],
            ["git", "rebase", "main"],
            ["git", "merge", "feature"],
            ["git", "pull"],
            ["git", "fetch", "origin"],
            ["git", "commit", "-m", "x"],
            ["git", "add", "."],
            ["git", "rm", "file.txt"],
            ["git", "branch", "-D", "old"],
            ["git", "branch", "new-branch"],
            ["git", "remote", "add", "origin", "https://example.com/repo.git"],
            ["git", "config", "user.name", "someone"],
            ["git", "tag", "v1.0"],
            ["git", "stash"],
            ["git", "-C", ".", "reset", "--hard"],
            ["git", "-c", "core.fsmonitor=calc.exe", "status"],
            ["git", "-c", "core.fsmonitor=cmd /c echo PWNED>fsmon.txt", "status"],
            ["git", "grep", "-Ocalc.exe", "needle"],
            ["git", "grep", "--open-files-in-pager=calc.exe", "needle"],
            ["git", "grep", "--ext-grep", "needle"],
            ["git", "grep", "--textconv", "needle"],
            ["git", "grep", "--mystery-option", "needle"],
            ["git", "log", "--output=out.txt"],
            ["pip", "install", "requests"],
            ["pip", "uninstall", "requests"],
            ["pip3", "install", "requests"],
            ["uv", "run", "script.py"],
            ["uv", "pip", "install", "requests"],
            ["npm", "install", "some-remote-pkg"],
            ["npm", "i", "some-remote-pkg"],
            ["npm", "ci"],
            ["npm", "exec", "some-tool"],
            ["npm", "run", "build"],
            ["npx", "some-tool"],
            ["npx", "--yes", "some-tool"],
            ["yarn", "add", "some-pkg"],
            ["pnpm", "add", "some-pkg"],
            ["npm", "version"],
            ["npm", "version", "patch"],
            ["yarn", "version"],
            ["pnpm", "version"],
            ["npm", "view", "some-pkg"],
            ["npm", "view", "--registry=http://169.254.169.254/", "some-pkg"],
            ["npm", "info", "some-pkg"],
            ["npm", "outdated"],
            ["npm", "search", "some-pkg"],
            ["npm", "ls", "--registry=http://169.254.169.254/"],
            ["yarn", "info", "some-pkg"],
            ["pnpm", "outdated"],
            ["curl", "https://example.com/"],
            ["curl", "-T", "notes.txt", "https://example.com/upload"],
            ["curl", "-X", "POST", "-d", "data", "https://example.com/api"],
            ["curl", "-X", "POST", "http://127.0.0.1:8080/api"],
            ["curl", "-o", "out.bin", "http://127.0.0.1:8080/file"],
            ["curl", "-L", "http://127.0.0.1:8080/redirect"],
            ["curl", "-F", "file=@notes.txt", "http://127.0.0.1:8080/upload"],
            ["curl", "-s", "-w", "@C:/Windows/win.ini", "http://127.0.0.1:1/"],
            ["curl", "--write-out", "%{http_code}", "http://127.0.0.1:1/"],
            ["curl", "-s", "-H", "@C:/Windows/win.ini", "http://127.0.0.1:1/"],
            ["wget", "https://example.com/file"],
            ["wget", "--post-data=x", "https://example.com/api"],
            ["wget", "--post-data=x", "http://127.0.0.1:8080/api"],
            ["wget", "-q", "http://127.0.0.1:8080/health"],
            ["wget", "-q", "--max-redirect=5", "http://127.0.0.1:8080/health"],
        ],
    )
    def test_dangerous_commands_are_high(self, argv):
        from core import agent_commands

        assert agent_commands.command_risk(argv) == "high", argv

    @pytest.mark.parametrize(
        "argv",
        [
            ["git", "status"],
            ["git.exe", "status", "-sb"],
            ["git", "log", "--oneline", "-5"],
            ["git", "diff"],
            ["git", "show", "HEAD"],
            ["git", "rev-parse", "HEAD"],
            ["git", "branch"],
            ["git", "branch", "-a"],
            ["git", "remote", "-v"],
            ["git", "tag", "-l"],
            ["git", "config", "--get", "user.name"],
            ["git", "stash", "list"],
            ["git", "-C", ".", "status"],
            ["git", "log", "-c"],
            ["git", "grep", "needle"],
            ["git", "grep", "-n", "needle"],
            ["git", "grep", "-n", "--line-number", "needle"],
            ["npm", "test"],
            ["npm", "run", "test"],
            ["npm", "ls"],
            ["npm", "list"],
            ["pip", "list"],
            ["pip", "show", "requests"],
            ["pip", "freeze"],
            ["yarn", "list"],
            ["pnpm", "list"],
            ["curl", "http://127.0.0.1:8080/health"],
            ["curl", "-s", "http://localhost:8080/health"],
            ["curl", "--silent", "--show-error", "-I", "http://[::1]:8080/"],
            ["wget", "-q", "--max-redirect=0", "http://127.0.0.1:8080/health"],
        ],
    )
    def test_read_only_and_loopback_commands_stay_normal(self, argv):
        from core import agent_commands

        assert agent_commands.command_risk(argv) == "normal", argv

    def test_delegate_prompts_for_the_previously_missed_commands(self, tmp_path):
        from core import agent_preview

        for argv in (
            ["git", "reset", "--hard"],
            ["git", "clean", "-fdx"],
            ["git", "push", "--force"],
            ["pip", "install", "requests"],
            ["npm", "install", "some-remote-pkg"],
            ["curl", "-T", "notes.txt", "https://example.com/upload"],
        ):
            plan = agent_preview.describe(
                "run_command", {"argv": argv}, str(tmp_path), "delegate"
            )
            assert plan["ok"] is True, (argv, plan)
            assert plan["risk"] == "high", (argv, plan)

        safe = agent_preview.describe(
            "run_command", {"argv": ["git", "status"]}, str(tmp_path), "delegate"
        )
        assert safe["ok"] is True
        assert safe["risk"] == "normal"

    @pytest.mark.parametrize(
        "argv",
        [
            ["git", "-c", "core.fsmonitor=calc.exe", "status"],
            ["git", "grep", "-Ocalc.exe", "needle"],
            ["git", "grep", "--open-files-in-pager=calc.exe", "needle"],
            ["git", "grep", "--ext-grep", "needle"],
            ["git", "grep", "--textconv", "needle"],
            ["git", "grep", "--mystery-option", "needle"],
            ["curl", "-s", "-w", "@C:/Windows/win.ini", "http://127.0.0.1:1/"],
            ["curl", "--write-out", "%{http_code}", "http://127.0.0.1:1/"],
            ["curl", "-s", "-H", "@C:/Windows/win.ini", "http://127.0.0.1:1/"],
            ["wget", "-q", "http://127.0.0.1:8080/health"],
            ["npm", "version"],
            ["npm", "version", "patch"],
            ["yarn", "version"],
            ["pnpm", "version"],
            ["npm", "view", "--registry=http://169.254.169.254/", "some-pkg"],
            ["npm", "view", "some-pkg"],
            ["npm", "ls", "--registry=http://169.254.169.254/"],
            ["yarn", "info", "some-pkg"],
            ["pnpm", "outdated"],
        ],
    )
    def test_delegate_requires_approval_for_redteam_vectors(self, argv, tmp_path):
        from core import agent_preview, tool_permissions

        plan = agent_preview.describe(
            "run_command", {"argv": argv}, str(tmp_path), "delegate"
        )
        assert plan["ok"] is True, (argv, plan)
        assert plan["risk"] == "high", (argv, plan)
        assert tool_permissions.requires_approval(
            "delegate", tool="run_command", risk=plan["risk"], is_write=True
        ) is True
