"""命令行入口 · 独立实现（依据 specs/00-architecture.md §命令面）。

当前实现提供只读扫描/分析，以及必须显式授权的用户态清理执行。
"""
from __future__ import annotations

import argparse
import json
import hashlib
import re
import signal
import stat
import sys
import threading
from collections.abc import Iterable
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path

from . import __version__
from .actions.planner import execute_plan, resolve_plan
from .analyzer import AnalyzeError, SpaceAnalysis, analyze_path
from .cleanup import (
    CleanupOutcome,
    CleanupReport,
    SelectionError,
    batch_conflict,
    execute_cleanup,
    incomplete_scan_block_reason,
    select_cleanup_items,
    with_cleanup_selection,
)
from .config import ConfigError, ConfigStore, validated_file_roots
from .diagnostic_review import EvidenceIndex
from .core.errors import AgentRuntimeError
from .display_mode import DisplayModeError, resolve_display_mode
from .engine import (
    Control,
    IgnoreRules,
    default_project_search_roots,
    finalize_overlapping_result,
    human,
    scan_domains,
    scan_project_artifacts,
)
from .knowledge_base import (
    DEFAULT_KNOWLEDGE_PATH,
    KnowledgeBase,
    KnowledgeBaseError,
    RulesStore,
)
from .knowledge_update import KnowledgeUpdateError, update_knowledge_base
from .large_files import DEFAULT_MAX_ENTRIES, DEFAULT_MIN_SIZE, LargeFilesError, scan_large_files
from .macos import volume_mount_point
from .models import Item, ScanResult, normalize_path
from .navigator import run_space_browser
from .predicates import ProtectionGate
from .progress import TerminalProgressRenderer
from .project_activity import ACTIVITY_MODES, RECOVERY_NOTE, project_plan
from .redaction import redact_json_payload
from .runtime.inspect_service import inspect_target, validated_home
from .runtime.run_store import RunStore, finding_to_dict, default_run_store_dir
from .scan_tui import ScanScreenFailure, start_scan_screen
from .scanpoints import DOMAINS
from .selection_file import SelectionFileError, load_selection_file
from .space_changes import SpaceChanges, partial_paths, percent_label, size_label
from .space_snapshots import (
    Baseline, Snapshot, SnapshotError, SnapshotProtection, SnapshotStore, SnapshotSyncError, snapshot_rules,
)
from .space_tui import SpaceReviewResult, SpaceTUIUnavailable, review_space
from .terminal_ui import pad_cells, safe_text, safety_label
from .strategies.registry import StrategyRegistry, pack_hash
from .tui import (
    CHEATSHEET_LINES, CHEATSHEET_NOTES, MENU_ITEMS, MENU_TITLES, MenuChoice,
    ReviewGroup, TUIUnavailable, choose_menu, item_diagnostic_summary, item_size_label,
    review_cleanup,
)

ALL_DOMAINS = list(DOMAINS.keys()) + ["project"]
CLEAN_CATEGORY_DOMAINS = {
    "junk": "system",
    "dev": "developer",
    "ai": "ai",
    "trash": "trash",
}
CLEAN_DOMAIN_LABELS = {
    "system": "System Junk",
    "developer": "Dev Tools",
    "ai": "AI Junk",
    "trash": "Trash",
}
CLI_SCHEMA_VERSION = 2
MINIMUM_PYTHON = (3, 11)
CAT_ART = " /\\_/\\\n( o.o )\n > ^ <"


def _run_interruptible_scan(scan_control, action, *args, **kwargs):
    """非交互扫描协作处理中断，避免 KeyboardInterrupt 打断线程锁操作。"""
    if threading.current_thread() is not threading.main_thread():
        return action(*args, **kwargs)
    previous = signal.getsignal(signal.SIGINT)
    if previous is not signal.default_int_handler:
        # 嵌入调用方自定义的信号策略仍由调用方管理。
        return action(*args, **kwargs)

    def request_interrupt(signum, frame):
        scan_control.interrupt_requested = True

    signal.signal(signal.SIGINT, request_interrupt)
    try:
        return action(*args, **kwargs)
    finally:
        signal.signal(signal.SIGINT, previous)
        if scan_control.interrupt_requested:
            scan_control.cancel()
            raise KeyboardInterrupt


class CliUsageError(Exception):
    """argparse 用法错误；由 ``main`` 转成文本或 JSON 契约。"""

    def __init__(self, message: str, usage: str) -> None:
        super().__init__(message)
        self.usage = usage


class CliError(Exception):
    """Agent Runtime 命令的可预期失败；由分派转成 ``_fail`` 契约。"""

    def __init__(self, code: str, message: str, *, exit_code: int = 2) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code


class CliArgumentParser(argparse.ArgumentParser):
    """保留 argparse help 行为，但不让用法错误提前终止进程。"""

    def __init__(self, *args, **kwargs) -> None:
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)

    def error(self, message: str) -> None:
        raise CliUsageError(message, self.format_usage())


# AR-03 §2 已知探测目标目录：codex 已随包分发；其余为已规划但尚未安装的
# pack（fail-closed 为 `pack_not_found`/exit 1，而非用法错误，AGENTS.md 硬约束 6）。
AGENT_TARGETS = (
    "codex",
    "qoder",
    "workbuddy",
    "claude",
    "cursor",
    "macos-system",
    "developer-tools",
    "browsers",
    "docker",
    "project-artifacts",
    "all",
)


def _command_from_argv(argv: list[str]) -> str:
    commands = {
        "scan",
        "clean",
        "analyze",
        "large",
        "purge",
        "optimize",
        "ignore",
        "config",
        "cat",
        "inspect",
        "show",
        "strategy",
    }
    for index, token in enumerate(argv):
        if token not in commands:
            continue
        if token in {"optimize", "ignore", "strategy"} and index + 1 < len(argv):
            action = argv[index + 1]
            if not action.startswith("-"):
                return f"{token} {action}"
        return token
    return "openclean"


def _print_json_error(
    command: str,
    code: str,
    message: str,
    *,
    exit_code: int,
    redact_paths: bool = False,
    path_seeds: tuple[str, ...] = (),
) -> None:
    _print_json({
        "schema_version": CLI_SCHEMA_VERSION,
        "command": command,
        "status": "error",
        "executed": False,
        "exit_code": exit_code,
        "error": {
            "code": code,
            "message": message,
        },
    }, redact_paths=redact_paths, path_seeds=path_seeds)


def _print_json(
    payload: dict[str, object],
    *,
    redact_paths: bool = False,
    path_seeds: tuple[str, ...] = (),
) -> None:
    payload = {"schema_version": CLI_SCHEMA_VERSION, **payload}
    output = (
        redact_json_payload(payload, path_seeds=path_seeds)
        if redact_paths
        else payload
    )
    print(json.dumps(output, ensure_ascii=False, indent=2))


def _fail(
    args: argparse.Namespace | None,
    command: str,
    code: str,
    message: str,
    *,
    exit_code: int = 2,
) -> int:
    if args is not None and getattr(args, "json", False):
        _print_json_error(
            command,
            code,
            message,
            exit_code=exit_code,
            redact_paths=getattr(args, "redact_paths", False),
            path_seeds=getattr(args, "_raw_argv", ()),
        )
    else:
        print(message, file=sys.stderr)
    return exit_code


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("必须是大于 0 的整数")
    return parsed


def _byte_size(value: str) -> int:
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(B|[KMGT]I?B)?", value.strip(), re.IGNORECASE)
    if match is None:
        raise argparse.ArgumentTypeError("大小应为正字节数或如 100MB、100MiB、1.5GiB")
    unit = (match[2] or "B").upper()
    power = "KMGT".index(unit[0]) + 1 if unit != "B" else 0
    size = int(Decimal(match[1]) * (1024 if "I" in unit else 1000) ** power)
    if size < 1:
        raise argparse.ArgumentTypeError("大小必须至少为 1 字节")
    return size


def _nonnegative_int(value: str) -> int:
    parsed = int(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("必须是大于或等于 0 的整数")
    return parsed


def _add_activity_guard(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--activity-guard", choices=tuple(ACTIVITY_MODES),
        help="项目保护（默认不读取活动索引）：近 30 天的 Codex 记录或 Claude 会话登记命中时保留；"
             "未命中不认定闲置，须逐项确认。both 同时检查两者。",
    )


def _add_rule_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--ignore",
        action="append",
        default=[],
        help=(
            "仅本次运行按路径子串临时忽略，可多次指定；"
            "持久规则使用 ignore add"
        ),
    )
    _add_rules_path_option(parser)


def _add_json_output_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument(
        "--redact-paths",
        action="store_true",
        help=(
            "仅与 --json 配合；把绝对路径替换为单份文档内的 opaque ref，"
            "输出不能直接用于后续 --select"
        ),
    )


def _add_rules_path_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--rules",
        "--ignore-rules",
        dest="rules",
        type=Path,
        help="自建 JSON 规则文件；默认读取 ~/.config/openclean/rules.json（若存在）",
    )


def _add_interactive_mode_group(parser: argparse.ArgumentParser) -> None:
    """三个显式模式参数互斥；判定集中在 resolve_display_mode。"""
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--interactive",
        action="store_true",
        help=(
            "显式进入全屏 TUI；需要 stdin/stdout 均连接终端，"
            "不能与 --json 或参数化选择同时使用"
        ),
    )
    group.add_argument(
        "--no-interactive",
        action="store_true",
        help="即使连接 TTY 也使用文本/参数化流程",
    )


def _add_cleanup_execution_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--yes",
        action="store_true",
        help="执行当前选择；没有该参数时始终只预览",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="跳过审阅并执行默认预选项；安全要求仍必须同时指定 --yes",
    )
    parser.add_argument(
        "--all",
        dest="select_all_safe",
        action="store_true",
        help="选择允许批选的 safe 项，包括默认未选择项",
    )
    parser.add_argument(
        "--include-confirm",
        action="store_true",
        help=(
            "无精确目标时选择允许批选的 confirm 项。精确模式中只作为 confirm 风险授权"
        ),
    )
    parser.add_argument(
        "--include-critical",
        action="store_true",
        help=(
            "无 --select 时选择允许批选的 critical 项；"
            "精确模式中只作为 critical 第二重授权"
        ),
    )
    parser.add_argument(
        "--select",
        action="append",
        default=[],
        metavar="PATH_OR_ID",
        help=(
            "精确选择完整路径或资源 identifier，可多次指定；"
            "不继承默认预选，confirm/critical 仍需对应授权"
        ),
    )
    parser.add_argument(
        "--select-file", type=Path, metavar="FILE",
        help="从非空 JSON 字符串数组精确选择路径/identifier（最多 50000 项、8 MiB）；重新扫描并复核",
    )
    _add_interactive_mode_group(parser)


def _load_ignore_rules(args: argparse.Namespace) -> IgnoreRules:
    knowledge_base = KnowledgeBase.load_configured(args.rules)
    return IgnoreRules(args.ignore, knowledge_base=knowledge_base)


def _progress_renderer(as_json: bool) -> TerminalProgressRenderer | None:
    if as_json or not sys.stderr.isatty():
        return None
    return TerminalProgressRenderer(stream=sys.stderr)


def _validate_cleanup_execution_args(args: argparse.Namespace) -> str | None:
    selection_file = getattr(args, "select_file", None)
    if selection_file is not None and args.select:
        return "--select-file 不能与 --select 同时使用"
    if args.force and not args.yes:
        return "--force 需要同时指定 --yes；拒绝执行删除"
    if args.force and (
        args.select_all_safe
        or args.include_confirm
        or args.include_critical
        or args.select
        or selection_file is not None
    ):
        return "--force 只执行默认预选项，不能与选择扩展参数同时使用"
    if (args.select or selection_file is not None) and args.select_all_safe:
        return "--select/--select-file 是精确选择模式，不能与批量选择参数 --all 同时使用"
    return None


def _validated_project_roots(raw_roots: list[Path]) -> list[Path]:
    roots: list[Path] = []
    seen: set[Path] = set()
    for raw_root in raw_roots:
        root = normalize_path(raw_root)
        if root in seen:
            continue
        seen.add(root)
        try:
            root_stat = root.lstat()
        except FileNotFoundError as exc:
            raise ValueError(f"项目扫描根目录不存在：{root}") from exc
        except (PermissionError, OSError) as exc:
            raise ValueError(f"无法访问项目扫描根目录 {root}：{exc}") from exc
        if stat.S_ISLNK(root_stat.st_mode):
            raise ValueError(f"项目扫描根目录不能是符号链接：{root}")
        if not stat.S_ISDIR(root_stat.st_mode):
            raise ValueError(f"项目扫描根路径不是目录：{root}")
        roots.append(root)
    return roots


def _file_review_scope(args, domains: list[str]) -> tuple[list[Path] | None, dict | None]:
    """显式范围 > 保存范围 > Downloads；只影响 system 的文件审阅扫描点。"""
    explicit = getattr(args, "file_root", None)
    if "system" not in domains:
        return None, None
    if explicit:
        roots = validated_file_roots(explicit)
        source = "argument"
    else:
        roots = ConfigStore(getattr(args, "config_path", None)).load().file_roots
        source = "config" if roots else "default"
    return ([Path(root) for root in roots] if roots else None), {
        "kind": "file_review_scope", "category": "文件审阅范围",
        "source": source, "roots": list(roots) or [str(normalize_path("~/Downloads"))],
        "recursive": True, "actionable": False,
    }


def _record_file_review_scope(result: ScanResult, scope: dict | None) -> None:
    if scope is not None:
        result.diagnostics.insert(0, {
            **scope,
            "complete": not result.cancelled and not any(
                i.blocking and i.task == "下载与磁盘镜像" for i in result.issues
            ),
        })


def _print_scan_scope(result: ScanResult) -> None:
    labels = {"argument": "本次参数", "config": "已保存配置", "default": "默认"}
    for diagnostic in result.diagnostics:
        if diagnostic.get("kind") == "file_review_scope":
            print(f"文件审阅范围（{labels.get(diagnostic['source'], '未知')}，有界递归，只读）：")
            for root in diagnostic["roots"]:
                print(f"  {safe_text(root)}")
        elif diagnostic.get("kind") == "project_search_scope":
            print(f"项目搜索深度 {diagnostic['max_depth']}，"
                  f"达到上限而跳过的目录 {diagnostic['depth_skipped_directories']} 个。")


