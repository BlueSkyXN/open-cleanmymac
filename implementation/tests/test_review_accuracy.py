from __future__ import annotations

import contextlib
import io
import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from openclean.cleanup import execute_cleanup
from openclean.cli import main
from openclean.engine import IgnoreRules, scan_project_artifacts
from openclean import macos
from openclean.space_tui import SpaceReviewResult
from openclean.tui import ReviewResult


class ReviewAccuracyTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.home = Path(tmp).resolve()
        self.enterContext(mock.patch.dict(os.environ, {"HOME": str(self.home)}))
        self.rules = self.home / "rules.json"
        self.rules.write_text('{"schema_version":1}', encoding="utf-8")
        self.project = self.home / "project"
        self.project.mkdir()
        (self.project / "package.json").write_text("{}")

    def cli(self, *args, menu_preview=False):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            status = main([*args, "--rules", str(self.rules)], menu_preview=menu_preview)
        return status, stdout.getvalue(), stderr.getvalue()

    def test_depth_limit_reports_distinct_unsearched_directories_and_preserves_results(self):
        shallow = self.project / "node_modules"
        shallow.mkdir()
        (shallow / "payload").write_bytes(b"x" * 8192)
        deep = self.project.joinpath(*"abcdefgh", "target")
        deep.mkdir(parents=True)
        (deep / "payload").write_bytes(b"x" * 8192)
        for args in (("purge", str(self.project)), ("scan", "--domain", "project", "--project-root", str(self.project))):
            status, stdout, _ = self.cli(*args, "--json")
            data = json.loads(stdout)
            self.assertEqual(status, 1)
            self.assertFalse(data["complete"])
            scope = next(row for row in data["diagnostics"] if row["kind"] == "project_search_scope")
            self.assertEqual((scope["max_depth"], scope["depth_skipped_directories"]), (6, 1))
            self.assertIn("project_depth_limit", [issue["code"] for issue in data["issues"]])
            self.assertIn(str(shallow), stdout)
            self.assertNotIn(str(deep), stdout)
        status, stdout, _ = self.cli("purge", str(self.project), "--max-depth", "12", "--json")
        self.assertEqual(status, 0)
        self.assertIn(str(deep), stdout)

    def test_unreadable_and_truly_empty_projects_have_different_stdout(self):
        locked = self.project / "locked"
        locked.mkdir()
        from openclean import engine
        read = engine.scandir_entries

        def directory_entries(path):
            if Path(path) == locked:
                raise PermissionError(13, "Permission denied", str(locked))
            return read(path)

        with mock.patch.object(engine, "scandir_entries", side_effect=directory_entries):
            status, stdout, stderr = self.cli("purge", str(self.project), "--no-interactive")
        self.assertEqual(status, 1)
        self.assertIn("项目扫描不完整", stdout)
        self.assertIn("permission_denied", stderr)
        status, stdout, _ = self.cli("purge", str(self.project), "--no-interactive")
        self.assertEqual(status, 0)
        self.assertNotIn("不完整", stdout)

    def test_analyze_top_displays_selected_omitted_path_only_once(self):
        root = self.home / "sized"
        root.mkdir()
        small, large = root / "small", root / "large"
        small.write_bytes(os.urandom(4096))
        large.write_bytes(os.urandom(1048576))
        status, stdout, _ = self.cli("analyze", str(root), "--top", "1", "--select", str(small),
                                    "--select", str(large), "--no-interactive")
        self.assertEqual(status, 0)
        self.assertIn("已选且在显示范围之外", stdout)
        self.assertEqual(stdout.count(str(small)), 1)
        self.assertEqual(stdout.count(str(large)), 1)

    def test_hardlinked_selection_predicts_zero_and_measures_real_volume_on_execution(self):
        artifact = self.project / "node_modules"
        artifact.mkdir()
        kept = self.home / "kept"
        kept.write_bytes(os.urandom(1048576))
        os.link(kept, artifact / "shared")
        args = ("purge", str(self.project), "--select", str(artifact), "--json")
        status, stdout, _ = self.cli(*args)
        data = json.loads(stdout)
        self.assertEqual(status, 0)
        self.assertEqual(data["actionable_bytes"], data["reclaimable_bytes"])
        self.assertGreaterEqual(data["actionable_bytes"], 1048576)
        self.assertEqual(data["estimated_immediate_release_bytes"], 0)
        status, stdout, _ = self.cli(*args, "--yes")
        self.assertEqual(status, 0)
        receipt = json.loads(stdout)["cleanup"]
        self.assertEqual(receipt["outcomes"][0]["status"], "moved_to_trash")
        row, = receipt["volume_space_changes"]
        self.assertEqual(row["device_id"], kept.stat().st_dev)
        self.assertGreater(row["free_before_bytes"], 0)
        self.assertEqual(row["free_delta_bytes"], row["free_after_bytes"] - row["free_before_bytes"])
        self.assertTrue(kept.samefile(Path(receipt["outcomes"][0]["destination"]) / "shared"))

    def test_exfat_is_blocked_in_scan_selection_and_execution_recheck(self):
        artifact = self.project / "node_modules"
        artifact.mkdir()
        (artifact / "payload").write_bytes(b"x" * 8192)
        original, = scan_project_artifacts([self.project]).items
        reason = "ExFAT 卷不支持本工具移入同卷废纸篓所需的独占重命名"
        with mock.patch("openclean.cleanup_guards.trash_move_volume_block_reason", return_value=reason):
            status, stdout, _ = self.cli("purge", str(self.project), "--json")
            self.assertEqual(status, 0)
            data = json.loads(stdout)
            item, = data["projects"][0]["artifacts"]
            self.assertEqual(item["action_block_reason"], reason)
            self.assertFalse(item["actionable"])
            self.assertFalse(item["preselected"])
            self.assertEqual(data["reclaimable_bytes"], 0)
            self.assertEqual(self.cli("purge", str(self.project), "--select", str(artifact), "--json")[0], 2)
            outcome, = execute_cleanup([original], IgnoreRules(), home=self.home).outcomes
        self.assertEqual((outcome.status, outcome.message), ("blocked", reason))
        self.assertTrue(artifact.exists())
        self.assertFalse((self.home / ".Trash").exists())

    @unittest.skipUnless(sys.platform == "darwin", "Darwin getattrlist ABI")
    def test_volume_type_and_valid_capability_bits(self):
        def probe(name, supported, valid):
            def get_attrs(_path, _request, buffer, length, _options):
                fs_name = name.encode() + b"\0"
                packet = struct.pack("=9IiI", 44 + len(fs_name), 0, supported, 0, 0,
                                     0, valid, 0, 0, 8, len(fs_name)) + fs_name
                buffer[:len(packet)] = packet
                return 0
            return get_attrs

        bit = 0x80000
        for fs, cap, valid, blocked in (("exfat", bit, bit, True), ("apfs", bit, bit, False),
                                        ("other", 0, bit, True), ("other", 0, 0, False)):
            with self.subTest(fs=fs, cap=cap, valid=valid), \
                    mock.patch.object(macos, "_getattrlist", side_effect=probe(fs, cap, valid)):
                self.assertEqual(bool(macos.trash_move_volume_block_reason(self.home)), blocked)

    def test_menu_critical_selection_requires_second_confirmation_and_current_rules(self):
        from openclean.analyzer import analyze_path

        target = self.project / "selected"
        target.write_bytes(b"data")
        item = next(e.item for e in analyze_path(self.project).entries if e.item.path == target)
        review = SpaceReviewResult((item,), True, False, False)
        with mock.patch("openclean.cli._display_mode", return_value="tui"), \
                mock.patch("openclean.cli.review_space", return_value=review):
            with mock.patch("builtins.input", side_effect=["--yes", ""]):
                self.assertEqual(self.cli("analyze", str(self.project), menu_preview=True)[0], 0)
                self.assertTrue(target.exists())

            def changed_rules(prompt):
                if "--yes" in prompt:
                    self.rules.write_text(json.dumps({"schema_version": 1, "ignore": {"paths": [str(target)]}}))
                    return "--yes"
                return "!"

            with mock.patch("builtins.input", side_effect=changed_rules):
                self.assertEqual(self.cli("analyze", str(self.project), menu_preview=True)[0], 1)
                self.assertTrue(target.exists())

    def test_missing_volume_reading_preserves_outcome_and_reports_unknown_delta(self):
        artifact = self.project / "node_modules"
        artifact.mkdir()
        (artifact / "payload").write_bytes(b"x" * 8192)
        with mock.patch("openclean.cleanup._volume_available", side_effect=[1024, None]):
            status, stdout, _ = self.cli("purge", str(self.project), "--select", str(artifact), "--yes", "--json")
        receipt = json.loads(stdout)["cleanup"]
        self.assertEqual(status, 0)
        self.assertTrue(receipt["complete"])
        row, = receipt["volume_space_changes"]
        self.assertEqual(row["free_before_bytes"], 1024)
        self.assertIsNone(row["free_after_bytes"])
        self.assertIsNone(row["free_delta_bytes"])

    def test_menu_preview_moves_only_reviewed_objects_after_explicit_authorization(self):
        for name in ("node_modules", "target"):
            (self.project / name).mkdir()
            (self.project / name / "file").write_bytes(b"x" * 8192)
        selected = self.project / "target"

        def review(groups, **options):
            self.assertFalse(options["allow_execution"])
            item = next(i for group in groups for i in group.items if i.path == selected)
            return ReviewResult((item,), True, False, False)

        with mock.patch("openclean.cli._display_mode", return_value="tui"), \
                mock.patch("openclean.cli.start_scan_screen", return_value=None), \
                mock.patch("openclean.cli.review_cleanup", side_effect=review):
            for answer in ("", "yes", "--yes"):
                with mock.patch("builtins.input", return_value=answer):
                    status, _, _ = self.cli("purge", str(self.project), menu_preview=True)
                self.assertEqual(status, 0)
                self.assertEqual(selected.exists(), answer != "--yes")
        self.assertTrue((self.project / "node_modules/file").exists())
        self.assertTrue((self.home / ".Trash/target/file").exists())
