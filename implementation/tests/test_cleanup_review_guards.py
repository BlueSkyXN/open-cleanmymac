"""同一次审阅的选择、复核与文件落点。所有文件和废纸篓均在临时 HOME 内。"""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from openclean import cleanup, cli
from openclean.cleanup import execute_cleanup, select_cleanup_items
from openclean.engine import IgnoreRules, scan_domains, scan_project_artifacts
from openclean.macos import TrashDiscovery
from openclean.models import ScanIssue, ScanResult
from openclean.processes import ProcessSnapshot
from openclean.runtime.finding_projection import item_from_payload, item_to_payload
from openclean.scanpoints import DEVELOPER_JUNK, DOMAINS, TRASH, ScanPoint
from openclean.tui import ReviewResult


class CleanupReviewGuards(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(mock.patch.dict(os.environ, {"HOME": str(self.home)}, clear=True))
        self.rules = self.home / "rules.json"
        self.rules.write_text('{"schema_version":1}')
        self.cache = self.home / "cache"
        self.trash = self.home / ".Trash"
        self.project = self.home / "project"
        self.modules = self.project / "node_modules"
        self.enterContext(mock.patch.dict(DOMAINS, {
            "system": [], "ai": [], "trash": TRASH,
            "developer": [ScanPoint("示例", (str(self.cache),))],
        }, clear=True))
        self.enterContext(mock.patch("openclean.engine.discover_trash_paths",
                                    return_value=TrashDiscovery(paths=(self.trash,))))

    def write(self, path, value=b"data"):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_bytes(value)
        return path

    def old_modules(self):
        self.write(self.project / "package.json", b"{}")
        data = self.write(self.modules / "pkg/file")
        old = time.time() - 9 * 86400
        for path in (data, data.parent, self.modules):
            os.utime(path, (old, old))
        return data

    def invoke(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            status = cli.main([*args, "--rules", str(self.rules), "--json"])
        return status, json.loads(out.getvalue())

    def test_all_domain_confirm_moves_cache_and_preserves_original_trash(self):
        self.write(self.cache / "pip")
        original = self.write(self.trash / "keep")
        status, payload = self.invoke("clean", "--include-confirm", "--yes")
        self.assertEqual(status, 0)
        self.assertEqual(payload["cleanup"]["permanently_deleted_bytes"], 0)
        outcome, = payload["cleanup"]["outcomes"]
        self.assertEqual(outcome["status"], "moved_to_trash")
        self.assertTrue((Path(outcome["destination"]) / "pip").exists())
        self.assertTrue(original.exists())

    def test_conflict_rejected_at_selection_and_execution_in_both_orders(self):
        source = self.write(self.cache / "pip")
        original = self.write(self.trash / "keep")
        for extra in ([], ["--yes"]):
            code, data = self.invoke("clean", "--select", str(self.cache), "--select",
                                     str(self.trash), "--include-confirm", *extra)
            self.assertEqual((code, data["error"]["code"]), (2, "selection_error"))
        items = scan_domains(["developer", "trash"]).items
        for order in (items, items[::-1]):
            report = execute_cleanup(order, IgnoreRules(), home=self.home)
            self.assertEqual([o.status for o in report.outcomes], ["blocked", "blocked"])
            self.assertTrue(source.exists() and original.exists())

    def test_trash_change_after_review_prevents_permanent_deletion(self):
        original = self.write(self.trash / "keep")
        item, = scan_domains(["trash"]).items
        added = self.write(self.trash / "added")
        report = execute_cleanup([item], IgnoreRules(), home=self.home)
        self.assertEqual(report.outcomes[0].status, "blocked")
        self.assertTrue(original.exists() and added.exists())

    def test_trash_rechecks_later_files_after_deletion_has_started(self):
        first = self.write(self.trash / "a")
        later = self.write(self.trash / "b")
        item, = scan_domains(["trash"]).items
        unlink = os.unlink

        def edit_after_unlink(name, *, dir_fd):
            unlink(name, dir_fd=dir_fd)
            if name == first.name:
                later.write_bytes(b"edit")

        with mock.patch("openclean.cleanup.os.unlink", side_effect=edit_after_unlink):
            report = execute_cleanup([item], IgnoreRules(), home=self.home)
        self.assertFalse(report.complete)
        self.assertEqual(report.outcomes[0].status, "partial")
        self.assertIn("变化", report.outcomes[0].message)
        self.assertFalse(first.exists())
        self.assertEqual(later.read_bytes(), b"edit")

    def test_deleting_one_hardlink_does_not_invalidate_the_next(self):
        first = self.write(self.trash / "a")
        os.link(first, self.trash / "b")
        outside = self.home / "keep"
        os.link(first, outside)
        item, = scan_domains(["trash"]).items
        report = execute_cleanup([item], IgnoreRules(), home=self.home)
        self.assertTrue(report.complete)
        self.assertEqual(list(self.trash.iterdir()), [])
        self.assertEqual(outside.read_bytes(), b"data")

    def test_last_file_edit_while_reserving_destination_stops_move(self):
        self.write(self.cache)
        item, = scan_domains(["developer"]).items
        reserve = cleanup._unique_destination

        def edit(trash, source):
            destination = reserve(trash, source)
            source.write_bytes(b"edit")
            return destination

        with mock.patch.object(cleanup, "_unique_destination", side_effect=edit):
            report = execute_cleanup([item], IgnoreRules(), home=self.home)
        self.assertFalse(report.complete)
        self.assertEqual(self.cache.read_bytes(), b"edit")
        self.assertEqual(list(self.trash.iterdir()), [])

    def test_stale_directory_blocks_batch_even_for_same_size_nested_edit(self):
        source = self.write(self.cache / "file")
        data = self.old_modules()
        first, = scan_domains(["developer"]).items
        project, = scan_project_artifacts([self.project]).items
        self.assertTrue(project.preselected)
        data.write_bytes(b"edit")
        report = execute_cleanup([first, project], IgnoreRules(), home=self.home)
        self.assertEqual([o.status for o in report.outcomes], ["not_run", "blocked"])
        self.assertIn("重新审阅", report.outcomes[1].message)
        self.assertTrue(source.exists() and data.exists())
        self.assertFalse(self.trash.exists())
        payload = item_to_payload(project)
        self.assertNotIn("_review_stamp", payload)
        self.assertEqual(item_from_payload(payload), project)
        with self.assertRaises(ValueError):
            item_from_payload({**payload, "_review_stamp": 0})

    def test_ordinary_new_file_during_trash_preparation_stops_move(self):
        self.write(self.cache / "nested/file")
        item, = scan_domains(["developer"]).items

        def prepare(_):
            self.trash.mkdir(mode=0o700)
            self.write(self.cache / "nested/new")
            return self.trash

        report = execute_cleanup([item], IgnoreRules(), home=self.home, trash_resolver=prepare)
        self.assertEqual(report.outcomes[0].status, "failed")
        self.assertTrue((self.cache / "nested/new").exists())
        self.assertEqual(list(self.trash.iterdir()), [])

    def test_direct_tui_reloads_rules_and_fails_closed_if_now_invalid(self):
        data = self.old_modules()
        for rule in (json.dumps({"schema_version": 1, "ignore": {"paths": [str(data)]}}), "{"):
            self.rules.write_text('{"schema_version":1}')

            def review(groups, **options):
                self.assertTrue(options["allow_execution"])
                self.rules.write_text(rule)
                return ReviewResult(groups[0].items, True, True, False)

            with mock.patch.object(cli, "_display_mode", return_value="tui"), \
                    mock.patch.object(cli, "start_scan_screen", return_value=None), \
                    mock.patch.object(cli, "review_cleanup", side_effect=review), \
                    contextlib.redirect_stdout(io.StringIO()):
                status = cli.main(["purge", str(self.project), "--rules", str(self.rules), "--yes"])
            self.assertEqual(status, 1)
            self.assertTrue(data.exists())
            self.assertFalse(self.trash.exists())

    def test_analyze_reloads_rules_for_exact_cli_selection(self):
        source = self.write(self.cache / "file")
        analyze = cli.analyze_path

        def changing_rules(*args, **kwargs):
            result = analyze(*args, **kwargs)
            self.rules.write_text(json.dumps({"schema_version": 1, "protect": {"paths": [str(source)]}}))
            return result

        with mock.patch.object(cli, "analyze_path", side_effect=changing_rules):
            status, result = self.invoke("analyze", str(self.cache), "--select", str(source), "--yes")
        self.assertEqual((status, result["cleanup"]["outcomes"][0]["status"]), (1, "blocked"))
        self.assertTrue(source.exists())

    def test_depth_limit_stops_batch_but_allows_independent_exact_selection(self):
        data = self.old_modules()
        deep = self.write(self.project / "a/b/c/d/e/f/g/target/keep")
        for flags in ([], ["--force"], ["--all"]):
            status, result = self.invoke("purge", str(self.project), *flags, "--yes")
            self.assertEqual(status, 1)
            self.assertFalse(result["complete"])
            self.assertEqual(result["cleanup"]["outcomes"][0]["status"], "blocked")
            self.assertTrue(data.exists())
            self.assertFalse(self.trash.exists())
        manifest = self.home / "selection.json"
        manifest.write_text(json.dumps([str(self.modules)]))
        status, result = self.invoke("purge", str(self.project), "--select-file", str(manifest), "--yes")
        self.assertEqual(status, 1)
        self.assertFalse(result["complete"])
        self.assertTrue(result["cleanup"]["complete"])
        self.assertTrue((self.trash / "node_modules/pkg/file").exists())
        self.assertTrue(deep.exists())

    def test_incomplete_tui_warns_before_confirmation_and_does_not_offer_execution(self):
        data = self.old_modules()
        self.write(self.project / "a/b/c/d/e/f/g/target/keep")

        def review(groups, **options):
            self.assertIn("仅预览", options["title"])
            self.assertIn("--max-depth", options["title"])
            self.assertFalse(options["allow_execution"])
            return ReviewResult(groups[0].items, True, False, False)

        for menu in (False, True):
            with mock.patch.object(cli, "_display_mode", return_value="tui"), \
                    mock.patch.object(cli, "start_scan_screen", return_value=None), \
                    mock.patch.object(cli, "review_cleanup", side_effect=review), \
                    mock.patch("builtins.input", side_effect=AssertionError("unexpected prompt")), \
                    contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
                args = ["purge", str(self.project), "--rules", str(self.rules)]
                status = cli.main(args if menu else args + ["--yes"], menu_preview=menu)
            self.assertEqual(status, 1)
            self.assertIn("仅预览", out.getvalue())
            self.assertNotIn("添加 --yes", out.getvalue())
            self.assertTrue(data.exists())

    def test_incomplete_explicit_selection_checks_issue_scope_and_permanence(self):
        self.write(self.cache / "file")
        self.write(self.trash / "keep")
        cache, = scan_domains(["developer"]).items
        trash, = scan_domains(["trash"]).items
        for item, issue_path in ((cache, None), (cache, self.home), (cache, self.cache / "child"),
                                (cache, self.home / "CACHE"), (trash, self.home / "other")):
            result = ScanResult([item], [ScanIssue("permission_denied", "denied", path=issue_path)])
            with mock.patch.object(cli, "scan_domains", return_value=result):
                status, payload = self.invoke("clean", "--select", str(item.path), "--include-confirm", "--yes")
            self.assertEqual((status, payload["cleanup"]["complete"]), (1, False))
            self.assertTrue((self.cache / "file").exists() and (self.trash / "keep").exists())
        result = ScanResult([cache], [ScanIssue("permission_denied", "denied", path=self.home / "cache-other")])
        with mock.patch.object(cli, "scan_domains", return_value=result):
            status, payload = self.invoke("clean", "--select", str(self.cache), "--yes")
        self.assertEqual((status, payload["cleanup"]["complete"]), (1, True))
        self.assertTrue((self.trash / "cache/file").exists())

    def test_cancelled_or_incomplete_measurement_cannot_use_exact_exception(self):
        source = self.write(self.cache / "file")
        cache, = scan_domains(["developer"]).items
        unrelated = ScanIssue("permission_denied", "denied", path=self.home / "other")
        for result in (
            ScanResult([cache], cancelled=True),
            ScanResult([replace(cache, _review_stamp=None)], [unrelated]),
            ScanResult([replace(cache, total_count=2, measured_count=1, measurement_complete=False)], [unrelated]),
        ):
            with mock.patch.object(cli, "scan_domains", return_value=result):
                status, payload = self.invoke("clean", "--select", str(self.cache), "--yes")
            self.assertEqual(status, 1)
            self.assertEqual(payload["cleanup"]["outcomes"][0]["status"], "blocked")
            self.assertTrue(source.exists())
            self.assertFalse(self.trash.exists())

    def test_development_stores_require_individual_selection(self):
        roots = (".m2/repository", ".cache/uv", "Library/pnpm/store", ".npm/_npx",
                 ".cargo/git/db", "go/pkg/mod", "Library/Application Support/Code/WebStorage",
                 "Library/Application Support/Code/Service Worker/CacheStorage")
        for root in (*roots, "Library/Application Support/Code/Cache"):
            self.write(self.home / root / "file")
        DOMAINS["developer"] = [point for point in DEVELOPER_JUNK if not point.scanner]
        with mock.patch("openclean.engine.capture_process_snapshot", return_value=ProcessSnapshot(())):
            result = scan_domains(["developer"])
        self.assertTrue(result.complete)
        self.assertEqual(len(result.items), len(roots) + 1)
        selected = select_cleanup_items(result.items, select_all_safe=True, include_confirm=True)
        self.assertEqual([item.path for item in selected], [self.home / "Library/Application Support/Code/Cache"])
        for item in result.items:
            if item not in selected:
                self.assertEqual((item.preselected, item.safety, item.requires_explicit_selection),
                                 (False, "confirm", True))
                self.assertEqual(select_cleanup_items(result.items, selectors=[str(item.path)],
                                                      include_confirm=True), [item])