def _prepare_cleanup_selection(
    result: ScanResult,
    args: argparse.Namespace,
) -> tuple[ScanResult, list[Item]]:
    selected = select_cleanup_items(
        result.items,
        selectors=args.select,
        select_all_safe=args.select_all_safe,
        include_confirm=args.include_confirm,
        include_critical=args.include_critical,
    )
    return with_cleanup_selection(result, selected), selected


def _parameterized_selection(args: argparse.Namespace, command: str) -> bool:
    """存在参数化选择来源时，自动 TUI 不应截获交互。"""
    if command == "analyze":
        return bool(args.select)
    classic = bool(
        getattr(args, "select", [])
        or getattr(args, "select_file", None) is not None
        or getattr(args, "select_all_safe", False)
        or getattr(args, "include_confirm", False)
        or getattr(args, "include_critical", False)
        or getattr(args, "force", False)
    )
    if command == "clean":
        return classic or bool(
            getattr(args, "run", None) or getattr(args, "finding", [])
        )
    return classic


def _display_mode(args: argparse.Namespace, command: str) -> str:
    """集中的模式判定入口；冲突在扫描前抛 DisplayModeError。"""
    return resolve_display_mode(
        json_output=bool(getattr(args, "json", False)),
        interactive=bool(getattr(args, "interactive", False)),
        line_interactive=bool(getattr(args, "line_interactive", False)),
        no_interactive=bool(getattr(args, "no_interactive", False)),
        parameterized_selection=_parameterized_selection(args, command),
        stdin_isatty=sys.stdin.isatty(),
        stdout_isatty=sys.stdout.isatty(),
    )


def _clean_review_groups(result: ScanResult) -> tuple[ReviewGroup, ...]:
    grouped = result.by_domain()
    return tuple(
        ReviewGroup(
            key=domain,
            label=CLEAN_DOMAIN_LABELS.get(domain, domain),
            items=tuple(grouped.get(domain, ())),
        )
        for domain in CLEAN_DOMAIN_LABELS
        if grouped.get(domain)
    )


def _purge_review_groups(result: ScanResult) -> tuple[ReviewGroup, ...]:
    return tuple(
        ReviewGroup(
            key=str(project_root),
            label=project_root.name,
            items=tuple(items),
        )
        for project_root, items in sorted(
            result.by_project().items(), key=lambda pair: str(pair[0])
        )
    )


def _resolve_cleanup_selection(
    result: ScanResult,
    args: argparse.Namespace,
    groups: tuple[ReviewGroup, ...],
    *,
    title: str,
    mode: str = "tui",
    menu_preview: bool = False,
) -> tuple[ScanResult, list[Item], bool, bool]:
    """返回结果快照、选择、是否允许执行、是否由用户取消。"""
    if mode == "tui":
        if not result.complete:
            title = _incomplete_notice(result)
        try:
            review = review_cleanup(
                groups,
                title=title,
                allow_execution=args.yes and result.complete,
                diagnostics=tuple(result.diagnostics),
            )
        except TUIUnavailable as exc:
            # 显式 --interactive 不静默换模式；无审阅执行风险同样拒绝回退。
            if args.yes or getattr(args, "interactive", False):
                raise SelectionError(
                    f"{exc}；为避免无审阅执行，请改用 --no-interactive"
                ) from exc
            print(f"终端审阅不可用，回退到文本预览：{exc}", file=sys.stderr)
        else:
            if review.cancelled:
                return result, [], False, True
            selected = list(review.selected)
            if conflict := batch_conflict(selected):
                raise SelectionError(conflict)
            confirmed = result.complete and review.submitted and (
                review.execution_confirmed if args.yes else menu_preview and _authorize_menu_selection(selected)
            )
            return (
                with_cleanup_selection(result, selected),
                selected,
                confirmed,
                False,
            )
    marked, selected = _prepare_cleanup_selection(result, args)
    return marked, selected, args.yes, False


def _authorize_menu_selection(selected: list[Item]) -> bool:
    if not selected:
        return False
    print(f"已审阅 {len(selected)} 项")
    for item in selected:
        action = "永久清理" if item.domain == "trash" or item.resource_kind == "docker" else "移入同卷废纸篓"
        print(f"  {action}  {safety_label(item.safety)}  {human(item.size)}  {safe_text(_item_location(item))}")
    try:
        if input("输入 --yes 执行以上选择，直接回车保留预览：").strip() != "--yes":
            return False
        if any(item.safety == "critical" for item in selected):
            return input("选择含 critical 项。输入 ! 确认，直接回车取消：").strip() == "!"
    except (EOFError, KeyboardInterrupt):
        return False
    return True


def _incomplete_notice(result: ScanResult) -> str:
    if result.cancelled:
        return "扫描已取消，仅预览已取得的结果"
    if any(issue.code == "project_depth_limit" for issue in result.issues):
        return "扫描不完整，仅预览 · 用 --max-depth N 扩大深度后重扫"
    reason = next((issue.message for issue in result.issues if issue.blocking), "请检查扫描范围")
    return f"扫描不完整，仅预览 · {safe_text(reason)}"


def _execute_reviewed(
    selected: list[Item], args: argparse.Namespace, result: ScanResult | SpaceAnalysis | SpaceReviewResult,
) -> CleanupReport:
    """所有经典入口复核同一选择，重读用户和托管规则，保留本次 --ignore。"""
    if not selected:
        return CleanupReport()
    if not result.complete:
        reason = incomplete_scan_block_reason(
            selected, result.issues, cancelled=result.cancelled, exact=bool(args.select),
        )
        if reason:
            return CleanupReport([CleanupOutcome(item, "blocked", message=reason) for item in selected])
    try:
        protection = _load_ignore_rules(args)
    except KnowledgeBaseError as exc:
        return CleanupReport([
            CleanupOutcome(item, "blocked", message=f"无法复核当前保护规则：{exc}") for item in selected
        ])
    return execute_cleanup(selected, protection)


def _empty_result_message(result) -> str:
    """区分扫描完成无候选、不完整与用户取消；只有完整扫描才说“未发现”。"""
    if result.cancelled:
        return "用户取消；本次扫描未完整执行。"
    if result.complete:
        return "扫描完成，没有发现候选。"
    return "扫描不完整，部分位置无法读取；完整问题见下方列表。"


def _print_issues(result) -> None:
    if not result.issues:
        return
    blocking = sum(issue.blocking for issue in result.issues)
    heading = (
        f"扫描未完整：{blocking} 个问题，{len(result.issues) - blocking} 个提示"
        if blocking
        else f"扫描提示：{len(result.issues)} 项"
    )
    print(f"\n{heading}", file=sys.stderr)
    summarized: set[tuple[str, str]] = set()
    for issue in result.issues:
        if not issue.blocking and issue.code in {"dataless_object_skipped", "cross_filesystem_skipped"}:
            key = (issue.task, issue.code)
            if key in summarized:
                continue
            summarized.add(key)
            count = sum((other.task, other.code) == key and not other.blocking for other in result.issues)
            print(f"- [info:{issue.code}] {issue.task}: {count} 个对象按边界跳过；逐路径明细见 --json", file=sys.stderr)
            continue
        location = f" ({issue.path})" if issue.path is not None else ""
        level = "warning" if issue.blocking else "info"
        print(
            f"- [{level}:{issue.code}] {issue.task}: {issue.message}{location}",
            file=sys.stderr,
        )


def _item_payload(item) -> dict[str, object]:
    return {
        "path": str(item.path) if item.path is not None else None,
        "resource_kind": item.resource_kind,
        "identifier": item.identifier or None,
        "bytes": item.size,
        "potential_bytes": item.size,
        "reclaimable_bytes": item.size if item.actionable else 0,
        "human": human(item.size),
        "resource_total_bytes": item.resource_total_size,
        "total_count": item.total_count,
        "measured_count": item.measured_count,
        "measurement_complete": item.measurement_complete,
        "active_count": item.active_count,
        "running_process_markers": list(item.running_process_markers),
        "cleanup_scope": item.cleanup_scope or None,
        "cleanup_root": (
            str(item.cleanup_root) if item.cleanup_root is not None else None
        ),
        "startup_program": item.startup_program or None,
        "startup_program_uses_path": item.startup_program_uses_path,
        "logical_bytes": item.logical_size,
        "allocated_bytes": item.allocated_size,
        "is_cloud_file": item.is_cloud_file,
        "cloud_file_count": item.cloud_file_count,
        "cloud_logical_bytes": item.cloud_logical_size,
        "actionable": item.actionable,
        "action_block_reason": item.action_block_reason or None,
        "requires_privilege": item.requires_privilege,
        "path_source": item.path_source,
        "requires_explicit_selection": item.requires_explicit_selection,
        "category": item.category,
        "safety": item.safety,
        "note": item.note,
        "project_root": (
            str(item.project_root) if item.project_root is not None else None
        ),
        "artifact_name": item.artifact_name or None,
        **({"project_review": project_plan(item)} if item.domain == "project" else {}),
        "latest_mtime": item.latest_mtime,
        "age_days": item.age_days,
        "preselected": item.preselected,
        "excluded_paths": item.excluded_paths,
        "cross_device_paths": item.cross_device_paths,
        "device_id": item.identity.device if item.identity is not None else None,
        "updater_status": item.updater_status or None,
        "installed_version": item.installed_version or None,
        "staged_version": item.staged_version or None,
        "updater_external_install": item.updater_external_install,
        "diagnostic_kind": item.diagnostic_kind or None,
        "open_handle_count": item.open_handle_count,
        "retention_file_count": item.retention_file_count,
        "retention_7d_bytes": item.retention_7d_bytes,
        "retention_14d_bytes": item.retention_14d_bytes,
        "retention_30d_bytes": item.retention_30d_bytes,
        "sqlite_page_size": item.sqlite_page_size,
        "sqlite_page_count": item.sqlite_page_count,
        "sqlite_freelist_count": item.sqlite_freelist_count,
        "sqlite_internal_free_bytes": item.sqlite_internal_free_bytes,
        "sqlite_internal_free_ratio": item.sqlite_internal_free_ratio,
        "sqlite_wal_bytes": item.sqlite_wal_bytes,
        "related_process_count": item.related_process_count,
        "paired_artifact_count": item.paired_artifact_count,
        "recent_artifact_count": item.recent_artifact_count,
        "domain": item.domain or None,
    }


def _volume_summaries(
    items: Iterable[Item],
    *,
    report_reclaimable: bool = True,
) -> list[dict[str, object]]:
    grouped: dict[int, list[Item]] = {}
    for item in items:
        if item.path is None or item.identity is None:
            continue
        grouped.setdefault(item.identity.device, []).append(item)

    summaries: list[dict[str, object]] = []
    for device_id, volume_items in grouped.items():
        try:
            mount_point = volume_mount_point(volume_items[0].path)
        except OSError:
            mount_point = None
        summaries.append(
            {
                "device_id": device_id,
                "mount_point": (
                    str(mount_point) if mount_point is not None else None
                ),
                "system_disk": mount_point in {
                    Path("/"),
                    Path("/System/Volumes/Data"),
                },
                "item_count": len(volume_items),
                "potential_bytes": sum(item.size for item in volume_items),
                "reclaimable_bytes": (
                    sum(item.size for item in volume_items if item.actionable)
                    if report_reclaimable
                    else 0
                ),
                "preselected_bytes": sum(
                    item.size
                    for item in volume_items
                    if item.preselected is True
                ),
                "requires_privilege_bytes": sum(
                    item.size
                    for item in volume_items
                    if item.requires_privilege
                ),
                "unsupported_bytes": sum(
                    item.size
                    for item in volume_items
                    if not item.actionable and not item.requires_privilege
                ),
            }
        )
    return sorted(
        summaries,
        key=lambda summary: -int(summary["potential_bytes"]),
    )


def _item_location(item) -> str:
    if item.path is not None:
        return str(item.path)
    return item.identifier or item.resource_kind


def _item_annotations(item: Item) -> str:
    annotations: list[str] = []
    if item.diagnostic_kind:
        annotations.append(f"[只读诊断: {item.diagnostic_kind}]")
    if item.diagnostic_kind == "open_unlinked" and item.logical_size:
        annotations.append(f"[逻辑大小上限: {human(item.logical_size)}]")
    if item.updater_status:
        versions = (
            f" installed={item.installed_version or 'unknown'}"
            f" staged={item.staged_version or 'unknown'}"
        )
        external = " external-install" if item.updater_external_install else ""
        annotations.append(
            f"[updater: {item.updater_status}{versions}{external}]"
        )
    if item.requires_explicit_selection:
        annotations.append("[需 --select 精确选择]")
    if item.requires_privilege:
        annotations.append("[需要特权 helper]")
    if not item.actionable:
        reason = item.action_block_reason or "该候选不可执行"
        annotations.append(f"[不可执行: {reason}]")
    return f"  {' '.join(annotations)}" if annotations else ""


def _cleanup_payload(report: CleanupReport) -> dict[str, object]:
    return {
        "complete": report.complete,
        "selected_count": report.selected_count,
        "selected_bytes": report.selected_bytes,
        "moved_to_trash_bytes": report.moved_bytes,
        "permanently_deleted_bytes": report.deleted_bytes,
        "volume_space_changes": report.volume_space_changes,
        "outcomes": [
            {
                "path": (
                    str(outcome.item.path)
                    if outcome.item.path is not None
                    else None
                ),
                "identifier": outcome.item.identifier or None,
                "category": outcome.item.category,
                "status": outcome.status,
                "planned_bytes": outcome.item.size,
                "bytes_affected": outcome.bytes_affected,
                "destination": (
                    str(outcome.destination)
                    if outcome.destination is not None
                    else None
                ),
                "message": outcome.message,
            }
            for outcome in report.outcomes
        ],
    }


