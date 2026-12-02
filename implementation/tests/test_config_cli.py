from __future__ import annotations

import contextlib
import io
import json
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from openclean.cli import CAT_ART, _run_root_menu, main
from openclean.config import CliConfig, ConfigError, ConfigStore
from openclean.tui import MenuChoice, TUIUnavailable


class _TTYBuffer(io.StringIO):
    def isatty(self) -> bool:
        return True


class ConfigStoreTests(unittest.TestCase):
    def test_missing_config_uses_private_default_without_creating_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            store = ConfigStore(path)

            config = store.load()

            self.assertEqual(config, CliConfig(analytics_enabled=False))
            self.assertFalse(path.exists())

    def test_set_is_atomic_private_and_round_trips(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "config.json"
            store = ConfigStore(path)

            updated = store.set_analytics(True)

            self.assertTrue(updated.analytics_enabled)
            self.assertEqual(store.load(), updated)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8")),
                {
                    "schema_version": 1,
                    "analytics_enabled": True,
                },
            )
            self.assertEqual(
                [entry.name for entry in path.parent.iterdir()],
                ["config.json"],
            )

    def test_invalid_existing_config_is_not_overwritten(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text('{"analytics_enabled": "yes"}', encoding="utf-8")
            before = path.read_bytes()

            with self.assertRaisesRegex(ConfigError, "必须是布尔值"):
                ConfigStore(path).set_analytics(False)

            self.assertEqual(path.read_bytes(), before)

    def test_rejects_unknown_fields_and_schema_versions(self) -> None:
        with self.assertRaisesRegex(ConfigError, "未知字段"):
            CliConfig.from_mapping({"unknown": True})
        with self.assertRaisesRegex(ConfigError, "schema_version"):
            CliConfig.from_mapping({"schema_version": 2})


class ConfigAndRootCliTests(unittest.TestCase):
    def test_config_cli_updates_and_reads_back_analytics_preference(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                update_status = main(
                    [
                        "config",
                        "--analytics",
                        "on",
                        "--config-path",
                        str(path),
                        "--json",
                    ]
                )
            updated = json.loads(stdout.getvalue())

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                read_status = main(
                    ["config", "--config-path", str(path), "--json"]
                )
            readback = json.loads(stdout.getvalue())

            self.assertEqual(update_status, 0)
            self.assertTrue(updated["changed"])
            self.assertTrue(updated["analytics_enabled"])
            self.assertFalse(updated["analytics_implemented"])
            self.assertEqual(read_status, 0)
            self.assertFalse(readback["changed"])
            self.assertTrue(readback["analytics_enabled"])

    def test_config_cli_rejects_corrupt_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text("not-json", encoding="utf-8")
            stderr = io.StringIO()

            with contextlib.redirect_stderr(stderr):
                status = main(
                    ["config", "--config-path", str(path)]
                )

            self.assertEqual(status, 2)
            self.assertIn("配置操作失败", stderr.getvalue())
            self.assertEqual(path.read_text(encoding="utf-8"), "not-json")

    def test_cat_text_and_json_are_stable(self) -> None:
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            text_status = main(["cat"])
        self.assertEqual(text_status, 0)
        self.assertEqual(stdout.getvalue().rstrip("\n"), CAT_ART)

        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            json_status = main(["cat", "--json"])
        self.assertEqual(json_status, 0)
        self.assertEqual(json.loads(stdout.getvalue())["cat"], CAT_ART)

    def test_no_subcommand_prints_help_when_not_attached_to_tty(self) -> None:
        stdin = io.StringIO()
        stdout = io.StringIO()

        with mock.patch.object(sys, "stdin", stdin), contextlib.redirect_stdout(stdout):
            status = main([])

        self.assertEqual(status, 0)
        self.assertIn("usage: openclean", stdout.getvalue())
        self.assertIn("config", stdout.getvalue())

    def test_argparse_json_error_uses_stable_envelope(self) -> None:
        stdout = io.StringIO()
        stderr = io.StringIO()

        with contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            status = main(["scan", "--workers", "0", "--json"])

        payload = json.loads(stdout.getvalue())
        self.assertEqual(status, 2)
        self.assertEqual(payload["command"], "scan")
        self.assertEqual(payload["status"], "error")
        self.assertEqual(payload["exit_code"], 2)
        self.assertEqual(payload["error"]["code"], "usage_error")
        self.assertFalse(payload["executed"])
        self.assertEqual(stderr.getvalue(), "")

    def test_root_menu_handles_invalid_choice_and_dispatches_cat(self) -> None:
        stdin = _TTYBuffer()
        stdout = _TTYBuffer()
        stderr = io.StringIO()

        with mock.patch.object(sys, "stdin", stdin), contextlib.redirect_stdout(
            stdout
        ), contextlib.redirect_stderr(stderr), mock.patch(
            "builtins.input", side_effect=["invalid", "m", "1", "", "2", "", "q", "q"]
        ), mock.patch(
            "openclean.cli.choose_menu", side_effect=TUIUnavailable("no tty")
        ):
            status = main([])

        self.assertEqual(status, 0)
        self.assertIn("无效选择", stderr.getvalue())
        self.assertIn("openclean", stdout.getvalue())
        self.assertIn("主菜单", stdout.getvalue())
        self.assertIn("命令速查", stdout.getvalue())
        self.assertIn(CAT_ART, stdout.getvalue())
        self.assertIn("改用行式菜单", stderr.getvalue())

    def test_root_dispatch_preserves_defaults_and_pauses_after_wrapper_returns(self) -> None:
        expected = [["clean"], ["purge"], ["analyze", str(Path.home())], ["config"], ["cat"],
                    ["optimize", "ram"], ["optimize", "purgeable"]]
        choices = [MenuChoice(action, 0) for action in
                   ("clean", "purge", "purge_default", "back", "analyze", "scope_home", "back", "config", "more", "cat", "back",
                    "optimize", "ram", "purgeable", "back", "quit")]
        events = []

        def choose(menu, cursor):
            events.append(("menu", menu))
            return choices.pop(0)

        def dispatch(command, *, menu_preview=False):
            self.assertEqual(events[-1][0], "menu")
            self.assertEqual(menu_preview, command[0] in {"clean", "purge", "analyze"})
            events.append(("command", command))
            return 0

        def pause(prompt):
            self.assertEqual(events[-1][0], "command")
            events.append(("pause", prompt))
            return ""

        with mock.patch("openclean.cli.choose_menu", side_effect=choose), \
                mock.patch("openclean.cli.main", side_effect=dispatch) as command, \
                mock.patch("builtins.input", side_effect=pause) as wait:
            self.assertEqual(_run_root_menu(), 0)
        self.assertEqual([call.args[0] for call in command.call_args_list], expected)
        self.assertEqual(wait.call_count, len(expected))
        self.assertIn(("menu", "more"), events)
        self.assertIn(("menu", "optimize"), events)

    def test_menu_retains_cursors_and_does_not_hide_child_exit_status(self) -> None:
        stderr = io.StringIO()
        with mock.patch("openclean.cli.choose_menu", side_effect=[
            MenuChoice("optimize", 3), MenuChoice("ram", 0), MenuChoice("back", 0),
            MenuChoice("quit", 3),
        ]) as chooser, mock.patch("builtins.input", return_value=""), \
                contextlib.redirect_stderr(stderr):
            self.assertEqual(_run_root_menu(), 0)
        self.assertEqual(chooser.call_args_list[-1], mock.call("root", 3))
        self.assertIn("返回退出码 1", stderr.getvalue())
        self.assertIn("未执行任何操作", stderr.getvalue())

        for status in (2, 130):
            with self.subTest(status=status), \
                    mock.patch("openclean.cli.choose_menu", return_value=MenuChoice("clean", 0)), \
                    mock.patch("openclean.cli.main", return_value=status), \
                    mock.patch("builtins.input") as wait, contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(_run_root_menu(), status)
                wait.assert_not_called()

    def test_menu_input_eof_and_interrupt_exit_without_dispatch(self) -> None:
        for error in (EOFError(), KeyboardInterrupt()):
            with self.subTest(error=type(error)), \
                    mock.patch("openclean.cli.choose_menu", side_effect=TUIUnavailable("no tty")), \
                    mock.patch("builtins.input", side_effect=error), \
                    mock.patch("openclean.cli.main") as command, \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(_run_root_menu(), 0)
                command.assert_not_called()

    def test_analyze_scope_selection_dispatches_only_explicit_path(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw).resolve()
            for action, expected in (("scope_home", root), ("scope_cwd", root),
                                     ("scope_custom", root / "with spaces"), ("scope_root", Path("/"))):
                choices = [MenuChoice("analyze", 2), MenuChoice(action, 0),
                           MenuChoice("back", 4), MenuChoice("quit", 2)]
                answers = [str(expected), ""] if action == "scope_custom" else [""]
                with self.subTest(action=action), mock.patch("openclean.cli.choose_menu", side_effect=choices), \
                        mock.patch("openclean.cli.main", return_value=0) as command, \
                        mock.patch("builtins.input", side_effect=answers), \
                        mock.patch.object(Path, "home", return_value=root), \
                        mock.patch.object(Path, "cwd", return_value=root):
                    self.assertEqual(_run_root_menu(), 0)
                command.assert_called_once_with(["analyze", str(expected)], menu_preview=True)

    def test_purge_scope_dispatches_only_selected_worktree_and_no_execution(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw).resolve()
            project = root / "Projects/project with spaces"
            (root / ".claude/worktrees").mkdir(parents=True)
            for tool in ("codex", "claude"):
                target = (root / ".codex/worktrees" if tool == "codex"
                          else project / ".claude/worktrees")
                target.mkdir(parents=True)
                choices = [MenuChoice("purge", 1), MenuChoice(f"purge_{tool}", 1),
                           MenuChoice("back", 4), MenuChoice("quit", 1)]
                answers = [str(project), ""] if tool == "claude" else [""]
                with self.subTest(tool=tool), mock.patch("openclean.cli.choose_menu", side_effect=choices), \
                        mock.patch("openclean.cli.main", return_value=0) as command, \
                        mock.patch("builtins.input", side_effect=answers), \
                        mock.patch.object(Path, "home", return_value=root):
                    self.assertEqual(_run_root_menu(), 0)
                command.assert_called_once_with(["purge", str(target)], menu_preview=True)

    def test_claude_project_scope_cancel_or_missing_does_not_fall_back_to_home(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            home = Path(raw).resolve()
            (home / ".claude/worktrees").mkdir(parents=True)
            project = home / "Projects/project"
            project.mkdir(parents=True)
            for answer in ("", str(project)):
                choices = [MenuChoice("purge", 1), MenuChoice("purge_claude", 2),
                           MenuChoice("back", 4), MenuChoice("quit", 1)]
                with self.subTest(answer=answer), mock.patch("openclean.cli.choose_menu", side_effect=choices), \
                        mock.patch("openclean.cli.main") as command, \
                        mock.patch("builtins.input", return_value=answer), \
                        mock.patch.object(Path, "home", return_value=home), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(_run_root_menu(), 0)
                command.assert_not_called()
                self.assertFalse((project / ".claude").exists())

    def test_custom_worktree_location_uses_existing_explicit_scope(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            custom = Path(raw).resolve() / "custom-worktrees"
            custom.mkdir()
            choices = [MenuChoice("purge", 1), MenuChoice("purge_custom", 3),
                       MenuChoice("back", 4), MenuChoice("quit", 1)]
            with mock.patch("openclean.cli.choose_menu", side_effect=choices), \
                    mock.patch("openclean.cli.main", return_value=0) as command, \
                    mock.patch("builtins.input", side_effect=[str(custom), ""]):
                self.assertEqual(_run_root_menu(), 0)
            command.assert_called_once_with(["purge", str(custom)], menu_preview=True)

    def test_missing_worktree_or_empty_custom_purge_scope_does_not_scan(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            choices = [MenuChoice("purge", 1), MenuChoice("purge_codex", 1),
                       MenuChoice("purge_custom", 3), MenuChoice("back", 4), MenuChoice("quit", 1)]
            with mock.patch("openclean.cli.choose_menu", side_effect=choices), \
                    mock.patch("openclean.cli.main") as command, mock.patch("builtins.input", return_value=""), \
                    mock.patch.object(Path, "home", return_value=Path(raw)), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(_run_root_menu(), 0)
            command.assert_not_called()

    def test_analyze_empty_custom_path_and_back_do_not_scan(self) -> None:
        choices = [MenuChoice("analyze", 2), MenuChoice("scope_custom", 2),
                   MenuChoice("back", 4), MenuChoice("quit", 2)]
        with mock.patch("openclean.cli.choose_menu", side_effect=choices), \
                mock.patch("builtins.input", return_value=""), mock.patch("openclean.cli.main") as command:
            self.assertEqual(_run_root_menu(), 0)
        command.assert_not_called()

    def test_noninteractive_commands_never_enter_menu_or_wait_for_input(self) -> None:
        for argv in ([], ["cat", "--json"], ["optimize", "ram", "--json"]):
            with self.subTest(argv=argv), \
                    mock.patch.object(sys, "stdin", io.StringIO()), \
                    contextlib.redirect_stdout(io.StringIO()), \
                    mock.patch("openclean.cli.choose_menu") as chooser, \
                    mock.patch("builtins.input") as wait:
                status = main(argv)
                self.assertEqual(status, 1 if "optimize" in argv else 0)
                chooser.assert_not_called()
                wait.assert_not_called()


if __name__ == "__main__":
    unittest.main()
