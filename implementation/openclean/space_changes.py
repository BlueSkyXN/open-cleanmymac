"""Analyze 本层的只读计量与差分。会话刷新和历史快照共用同一比较逻辑。"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from pathlib import Path

from .analyzer import SpaceAnalysis, SpaceEntry
from .engine import human
from .models import FileIdentity, Item
from .terminal_ui import pad_cells


def partial_paths(analysis: SpaceAnalysis) -> set[Path]:
    """按路径组件索引受影响的一级子项。根本身表示无法界定漏扫范围。"""
    root = analysis.root
    paths = set()
    for issue in analysis.issues:
        # 越过挂载点只记提示，但本层的计量范围已经变化；零占用时可能连行都没有。
        if not issue.blocking and issue.code != "cross_device_skipped":
            continue
        if issue.task in {
            "analyze-volume", "running-process-protection", "cleanup-protection",
        }:
            continue
        if issue.path is None or issue.path == root:
            paths.add(root)
        elif issue.path.is_relative_to(root):
            paths.add(root / issue.path.parts[len(root.parts)])
        else:
            paths.add(root)
    for entry in analysis.rows:
        item = entry.item
        if item.excluded_paths or item.cross_device_paths or item.cloud_file_count or item.is_cloud_file:
            paths.add(item.path)
    return paths


def size_label(item: Item, partial: set[Path]) -> str:
    if item.path in partial:
        return f"已测 {human(item.size)}" if item.size else "未测"
    return human(item.size)


def percent_label(entry: SpaceEntry, partial: set[Path]) -> str:
    if not entry.item.size and entry.item.path in partial:
        return "      —"
    return f"{entry.percent:6.1f}%"


def signed_size(delta: int) -> str:
    if not delta:
        return "0B"
    return ("+" if delta > 0 else "-") + human(abs(delta))


class Incomparable(ValueError):
    """扫描没有足够证据建立本层的比较范围。"""


def name_digest(name: str) -> str:
    return hashlib.sha256(os.fsencode(name)).hexdigest()


@dataclass(frozen=True)
class Measure:
    size: int | None
    identity: FileIdentity | None
    coverage: str


@dataclass(frozen=True)
class Reading:
    """只保留计量所需事实。历史记录不能还原为可选择或可执行的 Item。"""
    root_identity: tuple[int, ...]
    volume_free: int | None
    rows: dict[str, Measure]
    omitted: tuple[str, ...]
    links: dict[str, tuple[str, ...]]

    @classmethod
    def capture(cls, analysis: SpaceAnalysis) -> Reading:
        if analysis.cancelled:
            raise Incomparable("扫描已取消，本次不比较。")
        if analysis.root_identity is None:
            raise Incomparable("目录身份无法核实，本次不比较。")
        if analysis.comparison_limit:
            raise Incomparable("超出比较上限，请进入子目录后刷新。")
        partial = partial_paths(analysis)
        if analysis.root in partial:
            raise Incomparable("扫描范围不完整，本次无法比较。")
        rows = {}
        for entry in analysis.rows:
            item = entry.item
            if item.cross_device_paths:
                coverage = "mount"
            elif item.cloud_file_count or item.is_cloud_file:
                coverage = "cloud"
            elif item.path in partial:
                coverage = "partial"
            elif item.path in analysis.untracked_links:
                coverage = "untracked"
            else:
                coverage = "full"
            size = None if not item.size and coverage in {"mount", "cloud", "partial"} else item.size
            rows[item.path.name] = Measure(size, item.identity, coverage)
        for path in partial:
            # 只有错误、没有成功返回的行时，也不能当作路径消失。
            rows.setdefault(path.name, Measure(None, None, "partial"))
        links = {f"{device}:{inode}": tuple(sorted(path.name for path in paths))
                 for (device, inode), paths in analysis.link_groups.items()}
        omitted = tuple(sorted(name_digest(name) for name in analysis.skipped_names))
        return cls(analysis.root_identity, analysis.volume_free, rows, omitted, links)


@dataclass(frozen=True)
class Change:
    before: int | None
    after: int | None
    reason: str = ""

    @property
    def delta(self) -> int | None:
        if self.reason:
            return None
        return (self.after or 0) - (self.before or 0)

    def describe(self, *, columns=False) -> str:
        delta = self.delta
        if delta is None:
            return f"未比较 · {self.reason}"
        earlier = human(self.before) if self.before is not None else "此前未见"
        later = human(self.after) if self.after is not None else "本次未见"
        if columns:
            return (f"{pad_cells(signed_size(delta), 10, right=True)}  "
                    f"{pad_cells(earlier, 10, right=True)} → {pad_cells(later, 10)}")
        return f"{earlier} → {later}（{signed_size(delta)}）"


@dataclass
class SpaceChanges:
    unavailable: str = ""
    elapsed: float = 0
    rows: dict[Path, Change] = field(default_factory=dict)
    comparable: int = 0
    skipped: int = 0
    growth: int = 0
    decrease: int = 0
    free_delta: int | None = None
    baseline_label: str = ""

    @property
    def net(self) -> int | None:
        if self.unavailable or (self.skipped and not self.comparable):
            return None
        return self.growth - self.decrease

    @property
    def net_label(self) -> str:
        return "未知" if self.net is None else signed_size(self.net)

    @property
    def summary(self) -> str:
        if self.unavailable:
            return self.unavailable
        if self.elapsed < 1:
            interval = "<1 秒"
        elif self.elapsed < 60:
            interval = f"{int(self.elapsed)} 秒"
        elif self.elapsed >= 3600:
            hours, minutes = divmod(int(self.elapsed // 60), 60)
            interval = f"{hours} 小时" + (f" {minutes} 分钟" if minutes else "")
        else:
            minutes, seconds = divmod(int(self.elapsed), 60)
            interval = f"{minutes} 分钟" + (f" {seconds} 秒" if seconds else "")
        limit = f" · 未比较 {self.skipped} 项" if self.skipped else ""
        return f"可比项净变化 {self.net_label}{limit} · 间隔 {interval}"

    def ordered_rows(self) -> list[tuple[Path, Change]]:
        # 正增长在前，减少量按绝对值降序；无法比较的项目单列在最后。
        def rank(pair):
            path, change = pair
            delta = change.delta
            return (delta is None, (delta or 0) < 0, -abs(delta or 0), path.name)

        return sorted(self.rows.items(), key=rank)

    def to_dict(self) -> dict:
        if self.unavailable:
            return {"available": False, "reason": self.unavailable}
        return {
            "available": True,
            "elapsed_seconds": self.elapsed,
            "comparable_count": self.comparable,
            "skipped_count": self.skipped,
            "growth_bytes": self.growth,
            "decrease_bytes": self.decrease,
            "net_bytes": self.net,
            "volume_free_delta_bytes": self.free_delta,
            "rows": [
                {"path": str(path), "before_bytes": change.before, "after_bytes": change.after,
                 "delta_bytes": change.delta, "reason": change.reason or None}
                for path, change in self.ordered_rows()
            ],
        }

    def details(self, *, compact=False) -> list[str]:
        lines = [self.baseline_label, self.summary] if self.baseline_label else [self.summary]
        if self.unavailable:
            return lines
        if self.comparable:
            label = "可比项" if self.skipped else "已分配空间"
            note = "。未比较项不计入小计，不能据此判断整个目录的增减。" if self.skipped else ""
            lines.append(f"{label}增加 {human(self.growth)}，减少 {human(self.decrease)}{note}")
        if self.free_delta is not None:
            lines.append(f"卷可用空间变化 {signed_size(self.free_delta)}（含同期其它活动）")
        lines.append("移走或改名也会使路径消失，减少量不表示释放量。")
        named_skips = sum(bool(change.reason) for change in self.rows.values()) if self.skipped else 0
        if self.skipped > named_skips:
            lines.append(f"{self.skipped - named_skips} 项仅有跳过记录，无法判断其容量变化。")
        if not self.rows:
            if not self.skipped:
                lines.append("本层未发现变化。")
            elif self.comparable:
                lines.append("可比项未发现变化。")
            return lines
        if len(self.rows) > named_skips and not compact:
            lines.extend(["", "      变化        上次 → 本次        名称"])
        in_skipped = False
        for path, change in self.ordered_rows():
            if change.reason:
                if not in_skipped:
                    lines.extend(["", "未纳入净变化"])
                    in_skipped = True
                lines.append(f"  {path.name} · {change.reason}")
            elif compact:
                lines.append(f"{path.name}  {change.describe()}")
            else:
                lines.append(f"{change.describe(columns=True)}  {path.name}")
        return lines


def compare_space(before: SpaceAnalysis, after: SpaceAnalysis, elapsed: float) -> SpaceChanges:
    if before.root != after.root:
        return SpaceChanges("目录身份变化或无法核实，本次不比较。")
    try:
        return compare_readings(before.root, Reading.capture(before), Reading.capture(after), elapsed)
    except Incomparable as exc:
        return SpaceChanges(str(exc))


def compare_readings(root: Path, before: Reading, after: Reading, elapsed: float) -> SpaceChanges:
    if before.root_identity != after.root_identity:
        return SpaceChanges("目录身份变化或无法核实，本次不比较。")
    old, new = before.rows, after.rows
    omitted = set(before.omitted) | set(after.omitted)
    # 新增别名可让原来的单链接文件从一项转记到另一项，即使文件内容完全没变。
    # 两次任一方见过的关联项都要排除，不能只看本次被扣除容量的路径。
    relinked = set()
    for identity in before.links.keys() | after.links.keys():
        left = before.links.get(identity, ())
        right = after.links.get(identity, ())
        if left != right:
            relinked.update(left, right)

    old_ids = {item.identity for item in old.values()}
    new_ids = {item.identity for item in new.values()}
    # 两端都没有计量行的项目只留下名称摘要。先按摘要并集计数，
    # 另一端有同名行时仍展示原因，但不能再计一次。
    result = SpaceChanges(elapsed=elapsed, skipped=len(omitted))
    if before.volume_free is not None and after.volume_free is not None:
        result.free_delta = after.volume_free - before.volume_free
    for name in old.keys() | new.keys():
        left, right = old.get(name), new.get(name)
        was_omitted = bool(omitted) and name_digest(name) in omitted
        coverage = {row.coverage for row in (left, right) if row}
        reason = ""
        if "mount" in coverage:
            reason = "跳过了跨卷内容"
        elif "cloud" in coverage:
            reason = "含云占位内容"
        elif "partial" in coverage:
            earlier = left and left.coverage == "partial"
            later = right and right.coverage == "partial"
            side = "两次" if earlier and later else "上次" if earlier else "本次"
            reason = f"{side}未能完整计量"
        elif was_omitted:
            reason = "项目曾被跳过"
        elif "untracked" in coverage:
            reason = "硬链接数量超出比较上限"
        elif name in relinked:
            reason = "硬链接归属可能变化"
        elif left and right and (left.identity is None or right.identity is None):
            reason = "项目身份无法核实"
        elif left and right and left.identity != right.identity:
            reason = "同名项目已替换"
        elif not left or not right:
            identity = (left or right).identity
            opposite = before if right else after
            if identity is None or identity.device != before.root_identity[0]:
                reason = "无法核实同卷范围"
            elif identity in (old_ids if right else new_ids):
                reason = "可能移走或改名"
            elif f"{identity.device}:{identity.inode}" in opposite.links:
                # 一级单链接文件移入子目录后，另一端的硬链接表只列所属目录名。
                reason = "硬链接归属可能变化"
        change = Change(left.size if left else None, right.size if right else None, reason)
        delta = change.delta
        if delta is None:
            if not was_omitted:
                result.skipped += 1
        else:
            result.comparable += 1
            result.growth += max(0, delta)
            result.decrease += max(0, -delta)
        if delta != 0 or not left or not right:
            result.rows[root / name] = change
    return result