def _print_cleanup_summary(report: CleanupReport) -> None:
    if not report.outcomes:
        print("没有选中可执行候选；未修改文件。")
        return
    print("\n执行结果")
    print("─" * 88)
    for outcome in report.outcomes:
        location = _item_location(outcome.item)
        destination = (
            f" → {outcome.destination}"
            if outcome.destination is not None
            else ""
        )
        print(
            f"  {outcome.status:<18}{human(outcome.bytes_affected):>10}  "
            f"{safe_text(location)}{safe_text(destination)}"
        )
        if outcome.message:
            print(f"    {safe_text(outcome.message)}")
    print("─" * 88)
    print(
        f"移动到 Trash：{human(report.moved_bytes)}；"
        f"永久删除计量：{human(report.deleted_bytes)}"
    )
    print("以上为操作计量，不代表磁盘可用空间净增量。")
    for row in report.volume_space_changes:
        delta = row["free_delta_bytes"]
        change = "未测得" if delta is None else ("+" if delta >= 0 else "−") + human(abs(delta))
        print(f"卷 {row['device_id']} 的可用空间变化（含同期写入）：{change}")


def _line_menu(menu: str) -> MenuChoice:
    items = MENU_ITEMS[menu]
    while True:
        print(f"\n{MENU_TITLES[menu]}\n  完整命令与参数：openclean --help")
        for index, (_, label) in enumerate(items, 1):
            print(f"  {index}. {label}")
        print("  m. More  q/Esc. Quit" if menu == "root" else "  q/Esc. 返回主菜单")
        choice = input("选择：").strip().lower()
        if choice in {"q", "quit", "exit", "\x1b"}:
            return MenuChoice("quit" if menu == "root" else "back", 0)
        if menu == "root" and choice == "m":
            return MenuChoice("more", 0)
        for index, (action, _) in enumerate(items):
            if choice == str(index + 1):
                return MenuChoice(action, index)
        print("无效选择。", file=sys.stderr)


def _print_cheatsheet() -> None:
    print("\nopenclean · 命令速查")
    for heading, examples in CHEATSHEET_LINES:
        print(f"\n{heading}")
        for example in examples:
            print(f"  {example}")
    print()
    for note in CHEATSHEET_NOTES:
        print(note)
    print()


def _run_root_menu() -> int:
    actions = {
        "clean": ["clean"], "purge": ["purge"], "analyze": ["analyze"],
        "config": ["config"], "cat": ["cat"],
        "ram": ["optimize", "ram"], "purgeable": ["optimize", "purgeable"],
    }
    menu = "root"
    cursors = dict.fromkeys(MENU_ITEMS, 0)
    line_mode = False
    while True:
        try:
            if line_mode:
                choice = _line_menu(menu)
            else:
                try:
                    choice = choose_menu(menu, cursors[menu])
                except TUIUnavailable as exc:
                    print(f"{exc}；改用行式菜单。", file=sys.stderr)
                    line_mode = True
                    continue
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        cursors[menu] = choice.cursor
        if choice.action == "quit":
            return 0
        if choice.action == "cheatsheet":
            _print_cheatsheet()
            continue
        if choice.action in {"more", "optimize", "back", "analyze", "purge"}:
            menu = ("root" if choice.action == "back" else
                    f"{choice.action}_scope" if choice.action in {"analyze", "purge"} else choice.action)
            continue
        if choice.action.startswith("purge_"):
            try:
                if choice.action == "purge_default":
                    command = ["purge"]
                else:
                    if choice.action == "purge_custom":
                        path = input("待扫描项目目录（空输入返回）：").strip()
                        if not path:
                            continue
                    elif choice.action == "purge_claude":
                        project = input("Claude 项目根目录（空输入返回；自定义 worktree 位置请用自定义目录）：").strip()
                        if not project:
                            continue
                        path = normalize_path(project) / ".claude" / "worktrees"
                    else:
                        path = Path.home() / ".codex" / "worktrees"
                    root = normalize_path(path)
                    if not root.is_dir() or root.is_symlink():
                        print("项目扫描范围不存在或不是普通目录；未开始扫描。", file=sys.stderr)
                        continue
                    command = ["purge", str(root)]
            except (EOFError, KeyboardInterrupt):
                return 0
            except (OSError, ValueError) as exc:
                print(f"无法选择项目范围：{exc}", file=sys.stderr)
                continue
        elif choice.action.startswith("scope_"):
            try:
                if choice.action == "scope_custom":
                    path = input("待分析目录（空输入返回）：").strip()
                    if not path:
                        continue
                else:
                    path = {"scope_home": Path.home, "scope_cwd": Path.cwd,
                            "scope_root": lambda: Path("/")}[choice.action]()
                command = ["analyze", str(normalize_path(path))]
            except (EOFError, KeyboardInterrupt):
                return 0
            except (OSError, ValueError) as exc:
                print(f"无法选择分析范围：{exc}", file=sys.stderr)
                continue
        else:
            command = actions[choice.action]
        if command[0] in {"clean", "purge", "analyze"}:
            status = main(command, menu_preview=True)
        else:
            status = main(command)
        if status:
            print(f"{' '.join(command)} 返回退出码 {status}；请查看上述结果。", file=sys.stderr)
        if status not in {0, 1}:
            return status
        try:
            input("按 Enter 返回菜单：")
        except (EOFError, KeyboardInterrupt):
            print()
            return 0


def _issue_payload(issue) -> dict[str, object]:
    return {
        "code": issue.code,
        "message": issue.message,
        "task": issue.task,
        "path": str(issue.path) if issue.path is not None else None,
        "blocking": issue.blocking,
    }


def _diagnostic_payload(result: ScanResult) -> list[dict[str, object]]:
    diagnostics = list(result.diagnostics)
    failures = [issue for issue in result.issues if issue.blocking]
    if failures:
        diagnostics.append({
            "kind": "scan_coverage", "category": "扫描覆盖", "complete": result.complete,
            "unreadable_path_count": len({str(i.path) for i in failures if i.code == "permission_denied"}),
            "failures": [{
                "path": str(i.path) if i.path is not None else None,
                "task": i.task, "code": i.code,
                "cause": "undetermined" if i.code == "permission_denied" else i.code,
                "message": ("读取被系统拒绝；仅凭该错误不能区分 POSIX、TCC、SIP 或沙盒限制"
                            if i.code == "permission_denied" else i.message),
            } for i in failures],
        })
    return diagnostics


def _scan_summary(result: ScanResult) -> dict[str, object]:
    total, reclaimable = result.total, result.actionable_total
    return {
        "complete": result.complete,
        "cancelled": result.cancelled,
        "total_bytes": total,
        "potential_bytes": total,
        "actionable_bytes": reclaimable,
        "reclaimable_bytes": reclaimable,
        "requires_privilege_bytes": result.requires_privilege_total,
        "unsupported_bytes": result.unsupported_total,
        "total_human": human(total),
        "reclaimable_human": human(reclaimable),
    }


def _print_text_item(name: str, item: Item, *, selected: bool = False, extra: str = "") -> None:
    marker = "[!]" if not item.actionable else "[x]" if selected else "[ ]"
    state = "只读诊断" if item.diagnostic_kind else "不可执行" if not item.actionable else "需逐项选择" if item.requires_explicit_selection else "可审阅"
    print(f"  {marker} {pad_cells(name, 30)} {item_size_label(item):>10}  "
          f"{pad_cells(safety_label(item.safety), 10)} {state}{safe_text(extra)}")
    print(f"      {safe_text(_item_location(item))}")
    annotations = _item_annotations(item).strip()
    if annotations:
        print(f"      {safe_text(annotations)}")


def _print_text_totals(result: ScanResult, *, selection_label: str = "当前选择") -> None:
    print(f"发现 {human(result.total)} · 当前可执行 {human(result.actionable_total)}")
    print(f"{selection_label} {human(result.preselected_total)} · "
          f"只读/阻断 {human(sum(item.size for item in result.items if not item.actionable))}")
    for row in result.diagnostics:
        if row.get("kind") == "codex_transient_targets" and row.get("block_reasons"):
            print(f"{safe_text(row['category'])} · 阻断原因：")
            for reason in row["block_reasons"]:
                print(f"  {reason['count']} 项：{safe_text(reason['message'])}")


def _immediate_release_estimate(result: ScanResult) -> int | None:
    """同卷移动保留文件数据块，废纸篓清空与 Docker 回收量须在执行时观测。"""
    return None if any(
        item.preselected and (item.domain == "trash" or item.resource_kind != "filesystem")
        for item in result.items
    ) else 0


def _print_release_estimate(result: ScanResult) -> None:
    if any(item.preselected for item in result.items):
        if _immediate_release_estimate(result) == 0:
            print("本次选择移入同卷废纸篓，立即释放的文件数据为 0 B。")
        else:
            print("所选项包含永久清理操作，实际释放量须在执行后观测。")


def _print_text_evidence(item: Item, evidence: EvidenceIndex) -> None:
    entries = evidence.entries(item)
    if entries:
        print(f"      资源明细：{len(entries)} 项（只读，不改变选择）")
        for index, entry in enumerate(entries, 1):
            print(f"      {index}. {safe_text(entry.summary)}")
            for line in entry.lines:
                print(f"         {safe_text(line)}")


def _print_report(
    result: ScanResult,
    as_json: bool,
    requested_domains: list[str],
    *,
    redact_paths: bool = False,
    path_seeds: tuple[str, ...] = (),
    show_details: bool = False,
) -> None:
    if as_json:
        _print_json({
            "schema_version": CLI_SCHEMA_VERSION,
            "command": "scan",
            "mode": "report",
            "requested_domains": requested_domains,
            **_scan_summary(result),
            **({"diagnostics": _diagnostic_payload(result)} if result.diagnostics or result.issues else {}),
            "volumes": _volume_summaries(result.items),
            "items": [
                _item_payload(i)
                for i in sorted(result.items, key=lambda x: -x.size)
            ],
            "issues": [_issue_payload(issue) for issue in result.issues],
        }, redact_paths=redact_paths, path_seeds=path_seeds)
        return

    cats = result.by_category()
    print("\n扫描结果 · 只读报告")
    _print_scan_scope(result)
    print("─" * 78)
    evidence = EvidenceIndex(result.diagnostics) if show_details else None
    for cat, items in sorted(cats.items(),
                             key=lambda kv: -sum(i.size for i in kv[1])):
        for i in sorted(items, key=lambda x: -x.size):
            _print_text_item(cat, i, selected=i.preselected is True)
            if i.domain == "project" and i.note:
                print(f"      {safe_text(i.note)}")
            if evidence is not None:
                _print_text_evidence(i, evidence)
    print("─" * 78)
    _print_text_totals(result, selection_label="默认预选")
    if any(i.domain == "project" for i in result.items):
        print(RECOVERY_NOTE)
    _print_issues(result)


def _print_purge_report(
    result: ScanResult,
    as_json: bool,
    cleanup: CleanupReport | None = None,
    *,
    redact_paths: bool = False,
    path_seeds: tuple[str, ...] = (),
) -> None:
    projects = result.by_project()
    if as_json:
        project_payload = []
        for project_root, items in sorted(projects.items(), key=lambda pair: str(pair[0])):
            project_payload.append({
                "name": project_root.name,
                "path": str(project_root),
                "total_bytes": sum(item.size for item in items),
                "reclaimable_bytes": sum(
                    item.size for item in items if item.actionable
                ),
                "preselected_bytes": sum(
                    item.size for item in items if item.preselected is True
                ),
                "artifacts": [_item_payload(item) for item in items],
            })
        _print_json({
            "schema_version": CLI_SCHEMA_VERSION,
            "command": "purge",
            "mode": "result" if cleanup is not None else "preview",
            "estimated_immediate_release_bytes": _immediate_release_estimate(result),
            **_scan_summary(result),
            **({"diagnostics": _diagnostic_payload(result)} if result.diagnostics or result.issues else {}),
            "preselected_bytes": result.preselected_total,
            "preselected_human": human(result.preselected_total),
            "volumes": _volume_summaries(result.items),
            "projects": project_payload,
            "issues": [_issue_payload(issue) for issue in result.issues],
            "cleanup": (
                _cleanup_payload(cleanup) if cleanup is not None else None
            ),
        }, redact_paths=redact_paths, path_seeds=path_seeds)
        return

    _print_scan_scope(result)
    if not projects:
        if result.cancelled:
            print("项目扫描已取消。")
        elif result.complete:
            print("未发现项目构建产物。")
        else:
            print("项目扫描不完整，已检查范围内未发现构建产物。")
        _print_issues(result)
        return
    title = (
        "项目清理执行结果"
        if cleanup is not None
        else "项目构建产物（只读预览，不会删除）"
    )
    print(f"\n{title}")
    print("─" * 88)
    for project_root, items in sorted(projects.items(), key=lambda pair: str(pair[0])):
        project_total = sum(item.size for item in items)
        print(f"\n{project_root.name}  {human(project_total)}  {project_root}")
        for item in sorted(items, key=lambda candidate: -candidate.size):
            age = f"{item.age_days} 天" if item.age_days is not None else "未知"
            cloud = (
                f"  云占位 {item.cloud_file_count}"
                if item.cloud_file_count
                else ""
            )
            _print_text_item(item.artifact_name, item, selected=item.preselected is True, extra=f" · {age}{cloud}")
            if cleanup is None and item.note:
                print(f"      {safe_text(item.note)}")
    print("\n" + "─" * 88)
    _print_text_totals(result)
    if cleanup is None:
        print(RECOVERY_NOTE)
        print("当前是只读预览，执行前请核对选择并指定 --yes。" if result.complete else _incomplete_notice(result))
    else:
        _print_cleanup_summary(cleanup)
    _print_issues(result)


