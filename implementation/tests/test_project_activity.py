"""项目活动保护只读取合成元数据；执行测试不接触真实工作区。"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from openclean.cleanup import SelectionError, execute_cleanup, select_cleanup_items
from openclean.engine import IgnoreRules, scan_project_artifacts
from openclean.project_activity import ActivityIndex, RECOVERY_NOTE, project_plan
from openclean.runtime.finding_projection import item_to_payload
from openclean.tui import item_detail_lines


class ProjectActivityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(self.home), "PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
        }, clear=True))
        self.now = int(time.time())
        self.root = self.home / "Projects/demo"
        self.artifact = self.root / "node_modules"
        self.artifact.mkdir(parents=True)
        (self.root / "package.json").write_text("{}")
        self.payload = self.artifact / "generated.js"
        self.payload.write_text("generated")
        old = self.now - 10 * 86400
        for path in (self.payload, self.artifact):
            os.utime(path, (old, old))
        self.db = self.home / ".codex/state_5.sqlite"
        self.db.parent.mkdir()
        self.sessions = self.home / ".claude/sessions"
        self.sessions.mkdir(parents=True)
        self.trash = self.home / ".Trash"

    def sql(self, statement: str, *params: object) -> None:
        with closing(sqlite3.connect(self.db)) as db:
            db.execute(statement, params)
            db.commit()

    def codex(self, *paths: Path) -> None:
        self.sql("CREATE TABLE threads(cwd TEXT, updated_at INTEGER, first_user_message TEXT)")
        for path in paths:
            self.sql("INSERT INTO threads VALUES(?, ?, ?)", str(path), self.now, "SECRET_MESSAGE")

    def claude(self, cwd: Path) -> None:
        (self.sessions / "42.json").write_text(json.dumps({"cwd": str(cwd), "sessionId": "PRIVATE_ID"}))

    def scan(self, mode="codex"):
        return scan_project_artifacts([self.root], activity_guard=mode, now=self.now)

    def index(self, mode="codex"):
        return ActivityIndex(mode, IgnoreRules(), home=self.home, now=self.now)

    def cli(self, *args: str, code=0) -> str:
        run = subprocess.run([sys.executable, "-m", "openclean", *args],
                             cwd=Path(__file__).resolve().parents[1], capture_output=True,
                             text=True, timeout=30)
        self.assertEqual(run.returncode, code, (run.stdout, run.stderr))
        return run.stdout

    def test_default_preserves_existing_selection_without_inspecting_indexes(self):
        self.db.write_bytes(b"not an index")
        self.claude(self.root)
        item, = self.scan(None).items
        self.assertTrue(item.preselected)
        self.assertTrue(item.actionable)
        self.assertEqual(project_plan(item)["activity"], "not_checked")
        self.assertNotIn("_project_activity", item_to_payload(item))

    def test_positive_evidence_blocks_even_precise_selection_and_both_sources_are_reported(self):
        subdir = self.root / "secret-subdir"
        subdir.mkdir()
        self.codex(subdir)
        self.claude(self.root)
        before = self.db.read_bytes()
        output = self.cli("purge", str(self.root), "--activity-guard", "both", "--json", "--redact-paths")
        report = json.loads(output)
        item, = report["projects"][0]["artifacts"]
        self.assertTrue(report["complete"])
        self.assertFalse(item["actionable"])
        self.assertEqual(item["reclaimable_bytes"], 0)
        plan = item["project_review"]
        self.assertEqual(plan["activity"], "protected")
        self.assertEqual(plan["matched_sources"], ["codex", "claude"])
        self.assertEqual(plan["original_recovery"], "keep_in_place")
        self.assertIsNone(plan["action_if_authorized"])
        for invisible in (str(self.home), "secret-subdir", "SECRET_MESSAGE", "PRIVATE_ID", str(self.now)):
            self.assertNotIn(invisible, output)
        self.assertEqual(before, self.db.read_bytes())
        self.assertEqual(list(self.db.parent.iterdir()), [self.db])
        refused = self.cli("purge", str(self.root), "--activity-guard", "both", "--json",
                           "--select", str(self.artifact), "--include-confirm", "--yes", code=2)
        self.assertIn("selection_error", refused)
        self.assertTrue(self.payload.exists())
        self.assertFalse(self.trash.exists())

    def test_no_match_is_unknown_never_batch_selected_and_not_saved_to_run(self):
        self.codex(self.home / "elsewhere/demo", self.home / "Projects/demo-archive",
                   self.home / "detached-volume/project")
        result = self.scan()
        item, = result.items
        self.assertTrue(result.complete)
        self.assertTrue(item.actionable)
        self.assertTrue(item.requires_explicit_selection)
        self.assertFalse(item.preselected)
        self.assertNotIn("默认预选", item.note)
        self.assertIn("不代表闲置", item.note)
        self.assertIn("package.json", item.note)
        self.assertIn(RECOVERY_NOTE, item_detail_lines(item))
        self.assertEqual(item.safety, "confirm")
        self.assertEqual(select_cleanup_items([item], select_all_safe=True,
                                              include_confirm=True, include_critical=True), [])
        with self.assertRaises(SelectionError):
            select_cleanup_items([item], selectors=[str(self.artifact)])
        self.assertEqual(select_cleanup_items([item], selectors=[str(self.artifact)],
                                              include_confirm=True), [item])
        with self.assertRaises(ValueError):
            item_to_payload(item)
        plan = project_plan(item)
        self.assertEqual(plan["decision"], "individual_review")
        self.assertEqual(plan["activity"], "unknown")
        self.assertEqual(plan["estimated_immediate_release_bytes"], 0)
        self.assertIsNone(plan["estimated_after_empty_bytes"])
        self.assertEqual(plan["original_recovery"], "restore_from_trash_before_emptying")
        self.assertIn("依赖源", plan["rebuild_guidance"])

    def test_real_scan_cli_and_text_preview_match_purge(self):
        self.codex()
        out = self.cli("scan", "--domain", "project", "--project-root", str(self.root),
                       "--activity-guard", "codex", "--json")
        review = json.loads(out)["items"][0]["project_review"]
        self.assertEqual(review["activity"], "unknown")
        raw = self.cli("purge", str(self.root), "--activity-guard", "codex",
                       "--select", str(self.artifact), "--include-confirm", "--json")
        data = json.loads(raw)
        self.assertEqual(data["mode"], "preview")
        self.assertGreater(data["preselected_bytes"], 0)
        self.assertEqual(data["projects"][0]["artifacts"][0]["project_review"], review)
        text = self.cli("purge", str(self.root), "--activity-guard", "codex", "--no-interactive")
        self.assertIn("不代表闲置", text)
        self.assertEqual(text.count(RECOVERY_NOTE), 1)
        self.assertTrue(self.payload.exists())
        self.assertFalse(self.trash.exists())

    def test_scan_requires_project_domain(self):
        body = self.cli("scan", "--domain", "system", "--activity-guard", "claude", "--json", code=2)
        self.assertIn("invalid_option_combination", body)

    def test_missing_source_is_not_silent_or_overridden_by_other_source(self):
        result = self.scan("both")
        self.assertFalse(result.complete)
        self.assertEqual(result.issues[0].code, "project_activity_unavailable")
        item, = result.items
        self.assertFalse(item.actionable)
        self.assertEqual(project_plan(item)["unavailable_sources"], ["codex"])
        self.assertEqual(project_plan(item)["activity"], "unavailable")
        raw = self.cli("purge", str(self.root), "--activity-guard", "both", "--json", code=1)
        self.assertFalse(json.loads(raw)["complete"])
        self.assertFalse(self.db.exists())
        self.claude(self.root)
        item, = self.scan("both").items
        self.assertEqual(project_plan(item)["matched_sources"], ["claude"])
        self.assertEqual(project_plan(item)["unavailable_sources"], ["codex"])

    def test_metadata_ignore_missing_cwd_and_nonstandard_config_protect(self):
        self.codex(self.root / "missing")
        item, = self.scan().items
        self.assertEqual(project_plan(item)["unavailable_sources"], ["worktree"])
        index = ActivityIndex("codex", IgnoreRules(["state_5.sqlite"]), home=self.home, now=self.now)
        self.assertEqual(index.unavailable, ["codex"])
        os.environ["CODEX_HOME"] = str(self.home / "other")
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.home / "another")
        self.assertEqual(self.index("both").unavailable, ["codex", "claude"])

    def test_codex_seconds_and_milliseconds_boundary(self):
        self.sql("CREATE TABLE threads(cwd TEXT, updated_at INTEGER, updated_at_ms INTEGER, recency_at_ms INTEGER)")
        cutoff = self.now - 30 * 86400
        self.sql("INSERT INTO threads VALUES (?, ?, ?, NULL)", str(self.root), cutoff - 1, cutoff * 1000 - 1)
        self.assertEqual(self.index().review(self.root).status, "unknown")
        self.sql("UPDATE threads SET recency_at_ms=?", cutoff * 1000)
        self.assertEqual(self.index().review(self.root).status, "protected")
        self.sql("UPDATE threads SET updated_at=?, recency_at_ms=NULL", cutoff)
        self.assertEqual(self.index().review(self.root).status, "protected")
        self.sql("UPDATE threads SET updated_at='not-a-date'")
        self.assertEqual(self.index().review(self.root).status, "unavailable")

    def test_codex_untrusted_db_schema_and_paths_fail_closed(self):
        self.db.write_text("corrupt")
        self.assertEqual(self.index().unavailable, ["codex"])
        self.db.unlink()
        self.sql("CREATE TABLE other(cwd TEXT, updated_at INTEGER)")
        self.sql("CREATE VIEW threads AS SELECT * FROM other")
        self.assertEqual(self.index().unavailable, ["codex"])
        self.sql("DROP VIEW threads")
        self.codex()
        for cwd in ("relative", "/", "/tmp/../x", "\0"):
            with self.subTest(cwd=cwd):
                self.sql("DELETE FROM threads")
                self.sql("INSERT INTO threads VALUES (?, ?, NULL)", cwd, self.now)
                self.assertEqual(self.index().review(self.root).status, "unknown" if cwd == "/" else "unavailable")

    def test_pending_wal_journal_and_aliases_are_not_read_as_idle(self):
        self.codex()
        for suffix in ("-wal", "-journal"):
            pending = Path(str(self.db) + suffix)
            pending.write_bytes(b"pending")
            self.assertEqual(self.index().unavailable, ["codex"])
            item, = self.scan().items
            self.assertEqual(project_plan(item)["unavailable_reasons"], {"codex": "pending_journal"})
            self.assertIn("不要删除日志", item.action_block_reason)
            self.assertEqual(pending.read_bytes(), b"pending")
            pending.unlink()
        target = self.home / "elsewhere"
        os.link(self.db, target)
        self.assertEqual(self.index().unavailable, ["codex"])
        self.db.unlink()
        self.db.symlink_to(target)
        self.assertEqual(self.index().unavailable, ["codex"])

    def test_live_wal_is_not_checkpointed_or_mistaken_for_a_quiet_project(self):
        self.codex()
        with closing(sqlite3.connect(self.db)) as writer:
            writer.execute("PRAGMA journal_mode=wal")
            writer.execute("INSERT INTO threads VALUES (?, ?, NULL)", (str(self.root), self.now))
            writer.commit()
            journal = Path(str(self.db) + "-wal")
            before = journal.read_bytes()
            self.assertGreater(len(before), 0)
            self.assertEqual(self.index().unavailable, ["codex"])
            self.assertEqual(journal.read_bytes(), before)
        self.assertEqual(self.index().review(self.root).status, "protected")

    def test_new_thread_blocks_whole_batch_and_other_project_remains_untouched(self):
        self.codex()
        other = self.home / "another"
        (other / "node_modules").mkdir(parents=True)
        (other / "node_modules/generated.js").write_text("fixture")
        (other / "package.json").write_text("{}")
        result = scan_project_artifacts([self.root, other], activity_guard="codex")
        self.assertEqual(len(result.items), 2)
        self.sql("INSERT INTO threads VALUES (?, ?, NULL)", str(self.root), self.now)
        report = execute_cleanup(result.items, IgnoreRules(), home=self.home)
        self.assertEqual({o.status for o in report.outcomes}, {"blocked", "not_run"})
        self.assertTrue(all(item.path.exists() for item in result.items))
        self.assertFalse(self.trash.exists())

    def test_force_does_not_select_unknown_or_protected_artifacts(self):
        self.codex()
        for expected in ("unknown", "protected"):
            report = json.loads(self.cli("purge", str(self.root), "--activity-guard", "codex",
                                         "--force", "--yes", "--json"))
            item, = report["projects"][0]["artifacts"]
            self.assertEqual(item["project_review"]["activity"], expected)
            self.assertEqual(report["cleanup"]["selected_count"], 0)
            self.assertTrue(self.payload.exists())
            self.assertFalse(self.trash.exists())
            self.sql("INSERT INTO threads VALUES (?, ?, NULL)", str(self.root), self.now)

    def test_only_claude_session_metadata_is_considered(self):
        (self.sessions.parent / "history.jsonl").write_text('{"cwd": "ignored"}')
        (self.sessions / "notes.jsonl").write_text("not a session")
        self.assertEqual(self.index("claude").review(self.root).status, "unknown")
        metadata = self.sessions / "42.json"
        for value in ('{"cwd":"/", "cwd":"/"}', "x" * 65537, "{}", "null", '{"cwd":"../"}'):
            metadata.write_text(value)
            self.assertEqual(self.index("claude").unavailable, ["claude"])
        metadata.unlink()
        metadata.symlink_to(self.root / "package.json")
        self.assertEqual(self.index("claude").unavailable, ["claude"])

    def test_real_linked_worktree_and_same_named_checkout_are_independent(self):
        def git(*args):
            subprocess.run(["/usr/bin/git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
                            "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                            "-C", str(self.root), *args], check=True, capture_output=True)

        git("init", "-q")
        git("add", "package.json")
        git("commit", "-qm", "Initial")
        linked = self.root / "branches/demo"
        git("worktree", "add", "--detach", str(linked), "HEAD")
        subdir = linked / "package"
        subdir.mkdir()
        independent = self.home / "somewhere/demo"
        independent.mkdir(parents=True)
        self.codex(subdir)
        index = self.index()
        self.assertEqual(index.review(linked).status, "protected")
        self.assertEqual(index.review(subdir).status, "protected")
        self.assertEqual(index.review(self.root).status, "unknown")
        self.assertEqual(index.review(independent).status, "unknown")

    def test_orphaned_project_and_stale_source_after_preview_block(self):
        self.codex()
        item, = self.scan().items
        self.db.unlink()
        outcome, = execute_cleanup([item], IgnoreRules(), home=self.home).outcomes
        self.assertEqual(outcome.status, "blocked")
        self.assertTrue(self.payload.exists())
        gone = self.root.rename(self.home / "renamed")
        self.assertEqual(self.index("claude").review(self.root).status, "unavailable")
        self.assertTrue((gone / "node_modules/generated.js").exists())

    def test_original_block_on_secrets_survives_activity_guard(self):
        (self.artifact / "demo-keypair.json").write_text("secret")
        self.codex()
        item, = self.scan().items
        self.assertFalse(item.actionable)
        self.assertTrue(item.action_block_reason)
        self.assertIn("保留原位", item.note)

    def test_new_activity_after_preview_blocks_preflight(self):
        self.codex()
        item, = self.scan().items
        self.sql("INSERT INTO threads VALUES (?, ?, NULL)", str(self.root), self.now)
        outcome, = execute_cleanup([item], IgnoreRules(), home=self.home).outcomes
        self.assertEqual(outcome.status, "blocked")
        self.assertIn("工作树出现活动", outcome.message)
        self.assertTrue(self.payload.exists())
        self.assertFalse(self.trash.exists())

    def test_extra_confirmation_does_not_mask_missing_or_changed_project_marker(self):
        self.codex()
        item, = self.scan().items
        marker = self.root / "package.json"
        marker.rename(self.home / "saved-manifest")
        for state in ("missing", "replaced"):
            if state == "replaced":
                marker.write_text("{}")
            outcome, = execute_cleanup([item], IgnoreRules(), home=self.home).outcomes
            self.assertEqual(outcome.status, "blocked")
            self.assertIn("工具标记", outcome.message)
            self.assertTrue(self.payload.exists())
            self.assertFalse(self.trash.exists())

    def test_new_activity_after_preflight_blocks_final_move(self):
        item, = self.scan("claude").items

        def prepare(_):
            self.claude(self.root)
            self.trash.mkdir(mode=0o700)
            return self.trash

        outcome, = execute_cleanup([item], IgnoreRules(), home=self.home, trash_resolver=prepare).outcomes
        self.assertEqual(outcome.status, "failed")
        self.assertIn("工作树出现活动", outcome.message)
        self.assertTrue(self.payload.exists())
        self.assertEqual(list(self.trash.iterdir()), [])

    def test_identical_database_with_replaced_inode_also_blocks(self):
        self.codex()
        item, = self.scan().items
        saved = self.db.rename(self.home / "saved")
        self.db.write_bytes(saved.read_bytes())
        outcome, = execute_cleanup([item], IgnoreRules(), home=self.home).outcomes
        self.assertEqual(outcome.status, "blocked")
        self.assertIn("身份已变化", outcome.message)
        self.assertTrue(self.payload.exists())

    def test_replaced_worktree_with_same_artifact_inode_also_blocks(self):
        self.codex()
        item, = self.scan().items
        original = self.root.rename(self.home / "original")
        self.root.mkdir()
        (self.root / "package.json").write_text("{}")
        (original / self.artifact.name).rename(self.artifact)
        outcome, = execute_cleanup([item], IgnoreRules(), home=self.home).outcomes
        self.assertEqual(outcome.status, "blocked")
        self.assertTrue(self.payload.exists())
        self.assertFalse(self.trash.exists())

    @unittest.skipUnless(sys.platform == "darwin", "安全移动依赖 macOS renameatx_np")
    def test_confirmed_unknown_can_move_on_macos_only(self):
        self.codex()
        self.trash.mkdir(mode=0o700)
        self.cli("purge", str(self.root), "--activity-guard", "codex", "--select", str(self.artifact),
                 "--include-confirm", "--yes", "--json")
        self.assertFalse(self.artifact.exists())
        self.assertTrue((self.trash / "node_modules/generated.js").exists())
        self.assertTrue((self.root / "package.json").exists())
