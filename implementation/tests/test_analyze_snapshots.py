"""跨进程 Analyze 快照，所有目录、配置和写入均位于临时 HOME。"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest import mock

from openclean import engine, space_snapshots as storage
from openclean.analyzer import analyze_path
from openclean.cli import main
from openclean.knowledge_base import KnowledgeBase
from openclean.models import FileFacts
from openclean.space_snapshots import SnapshotError, SnapshotStore, snapshot_rules
from test_space_tui import _FakeScreen


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.home / "项目"
        self.root.mkdir()
        self.state = self.home / "state"
        self.enterContext(mock.patch.dict(os.environ, {"HOME": str(self.home), "XDG_STATE_HOME": str(self.state)}))
        self.enterContext(mock.patch("openclean.knowledge_base.DEFAULT_KNOWLEDGE_PATH", self.home / "kb"))
        self.enterContext(mock.patch("openclean.knowledge_base.DEFAULT_RULES_PATH", self.home / "rules"))
        self.store = SnapshotStore(self.root)
        self.file = self.store.directory / self.store.filename
        self.target = self.root / "small-private"
        self.target.write_bytes(b"a" * 4096)
        _, self.scope = snapshot_rules(KnowledgeBase.empty(), [], self.store)

    def cli(self, *args, tty=False, root=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
             mock.patch("sys.stdin.isatty", return_value=tty), mock.patch("sys.stdout.isatty", return_value=tty):
            status = main(["analyze", str(root or self.root), *args])
        return status, out.getvalue(), err.getvalue()

    def report(self, *args, status=0, root=None):
        code, out, err = self.cli(*args, "--json", root=root)
        self.assertEqual(code, status, (out, err))
        self.assertEqual(err, "")
        payload = json.loads(out)
        self.assertEqual(payload["schema_version"], 2)
        return payload

    def save(self, *args, **options):
        return self.report("--save-snapshot", "--yes", *args, **options)

    def invoke(self, *options):
        work = Path(__file__).resolve().parents[1]
        result = subprocess.run(
            [sys.executable, "-B", "-m", "openclean", "analyze", str(self.root), *options, "--json"],
            cwd=work, env=dict(os.environ, PYTHONPATH=str(work)), capture_output=True,
            text=True, timeout=15, check=True,
        )
        self.assertEqual(result.stderr, "")
        return json.loads(result.stdout)

    def test_default_analyze_and_empty_history_never_create_state(self):
        normal = self.report()
        self.assertEqual(normal["mode"], "browse")
        self.assertNotIn("snapshot", normal)
        with mock.patch("openclean.cli.analyze_path") as scan:
            self.assertEqual(self.report("--list-snapshots")["snapshots"], [])
            self.assertEqual(self.report("--compare", "latest", status=1)["error"]["code"], "snapshot_unavailable")
            self.report("--diff", "latest", "latest", status=1)
            scan.assert_not_called()
        self.assertFalse(self.state.exists())

    def test_conflicts_refuse_before_scan_write_or_selection(self):
        with mock.patch("openclean.cli.analyze_path") as scan, mock.patch("openclean.cli._execute_reviewed") as execute:
            for args in (
                ("--save-snapshot",), ("--compare", "latest", "--yes"),
                ("--save-snapshot", "--yes", "--select", str(self.target)),
                ("--list-snapshots", "--ignore", "x"), ("--list-snapshots", "--yes"),
                ("--compare", "../outside"), ("--diff", "latest", "invalid"),
                ("--diff", "latest", "latest", "--rules", str(self.home / "missing")),
                ("--compare", "latest", "--select", str(self.target)),
                ("--compare", "latest", "--save-snapshot", "--yes"),
            ):
                with self.subTest(args=args):
                    self.assertFalse(self.report(*args, status=2)["executed"])
            for flag in ("--interactive", "--line-interactive"):
                self.assertEqual(self.cli("--save-snapshot", "--yes", flag, tty=True)[0], 2)
            scan.assert_not_called()
            execute.assert_not_called()
        self.assertFalse(self.state.exists())
        self.assertTrue(self.target.is_file())

    def test_real_processes_reopen_store_compare_beyond_top_and_do_not_advance_on_read(self):
        (self.root / "big").write_bytes(b"x" * 524288)
        initial = self.invoke("--save-snapshot", "--yes", "--top", "1")
        self.assertTrue(initial["saved"])
        self.assertIsNone(initial["changes"])
        self.assertEqual(initial["snapshot"]["entry_count"], 2)
        old_bytes = self.target.stat().st_blocks * 512
        self.target.write_bytes(b"b" * 65536)
        expected = self.target.stat().st_blocks * 512 - old_bytes
        before = self.file.stat().st_mtime_ns
        live = self.invoke("--compare", "latest", "--top", "1")
        self.assertEqual(live["baseline"], initial["snapshot"])
        self.assertFalse(live["saved"])
        self.assertEqual(live["changes"]["net_bytes"], expected)
        self.assertEqual(live["changes"]["rows"][0]["path"], str(self.target))
        self.assertEqual(self.file.stat().st_mtime_ns, before)
        second = self.invoke("--save-snapshot", "--yes")
        self.assertEqual(second["changes"]["net_bytes"], expected)
        self.assertEqual(second["baseline"], initial["snapshot"])
        self.assertEqual(self.invoke("--compare", "latest")["changes"]["net_bytes"], 0)
        self.assertEqual(self.invoke("--compare", initial["snapshot"]["snapshot_id"])["changes"]["net_bytes"], expected)
        self.assertFalse((self.home / ".Trash").exists())

    def test_diff_requires_distinct_snapshots_after_resolving_latest(self):
        observed = 1_750_000_000_000_000_000
        with mock.patch("time.time_ns", return_value=observed):
            first = self.save()["snapshot"]
        key = first["snapshot_id"]
        prior = (self.file.read_bytes(), self.file.stat().st_mtime_ns)
        with mock.patch("openclean.cli.analyze_path") as scan:
            for pair in ((key, key), (key, "latest"), ("latest", key), ("latest", "latest")):
                with self.subTest(pair=pair):
                    result = self.report("--diff", *pair, "--redact-paths", status=1)
                    self.assertFalse(result["complete"])
                    self.assertFalse(result["saved"])
                    self.assertEqual(result["baseline"], result["snapshot"])
                    self.assertFalse(result["changes"]["available"])
                    self.assertIn("同一份快照", result["changes"]["reason"])
                    self.assertNotIn("net_bytes", result["changes"])
            status, text, err = self.cli("--diff", key, "latest")
            self.assertEqual((status, err), (1, ""))
            self.assertNotIn("本层未发现变化", text)
            scan.assert_not_called()
        self.assertEqual((self.file.read_bytes(), self.file.stat().st_mtime_ns), prior)

        # 两次独立计量的时间可以显示在同一秒，且容量相同。
        with mock.patch("time.time_ns", return_value=observed + 1_000_000):
            second = self.save()["snapshot"]
        self.assertNotEqual(key, second["snapshot_id"])
        self.assertEqual(first["observed_at"], second["observed_at"])
        self.report("--diff", key, key, status=1)
        self.report("--diff", second["snapshot_id"], "latest", status=1)
        changes = self.report("--diff", key, "latest")["changes"]
        self.assertTrue(changes["available"])
        self.assertEqual((changes["elapsed_seconds"], changes["net_bytes"]), (0.001, 0))

    def test_offline_diff_and_list_survive_moved_root_without_rules_or_traversal(self):
        one = self.save()["snapshot"]
        self.target.rename(self.home / "elsewhere")
        two = self.save()["snapshot"]
        (self.root / "new").write_bytes(b"next")
        three = self.save()["snapshot"]
        self.root.rename(self.home / "different")
        with mock.patch("openclean.cli.analyze_path") as scan, \
             mock.patch("openclean.cli.KnowledgeBase.load_configured") as rules:
            result = self.report("--list-snapshots")
            self.assertEqual(result["snapshots"], [three, two, one])
            delta = self.report("--diff", one["snapshot_id"], two["snapshot_id"])
            self.assertEqual(delta["changes"]["net_bytes"], -one["allocated_bytes"])
            self.assertIsNone(delta["changes"]["rows"][0]["after_bytes"])
            self.assertEqual(delta["reclaimable_bytes"], 0)
            self.assertFalse(delta["saved"])
            self.assertFalse(self.report("--diff", "latest", one["snapshot_id"], status=1)["changes"]["available"])
            hidden = self.report("--diff", one["snapshot_id"], "latest", "--redact-paths")
            self.assertNotIn(str(self.home), json.dumps(hidden))
            self.assertNotIn(self.target.name, json.dumps(hidden))
            self.assertTrue(all(row["path"].startswith("path:") for row in hidden["changes"]["rows"]))
            scan.assert_not_called()
            rules.assert_not_called()

    def test_snapshot_redaction_keeps_literal_equals_paths_distinct(self):
        before = self.save()["snapshot"]["snapshot_id"]
        names = ("a=~", "b=~", "control")
        for i, name in enumerate(names, 1):
            (self.root / name).write_bytes(b"x" * (8192 * i))
        self.save()
        for args in (("--diff", before, "latest"), ("--compare", before)):
            with self.subTest(mode=args[0]):
                plain = self.invoke(*args)["changes"]
                hidden = self.invoke(*args, "--redact-paths")
                changes = hidden["changes"]
                self.assertCountEqual([Path(row["path"]).name for row in plain["rows"]], names)
                refs = [row["path"] for row in changes["rows"]]
                self.assertEqual(len(refs), len(names))
                self.assertEqual(len(set(refs)), len(names))
                self.assertNotIn(hidden["root"], refs)
                for ref in refs:
                    self.assertRegex(ref, r"^path:\d{4,}$")
                self.assertEqual(changes["net_bytes"], plain["net_bytes"])
                self.assertNotIn(str(self.home), json.dumps(hidden))
                self.assertNotIn("=~", json.dumps(hidden))

    def test_persistent_data_excludes_private_rules_omissions_and_action_metadata(self):
        (self.root / "never-record").write_bytes(b"private")
        (self.root / "ignored-link").symlink_to(self.target)
        self.save("--ignore", "never-record")
        self.assertEqual(stat.S_IMODE(self.store.directory.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        data = self.file.read_text()
        self.assertIn(self.target.name, data)
        for text in (str(self.home), "never-record", "ignored-link", "actionable", "selected", "_review_stamp",
                     "safety", "note", "process", "candidate", "cleanup"):
            self.assertNotIn(text, data)
        self.assertEqual(len(self.store.load()[0].reading.omitted), 2)
        other = self.home / "unrelated"
        other.mkdir()
        self.assertEqual(self.report("--list-snapshots", root=other)["snapshots"], [])

    def test_scope_uses_active_rules_and_new_scope_starts_own_baseline(self):
        rulefile = self.home / "private-rulefile"
        rulefile.write_text('{"schema_version":1}')
        first = self.save("--rules", str(rulefile))["snapshot"]
        self.assertTrue(self.report("--compare", "latest")["changes"]["available"])
        rulefile.write_text('{"schema_version":1,"protect":{"globs":["*/hidden"]}}')
        with mock.patch("openclean.cli.analyze_path") as scan:
            self.report("--compare", "latest", "--rules", str(rulefile), status=1)
            self.report("--compare", "latest", "--ignore", "hidden", status=1)
            scan.assert_not_called()
        second = self.save("--rules", str(rulefile))
        self.assertTrue(second["saved"])
        self.assertFalse(second["changes"]["available"])
        self.assertIn("规则", second["changes"]["reason"])
        self.report("--diff", first["snapshot_id"], "latest", status=1)
        self.assertTrue(self.report("--compare", "latest", "--rules", str(rulefile))["changes"]["available"])

    def test_blocked_subtree_keeps_old_snapshot_and_preserves_comparable_sibling(self):
        folder = self.root / "blocked"
        folder.mkdir()
        (folder / "data").write_bytes(b"x" * 65536)
        first = self.save()
        raw = self.file.read_bytes()
        old_size = self.target.stat().st_blocks * 512
        self.target.write_bytes(b"y" * 32768)
        delta = self.target.stat().st_blocks * 512 - old_size
        original = engine.scandir_entries

        def restricted(path):
            if path == folder:
                raise PermissionError("fixture")
            return original(path)

        with mock.patch.object(engine, "scandir_entries", side_effect=restricted):
            failed = self.save(status=1)
            self.assertFalse(failed["saved"])
            self.assertFalse(failed["complete"])
            self.assertEqual(failed["issues"][0]["code"], "permission_denied")
            partial = self.report("--compare", "latest", status=1)
        self.assertEqual(partial["changes"]["net_bytes"], delta)
        self.assertEqual(partial["changes"]["skipped_count"], 1)
        self.assertIsNone(partial["changes"]["rows"][-1]["delta_bytes"])
        self.assertIsNone(partial["changes"]["rows"][-1]["after_bytes"])
        self.assertEqual(self.file.read_bytes(), raw)
        recovered = self.save()
        self.assertEqual(recovered["baseline"], first["snapshot"])
        self.assertEqual(recovered["changes"]["net_bytes"], delta)

    def test_replacement_and_volume_change_never_look_like_new_growth(self):
        self.save()
        self.root.rename(self.home / "old-root")
        self.root.mkdir()
        self.target.write_bytes(b"x" * 65536)
        self.assertFalse(self.report("--compare", "latest", status=1)["changes"]["available"])
        self.assertFalse(self.save()["changes"]["available"])
        recorded = self.store.load()[-1]
        with mock.patch.object(storage, "filesystem_id_retry", return_value=recorded.filesystem + 1):
            self.assertFalse(self.report("--compare", "latest", status=1)["changes"]["available"])

    def test_rename_hardlinks_and_skipped_name_survive_round_trip(self):
        src = self.root / "z"
        src.mkdir()
        (src / "shared").write_bytes(b"x" * 65536)
        other = self.root / "a"
        other.mkdir()
        alias = self.root / "was-symlink"
        alias.symlink_to(self.target)
        self.save()
        os.link(src / "shared", other / "link")
        self.target.rename(self.root / "after-rename")
        alias.rename(self.home / "old-link")
        alias.write_bytes(b"new")
        report = self.save()
        rows = report["changes"]["rows"]
        self.assertEqual(len(rows), 5)
        self.assertTrue(all(row["delta_bytes"] is None for row in rows))
        self.assertIsNone(report["changes"]["net_bytes"])
        self.assertEqual(sum("硬链接" in row["reason"] for row in rows), 2)
        self.assertIn("项目曾被跳过", {row["reason"] for row in rows})

    def test_fully_skipped_comparison_is_unknown_but_empty_is_zero(self):
        ignore = ("--ignore", self.target.name)
        first = self.save(*ignore)["snapshot"]["snapshot_id"]
        self.target.write_bytes(b"x" * 65536)
        saved = self.save(*ignore)
        diff = self.report("--diff", first, "latest")
        live = self.report("--compare", first, *ignore)
        for report in (saved, diff, live):
            changes = report["changes"]
            self.assertEqual((changes["comparable_count"], changes["skipped_count"]), (0, 1))
            self.assertIsNone(changes["net_bytes"])
            self.assertEqual(changes["rows"], [])
            self.assertNotIn(self.target.name, json.dumps(report))
        text = self.cli("--diff", first, "latest")[1]
        self.assertIn("净变化 未知", text)
        self.assertNotIn("本层未发现变化", text)
        self.assertNotIn(self.target.name, text)
        empty = self.home / "empty"
        empty.mkdir()
        self.save(*ignore, root=empty)
        changes = self.save(*ignore, root=empty)["changes"]
        self.assertEqual((changes["skipped_count"], changes["net_bytes"]), (0, 0))

    def test_direct_file_and_nested_hardlinks_match_in_both_directions(self):
        left, right = self.root / "left", self.root / "right"
        left.mkdir()
        right.mkdir()
        self.target.write_bytes(b"x" * 65536)
        initial = self.save()["snapshot"]
        nested = self.target.rename(left / "shared")
        with tempfile.TemporaryDirectory(dir=right) as aliases:
            os.link(nested, Path(aliases) / "alias")
            live = self.report("--compare", "latest")
            second = self.save()
            self.assertEqual(initial["allocated_bytes"], second["snapshot"]["allocated_bytes"])
            diff = self.report("--diff", initial["snapshot_id"], "latest")
            for report in (live, second, diff):
                changes = report["changes"]
                self.assertEqual((changes["comparable_count"], changes["skipped_count"]), (0, 3))
                self.assertIsNone(changes["net_bytes"])
                self.assertEqual({Path(r["path"]) for r in changes["rows"]}, {self.target, left, right})
                self.assertTrue(all("硬链接" in r["reason"] for r in changes["rows"]))

            nested.write_bytes(b"x" * 131072)
            grown = self.save()
            growth = grown["snapshot"]["allocated_bytes"] - initial["allocated_bytes"]
            self.assertGreater(growth, 0)
            self.assertEqual(grown["changes"]["net_bytes"], growth)
            nested.rename(self.target)

        # 恢复为一级单链接后，只计独立新增的兄弟项。
        peer = self.root / "independent"
        peer.write_bytes(b"y" * 16384)
        returned = self.report("--compare", "latest")["changes"]
        self.assertEqual(returned["skipped_count"], 3)
        self.assertEqual(returned["net_bytes"], peer.stat().st_blocks * 512)

    def test_in_scope_state_files_do_not_cause_false_growth(self):
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")}):
            self.save()
            again = self.save()
            self.assertEqual(again["changes"]["growth_bytes"], 0)
            self.assertEqual(again["changes"]["skipped_count"], 1)
            self.assertEqual(again["changes"]["net_bytes"], 0)
            self.assertEqual(self.save()["changes"]["growth_bytes"], 0)

    def test_storage_exclusion_follows_actual_directory_across_case_aliases(self):
        root = self.home / "Project"
        root.mkdir()
        (root / "stable").write_bytes(b"stable")
        xdg = self.home / "project/state"
        # 不敏感卷上 XDG 与扫描根的大小写均不同；敏感卷上两者独立存在。
        user_dir = root / "State"
        user_dir.mkdir()
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(xdg)}):
            first = self.save(root=root)
            shared = root.samefile(xdg.parent)
            live = self.report("--compare", "latest", root=root)
            again = self.save(root=root)
            for result in (live, again):
                self.assertEqual(result["changes"]["net_bytes"], 0)
                self.assertEqual(result["changes"]["skipped_count"], int(shared))
            self.assertEqual(first["snapshot"]["allocated_bytes"], again["snapshot"]["allocated_bytes"])
            if not shared:
                unrelated = user_dir / "openclean/analyze"
                unrelated.mkdir(parents=True)
                (unrelated / "user").write_bytes(b"user-data")
                self.assertGreater(self.report("--compare", "latest", root=root)["changes"]["net_bytes"], 0)

    def test_similar_spelling_never_excludes_an_independent_directory(self):
        other = self.home / "other"
        other.mkdir()
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")}):
            self.save()
            directory = SnapshotStore(self.root).directory
            with mock.patch("openclean.cli.analyze_path", wraps=analyze_path) as scan:
                self.report("--compare", "latest")
        protection = scan.call_args.kwargs["protection"]
        # 用同一拼写和两个真实目录的身份，覆盖不依赖宿主卷的反例。
        alias = directory.with_name("ANALYZE")
        self.assertFalse(protection.should_ignore(FileFacts(alias, other.lstat())))
        self.assertTrue(protection.should_ignore(FileFacts(alias, directory.lstat())))

    def test_snapshot_labels_distinguish_unmeasured_from_empty_and_measured_zero(self):
        cases = (
            ("empty", {}, "0 项 · 已测 0B"),
            ("zero", {"zero": 0}, "1 项 · 已测 0B"),
            ("ignored", {"skip": 8192}, "无实测项 · 跳过 1 项"),
            ("cloud", {"cloud": None}, "1 项 · 未测"),
            ("cloud-zero", {"cloud": None, "zero": 0}, "2 项 · 已测 0B · 未测 1 项"),
            ("cloud-data", {"cloud": None, "data": 16384}, "2 项 · 已测 16.0KB · 未测 1 项"),
            ("partial", {"sub/cloud": None, "sub/data": 16384}, "1 项 · 已测 16.0KB · 部分计量 1 项"),
            ("ignored-zero", {"skip": 8192, "zero": 0}, "1 项 · 已测 0B · 跳过 1 项"),
        )
        for case, files, label in cases:
            with self.subTest(case=case):
                root = self.home / case
                root.mkdir()
                for name, size in files.items():
                    path = root / name
                    path.parent.mkdir(exist_ok=True)
                    if size is None:
                        # 用临时稀疏文件触发零分配块判定，不接触云服务。
                        with path.open("xb") as stream:
                            stream.truncate(1024 * 1024)
                    else:
                        path.write_bytes(b"x" * size)
                for args in (("--save-snapshot", "--yes", "--ignore", "skip"), ("--list-snapshots",)):
                    status, text, err = self.cli(*args, root=root)
                    self.assertEqual((status, err), (0, ""))
                    self.assertTrue(text.splitlines()[1].endswith(label), text)

    def test_saved_cloud_placeholder_remains_unknown_but_empty_file_is_zero(self):
        empty = self.root / "empty"
        empty.touch()
        page = analyze_path(self.root, include_empty=True)
        measured = [entry for entry in page.rows if entry.item.path == self.target][0]
        cloud = replace(measured, item=replace(measured.item, size=0, cloud_file_count=1,
                                                is_cloud_file=True, actionable=False))
        page.browse_entries = [cloud if entry is measured else entry for entry in page.rows]
        self.store.save(page, self.scope)
        previous = self.store.load()[0]
        self.assertIsNone(previous.reading.rows[self.target.name].size)
        self.assertEqual(previous.reading.rows[empty.name].size, 0)
        live = self.report("--compare", "latest")
        self.assertEqual(live["changes"]["net_bytes"], 0)
        self.assertEqual(live["changes"]["skipped_count"], 1)
        self.assertIn("云占位", live["changes"]["rows"][0]["reason"])

    def test_tui_keeps_pinned_snapshot_across_refresh_and_disables_selection(self):
        first = self.save()["snapshot"]
        old = self.target.stat().st_blocks * 512
        self.target.write_bytes(b"X" * 32768)
        target = self.target

        class Screen(_FakeScreen):
            def getch(self):
                key = super().getch()
                if key == ord("r"):
                    target.write_bytes(b"x" * 131072)
                return key

        screen = Screen([ord("v"), 27, ord("r"), ord("v"), 27, ord(" "), ord("a"), ord("d"),
                         ord("y"), ord("!"), ord("q")])
        with mock.patch("curses.wrapper", side_effect=lambda run: run(screen)), mock.patch("curses.curs_set"), \
             mock.patch("openclean.cli._execute_reviewed") as execute:
            self.assertEqual(self.cli("--compare", "latest", "--interactive", tty=True)[0], 0)
            execute.assert_not_called()
        lines = "".join(screen.lines)
        self.assertIn("快照对比仅供浏览", lines)
        self.assertGreaterEqual(lines.count(first["snapshot_id"]), 2)
        self.assertIn("可比项净变化 +" + engine.human(target.stat().st_blocks * 512 - old), lines)
        self.assertNotIn("Delete 汇总", lines)
        self.assertNotIn("全局已选", lines)
        self.assertEqual(len(self.store.load()), 1)

    def test_line_and_plain_text_reports_and_control_characters(self):
        self.save()
        (self.root / "unsafe\x1b[31m\noutput").write_bytes(b"data")
        for mode in ("--line-interactive", "--no-interactive"):
            with self.subTest(mode=mode), mock.patch("builtins.input", side_effect=["r", "q"]):
                status, text, _ = self.cli("--compare", "latest", mode)
            self.assertEqual(status, 0)
            self.assertIn("对比快照", text)
            self.assertIn("可比项净变化", text)
            self.assertNotIn("\x1b", text)
            self.assertNotIn("31m\noutput", text)
        self.assertEqual(len(self.store.load()), 1)

    def test_bad_content_is_not_overwritten_or_used_as_a_path(self):
        self.save()
        original = self.file.read_bytes()
        for corrupt in (b"not json", original[:-8], original.replace(b'"version":1', b'"version":1,"version":1'),
                        original.replace(b"small-private", b"other-name")):
            self.file.write_bytes(corrupt)
            with mock.patch("openclean.cli.analyze_path") as scan:
                self.report("--compare", "latest", status=1)
                scan.assert_not_called()
            self.save(status=1)
            self.assertEqual(self.file.read_bytes(), corrupt)
        for name, change in (("../outside", {}), ("valid", {"size": -1}),
                             ("valid", {"size": True}), ("valid", {"actionable": True})):
            data = json.loads(original)
            row = data["records"][0]["reading"]["rows"].pop(self.target.name)
            data["records"][0]["reading"]["rows"][name] = {**row, **change}
            data.pop("checksum")
            data["checksum"] = hashlib.sha256(storage._encode(data)).hexdigest()
            self.file.write_bytes(storage._encode(data))
            with self.assertRaises(SnapshotError):
                self.store.load()

    def test_unsafe_storage_rejected_before_read_or_replacement(self):
        self.save()
        raw = self.file.read_bytes()
        other = self.home / "data-original"
        self.file.rename(other)
        self.file.symlink_to(other)
        self.report("--list-snapshots", status=1)
        self.save(status=1)
        self.assertTrue(self.file.is_symlink())
        self.file.rename(self.home / "link-old")
        os.link(other, self.file)
        self.save(status=1)
        self.assertEqual(other.read_bytes(), raw)
        self.assertTrue(self.file.samefile(other))
        redirect = self.home / "redirect"
        redirect.symlink_to(self.state, target_is_directory=True)
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(redirect)}):
            self.report("--list-snapshots", status=1)
            self.save(status=1)

    def test_wrong_mode_or_owner_is_not_repaired(self):
        self.save()
        original = self.file.stat()
        for index, value in ((0, stat.S_IFREG | 0o644), (4, original.st_uid + 1)):
            fields = list(original)
            fields[index] = value
            with self.assertRaises(SnapshotError):
                storage._private(os.stat_result(fields))
        fields = list(self.store.directory.stat())
        fields[0] = stat.S_IFDIR | 0o755
        with self.assertRaises(SnapshotError):
            storage._private(os.stat_result(fields), directory=True)

    def test_store_limit_eviction_and_oversized_save_preserve_valid_records(self):
        with mock.patch.object(storage, "MAX_SNAPSHOTS", 2):
            first, second, third = (self.save()["snapshot"] for _ in range(3))
            self.assertEqual(self.report("--list-snapshots")["snapshots"], [third, second])
            self.report("--compare", first["snapshot_id"], status=1)
        raw = self.file.read_bytes()
        with mock.patch.object(storage, "MAX_SNAPSHOT_BYTES", 20):
            self.save(status=1)
        self.assertEqual(self.file.read_bytes(), raw)
        with mock.patch.object(storage, "MAX_HISTORY_BYTES", len(raw) + 64):
            self.save()
            self.assertEqual(len(self.store.load()), 2)
        self.assertFalse(any(p.suffix == ".tmp" for p in self.store.directory.iterdir()))

    def test_cancelled_over_limit_or_failed_atomic_write_leave_history_intact(self):
        self.save()
        raw = self.file.read_bytes()
        scan = analyze_path(self.root, include_empty=True)
        for invalid in (replace(scan, cancelled=True), replace(scan, comparison_limit=True)):
            with self.assertRaises(SnapshotError):
                self.store.save(invalid, self.scope)
        with mock.patch("openclean.cli.analyze_path", side_effect=KeyboardInterrupt):
            self.save(status=130)
        with mock.patch.object(storage.os, "replace", side_effect=OSError(5, "fixture")):
            self.save(status=1)
        self.assertEqual(self.file.read_bytes(), raw)
        self.assertEqual(list(self.store.directory.iterdir()), [self.file])

    def test_interrupt_before_and_after_replace_reports_actual_commit(self):
        self.save()
        original = storage.os.fsync
        for before in (True, False):
            def interrupt(fd):
                if stat.S_ISREG(os.fstat(fd).st_mode) == before:
                    signal.raise_signal(signal.SIGINT)
                return original(fd)

            prior = self.store.load()
            with self.subTest(before=before), mock.patch.object(storage.os, "fsync", side_effect=interrupt):
                result = self.save("--redact-paths", status=130)
                self.assertNotIn(str(self.home), json.dumps(result))
                actual = self.store.load()
                if before:
                    self.assertEqual(actual, prior)
                    self.assertEqual(result["error"]["code"], "cancelled")
                    self.assertFalse(result["executed"])
                else:
                    self.assertEqual(actual[:-1], prior)
                    self.assertTrue(result["executed"])
                    self.assertTrue(result["saved"])
                    self.assertFalse(result["complete"])
                    self.assertEqual(result["snapshot"], actual[-1].summary())
                    self.assertEqual(result["error"]["code"], "snapshot_sync_interrupted")
                    self.assertIn("--list-snapshots", result["error"]["message"])

    def test_interrupt_as_replace_returns_reports_visible_snapshot_in_text(self):
        original = storage.os.replace

        def replace_then_interrupt(*args, **kwargs):
            original(*args, **kwargs)
            raise KeyboardInterrupt

        with mock.patch.object(storage.os, "replace", side_effect=replace_then_interrupt):
            status, output, error = self.cli("--save-snapshot", "--yes")
        installed, = self.store.load()
        self.assertEqual((status, output), (130, ""))
        self.assertIn(installed.snapshot_id, error)
        self.assertIn("--list-snapshots", error)
        self.assertNotIn("已取消", error)

    def test_directory_sync_error_is_not_a_failed_preparation(self):
        original = storage.os.fsync

        def fail_directory_sync(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError(5, "fixture")
            return original(fd)

        with mock.patch.object(storage.os, "fsync", side_effect=fail_directory_sync):
            result = self.save(status=1)
        self.assertTrue(result["executed"])
        self.assertTrue(result["saved"])
        self.assertFalse(result["complete"])
        self.assertEqual(result["error"]["code"], "snapshot_sync_failed")
        self.assertEqual(result["snapshot"], self.store.load()[-1].summary())

    def test_post_save_interrupt_reports_this_snapshot_even_after_another_writer(self):
        first = self.save()["snapshot"]
        visible = []

        def interrupt_comparison(before, root, later):
            saved = self.invoke("--list-snapshots")["snapshots"][0]
            self.assertEqual(saved["snapshot_id"], later.snapshot_id)
            visible.append(saved)
            # 模拟报告完成前另一个进程又写入一条，不能拿 latest 代替本次编号。
            visible.append(self.invoke("--save-snapshot", "--yes")["snapshot"])
            signal.raise_signal(signal.SIGINT)

        with mock.patch.object(storage.Snapshot, "compare", interrupt_comparison):
            result = self.save("--redact-paths", status=130)
        self.assertEqual(self.report("--list-snapshots")["snapshots"], [visible[1], visible[0], first])
        self.assertEqual(result["snapshot"]["snapshot_id"], visible[0]["snapshot_id"])
        self.assertEqual(result["baseline"]["snapshot_id"], first["snapshot_id"])
        self.assertIsNone(result["changes"])
        self.assertTrue(result["executed"])
        self.assertTrue(result["saved"])
        self.assertFalse(result["complete"])
        self.assertEqual(result["error"]["code"], "snapshot_report_interrupted")
        self.assertEqual(result["exit_code"], 130)
        self.assertNotIn(str(self.home), json.dumps(result))

    def test_interrupted_receipt_does_not_retry_summary_or_save(self):
        with mock.patch.object(storage.Snapshot, "summary", side_effect=KeyboardInterrupt):
            result = self.save(status=130)
        installed, = self.store.load()
        self.assertEqual(result["snapshot"]["snapshot_id"], installed.snapshot_id)
        self.assertIsNone(result["baseline"])
        self.assertTrue(result["saved"])
        self.assertFalse(result["complete"])
        self.assertEqual(result["error"]["code"], "snapshot_report_interrupted")

        with mock.patch.object(storage.Snapshot, "compare", side_effect=KeyboardInterrupt):
            status, output, error = self.cli("--save-snapshot", "--yes")
            read_only = self.report("--compare", "latest", status=130)
        first, second = self.store.load()
        self.assertEqual(first, installed)
        self.assertEqual((status, output), (130, ""))
        self.assertIn(second.snapshot_id, error)
        self.assertIn("已保存", error)
        self.assertNotIn("同步中断", error)
        self.assertFalse(read_only["executed"])
        self.assertEqual(read_only["error"]["code"], "cancelled")

    def test_measurement_that_finishes_saving_late_cannot_replace_newer_reading(self):
        original = storage.Reading.capture
        committed = []

        def delay(analysis):
            reading = original(analysis)
            self.target.write_bytes(b"new" * 16384)
            committed.append(self.invoke("--save-snapshot", "--yes")["snapshot"])
            return reading

        with mock.patch.object(storage.Reading, "capture", side_effect=delay):
            rejected = self.save(status=1)
        self.assertFalse(rejected["executed"])
        self.assertEqual(self.report("--list-snapshots")["snapshots"], committed)
        self.assertEqual(self.report("--compare", "latest")["changes"]["net_bytes"], 0)

    def test_delaying_before_save_does_not_redate_the_scan(self):
        earlier = analyze_path(self.root, include_empty=True)
        self.target.write_bytes(b"x" * 65536)
        newer = self.save()
        raw = self.file.read_bytes()
        with self.assertRaises(SnapshotError):
            self.store.save(earlier, self.scope)
        self.assertEqual(self.file.read_bytes(), raw)
        self.assertEqual(self.store.load()[0].summary(), newer["snapshot"])

    def test_concurrent_writers_extend_the_last_committed_history(self):
        scan = analyze_path(self.root, include_empty=True)
        entered, unblock = threading.Event(), threading.Event()
        original = storage._replace

        def slow_replace(*args):
            if not entered.is_set():
                entered.set()
                self.assertTrue(unblock.wait(5))
            original(*args)

        with mock.patch.object(storage, "_replace", side_effect=slow_replace), ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.store.save, scan, self.scope)
            self.assertTrue(entered.wait(5))
            later = analyze_path(self.root, include_empty=True)
            second = pool.submit(self.store.save, later, self.scope)
            unblock.set()
            left, right = first.result(timeout=5), second.result(timeout=5)
        self.assertEqual(right[0], left[1])
        self.assertEqual(self.store.load(), [left[1], right[1]])

    def test_stale_writer_cannot_become_latest_and_relative_xdg_falls_back(self):
        self.save()
        record = self.store.load()[0]
        with mock.patch("time.time_ns", return_value=record.observed_ns - 10):
            self.save(status=1)
            self.report("--compare", "latest", status=1)
        self.assertEqual(self.store.load(), [record])
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": "relative"}):
            self.save()
            self.assertEqual(SnapshotStore(self.root).directory, self.home / ".local/state/openclean/analyze")