def _print_clean_report(
    result: ScanResult,
    as_json: bool,
    requested_category: str | None,
    cleanup: CleanupReport | None = None,
    *,
    redact_paths: bool = False,
    path_seeds: tuple[str, ...] = (),
    show_details: bool = False,
) -> None:
    grouped = result.by_domain()
    domains = [
        domain
        for domain in CLEAN_DOMAIN_LABELS
        if grouped.get(domain)
    ]
    if as_json:
        categories = []
        for domain in domains:
            items = sorted(grouped[domain], key=lambda item: -item.size)
            categories.append({
                "domain": domain,
                "name": CLEAN_DOMAIN_LABELS[domain],
                "total_bytes": sum(item.size for item in items),
                "reclaimable_bytes": sum(
                    item.size for item in items if item.actionable
                ),
                "preselected_bytes": sum(
                    item.size for item in items if item.preselected is True
                ),
                "items": [_item_payload(item) for item in items],
            })
        _print_json({
            "schema_version": CLI_SCHEMA_VERSION,
            "command": "clean",
            "category": requested_category or "all",
            "mode": "result" if cleanup is not None else "preview",
            "estimated_immediate_release_bytes": _immediate_release_estimate(result),
            **_scan_summary(result),
            **({"diagnostics": _diagnostic_payload(result)} if result.diagnostics or result.issues else {}),
            "preselected_bytes": result.preselected_total,
            "preselected_human": human(result.preselected_total),
            "volumes": _volume_summaries(result.items),
            "categories": categories,
            "issues": [_issue_payload(issue) for issue in result.issues],
            "cleanup": (
                _cleanup_payload(cleanup) if cleanup is not None else None
            ),
        }, redact_paths=redact_paths, path_seeds=path_seeds)
        return

    _print_scan_scope(result)
    if not domains:
        print(_empty_result_message(result))
        _print_issues(result)
        return
    title = (
        "清理执行结果"
        if cleanup is not None
        else "清理扫描结果（只读预览，不会删除）"
    )
    print(f"\n{title}")
    print("─" * 88)
    evidence_index = EvidenceIndex(result.diagnostics) if show_details else None
    for domain in domains:
        items = grouped[domain]
        domain_total = sum(item.size for item in items)
        print(f"\n{CLEAN_DOMAIN_LABELS[domain]}  {human(domain_total)}")
        for item in sorted(items, key=lambda candidate: -candidate.size):
            cloud = (
                f"  云占位 {item.cloud_file_count}"
                if item.cloud_file_count
                else ""
            )
            _print_text_item(item.category, item, selected=item.preselected is True, extra=cloud)
            if cleanup is None and item.actionable and item.requires_explicit_selection and item.note:
                print(f"      {safe_text(item.note)}")
            for evidence in item_diagnostic_summary(item):
                print(f"      {safe_text(evidence)}")
            if evidence_index is not None:
                _print_text_evidence(item, evidence_index)
    print("\n" + "─" * 88)
    _print_text_totals(result)
    if cleanup is None:
        _print_release_estimate(result)
        print("当前是只读预览，执行前请核对选择并指定 --yes。" if result.complete else _incomplete_notice(result))
    else:
        _print_cleanup_summary(cleanup)
    _print_issues(result)


def _print_large_report(result, args: argparse.Namespace) -> None:
    if args.json:
        _print_json({
            "command": "large", "mode": "report", "executed": False,
            "root": str(result.root), "min_size_bytes": args.min_size,
            "size_basis": "logical", "top": args.top, "max_entries": args.max_entries,
            "complete": result.complete, "cancelled": result.cancelled,
            "truncated": result.truncated,
            "scanned_entries": result.scanned_entries, "scanned_files": result.scanned_files,
            "matched_file_count": result.matched_files, "returned_file_count": len(result.items),
            "logical_bytes": result.logical_bytes, "allocated_bytes": result.allocated_bytes,
            "potential_bytes": result.allocated_bytes, "reclaimable_bytes": 0, "preselected_bytes": 0,
            "skipped": result.skipped,
            "items": [_item_payload(item) for item in result.items],
            "issues": [_issue_payload(issue) for issue in result.issues],
        }, redact_paths=args.redact_paths, path_seeds=args._raw_argv)
        return
    print(f"\n大文件扫描：{result.root}（表观大小 ≥ {human(args.min_size)}；阈值 {args.min_size} B）")
    print(f"{pad_cells('表观大小', 12, right=True)}  {pad_cells('已分配空间', 12, right=True)}  "
          f"{pad_cells('修改距今天数', 12, right=True)}  路径")
    for item in result.items:
        print(f"{human(item.logical_size):>12}  {human(item.allocated_size):>12}  {item.age_days:>12}  {safe_text(item.path)}")
    print(f"\n匹配 {result.matched_files} 个文件，显示 {len(result.items)} 个"
          + ("（列表已截断）" if result.truncated else ""))
    print(f"匹配文件表观合计 {human(result.logical_bytes)}；已分配合计 {human(result.allocated_bytes)}；"
          "可回收量 0 B，本命令只读。")
    print("修改时间不等于最后使用时间；占用不代表垃圾，APFS 共享块不代表独占空间。")
    if any(result.skipped.values()):
        labels = {"ignored": "忽略/保护", "unreadable": "元数据失败", "symlinks": "符号链接",
                  "cloud_placeholders": "云占位", "cross_filesystem": "跨文件系统",
                  "hardlink_aliases": "重复硬链接", "special_files": "特殊文件"}
        print("跳过：" + "，".join(f"{labels[key]} {count}" for key, count in result.skipped.items() if count))
    print("扫描完整（在上述边界内）" if result.complete else "扫描不完整；仅展示本次已取得的结果。")
    _print_issues(result)


def _snapshot_label(snapshot: Snapshot) -> str:
    summary = snapshot.summary()
    count = summary["entry_count"]
    skipped = len(snapshot.reading.omitted)
    parts = [summary["snapshot_id"], summary["observed_at"]]
    if not count and skipped:
        parts.append("无实测项")
    else:
        # 未测行也计入 partial_count。其余部分计量行仍有实测值，零字节也有效。
        unknown = sum(row.size is None for row in snapshot.reading.rows.values())
        partial = summary["partial_count"] - unknown
        parts.append(f"{count} 项")
        if unknown and unknown == count:
            parts.append("未测")
        else:
            parts.append(f"已测 {human(summary['allocated_bytes'])}")
            if unknown:
                parts.append(f"未测 {unknown} 项")
        if partial:
            parts.append(f"部分计量 {partial} 项")
    if skipped:
        parts.append(f"跳过 {skipped} 项")
    return " · ".join(parts)


def _snapshot_report(
    args, store: SnapshotStore, mode: str, *, before: Snapshot | None = None,
    after: Snapshot | None = None, changes: SpaceChanges | None = None,
    analysis: SpaceAnalysis | None = None, sync_error: SnapshotSyncError | None = None,
) -> int:
    saved = mode == "snapshot-save" and after is not None
    complete = sync_error is None and (analysis is None or analysis.complete) and (
        saved or (changes is not None and not changes.unavailable)
    )
    exit_code = 0 if complete else 1
    if sync_error and sync_error.interrupted:
        exit_code = 130
    if args.json:
        payload = {
            "command": "analyze", "mode": mode, "root": str(store.root),
            "complete": complete, "saved": saved, "reclaimable_bytes": 0,
            "baseline": before.summary() if before else None,
            "snapshot": after.summary() if after else None,
            "changes": changes.to_dict() if changes else None,
            "issues": [_issue_payload(issue) for issue in analysis.issues] if analysis else [],
        }
        if sync_error:
            code = "snapshot_sync_interrupted" if sync_error.interrupted else "snapshot_sync_failed"
            payload.update(status="error", executed=True, exit_code=exit_code,
                           error={"code": code, "message": str(sync_error)})
        _print_json(payload, redact_paths=args.redact_paths, path_seeds=args._raw_argv)
    elif sync_error:
        print(str(sync_error), file=sys.stderr)
    else:
        print(f"空间快照 · {safe_text(store.root)}")
        if after:
            print(("已保存 " if saved else "目标快照 ") + _snapshot_label(after))
        if changes:
            for line in changes.details():
                print(safe_text(line))
        if saved and (changes is None or changes.unavailable):
            print("已建立新的比较基线。下次可用 --compare latest 查看变化。")
        if analysis:
            _print_issues(analysis)
    return exit_code


def _snapshot_command(args, mode: str) -> int:
    """快照命令单独分派，--yes 只能授权保存，不进入选择、清理或菜单提交路径。"""
    offline = args.list_snapshots or args.diff is not None
    if args.select:
        raise DisplayModeError("快照操作不能与 --select 合用。请单独运行普通 analyze 审阅清理选择。")
    if args.save_snapshot and not args.yes:
        raise DisplayModeError("保存本机计量记录需要 --save-snapshot --yes。")
    if args.yes and not args.save_snapshot:
        raise DisplayModeError("快照查询和对比只读，请去掉 --yes。")
    if args.compare is None and (args.interactive or args.line_interactive):
        raise DisplayModeError("保存、列出和比较两份历史快照使用一次性报告；交互对比请用 --compare ID。")
    if offline and (args.ignore or args.rules is not None):
        raise DisplayModeError("历史查询不扫描目录，不能重新指定 --ignore 或 --rules。")
    identifiers = args.diff or ([args.compare] if args.compare is not None else [])
    if any(not re.fullmatch(r"latest|[0-9a-f]{12}", value) for value in identifiers):
        raise DisplayModeError("快照编号应为 latest 或 --list-snapshots 列出的 12 位编号。")
    store = SnapshotStore(args.path)
    if offline:
        records = store.load()
        if args.diff:
            before, after = (store.resolve(records, key) for key in args.diff)
            if before.snapshot_id == after.snapshot_id:
                changes = SpaceChanges("两端指向同一份快照，无法比较。至少需要两份快照，请用 --list-snapshots 核对编号。")
            else:
                changes = before.compare(store.root, after)
            return _snapshot_report(args, store, "snapshot-diff", before=before, after=after, changes=changes)
        if args.json:
            _print_json({"command": "analyze", "mode": "snapshot-list", "root": str(store.root),
                         "complete": True, "reclaimable_bytes": 0,
                         "snapshots": [s.summary() for s in reversed(records)]},
                        redact_paths=args.redact_paths, path_seeds=args._raw_argv)
        else:
            print(f"空间快照 · {safe_text(store.root)} · 最新在前")
            if not records:
                print("没有已保存的快照。可用 --save-snapshot --yes 保存第一次计量。")
            for snapshot in reversed(records):
                print(_snapshot_label(snapshot))
        return 0

    knowledge, scope = snapshot_rules(KnowledgeBase.load_configured(args.rules), args.ignore, store)
    protection = SnapshotProtection(args.ignore, knowledge, store.directory)
    baseline = None
    if args.compare is not None:
        snapshot = store.resolve(store.load(), args.compare)
        if snapshot.scope != scope:
            raise SnapshotError("忽略或保护规则与快照不同。请使用相同规则，或保存一份新快照。")
        baseline = Baseline(store.root, snapshot)
        if mode == "tui":
            try:
                review_space(store.root, protection=protection, top=args.top,
                             allow_execution=False, baseline=baseline)
                return 0
            except SpaceTUIUnavailable as exc:
                if args.interactive:
                    return _fail(args, "analyze", "interactive_unavailable", str(exc))
                print(f"{exc}；回退到行式只读导航。", file=sys.stderr)
                mode = "line"
        if mode == "line":
            return run_space_browser(store.root, protection=protection, top=args.top, baseline=baseline)

    control = Control()
    analysis = _run_interruptible_scan(control, analyze_path, store.root, control=control,
                                       protection=protection, include_empty=True)
    if baseline:
        return _snapshot_report(args, store, "snapshot-compare", before=baseline.snapshot,
                                changes=baseline.compare(analysis), analysis=analysis)
    if not analysis.complete:
        return _snapshot_report(args, store, "snapshot-save", analysis=analysis,
                                changes=SpaceChanges("扫描不完整，未保存快照。"))
    try:
        previous, current = store.save(analysis, scope)
    except SnapshotSyncError as exc:
        return _snapshot_report(args, store, "snapshot-save", after=exc.snapshot, analysis=analysis, sync_error=exc)
    try:
        return _snapshot_report(args, store, "snapshot-save", before=previous, after=current,
                                changes=previous.compare(store.root, current) if previous else None,
                                analysis=analysis)
    except KeyboardInterrupt:
        # 保存和目录同步均已完成。只用本次返回的编号，不重算摘要，也不重读可能已变化的 latest。
        message = f"快照 {current.snapshot_id} 已保存，生成报告时中断。可用 --list-snapshots 核对，无需重复保存。"
        if args.json:
            _print_json({
                "command": "analyze", "mode": "snapshot-save", "root": str(store.root),
                "status": "error", "exit_code": 130, "executed": True, "saved": True,
                "complete": False, "reclaimable_bytes": 0,
                "snapshot": {"snapshot_id": current.snapshot_id},
                "baseline": {"snapshot_id": previous.snapshot_id} if previous else None,
                "changes": None, "error": {"code": "snapshot_report_interrupted", "message": message},
            }, redact_paths=args.redact_paths, path_seeds=args._raw_argv)
        else:
            print(message, file=sys.stderr)
        return 130


