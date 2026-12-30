"""Analyze 的比较只读本次会话证据，实际文件操作只针对临时夹具。"""
from __future__ import annotations

import contextlib
import curses
import io
import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from openclean import engine
from openclean.analyzer import AnalyzeError, SpaceAnalysis, SpaceEntry, analyze_path
from openclean.cli import main
from openclean.models import FileIdentity, Item, ScanIssue
from openclean.navigator import run_space_browser
from openclean.space_changes import compare_space, partial_paths, size_label
from openclean.space_session import SpaceCache
from openclean.space_tui import _draw_browser, _run_space_review
from scripts.capture_tui_assets import GridScreen
from test_space_tui import _FakeScreen


class AnalyzeChangesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / "data"
        self.root.mkdir()
        self.enterContext(mock.patch.dict(os.environ, {"HOME": str(self.home)}))
        info = self.root.stat()
        self.identity = (info.st_dev, info.st_ino, info.st_uid, getattr(info, "st_flags", 0))
        self.inodes = {}

    def scan(self):
        return analyze_path(self.root, include_empty=True)

    def page(self, **sizes):
        total = sum(sizes.values())
        entries = []
        for name, size in sorted(sizes.items(), key=lambda pair: -pair[1]):
            inode = self.inodes.setdefault(name, len(self.inodes) + 1)
            item = Item(self.root / name, size, "空间占用", "critical", domain="analyze",
                        identity=FileIdentity(self.identity[0], inode, self.identity[2]))
            entries.append(SpaceEntry(item, 100 * size / total if total else 0))
        return SpaceAnalysis(self.root, entries, root_identity=self.identity)

    def test_gross_net_and_volume_changes_are_independent(self):
        earlier = self.page(stable=800, gone=90, grown=40, smaller=50)
        later = self.page(stable=800, added=100, grown=70, smaller=30)
        earlier.volume_free, later.volume_free = 9000, 8500
        changes = compare_space(earlier, later, 120)
        self.assertEqual((changes.growth, changes.decrease, changes.free_delta), (130, 110, -500))
        self.assertEqual(changes.net_label, "+20B")
        self.assertNotIn(self.root / "stable", changes.rows)
        detail = "\n".join(changes.details())
        self.assertIn("此前未见", detail)
        self.assertIn("本次未见", detail)
        self.assertIn("卷可用空间变化 -500B", detail)
        self.assertLess(detail.index("added"), detail.index("grown"))
        self.assertLess(detail.index("gone"), detail.index("smaller"))
        self.assertEqual(compare_space(later, earlier, 120).net_label, "-20B")
        self.assertEqual(compare_space(later, later, 1).rows, {})

    def test_permission_change_in_either_scan_keeps_readable_sibling(self):
        complete = self.page(data=40, database=2)
        partial = self.page(data=1, database=5)
        partial.issues = [ScanIssue("permission_denied", "拒绝", path=self.root / "data/blocked")]
        self.assertEqual(partial.total - complete.total, -36)
        self.assertEqual(partial_paths(partial), {self.root / "data"})
        for a, b, sign in [(complete, partial, 1), (partial, complete, -1)]:
            result = compare_space(a, b, 10)
            self.assertEqual(result.rows[self.root / "database"].delta, sign * 3)
            self.assertIsNone(result.rows[self.root / "data"].delta)
            self.assertEqual((result.skipped, result.growth - result.decrease), (1, sign * 3))
        partial.entries = []
        partial.issues[0] = replace(partial.issues[0], path=self.root)
        self.assertTrue(compare_space(complete, partial, 1).unavailable)

    def test_unreadable_is_not_empty_and_incomplete_subtree_keeps_measured_bytes(self):
        for name in ("partial", "partial/private", "empty", "blocked"):
            (self.root / name).mkdir()
        (self.root / "partial/public").write_bytes(b"visible")
        (self.root / "partial/private/hidden").write_bytes(b"hidden")
        original = engine.scandir_entries

        def restricted(path):
            if path.name in {"blocked", "private"}:
                raise PermissionError("无法访问")
            return original(path)

        with mock.patch.object(engine, "scandir_entries", side_effect=restricted):
            analysis = self.scan()
            labels = {e.item.path.name: size_label(e.item, partial_paths(analysis)) for e in analysis.rows}
            output = io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["analyze", str(self.root), "--no-interactive"]), 1)
            self.assertIn("已测", output.getvalue())
            self.assertNotIn("当前层级合计：", output.getvalue())
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(main(["analyze", str(self.root), "--json", "--redact-paths"]), 1)
        self.assertEqual(labels["empty"], "0B")
        self.assertEqual(labels["blocked"], "未测")
        self.assertTrue(labels["partial"].startswith("已测 "))
        self.assertNotIn(str(self.home), output.getvalue())
        report = json.loads(output.getvalue())
        self.assertEqual(report["schema_version"], 2)
        self.assertFalse(report["complete"])
        self.assertEqual(report["reclaimable_bytes"], 0)
        self.assertEqual(report["entry_count_total"], 1)
        self.assertNotIn("link_groups", output.getvalue())
        self.assertNotIn("changes", report)

    def test_failed_stat_missing_row_and_global_failure_do_not_create_negative_deltas(self):
        old = self.page(missing=90)
        new = self.page()
        new.issues.append(ScanIssue("path_disappeared", "gone", path=self.root / "missing"))
        changes = compare_space(old, new, 5)
        self.assertEqual(changes.net_label, "未知")
        self.assertEqual(changes.decrease, 0)
        self.assertIsNone(changes.rows[self.root / "missing"].delta)
        new.issues = [ScanIssue("task_failed", "aborted")]
        self.assertTrue(compare_space(old, new, 1).unavailable)
        self.assertEqual(compare_space(self.page(), self.page(), 1).net_label, "0B")

    def test_nonblocking_cross_mount_and_omitted_names_are_not_growth(self):
        old = self.page(mount=20, alias=10, other=1)
        new = self.page(mount=5, other=7)
        new.entries[1] = replace(new.entries[1], item=replace(new.entries[1].item, cross_device_paths=1))
        new.skipped_names.add("alias")
        new.issues.append(ScanIssue("cross_device_skipped", "skipped", path=self.root / "mount/sub",
                                    blocking=False))
        self.assertTrue(new.complete)
        changes = compare_space(old, new, 4)
        self.assertEqual((changes.skipped, changes.net_label), (2, "+6B"))
        self.assertIsNone(changes.rows[self.root / "mount"].delta)
        self.assertIsNone(changes.rows[self.root / "alias"].delta)
        # 未保留空行的扫描只能从提示中恢复漏扫范围。
        new.entries = new.entries[:1]
        changes = compare_space(old, new, 4)
        self.assertEqual((changes.decrease, changes.skipped, changes.net_label), (0, 2, "+6B"))

    def test_omitted_names_count_once_with_or_without_visible_rows(self):
        before = self.page(visible=0)
        before.skipped_names.update({"hidden", "once"})
        after = self.page(visible=256, once=64)
        after.skipped_names.update({"hidden", "new"})
        for old, new, net in ((before, after, 256), (after, before, -256)):
            change = compare_space(old, new, 5)
            self.assertEqual((change.comparable, change.skipped, change.net), (1, 3, net))
            self.assertIsNone(change.rows[self.root / "once"].delta)
            details = "\n".join(change.details())
            self.assertIn("2 项仅有跳过记录", details)
            self.assertIn("上次 → 本次", details)
            self.assertNotIn("hidden", details)
        self.assertEqual(compare_space(before, before, 1).net, 0)

    def test_top_level_replaced_by_symlink_is_not_a_disappearance(self):
        target = self.root / "original"
        target.write_bytes(b"inside")
        old = self.scan()
        target.rename(self.home / "elsewhere")
        target.symlink_to(self.home / "elsewhere")
        new = self.scan()
        self.assertEqual(new.rows, [])
        self.assertIn(target.name, new.skipped_names)
        self.assertIsNone(compare_space(old, new, 1).rows[target].delta)

    def test_added_hardlink_does_not_turn_attribution_into_growth(self):
        a, z = self.root / "A", self.root / "Z"
        for directory in (a, z):
            directory.mkdir()
            (directory / "own").write_bytes(b"own")
        shared = z / "shared"
        shared.write_bytes(b"x" * 65536)
        before = self.scan()
        os.link(shared, a / "alias")
        after = self.scan()
        self.assertEqual(before.total, after.total)
        self.assertNotEqual({e.item.path: e.item.size for e in before.rows},
                            {e.item.path: e.item.size for e in after.rows})
        for first, last in ((before, after), (after, before)):
            changes = compare_space(first, last, 1)
            self.assertEqual((changes.growth, changes.decrease), (0, 0))
            self.assertEqual(changes.skipped, 2)
            self.assertTrue(all("硬链接" in row.reason for row in changes.rows.values()))
        (z / "other").write_bytes(b"more")
        stable = compare_space(after, self.scan(), 1)
        self.assertEqual(stable.rows[z].delta, (z / "other").stat().st_blocks * 512)

    def test_rename_and_replacement_are_not_confirmed_growth(self):
        target = self.root / "item"
        target.write_bytes(b"x" * 1024)
        old = self.scan()
        target.rename(self.root / "moved")
        target.write_bytes(b"y" * 32768)
        changes = compare_space(old, self.scan(), 12)
        self.assertEqual((changes.skipped, changes.growth, changes.decrease), (2, 0, 0))
        self.assertIn("改名", changes.rows[self.root / "moved"].reason)
        self.assertIn("替换", changes.rows[target].reason)

    def test_link_budget_only_excludes_affected_items(self):
        shared = self.root / "deps"
        shared.mkdir()
        for i in range(3):
            file = shared / str(i)
            file.write_bytes(b"data")
            os.link(file, shared / f"alias-{i}")
        other = self.root / "build"
        other.write_bytes(b"small")
        with mock.patch("openclean.analyzer.MAX_COMPARISON_ENTRIES", 2):
            before = self.scan()
            other.write_bytes(b"b" * 65536)
            after = self.scan()
        self.assertFalse(before.link_groups)
        self.assertEqual(before.untracked_links, {shared})
        changes = compare_space(before, after, 1)
        self.assertIsNone(changes.rows[shared].delta)
        self.assertGreater(changes.rows[other].delta, 0)

    def test_unrelated_warnings_do_not_mask_growth_or_imply_free_space(self):
        before = self.page(file=4)
        after = self.page(file=28)
        after.issues = [ScanIssue("snapshot_discovery_failed", "tmutil", path=self.root, blocking=False),
                        ScanIssue("filesystem_error", "volume", task="analyze-volume", path=self.root)]
        before.volume_free = 100
        changes = compare_space(before, after, 1)
        self.assertEqual(changes.net_label, "+24B")
        self.assertIsNone(changes.free_delta)
        self.assertNotIn("卷可用空间变化", "".join(changes.details()))

    def test_cache_retains_last_complete_baseline_only_for_comparison(self):
        cache = SpaceCache()
        initial = self.page(x=40, y=30)
        self.assertIsNone(cache.put(initial))
        partial = self.page(x=5, y=50)
        partial.issues.append(ScanIssue("permission_denied", "denied", path=self.root / "x"))
        self.assertEqual(cache.put(partial, refresh=True).net_label, "+20B")
        self.assertIsNone(cache.get(self.root))
        self.assertTrue(cache.put(replace(initial, cancelled=True), refresh=True).unavailable)
        changes = cache.put(self.page(x=45, y=50), refresh=True)
        self.assertEqual(changes.net_label, "+25B")
        self.assertIs(cache.get(self.root).changes, changes)
        self.assertEqual(cache.put(self.page(x=45, y=50), refresh=True).net_label, "0B")

    def test_refresh_invalidates_cached_descendants_and_rejects_a_replaced_root(self):
        (self.root / "child").mkdir()
        cache = SpaceCache()
        cache.put(self.scan())
        cache.put(analyze_path(self.root / "child"))
        cache.put(self.scan(), refresh=True)
        self.assertIsNone(cache.get(self.root / "child"))
        self.root.rename(self.home / "original")
        self.root.mkdir()
        (self.root / "new").write_bytes(b"data")
        changes = cache.put(self.scan(), refresh=True)
        self.assertTrue(changes.unavailable)
        self.assertFalse(changes.rows)
        self.assertEqual(cache.put(self.scan(), refresh=True).net_label, "0B")

    def test_down_after_parent_refresh_compares_only_previously_visited_layers(self):
        child = self.root / "child"
        child.mkdir()
        target = child / "build"
        target.write_bytes(b"data")
        sizes = []

        def tracked(path, **options):
            if len(sizes) == 2:
                target.write_bytes(b"data" * 65536)
            page = analyze_path(path, **options)
            sizes.append(page.total)
            return page

        screen = _FakeScreen([curses.KEY_RIGHT, curses.KEY_LEFT, ord("r"), curses.KEY_RIGHT,
                              ord("v"), ord("q")])
        with mock.patch("curses.curs_set"):
            _run_space_review(screen, self.root, protection=engine.IgnoreRules(), top=0,
                              allow_execution=False, analyzer=tracked)
        self.assertEqual(len(sizes), 4)
        self.assertEqual(sizes[0], sizes[1])
        self.assertEqual(sizes[2], sizes[3])
        self.assertGreater(sizes[3], sizes[1])
        self.assertEqual(sum("可比项净变化" in line for line in screen.lines), 3)
        self.assertIn("build", "".join(screen.lines[screen.lines.index("Analyze · 本层变化（只读）"):]))

    def test_over_budget_baseline_and_eviction_do_not_create_deltas(self):
        cache = SpaceCache(max_entries=1)
        cache.put(self.page(a=80))
        result = cache.put(self.page(a=20, b=80), refresh=True)
        self.assertIn("上限", result.unavailable)
        self.assertIsNone(cache.get(self.root))
        cache.discard(self.root)
        self.assertTrue(cache.put(self.page(b=80), refresh=True).unavailable)
        self.assertTrue(compare_space(self.page(), replace(self.page(), comparison_limit=True), 0).unavailable)

    def test_disappeared_rows_stay_in_live_details_without_exceeding_cache_budget(self):
        cache = SpaceCache(max_entries=1)
        cache.put(self.page(old=30))
        changes = cache.put(self.page(new=50), refresh=True)
        self.assertEqual((len(changes.rows), changes.net_label), (2, "+20B"))
        self.assertIsNone(cache.get(self.root).changes)
        self.assertEqual(cache.put(self.page(new=51), refresh=True).net_label, "+1B")

    def test_line_refresh_compares_all_rows_before_top_limit(self):
        (self.root / "large").write_bytes(b"x" * 524288)
        small = self.root / "small"
        small.write_bytes(b"1")
        old_bytes = small.stat().st_blocks * 512
        output = io.StringIO()
        commands = iter(["r", "q"])

        def command(_):
            if (key := next(commands)) == "r":
                self.assertNotIn("可比项净变化", output.getvalue())
                small.write_bytes(b"2" * 65536)
            return key

        self.assertEqual(run_space_browser(self.root, protection=engine.IgnoreRules(), top=1,
                                           input_fn=command, output=output, error=io.StringIO()), 0)
        text = output.getvalue()
        self.assertIn("可比项净变化 +" + engine.human(small.stat().st_blocks * 512 - old_bytes), text)
        self.assertIn("small", text)
        self.assertEqual(text.count("仅显示最大的 1/2 项"), 2)

    def test_failed_refresh_retries_from_prior_complete_scan(self):
        def attempts():
            return mock.Mock(side_effect=[self.page(file=100), AnalyzeError("暂时无法读取"), self.page(file=125)])

        screen = _FakeScreen([ord("r"), ord("e"), 27, ord("r"), ord("q")])
        with mock.patch("curses.curs_set"):
            _run_space_review(screen, self.root, protection=engine.IgnoreRules(), top=0,
                              allow_execution=False, analyzer=attempts())
        self.assertIn("暂时无法读取", "".join(screen.lines))
        self.assertIn("可比项净变化 +25B", "".join(screen.lines))
        commands = iter(["r", "r", "q"])
        output, error = io.StringIO(), io.StringIO()
        status = run_space_browser(self.root, protection=engine.IgnoreRules(), input_fn=lambda _: next(commands),
                                   analyzer=attempts(), output=output, error=error)
        self.assertEqual(status, 0)
        self.assertIn("可比项净变化 +25B", output.getvalue())
        self.assertIn("暂时无法读取", error.getvalue())

    def test_change_details_do_not_select_hidden_rows_or_reuse_old_authority(self):
        big = self.root / "big"
        big.write_bytes(b"x" * 524288)
        small = self.root / "changed-outside-top"
        small.write_bytes(b"1")

        class Screen(_FakeScreen):
            def getch(self):
                key = super().getch()
                if key == ord("R"):
                    small.write_bytes(b"x" * 65536)
                return key

        screen = Screen([ord(" "), ord("R"), ord("V"), ord("a"), ord(" "), ord("d"),
                         ord("y"), ord("!"), 27, ord("d"), 10])
        with mock.patch("curses.curs_set"):
            result = _run_space_review(screen, self.root, protection=engine.IgnoreRules(), top=1,
                                       allow_execution=False)
        self.assertTrue(result.submitted)
        self.assertFalse(result.execution_confirmed)
        self.assertEqual([item.path for item in result.selected], [big])
        details = screen.lines.index("Analyze · 本层变化（只读）")
        self.assertIn(small.name, "".join(screen.lines[details:screen.lines.index("<erase>", details)]))
        self.assertFalse((self.home / ".Trash").exists())

    def test_refresh_does_not_reauthorize_a_changed_selection(self):
        target = self.root / "growing"
        target.write_bytes(b"small")

        class Screen(_FakeScreen):
            def getch(self):
                key = super().getch()
                if key == ord("r"):
                    target.write_bytes(b"x" * 65536)
                return key

        screen = Screen([ord(" "), ord("r"), ord("v"), 27, ord("d"), ord("q")])
        with mock.patch("curses.curs_set"):
            result = _run_space_review(screen, self.root, protection=engine.IgnoreRules(), top=0,
                                       allow_execution=True)
        self.assertIn("可比项净变化 +", "".join(screen.lines))
        self.assertIn("已撤销", "".join(screen.lines))
        self.assertTrue(result.cancelled)
        self.assertFalse(result.execution_confirmed)
        self.assertEqual(target.stat().st_size, 65536)
        self.assertFalse((self.home / ".Trash").exists())

    def test_untracked_nested_single_link_only_allows_a_comparable_subtotal(self):
        (self.root / "pip").mkdir()
        nested = self.root / "pip/input"
        nested.write_bytes(b"x" * 65536)
        old = self.scan()
        first = nested.rename(self.root / "first")
        os.link(first, self.root / "second")
        peer = self.root / "peer"
        peer.write_bytes(b"y" * 16384)
        new = self.scan()
        # 旧计量不含 input 的身份，不能按容量猜测后来的硬链接来自哪个子目录。
        self.assertEqual(new.total - old.total, 16384)
        change = compare_space(old, new, 31)
        self.assertEqual((change.net, change.skipped), (-49152, 2))
        self.assertEqual(change.rows[peer].delta, 16384)
        self.assertIn("不能据此判断整个目录的增减", "\n".join(change.details()))
        screen = GridScreen(width=48, height=14)
        with mock.patch("openclean.space_tui._is_directory", return_value=False):
            _draw_browser(screen, new, new.entries, 0, {}, "", changes=change)
        title = screen.plain_text().splitlines()[0]
        self.assertIn("可比项", title)
        self.assertIn("-48.0KB", title)
        self.assertIn("跳过 2 项", title)

    def test_narrow_layout_preserves_controls(self):
        old, new = self.page(项目=1024), self.page(项目=4096)
        changes = compare_space(old, new, 31)
        for width in (48, 66, 120):
            screen = GridScreen(width=width, height=14)
            with mock.patch("openclean.space_tui._is_directory", return_value=True):
                _draw_browser(screen, new, new.entries, 0, {}, "", changes=changes)
            text = screen.plain_text()
            self.assertIn("+3.0KB", text)
            self.assertIn("项目", text)
            self.assertIn("V 变化明细", text)
            self.assertIn("Q 退出", text)
            self.assertIn("Delete 汇总", text)
            selected = {self.root: Item(self.root, 4096, "空间占用", "critical")}
            with mock.patch("openclean.space_tui._is_directory", return_value=True):
                _draw_browser(screen, new, new.entries, 0, selected, "", changes=changes)
            self.assertIn("[x] 随上级", screen.plain_text())
            self.assertIn("项目", screen.plain_text())

    def test_changes_scroll_without_rescan_or_selection(self):
        sizes = {f"measurement-{index:02}": index + 1 for index in range(50)}
        analyzer = mock.Mock(side_effect=[self.page(), self.page(**sizes)])
        screen = _FakeScreen([ord("r"), ord("v"), *([curses.KEY_NPAGE] * 12),
                              curses.KEY_PPAGE, 27, ord("q")], width=48, height=14)
        with mock.patch("curses.curs_set"):
            result = _run_space_review(screen, self.root, protection=engine.IgnoreRules(), top=1,
                                       allow_execution=True, analyzer=analyzer)
        self.assertEqual(analyzer.call_count, 2)
        self.assertTrue(result.cancelled)
        self.assertEqual(result.selected, ())
        self.assertIn("measurement-00", "".join(screen.lines))