def _print_analyze_report(
    analysis: SpaceAnalysis,
    as_json: bool,
    top: int,
    selected: list[Item] | None = None,
    cleanup: CleanupReport | None = None,
    *,
    redact_paths: bool = False,
    path_seeds: tuple[str, ...] = (),
) -> None:
    selected = selected or []
    selected_paths = {item.path for item in selected}
    entries = analysis.entries[:top] if top else analysis.entries
    total = analysis.total
    if as_json:
        entry_count_total = len(analysis.entries)
        entry_count_returned = len(entries)
        _print_json({
            "schema_version": CLI_SCHEMA_VERSION,
            "command": "analyze",
            "mode": (
                "result"
                if cleanup is not None
                else "selection-preview"
                if selected
                else "browse"
            ),
            "top": top,
            "truncated": entry_count_returned < entry_count_total,
            "entry_count_total": entry_count_total,
            "entry_count_returned": entry_count_returned,
            "root": str(analysis.root),
            "complete": analysis.complete,
            "cancelled": analysis.cancelled,
            "total_bytes": total,
            "potential_bytes": total,
            # Space Lens 只描述占用，不把任意一级目录归类为垃圾。
            "reclaimable_bytes": 0,
            "allocated_bytes": total,
            "total_human": human(total),
            "volumes": _volume_summaries(
                (entry.item for entry in analysis.entries),
                report_reclaimable=False,
            ),
            "volume": {
                "total_bytes": analysis.volume_total,
                "used_bytes": analysis.volume_used,
                "free_bytes": analysis.volume_free,
            },
            "local_snapshots": {
                "checked": analysis.local_snapshots_checked,
                "mount_point": (
                    str(analysis.snapshot_mount_point)
                    if analysis.snapshot_mount_point is not None
                    else None
                ),
                "count": len(analysis.local_snapshots),
                "names": list(analysis.local_snapshots),
                "size_bytes": analysis.local_snapshot_size,
                "size_known": analysis.local_snapshot_size is not None,
                "deletion_supported": False,
            },
            "entries": [
                {
                    **_item_payload(entry.item),
                    "reclaimable_bytes": 0,
                    "percent": entry.percent,
                    "selected": entry.item.path in selected_paths,
                }
                for entry in entries
            ],
            "selection": {
                "count": len(selected),
                "bytes": sum(item.size for item in selected),
                "estimated_immediate_release_bytes": 0,
                "paths": [str(item.path) for item in selected],
            },
            "cleanup": (
                _cleanup_payload(cleanup) if cleanup is not None else None
            ),
            "issues": [_issue_payload(issue) for issue in analysis.issues],
        }, redact_paths=redact_paths, path_seeds=path_seeds)
        return

    print(f"\n空间分析：{safe_text(analysis.root)}")
    if analysis.volume_total is not None and analysis.volume_free is not None:
        print(
            f"卷空间：{human(analysis.volume_free)} 可用 / "
            f"{human(analysis.volume_total)} 总计"
        )
    if analysis.local_snapshots_checked:
        print(
            f"Time Machine 本地快照：{len(analysis.local_snapshots)} 个；"
            "公开列表不提供精确占用，本工具不会自动删除"
        )
    print("─" * 88)
    partial = partial_paths(analysis)
    for entry in entries:
        marker = "[x]" if entry.item.path in selected_paths else "[ ]"
        cloud = (
            f"  云占位 {entry.item.cloud_file_count}"
            if entry.item.cloud_file_count
            else ""
        )
        print(
            f"{marker} {pad_cells(size_label(entry.item, partial), 13, right=True)}  {percent_label(entry, partial)}  "
            f"{safe_text(entry.item.path)}{cloud}{_item_annotations(entry.item)}"
        )
    if not entries:
        if analysis.cancelled:
            print("用户取消；本次分析未完整执行。")
        elif analysis.complete and not partial:
            print("扫描完成，此目录没有可显示的一级项目。")
        else:
            print("分析不完整，部分位置无法读取；完整问题见下方列表。")
    print("─" * 88)
    if len(entries) < len(analysis.entries):
        print(
            f"仅显示最大的 {len(entries)}/{len(analysis.entries)} 项；"
            "当前层级合计仍包含全部项目。"
        )
        displayed = {entry.item.path for entry in entries}
        hidden_selection = [item for item in selected if item.path not in displayed]
        if hidden_selection:
            print("已选且在显示范围之外")
            for item in hidden_selection:
                print(f"[x] {human(item.size):>10}  {safe_text(item.path)}")
    if partial or analysis.cancelled:
        print(f"当前层级已测：{human(total)}（部分内容未计量）" if total else "当前层级容量未测全。")
    else:
        print(f"当前层级合计：{human(total)}")
    if cleanup is not None:
        _print_cleanup_summary(cleanup)
    elif selected:
        print(
            f"已选择 {len(selected)} 项，共 "
            f"{human(sum(item.size for item in selected))}；未执行。"
        )
        print("所选文件移入同卷废纸篓时立即释放的文件数据为 0 B。")
    else:
        print("当前是只读单层视图；TTY 模式可导航、复选和 Finder reveal。")
    _print_issues(analysis)


def _select_analyze_items(
    analysis: SpaceAnalysis, selectors: list[str]
) -> list[Item]:
    selected: list[Item] = []
    for selector in selectors:
        target = normalize_path(selector)
        item = next(
            (entry.item for entry in analysis.entries if entry.item.path == target),
            None,
        )
        if item is None:
            raise SelectionError(f"当前层级未找到分析候选：{selector}")
        if not item.actionable:
            reason = item.action_block_reason or "该候选不可执行"
            raise SelectionError(f"拒绝选择 {selector}：{reason}")
        if item not in selected:
            selected.append(item)
    return selected


def _print_space_tui_result(
    selected: list[Item], cleanup: CleanupReport | None, *, complete: bool
) -> None:
    if not selected:
        print("没有选择任何空间项；未修改文件。")
        return
    print("\nAnalyze 选择结果")
    print("─" * 88)
    for item in selected:
        print(f"  [x] {human(item.size):>10}  {safe_text(item.path)}")
    print("─" * 88)
    print(
        f"共 {len(selected)} 项，{human(sum(item.size for item in selected))}"
    )
    if cleanup is None:
        print("未指定或未确认 --yes；没有修改文件。" if complete else "扫描不完整，仅预览，未执行移动。")
        print("所选文件移入同卷废纸篓时立即释放的文件数据为 0 B。")
    else:
        _print_cleanup_summary(cleanup)


def _agent_protection(args) -> ProtectionGate:
    # Resolve defaults at invocation time, not at module import / the real HOME.
    home = validated_home(getattr(args, "home", "") or None)
    if args.rules is not None:
        knowledge = KnowledgeBase.load(args.rules)
    else:
        knowledge = KnowledgeBase.empty()
        for name in ("knowledge.json", "rules.json"):
            path = home / ".config/openclean" / name
            if path.exists():
                knowledge = knowledge.merge(KnowledgeBase.load(path))
    protection = IgnoreRules(getattr(args, "ignore", ()), knowledge_base=knowledge)
    canonical = json.dumps({"knowledge": asdict(knowledge),
                            "ignore": list(getattr(args, "ignore", ()))},
                           default=str, sort_keys=True, separators=(",", ":"))
    protection.config_hash = "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()
    return protection


def _agent_run_store(args) -> RunStore:
    override = getattr(args, "run_store", "")
    if override:
        return RunStore(directory=Path(override).expanduser())
    home = getattr(args, "home", "")
    if home:
        return RunStore(directory=validated_home(home) / ".local/state/openclean/runs")
    return RunStore()


def _developer_mode(args) -> bool:
    return any(bool(getattr(args, key, "")) for key in ("home", "packs_dir", "run_store"))


def _load_registry(args) -> StrategyRegistry:
    raw = getattr(args, "packs_dir", "")
    packs_dir = Path(raw).expanduser() if raw else None
    return StrategyRegistry.load(packs_dir=packs_dir)


def _finding_summary(finding) -> dict:
    return {
        "finding_id": finding.finding_id,
        "run_id": finding.run_id,
        "strategy_id": finding.strategy_id,
        "strategy_version": finding.strategy_version,
        "actionable": finding.assessment.actionable,
        "classification": finding.assessment.classification,
        "action_risk": finding.assessment.action_risk,
        "block_reasons": list(finding.assessment.block_reasons),
        "target_kind": finding.target.kind,
        "display_path": finding.target.display_path,
        "identifier": finding.target.identifier,
        "size": finding.measurement.size,
        "evidence_kind": finding.evidence.kind,
        "summary": finding.recommendation.summary,
        "do_not_do": list(finding.recommendation.do_not_do),
    }


def _clean_payload(plan, *, executed: bool, outcome) -> dict:
    complete = outcome is None or outcome["complete"]
    payload = {
        "command": "clean", "status": "ok" if complete else "error" if executed else "blocked",
        "mode": plan.mode, "run_id": plan.run_id, "executed": executed,
        "plan": {**asdict(plan), "executed": executed},
    }
    if outcome is not None:
        payload["outcome"] = outcome
        if not complete:
            code = ("execution_failed" if executed else "run_incomplete"
                    if any("run_incomplete" in i.block_reasons for i in plan.plan_items)
                    else "batch_blocked")
            payload["error"] = {"code": code, "message": "See plan and outcome for each selected Finding"}
    return payload


def _cmd_inspect(args) -> int:
    registry = _load_registry(args)
    protection = _agent_protection(args)
    store = _agent_run_store(args)
    home = Path(args.home).expanduser() if getattr(args, "home", "") else None
    result = inspect_target(
        args.target, protection, registry=registry, run_store=store, home=home,
        protect_config_hash=protection.config_hash,
    )
    run = result.run
    findings = result.findings
    redact = bool(getattr(args, "redact_paths", False))
    payload = {
        "command": f"inspect {args.target}",
        "status": "ok" if run.complete else "incomplete",
        "developer_mode": _developer_mode(args),
        "home": run.home,
        "run_store": str(store.directory),
        "run_id": run.run_id,
        "requested_target": run.requested_target,
        "created_at": run.created_at,
        "expires_at": run.expires_at,
        "openclean_version": run.openclean_version,
        "macos_version": run.macos_version,
        "strategy_pack_hashes": dict(run.strategy_pack_hashes),
        "protect_config_hash": run.protect_config_hash,
        "complete": run.complete,
        "totals": {
            "findings": len(findings),
            "actionable": sum(1 for f in findings if f.assessment.actionable),
            "report_only": sum(
                1 for f in findings if f.assessment.classification == "report_only"
            ),
        },
        "findings": [_finding_summary(f) for f in findings],
        "issues": [
            {"code": i.code, "message": i.message, "blocking": i.blocking}
            for i in run.issues
        ],
        "redaction": {"selection_replayable": not redact},
    }
    if args.json:
        _print_json(payload, redact_paths=redact, path_seeds=getattr(args, "_raw_argv", ()))
        return 0 if run.complete else 1
    print(
        f"Run {run.run_id} · target={run.requested_target} · findings={len(findings)}"
        f"（actionable {payload['totals']['actionable']} /"
        f" report_only {payload['totals']['report_only']}）"
    )
    for finding in findings:
        flag = "可执行" if finding.assessment.actionable else "只读"
        label = finding.target.display_path or finding.target.identifier
        print(
            f"  [{flag}] {finding.finding_id}  {finding.strategy_id}  {label}"
            f"  {human(finding.measurement.size)}"
        )
        for reason in finding.assessment.block_reasons:
            print(f"        block: {reason}")
    for issue in run.issues:
        print(f"  issue[{issue.code}] {issue.message}")
    if not run.complete:
        print("  注意：本次 Run 不完整（complete=false）。")
    print(f"\n下一步：openclean show --run {run.run_id} --finding <finding_id>")
    if _developer_mode(args):
        print(f"  此 Run 位于 {store.directory}；show/clean 预览请显式传 --run-store，切勿作为生产执行。")
    return 0 if run.complete else 1


def _cmd_show(args) -> int:
    store = _agent_run_store(args)
    finding = store.load_finding(args.run, args.finding)
    redact = bool(getattr(args, "redact_paths", False))
    payload = {
        **finding_to_dict(finding),
        "command": "show",
        "status": "ok",
        "redaction": {"selection_replayable": not redact},
    }
    if args.json:
        _print_json(payload, redact_paths=redact, path_seeds=getattr(args, "_raw_argv", ()))
        return 0
    label = finding.target.display_path or finding.target.identifier
    print(f"Finding {finding.finding_id}（run {finding.run_id}）")
    print(f"  策略：{finding.strategy_id} v{finding.strategy_version}")
    print(f"  目标：{label}（{finding.target.kind}）")
    print(
        f"  分类：{finding.assessment.classification} ·"
        f" 可执行：{'是' if finding.assessment.actionable else '否'} ·"
        f" 风险：{finding.assessment.action_risk}"
    )
    print(f"  证据：{finding.evidence.kind} · 大小：{human(finding.measurement.size)}")
    if finding.assessment.block_reasons:
        print(f"  阻断：{', '.join(finding.assessment.block_reasons)}")
    if finding.recommendation.summary:
        print(f"  说明：{finding.recommendation.summary}")
    if finding.recommendation.do_not_do:
        print(f"  不要做：{'; '.join(finding.recommendation.do_not_do)}")
    return 0


def _cmd_strategy(args) -> int:
    registry = _load_registry(args)
    redact = getattr(args, "redact_paths", False)
    seeds = getattr(args, "_raw_argv", ())
    if args.strategy_action == "show":
        strategy = registry.get(args.id)
        if args.json:
            _print_json(
                {"command": "strategy show", "status": "ok", "strategy": asdict(strategy)},
                redact_paths=redact,
                path_seeds=seeds,
            )
            return 0
        print(
            f"{strategy.id} v{strategy.version} · pack={strategy.pack} ·"
            f" status={strategy.status}"
        )
        print(f"  detector: {strategy.detector.name} params={strategy.detector.params}")
        print(f"  action: {strategy.action.name}（supported={strategy.action.supported}）")
        print(
            f"  assessment: {strategy.assessment.classification}/"
            f"{strategy.assessment.certainty}/{strategy.assessment.action_risk}"
        )
        return 0
    if args.strategy_action == "verify":
        packs = sorted(registry.packs, key=lambda p: p.name)
        payload = {
            "command": "strategy verify",
            "status": "ok",
            "packs": [
                {"name": p.name, "hash": pack_hash(p), "strategy_count": len(p.strategies)}
                for p in packs
            ],
        }
        if args.json:
            _print_json(payload, redact_paths=redact, path_seeds=seeds)
            return 0
        for pack in packs:
            print(f"OK {pack.name}: {pack_hash(pack)}（{len(pack.strategies)} 策略）")
        return 0
    packs = sorted(registry.packs, key=lambda p: p.name)
    payload = {
        "command": "strategy list",
        "status": "ok",
        "packs": [
            {
                "name": p.name,
                "schema_version": p.schema_version,
                "hash": pack_hash(p),
                "strategy_count": len(p.strategies),
                "strategies": [
                    {
                        "id": s.id,
                        "version": s.version,
                        "status": s.status,
                        "classification": s.assessment.classification,
                        "detector": s.detector.name,
                        "action": s.action.name,
                        "supported": s.action.supported,
                    }
                    for s in sorted(p.strategies, key=lambda s: s.id)
                ],
            }
            for p in packs
        ],
    }
    if args.json:
        _print_json(payload, redact_paths=redact, path_seeds=seeds)
        return 0
    for pack in packs:
        print(
            f"{pack.name}（schema v{pack.schema_version}）  hash={pack_hash(pack)}"
            f"  {len(pack.strategies)} 策略"
        )
        for strategy in sorted(pack.strategies, key=lambda s: s.id):
            print(
                f"    [{strategy.status}] {strategy.id} v{strategy.version} ·"
                f" {strategy.assessment.classification}"
            )
    return 0


def _cmd_clean_finding(args) -> int:
    store = _agent_run_store(args)
    registry = _load_registry(args)
    protection = _agent_protection(args)
    if args.yes and (getattr(args, "packs_dir", "") or
                     store.directory != default_run_store_dir()):
        raise CliError("developer_execution_disabled",
                       "外部策略和非默认 Run Store 仅支持读取与预览。", exit_code=1)
    run, findings = store.load_bundle(args.run)
    if args.yes and (not run.home or normalize_path(run.home) != normalize_path(Path.home())):
        raise CliError("run_home_mismatch", "Run HOME 与当前 HOME 不一致；请重新 inspect。", exit_code=1)
    selected = list(dict.fromkeys(args.finding))
    if not selected:
        raise CliError("empty_selection", "clean --run 至少需要一个 --finding。", exit_code=2)
    plan = resolve_plan(
        run=run,
        findings=findings,
        selected_ids=selected,
        registry=registry,
        user_confirmed=bool(args.yes),
        include_confirm=bool(args.include_confirm),
        include_critical=bool(args.include_critical),
    )
    redact = getattr(args, "redact_paths", False)
    seeds = getattr(args, "_raw_argv", ())
    if plan.mode == "preview":
        if args.json:
            _print_json(
                _clean_payload(plan, executed=False, outcome=None),
                redact_paths=redact,
                path_seeds=seeds,
            )
        else:
            print(f"CleanupPlan · run={run.run_id} · mode=preview")
            for item in plan.plan_items:
                state = (
                    "可执行"
                    if item.can_execute
                    else f"阻断（{', '.join(item.block_reasons)}）"
                )
                print(f"  {item.finding_id}  {item.strategy_id}  {state}")
            print("\n预览模式（未加 --yes）。确认后重跑并加 --yes 执行。")
        return 0
    report, records = execute_plan(
        plan, findings, protection, run=run, registry=registry,
        user_confirmed=bool(args.yes), include_confirm=bool(args.include_confirm),
        include_critical=bool(args.include_critical), home=Path(run.home),
    )
    executed = any(r.status not in {"blocked", "not_run"} for r in records)
    outcome = {
        "complete": report.complete,
        "moved_to_trash_bytes": report.moved_bytes,
        "permanently_deleted_bytes": report.deleted_bytes,
        "volume_space_changes": report.volume_space_changes,
        "outcomes": [
            {
                "finding_id": r.finding_id,
                "status": r.status,
                "bytes_affected": r.bytes_affected,
                "destination": r.destination,
                "message": r.message,
            }
            for r in records
        ],
    }
    if args.json:
        _print_json(
            _clean_payload(plan, executed=executed, outcome=outcome),
            redact_paths=redact,
            path_seeds=seeds,
        )
    else:
        _print_cleanup_summary(report)
    return 0 if report.complete else 1


def main(argv: list[str] | None = None, *, menu_preview: bool = False) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    ap = CliArgumentParser(
        prog="openclean",
        description="open-cleanmymac：macOS 清理工具（独立净室实现）")
    ap.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    sub = ap.add_subparsers(dest="cmd")

    sp = sub.add_parser(
        "scan",
        help="扫描并报告磁盘占用、清理候选和只读诊断（不删除）",
    )
    sp.add_argument("--domain", action="append", choices=ALL_DOMAINS,
                    help=f"扫描域，可多次指定；默认全部：{', '.join(ALL_DOMAINS)}")
    _add_activity_guard(sp)
    sp.add_argument(
        "--project-root",
        action="append",
        type=Path,
        help=(
            "项目产物扫描根目录，可多次指定；必须是非 symlink 的现有目录，"
            "并配合 --domain project"
        ),
    )
    sp.add_argument("--file-root", action="append", metavar="PATH",
                    help="下载/镜像只读审阅根，可重复；覆盖保存配置或默认 Downloads，需包含 system 域")
    sp.add_argument("--config-path", type=Path, help="读取指定 CLI 配置文件")
    sp.add_argument("--details", action="store_true", help="文本展开本次扫描的只读资源明细；JSON 已含明细")
    _add_rule_options(sp)
    sp.add_argument(
        "--workers",
        type=_positive_int,
        default=8,
        help="并发扫描 worker 数；默认 8",
    )
    _add_json_output_options(sp)

    clean = sub.add_parser(
        "clean",
        help="扫描并审阅 junk/dev/ai/trash；仅 --yes 才执行当前选择",
        description=(
            "默认只读预览。普通文件移入同卷 Trash。全分类批选跳过废纸篓，"
            "请单独使用 clean trash 清空。清空和 Docker prune 均为永久操作。"
            "扫描不完整时停止批量清理。"
        ),
    )
    clean.add_argument(
        "category",
        nargs="?",
        choices=tuple(CLEAN_CATEGORY_DOMAINS),
        help="可选清理分类；省略时扫描全部分类",
    )
    _add_cleanup_execution_options(clean)
    clean.add_argument("--config-path", type=Path, help="读取指定 CLI 配置文件（文件审阅范围）")
    clean.add_argument("--details", action="store_true", help="文本展开只读资源明细；TUI 可按 F，JSON 已含明细")
    _add_rule_options(clean)
    clean.add_argument(
        "--workers",
        type=_positive_int,
        default=8,
        help="并发扫描 worker 数；默认 8",
    )
    clean.add_argument("--run", default=None, metavar="RUN_ID",
                       help="Agent Runtime：按已固化 Run + --finding 解析目标（与分类清理互斥）")
    clean.add_argument("--finding", action="append", default=[], metavar="FINDING_ID",
                       help="与 --run 配合；可多次指定要清理的 Finding")
    clean.add_argument("--run-store", default="", help=argparse.SUPPRESS)
    clean.add_argument("--packs-dir", default="", help=argparse.SUPPRESS)
    _add_json_output_options(clean)

    analyze = sub.add_parser(
        "analyze",
        help="交互分析空间；删除所选项仍必须显式 --yes",
    )
    analyze.add_argument(
        "path",
        nargs="?",
        type=Path,
        default=Path("/"),
        help="待分析目录；省略时使用启动盘根目录 /",
    )
    analyze.add_argument(
        "--top",
        type=_nonnegative_int,
        default=0,
        help="列表仅显示最大的 N 项；0 表示全部。刷新对比覆盖本层全部项目",
    )
    _add_rule_options(analyze)
    history = analyze.add_mutually_exclusive_group()
    history.add_argument("--save-snapshot", action="store_true",
                         help="配合 --yes 保存本层计量并对比上次快照，每目录保留最近 8 份、合计最多 16 MiB")
    history.add_argument("--compare", metavar="ID", help="只读对比当前目录与已存快照，latest 表示最近一次")
    history.add_argument("--list-snapshots", action="store_true", help="列出该目录的本机快照，不扫描目录")
    history.add_argument("--diff", nargs=2, metavar=("BEFORE", "AFTER"), help="只读比较两份不同的快照，不扫描目录")
    analyze_mode = analyze.add_mutually_exclusive_group()
    analyze_mode.add_argument(
        "--interactive",
        action="store_true",
        help=(
            "显式进入全屏 TUI，R 刷新对比，V 查看变化；需要 stdin/stdout 均连接终端，"
            "不能与 --json 或 --select 同时使用"
        ),
    )
    analyze_mode.add_argument(
        "--no-interactive",
        action="store_true",
        help="即使连接 TTY 也只输出当前层级报告",
    )
    analyze_mode.add_argument(
        "--line-interactive",
        action="store_true",
        help="使用行式只读导航，输入 r 刷新并查看本层变化",
    )
    analyze.add_argument(
        "--yes",
        action="store_true",
        help="配合 --save-snapshot 时仅授权保存快照；普通分析中允许在全屏确认或精确 --select 后移动到同卷 Trash",
    )
    analyze.add_argument(
        "--select",
        action="append",
        default=[],
        metavar="PATH",
        help="非交互模式精确选择当前层级路径，可多次指定",
    )
    _add_json_output_options(analyze)

    large = sub.add_parser(
        "large", help="递归扫描大文件；仅只读报告，不提供清理操作",
        description="按表观大小递归列出普通文件；不读取正文、不跟随符号链接、不跨文件系统。",
    )
    large.add_argument("path", nargs="?", type=Path, default=Path.home(), help="扫描目录；默认家目录")
    large.add_argument("--min-size", type=_byte_size, default=DEFAULT_MIN_SIZE,
                       help="表观大小下限；默认 100MiB；支持 B/KB/MB/GB/TB 与 KiB/MiB/GiB/TiB")
    large.add_argument("--top", type=_nonnegative_int, default=50, help="显示最大的 N 个文件；默认 50，0 为全部")
    large.add_argument("--max-entries", type=_positive_int, default=DEFAULT_MAX_ENTRIES,
                       help="最多检查的目录项数；默认 200000，达到上限时返回不完整结果")
    _add_rule_options(large)
    _add_json_output_options(large)

    purge = sub.add_parser(
        "purge",
        help="按项目扫描可重建产物；仅 --yes 才执行当前选择",
        description=(
            "默认只读预览。缺少对应工具标记的同名目录需逐项审阅。"
            "指定 --yes 后将所选产物移入同卷 Trash。扫描不完整时停止批量清理。"
        ),
    )
    purge.add_argument(
        "path",
        nargs="?",
        type=Path,
        help="待扫描目录；默认扫描 ~/Projects、~/Code、~/dev、~/GitHub、~/Workspace",
    )
    _add_cleanup_execution_options(purge)
    _add_activity_guard(purge)
    purge.add_argument(
        "--max-depth",
        type=_nonnegative_int,
        default=6,
        help="项目发现及项目内产物搜索的最大深度，默认 6。实际跳过目录时返回不完整结果",
    )
    _add_rule_options(purge)
    _add_json_output_options(purge)

    optimize = sub.add_parser(
        "optimize",
        help="显示 ram/purgeable 能力状态；安全公开执行器尚不可用",
    )
    _add_json_output_options(optimize)
    optimize_sub = optimize.add_subparsers(dest="optimize_cmd")
    optimize_ram = optimize_sub.add_parser(
        "ram",
        argument_default=argparse.SUPPRESS,
        help="释放 RAM（当前安全拒绝执行）",
        description=(
            "当前只提供能力探测：macOS 没有已验证的公开无特权 RAM "
            "释放接口；命令返回 unavailable、预期退出码 1，且不执行操作。"
        ),
    )
    _add_json_output_options(optimize_ram)
    optimize_purgeable = optimize_sub.add_parser(
        "purgeable",
        argument_default=argparse.SUPPRESS,
        help="释放 purgeable disk space（当前安全拒绝执行）",
        description=(
            "当前只提供能力探测：尚未找到可验证且安全的公开 purgeable "
            "space 释放接口；命令返回 unavailable、预期退出码 1，且不执行操作。"
        ),
    )
    _add_json_output_options(optimize_purgeable)

    ignore_command = sub.add_parser(
        "ignore",
        help="管理 scan、clean、purge 和 analyze 共用的持久忽略路径",
        description=(
            "管理 scan、clean、purge 和 analyze 共用的持久忽略路径。"
        ),
    )
    ignore_sub = ignore_command.add_subparsers(
        dest="ignore_cmd", required=True
    )
    ignore_list = ignore_sub.add_parser("list", help="列出忽略路径")
    _add_rules_path_option(ignore_list)
    _add_json_output_options(ignore_list)
    ignore_add = ignore_sub.add_parser("add", help="添加忽略路径")
    ignore_add.add_argument(
        "path",
        type=Path,
        help="要持久忽略的路径；保存为规范化绝对路径",
    )
    _add_rules_path_option(ignore_add)
    _add_json_output_options(ignore_add)
    ignore_remove = ignore_sub.add_parser("remove", help="移除精确匹配的忽略路径")
    ignore_remove.add_argument(
        "path",
        type=Path,
        help="要移除的路径；必须与持久规则精确匹配",
    )
    _add_rules_path_option(ignore_remove)
    _add_json_output_options(ignore_remove)

    config_command = sub.add_parser(
        "config", help="查看或更新 CLI 偏好设置"
    )
    config_action = config_command.add_mutually_exclusive_group()
    config_action.add_argument(
        "--analytics",
        choices=("on", "off"),
        help="持久化 analytics 偏好；当前版本尚未实现遥测上传",
    )
    config_action.add_argument(
        "--update-knowledge",
        metavar="HTTPS_URL",
        help="从显式 HTTPS URL 下载并安装签名托管知识库",
    )
    config_action.add_argument(
        "--file-root", action="append", metavar="PATH",
        help="保存下载/镜像审阅根，可重复；整组替换已保存范围，不扫描或清理",
    )
    config_action.add_argument(
        "--clear-file-roots", action="store_true",
        help="清除保存的文件审阅根，恢复默认 Downloads",
    )
    config_command.add_argument(
        "--knowledge-public-key",
        type=Path,
        metavar="PEM",
        help="知识库签名公钥；与 --update-knowledge 同时使用",
    )
    config_command.add_argument(
        "--allow-key-rotation",
        action="store_true",
        help="显式允许托管知识库更换已钉住的公钥",
    )
    config_command.add_argument(
        "--knowledge-path",
        type=Path,
        help=argparse.SUPPRESS,
    )
    config_command.add_argument(
        "--config-path",
        type=Path,
        help="读取或写入指定 CLI 配置文件",
    )
    _add_json_output_options(config_command)

    cat_command = sub.add_parser("cat", help="召唤一位终端朋友")
    _add_json_output_options(cat_command)

    inspect_command = sub.add_parser(
        "inspect", help="按策略包只读探测，产出 Run + Finding 并固化到本地 Run Store")
    inspect_command.add_argument("target", choices=AGENT_TARGETS, help="探测目标 pack（all = 全部 active/trusted）")
    inspect_command.add_argument("--home", default="", help="仅测试/隔离：覆盖 HOME")
    _add_rule_options(inspect_command)
    _add_json_output_options(inspect_command)
    inspect_command.add_argument("--run-store", default="", help=argparse.SUPPRESS)
    inspect_command.add_argument("--packs-dir", default="", help=argparse.SUPPRESS)

    show_command = sub.add_parser("show", help="从 Run Store 读取单个 Finding 的完整证据")
    show_command.add_argument("--run", required=True, metavar="RUN_ID")
    show_command.add_argument("--finding", required=True, metavar="FINDING_ID")
    _add_json_output_options(show_command)
    show_command.add_argument("--run-store", default="", help=argparse.SUPPRESS)

    strategy_command = sub.add_parser("strategy", help="查看/校验已安装策略包")
    strategy_command.add_argument("strategy_action", choices=("list", "show", "verify"))
    strategy_command.add_argument("--id", default="", help="strategy show 的策略 id")
    _add_json_output_options(strategy_command)
    strategy_command.add_argument("--packs-dir", default="", help=argparse.SUPPRESS)

    try:
        args = ap.parse_args(raw_argv)
    except CliUsageError as exc:
        if "--json" in raw_argv:
            _print_json_error(
                _command_from_argv(raw_argv),
                "usage_error",
                str(exc),
                exit_code=2,
                redact_paths="--redact-paths" in raw_argv,
                path_seeds=tuple(raw_argv),
            )
        else:
            print(exc.usage, end="", file=sys.stderr)
            print(f"openclean: error: {exc}", file=sys.stderr)
        return 2

    args._raw_argv = tuple(raw_argv)

    if args.cmd is None:
        if sys.stdin.isatty() and sys.stdout.isatty():
            return _run_root_menu()
        ap.print_help()
        return 0

    if getattr(args, "redact_paths", False) and not args.json:
        return _fail(
            args,
            _command_from_argv(raw_argv),
            "invalid_output_options",
            "--redact-paths 必须与 --json 同时使用。",
        )

    if tuple(sys.version_info[:2]) < MINIMUM_PYTHON:
        running = ".".join(str(part) for part in sys.version_info[:3])
        return _fail(
            args,
            _command_from_argv(raw_argv),
            "unsupported_python",
            "openclean 需要 Python 3.11 或更高版本；"
            f"当前运行时为 Python {running}。",
        )

    if args.cmd == "optimize":
        reasons = {
            "ram": "macOS 没有已验证的公开无特权 RAM 释放接口",
            "purgeable": "尚未找到可验证且安全的公开 purgeable space 释放接口",
        }
        command = "optimize" if args.optimize_cmd is None else f"optimize {args.optimize_cmd}"
        targets = [args.optimize_cmd] if args.optimize_cmd else list(reasons)
        reason = "。".join(reasons[target] for target in targets)
        if args.json:
            _print_json({
                "schema_version": CLI_SCHEMA_VERSION,
                "command": command,
                "mode": "guard",
                "status": "unavailable",
                "executed": False,
                "reason": reason,
                **({"tasks": [{"target": target, "status": "unavailable", "executed": False, "reason": reasons[target]}
                              for target in targets]} if args.optimize_cmd is None else {}),
            }, redact_paths=args.redact_paths, path_seeds=tuple(raw_argv))
        else:
            print(
                f"{command}：{reason}；未执行任何操作。",
                file=sys.stderr,
            )
        return 1

    if args.cmd == "inspect":
        try:
            return _cmd_inspect(args)
        except KnowledgeBaseError as exc:
            return _fail(args, f"inspect {args.target}", "rules_error", str(exc), exit_code=2)
        except (CliError, AgentRuntimeError) as exc:
            return _fail(args, f"inspect {args.target}", exc.code, exc.message, exit_code=exc.exit_code)
    if args.cmd == "show":
        try:
            return _cmd_show(args)
        except KnowledgeBaseError as exc:
            return _fail(args, "show", "rules_error", str(exc), exit_code=2)
        except (CliError, AgentRuntimeError) as exc:
            return _fail(args, "show", exc.code, exc.message, exit_code=exc.exit_code)
    if args.cmd == "strategy":
        try:
            return _cmd_strategy(args)
        except KnowledgeBaseError as exc:
            return _fail(args, f"strategy {args.strategy_action}", "rules_error", str(exc), exit_code=2)
        except (CliError, AgentRuntimeError) as exc:
            return _fail(args, f"strategy {args.strategy_action}", exc.code, exc.message,
                         exit_code=exc.exit_code)
    if args.cmd == "scan":
        domains = list(dict.fromkeys(args.domain or ALL_DOMAINS))
        if args.activity_guard and "project" not in domains:
            return _fail(args, "scan", "invalid_option_combination", "--activity-guard 需要 project 域")
        if (
            args.project_root
            and args.domain is not None
            and "project" not in domains
        ):
            return _fail(
                args,
                "scan",
                "invalid_option_combination",
                "scan：--project-root 需要同时请求 --domain project。",
            )
        if args.file_root and "system" not in domains:
            return _fail(args, "scan", "invalid_option_combination", "--file-root 需要 system 域")
        try:
            explicit_file_roots, file_scope = _file_review_scope(args, domains)
        except ConfigError as exc:
            return _fail(args, "scan", "invalid_file_root" if args.file_root else "config_error", str(exc))
        explicit_project_roots: list[Path] | None = None
        if args.project_root:
            try:
                explicit_project_roots = _validated_project_roots(
                    args.project_root
                )
            except ValueError as exc:
                return _fail(
                    args,
                    "scan",
                    "invalid_project_root",
                    f"scan：{exc}。",
                )
        ctl = Control()
        try:
            ignore = _load_ignore_rules(args)
        except KnowledgeBaseError as exc:
            return _fail(
                args,
                "scan",
                "rules_error",
                f"规则加载失败：{exc}",
            )
        items_result = ScanResult()
        try:
            regular = [d for d in domains if d != "project"]
            if regular:
                renderer = _progress_renderer(args.json)
                try:
                    regular_result = _run_interruptible_scan(
                        ctl, scan_domains,
                        regular,
                        ctl,
                        ignore,
                        args.workers,
                        on_progress=renderer,
                        **({"file_roots": explicit_file_roots} if explicit_file_roots is not None else {}),
                    )
                finally:
                    if renderer is not None:
                        renderer.finish()
                items_result.extend(regular_result)
            if "project" in domains:
                roots = explicit_project_roots or default_project_search_roots()
                if roots:
                    renderer = _progress_renderer(args.json)
                    try:
                        pr = _run_interruptible_scan(
                            ctl, scan_project_artifacts,
                            roots,
                            ctl,
                            ignore,
                            include_unmarked_roots=bool(args.project_root),
                            **({"activity_guard": args.activity_guard} if args.activity_guard else {}),
                            on_progress=renderer,
                        )
                    finally:
                        if renderer is not None:
                            renderer.finish()
                    items_result.extend(pr)
        except KeyboardInterrupt:
            ctl.cancel()
            return _fail(
                args,
                "scan",
                "cancelled",
                "已取消。",
                exit_code=130,
            )

        items_result = finalize_overlapping_result(items_result)
        _record_file_review_scope(items_result, file_scope)
        if not items_result.items and not args.json:
            _print_scan_scope(items_result)
            print(_empty_result_message(items_result))
            _print_issues(items_result)
        else:
            _print_report(
                items_result,
                args.json,
                domains,
                redact_paths=args.redact_paths,
                path_seeds=tuple(raw_argv),
                show_details=args.details,
            )
        return 0 if items_result.complete else 1

    if args.cmd == "clean":
        # P0 BUG-001 fix：Agent 参数与经典参数严格互斥校验。
        _agent_findings = bool(getattr(args, "finding", []))
        _agent_run = bool(getattr(args, "run", None))
        _classic_selector = bool(
            args.category
            or args.config_path
            or args.details
            or getattr(args, "select", [])
            or getattr(args, "select_file", None) is not None
            or getattr(args, "select_all_safe", False)
            or getattr(args, "force", False)
            or any(arg == "--workers" or arg.startswith("--workers=") for arg in raw_argv)
        )
        if not (_agent_run or _agent_findings) and (
            getattr(args, "packs_dir", "") or getattr(args, "run_store", "")
        ):
            return _fail(args, "clean", "mixed_clean_modes",
                         "--packs-dir/--run-store 只能用于 Agent 模式。", exit_code=2)
        if _agent_findings and not _agent_run:
            return _fail(
                args, "clean", "agent_selection_requires_run",
                "clean：--finding 必须与 --run 同时指定。",
                exit_code=2,
            )
        if _agent_run and not _agent_findings:
            return _fail(
                args, "clean", "run_requires_finding",
                "clean：--run 必须与至少一个 --finding 同时指定。",
                exit_code=2,
            )
        if (_agent_run or _agent_findings) and _classic_selector:
            return _fail(
                args, "clean", "mixed_clean_modes",
                "clean：Agent 参数（--run/--finding）不能与经典参数"
                "（category/--select/--select-file/--all/--force）混用。",
                exit_code=2,
            )
        try:
            clean_mode = _display_mode(args, "clean")
        except DisplayModeError as exc:
            return _fail(args, "clean", exc.code, f"clean：{exc}")
        if _agent_run:
            try:
                return _cmd_clean_finding(args)
            except KnowledgeBaseError as exc:
                return _fail(args, "clean", "rules_error", str(exc), exit_code=2)
            except (CliError, AgentRuntimeError) as exc:
                return _fail(args, "clean", exc.code, exc.message, exit_code=exc.exit_code)
        if error := _validate_cleanup_execution_args(args):
            return _fail(
                args,
                "clean",
                "invalid_selection_options",
                f"clean：{error}。",
            )
        if args.select_file is not None:
            try:
                args.select = list(load_selection_file(args.select_file))
            except SelectionFileError as exc:
                return _fail(args, "clean", "invalid_selection_file", str(exc))
        domains = (
            [CLEAN_CATEGORY_DOMAINS[args.category]]
            if args.category is not None
            else list(CLEAN_CATEGORY_DOMAINS.values())
        )
        try:
            file_roots, file_scope = _file_review_scope(args, domains)
        except ConfigError as exc:
            return _fail(args, "clean", "config_error", str(exc))
        file_root_options = {"file_roots": file_roots} if file_roots is not None else {}
        try:
            ignore = _load_ignore_rules(args)
        except KnowledgeBaseError as exc:
            return _fail(
                args,
                "clean",
                "rules_error",
                f"规则加载失败：{exc}",
            )
        scan_outcome = None
        if clean_mode == "tui":
            try:
                scan_outcome = start_scan_screen(
                    lambda control, publish: scan_domains(
                        domains,
                        control,
                        ignore,
                        args.workers,
                        on_progress=publish,
                        **file_root_options,
                    ),
                    title="Clean · 扫描",
                    scope=" · ".join(
                        CLEAN_DOMAIN_LABELS[domain] for domain in domains
                    ),
                )
            except TUIUnavailable as exc:
                if args.interactive:
                    return _fail(
                        args,
                        "clean",
                        "interactive_unavailable",
                        f"clean：{exc}；显式 --interactive 失败，未执行其他模式。",
                    )
                # 初始化失败发生在扫描开始前：回退既有文本流程重跑一次同步扫描。
                print(f"扫描界面不可用，改用文本流程：{exc}", file=sys.stderr)
            except ScanScreenFailure as exc:
                return _fail(
                    args,
                    "clean",
                    "scan_screen_failed",
                    f"clean：{exc}；扫描已取消并完成收尾。",
                    exit_code=1,
                )
            except KeyboardInterrupt:
                return _fail(
                    args, "clean", "cancelled", "已取消。", exit_code=130,
                )
            if scan_outcome is not None:
                if scan_outcome.status == "cancelled":
                    print("已取消审阅；未执行清理。")
                    return 0
                if scan_outcome.error is not None:
                    raise scan_outcome.error
        if scan_outcome is None:
            ctl = Control()
            renderer = _progress_renderer(args.json)
            try:
                result = finalize_overlapping_result(
                    _run_interruptible_scan(
                        ctl, scan_domains,
                        domains,
                        ctl,
                        ignore,
                        args.workers,
                        on_progress=renderer,
                        **file_root_options,
                    )
                )
            except KeyboardInterrupt:
                ctl.cancel()
                return _fail(
                    args,
                    "clean",
                    "cancelled",
                    "已取消。",
                    exit_code=130,
                )
            finally:
                if renderer is not None:
                    renderer.finish()
        else:
            result = finalize_overlapping_result(scan_outcome.result)
        _record_file_review_scope(result, file_scope)
        try:
            result, selected, execution_confirmed, cancelled = (
                _resolve_cleanup_selection(
                    result,
                    args,
                    _clean_review_groups(result),
                    title="Clean · 扫描结果",
                    mode=clean_mode,
                    menu_preview=menu_preview,
                )
            )
        except SelectionError as exc:
            return _fail(
                args,
                "clean",
                "selection_error",
                f"清理选择无效：{exc}",
            )
        if cancelled:
            return 0
        cleanup = (
            _execute_reviewed(selected, args, result)
            if execution_confirmed
            else None
        )
        _print_clean_report(
            result,
            args.json,
            args.category,
            cleanup,
            redact_paths=args.redact_paths,
            path_seeds=tuple(raw_argv),
            show_details=args.details,
        )
        return 0 if (
            result.complete and (cleanup is None or cleanup.complete)
        ) else 1

    if args.cmd == "large":
        try:
            ignore = _load_ignore_rules(args)
            result = scan_large_files(args.path, min_size=args.min_size, top=args.top,
                                      max_entries=args.max_entries, protection=ignore)
        except KnowledgeBaseError as exc:
            return _fail(args, "large", "rules_error", f"规则加载失败：{exc}")
        except LargeFilesError as exc:
            return _fail(args, "large", "invalid_path", str(exc))
        except KeyboardInterrupt:
            return _fail(args, "large", "cancelled", "已取消。", exit_code=130)
        _print_large_report(result, args)
        return 130 if result.cancelled else 0 if result.complete else 1

    if args.cmd == "analyze":
        try:
            analyze_mode = _display_mode(args, "analyze")
            if args.save_snapshot or args.compare is not None or args.list_snapshots or args.diff:
                return _snapshot_command(args, analyze_mode)
        except DisplayModeError as exc:
            return _fail(args, "analyze", exc.code, f"analyze：{exc}")
        except SnapshotError as exc:
            return _fail(args, "analyze", "snapshot_unavailable", str(exc), exit_code=1)
        except KnowledgeBaseError as exc:
            return _fail(args, "analyze", "rules_error", f"规则加载失败：{exc}")
        except AnalyzeError as exc:
            return _fail(args, "analyze", "invalid_path", str(exc))
        except ScanScreenFailure as exc:
            return _fail(args, "analyze", "scan_screen_failed", str(exc), exit_code=1)
        except KeyboardInterrupt:
            return _fail(args, "analyze", "cancelled", "已取消。", exit_code=130)
        try:
            ignore = _load_ignore_rules(args)
        except KnowledgeBaseError as exc:
            return _fail(
                args,
                "analyze",
                "rules_error",
                f"规则加载失败：{exc}",
            )
        if analyze_mode == "line":
            if args.yes or args.select:
                return _fail(
                    args,
                    "analyze",
                    "invalid_mode_options",
                    "--line-interactive 是只读导航模式，不能与 "
                    "--yes 或 --select 同时使用。",
                )
            return run_space_browser(
                args.path,
                protection=ignore,
                top=args.top,
            )
        if analyze_mode == "tui":
            try:
                review = review_space(
                    args.path,
                    protection=ignore,
                    top=args.top,
                    allow_execution=args.yes,
                )
            except ScanScreenFailure as exc:
                return _fail(args, "analyze", "scan_screen_failed", str(exc), exit_code=1)
            except SpaceTUIUnavailable as exc:
                if args.interactive:
                    return _fail(
                        args,
                        "analyze",
                        "interactive_unavailable",
                        f"analyze：{exc}；显式 --interactive 失败，未执行其他模式。",
                    )
                if args.yes:
                    print(
                        f"{exc}；为避免无审阅执行，请改用 "
                        "--no-interactive --select PATH。",
                        file=sys.stderr,
                    )
                    return 2
                print(f"{exc}；回退到行式只读导航。", file=sys.stderr)
                return run_space_browser(
                    args.path,
                    protection=ignore,
                    top=args.top,
                )
            except AnalyzeError as exc:
                return _fail(
                    args,
                    "analyze",
                    "invalid_path",
                    str(exc),
                )
            except KeyboardInterrupt:
                return _fail(args, "analyze", "cancelled", "已取消。", exit_code=130)
            if review.cancelled:
                return 0
            selected = list(review.selected)
            authorized = (review.complete and args.yes and review.execution_confirmed) or (
                menu_preview and review.complete and not args.yes and _authorize_menu_selection(selected)
            )
            cleanup = (
                _execute_reviewed(selected, args, review)
                if authorized
                else None
            )
            _print_space_tui_result(selected, cleanup, complete=review.complete)
            _print_issues(ScanResult(issues=list(review.issues)))
            return 0 if review.complete and (cleanup is None or cleanup.complete) else 1
        if args.yes and not args.select:
            return _fail(
                args,
                "analyze",
                "selection_required",
                "非交互 analyze 执行必须用 --select 精确指定当前层级路径。",
            )
        ctl = Control()
        try:
            analysis = _run_interruptible_scan(
                ctl, analyze_path,
                args.path,
                protection=ignore,
                control=ctl,
            )
        except AnalyzeError as exc:
            return _fail(
                args,
                "analyze",
                "invalid_path",
                str(exc),
            )
        except KeyboardInterrupt:
            ctl.cancel()
            return _fail(
                args,
                "analyze",
                "cancelled",
                "已取消。",
                exit_code=130,
            )
        try:
            selected = _select_analyze_items(analysis, args.select)
        except SelectionError as exc:
            return _fail(
                args,
                "analyze",
                "selection_error",
                f"分析选择无效：{exc}",
            )
        cleanup = (
            _execute_reviewed(selected, args, analysis) if args.yes else None
        )
        _print_analyze_report(
            analysis,
            args.json,
            args.top,
            selected=selected,
            cleanup=cleanup,
            redact_paths=args.redact_paths,
            path_seeds=tuple(raw_argv),
        )
        return 0 if (
            analysis.complete and (cleanup is None or cleanup.complete)
        ) else 1

    if args.cmd == "purge":
        if error := _validate_cleanup_execution_args(args):
            return _fail(
                args,
                "purge",
                "invalid_selection_options",
                f"purge：{error}。",
            )
        try:
            purge_mode = _display_mode(args, "purge")
        except DisplayModeError as exc:
            return _fail(args, "purge", exc.code, f"purge：{exc}")
        if args.select_file is not None:
            try:
                args.select = list(load_selection_file(args.select_file))
            except SelectionFileError as exc:
                return _fail(args, "purge", "invalid_selection_file", str(exc))
        if args.path is not None:
            root = args.path.expanduser()
            if not root.exists() or not root.is_dir() or root.is_symlink():
                return _fail(
                    args,
                    "purge",
                    "invalid_path",
                    f"无效的扫描目录：{root}",
                )
            roots = [root]
            include_unmarked_roots = True
        else:
            roots = default_project_search_roots()
            include_unmarked_roots = False
        try:
            ignore = _load_ignore_rules(args)
        except KnowledgeBaseError as exc:
            return _fail(
                args,
                "purge",
                "rules_error",
                f"规则加载失败：{exc}",
            )
        purge_outcome = None
        if purge_mode == "tui":
            try:
                purge_outcome = start_scan_screen(
                    lambda control, publish: scan_project_artifacts(
                        roots,
                        control,
                        ignore,
                        max_depth=args.max_depth,
                        include_unmarked_roots=include_unmarked_roots,
                        **({"activity_guard": args.activity_guard} if args.activity_guard else {}),
                        on_progress=publish,
                    ),
                    title="Purge · 扫描",
                    scope=" · ".join(str(root) for root in roots) or "默认项目目录",
                )
            except TUIUnavailable as exc:
                if args.interactive:
                    return _fail(
                        args,
                        "purge",
                        "interactive_unavailable",
                        f"purge：{exc}；显式 --interactive 失败，未执行其他模式。",
                    )
                print(f"扫描界面不可用，改用文本流程：{exc}", file=sys.stderr)
            except ScanScreenFailure as exc:
                return _fail(
                    args,
                    "purge",
                    "scan_screen_failed",
                    f"purge：{exc}；扫描已取消并完成收尾。",
                    exit_code=1,
                )
            except KeyboardInterrupt:
                return _fail(
                    args, "purge", "cancelled", "已取消。", exit_code=130,
                )
            if purge_outcome is not None:
                if purge_outcome.status == "cancelled":
                    print("已取消审阅；未执行清理。")
                    return 0
                if purge_outcome.error is not None:
                    raise purge_outcome.error
        if purge_outcome is None:
            ctl = Control()
            renderer = _progress_renderer(args.json)
            try:
                result = _run_interruptible_scan(
                    ctl, scan_project_artifacts,
                    roots,
                    ctl,
                    ignore,
                    max_depth=args.max_depth,
                    include_unmarked_roots=include_unmarked_roots,
                    **({"activity_guard": args.activity_guard} if args.activity_guard else {}),
                    on_progress=renderer,
                )
            except KeyboardInterrupt:
                ctl.cancel()
                return _fail(
                    args,
                    "purge",
                    "cancelled",
                    "已取消。",
                    exit_code=130,
                )
            finally:
                if renderer is not None:
                    renderer.finish()
        else:
            result = purge_outcome.result
        try:
            result, selected, execution_confirmed, cancelled = (
                _resolve_cleanup_selection(
                    result,
                    args,
                    _purge_review_groups(result),
                    title="Purge · 项目构建产物",
                    mode=purge_mode,
                    menu_preview=menu_preview,
                )
            )
        except SelectionError as exc:
            return _fail(
                args,
                "purge",
                "selection_error",
                f"清理选择无效：{exc}",
            )
        if cancelled:
            return 0
        cleanup = (
            _execute_reviewed(selected, args, result)
            if execution_confirmed
            else None
        )
        _print_purge_report(
            result,
            args.json,
            cleanup,
            redact_paths=args.redact_paths,
            path_seeds=tuple(raw_argv),
        )
        return 0 if (
            result.complete and (cleanup is None or cleanup.complete)
        ) else 1

    if args.cmd == "ignore":
        store = RulesStore(args.rules)
        try:
            if args.ignore_cmd == "list":
                paths = store.list_ignored_paths()
                changed = None
            elif args.ignore_cmd == "add":
                changed = store.add_ignored_path(args.path)
                paths = store.list_ignored_paths()
            else:
                changed = store.remove_ignored_path(args.path)
                paths = store.list_ignored_paths()
        except KnowledgeBaseError as exc:
            return _fail(
                args,
                f"ignore {args.ignore_cmd}",
                "rules_error",
                f"规则更新失败：{exc}",
            )

        if args.json:
            payload = {
                "schema_version": CLI_SCHEMA_VERSION,
                "command": f"ignore {args.ignore_cmd}",
                "rules_path": str(store.path),
                "paths": [str(path) for path in paths],
            }
            if changed is not None:
                payload["changed"] = changed
            _print_json(
                payload,
                redact_paths=args.redact_paths,
                path_seeds=tuple(raw_argv),
            )
        elif args.ignore_cmd == "list":
            if paths:
                print("\n".join(str(path) for path in paths))
            else:
                print("忽略列表为空。")
        elif args.ignore_cmd == "add":
            message = "已加入忽略列表" if changed else "该路径已被现有规则覆盖"
            print(f"{message}：{normalize_path(args.path)}")
        else:
            message = "已从忽略列表移除" if changed else "未找到精确匹配的忽略路径"
            print(f"{message}：{normalize_path(args.path)}")
        return 0

    if args.cmd == "config":
        if args.update_knowledge is not None:
            if args.knowledge_public_key is None:
                return _fail(
                    args,
                    "config update-knowledge",
                    "missing_public_key",
                    "配置操作失败：--update-knowledge 必须同时指定 "
                    "--knowledge-public-key。",
                )
            try:
                update = update_knowledge_base(
                    args.update_knowledge,
                    args.knowledge_public_key,
                    destination=(
                        args.knowledge_path or DEFAULT_KNOWLEDGE_PATH
                    ),
                    allow_key_rotation=args.allow_key_rotation,
                )
            except KnowledgeUpdateError as exc:
                return _fail(
                    args,
                    "config update-knowledge",
                    "knowledge_update_error",
                    f"知识库更新失败：{exc}",
                )
            if args.json:
                _print_json({
                    "schema_version": CLI_SCHEMA_VERSION,
                    "command": "config update-knowledge",
                    "destination": str(update.destination),
                    "sequence": update.sequence,
                    "source_url": update.source_url,
                    "public_key_sha256": update.public_key_sha256,
                    "rules_sha256": update.rules_sha256,
                }, redact_paths=args.redact_paths, path_seeds=tuple(raw_argv))
            else:
                print(
                    f"托管知识库已更新到 sequence {update.sequence}："
                    f"{update.destination}"
                )
            return 0
        if (
            args.knowledge_public_key is not None
            or args.allow_key_rotation
            or args.knowledge_path is not None
        ):
            return _fail(
                args,
                "config",
                "invalid_config_options",
                "配置操作失败：知识库公钥和 key rotation 只能与 "
                "--update-knowledge 同时使用。",
            )
        store = ConfigStore(args.config_path)
        try:
            before = store.load()
            if args.analytics is not None:
                config = store.set_analytics(args.analytics == "on")
            elif args.file_root is not None or args.clear_file_roots:
                config = store.set_file_roots(args.file_root or [])
            else:
                config = before
        except ConfigError as exc:
            return _fail(
                args,
                "config",
                "config_error",
                f"配置操作失败：{exc}",
            )
        changed = config != before
        if args.json:
            _print_json({
                "schema_version": CLI_SCHEMA_VERSION,
                "command": "config",
                "changed": changed,
                "config_path": str(store.path),
                "analytics_enabled": config.analytics_enabled,
                "analytics_implemented": False,
                "file_roots": list(config.file_roots),
                "effective_file_roots": list(config.file_roots) or [str(normalize_path("~/Downloads"))],
                "file_roots_source": "config" if config.file_roots else "default",
            }, redact_paths=args.redact_paths, path_seeds=tuple(raw_argv))
        else:
            state = "on" if config.analytics_enabled else "off"
            print(f"Analytics 偏好：{state}")
            print("当前版本未实现遥测上传；该开关仅持久化本地偏好。")
            print("文件审阅目录（替代默认 Downloads，有界递归，只读）：" if config.file_roots
                  else "文件审阅目录（默认，只读）：")
            for root in config.file_roots or (str(normalize_path("~/Downloads")),):
                print(f"  {safe_text(root)}")
            if args.file_root is not None or args.clear_file_roots:
                print("文件审阅范围配置已更新。" if changed else "文件审阅范围配置未变化。")
        return 0

    if args.cmd == "cat":
        if args.json:
            _print_json({
                "schema_version": CLI_SCHEMA_VERSION,
                "command": "cat",
                "cat": CAT_ART,
            }, redact_paths=args.redact_paths, path_seeds=tuple(raw_argv))
        else:
            print(CAT_ART)
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
