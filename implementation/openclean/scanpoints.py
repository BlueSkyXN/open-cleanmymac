"""扫描点数据表 · 独立实现（依据 specs/02-scan-points.md）。

本表由本项目依据"功能性事实"独立整理与表达，
数据组织、注释、结构均为本项目原创，与 MacPaw 产品的内部表达无关。
路径为 macOS 上各类缓存/构建产物的公开常识位置。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ScanPoint:
    """一个扫描点：判定某类可清理项的位置。"""
    category: str          # 类别（如 "pip 缓存"）
    paths: tuple[str, ...]  # 候选路径（支持 ~ 与绝对路径；相对名用于项目内匹配）
    safety: str = "safe"    # safe | confirm | critical
    note: str = ""
    domain: str = ""
    env_paths: tuple[str, ...] = ()
    scanner: str | None = None
    running_process_markers: tuple[str, ...] = ()
    path_globs: tuple[str, ...] = ()
    expand_children: bool = False
    child_globs: tuple[str, ...] = ()
    child_extensions: tuple[str, ...] = ()
    path_provider: str | None = None
    requires_privilege: bool = False
    process_owner_protection: bool = False
    updater_protection: bool = False
    stay_on_device: bool = False
    default_selected: bool | None = None
    requires_explicit_selection: bool = False

    def __post_init__(self) -> None:
        if self.default_selected is not None and not isinstance(
            self.default_selected, bool
        ):
            raise ValueError("default_selected 必须是 bool 或 None")
        if (self.child_globs or self.child_extensions) and not self.expand_children:
            raise ValueError("child 过滤器只能用于 expand_children 扫描点")
        if any("**" in pattern for pattern in self.path_globs):
            raise ValueError("path_globs 不支持递归 **")
        if any(not extension.startswith(".") for extension in self.child_extensions):
            raise ValueError("child_extensions 必须使用带点扩展名")
        if self.scanner is not None and self.path_provider is not None:
            raise ValueError("scanner 与 path_provider 不能同时使用")


# ── 域 B · 开发工具缓存 ─────────────────────────────────────────────
DEVELOPER_JUNK: list[ScanPoint] = [
    ScanPoint("pip 缓存", ("~/Library/Caches/pip",)),
    ScanPoint(
        "Poetry 缓存",
        ("~/Library/Caches/pypoetry",),
        env_paths=("POETRY_CACHE_DIR",),
    ),
    ScanPoint("uv 缓存", ("~/.cache/uv",), "confirm",
              "共享缓存可能仍被项目环境引用。请核实依赖和离线重建条件。",
              env_paths=("UV_CACHE_DIR",), requires_explicit_selection=True),
    ScanPoint("Yarn 缓存", ("~/Library/Caches/Yarn",)),
    ScanPoint("pnpm store", ("~/Library/pnpm/store",), "confirm",
              "多个项目可能共享依赖文件。请先核实重新下载条件。",
              requires_explicit_selection=True),
    ScanPoint("npm 缓存", ("~/.npm/_cacache",)),
    ScanPoint(
        "npm 临时与日志缓存",
        ("~/.npm/_prebuilds", "~/.npm/_logs"),
        "confirm",
        "按 npm 子目录精确审阅；删除后可能重新下载或失去历史日志",
    ),
    ScanPoint("npx 执行环境", ("~/.npm/_npx",), "confirm",
              "包含全部 npx 环境，可能仍有工具通过固定版本离线调用。",
              requires_explicit_selection=True),
    ScanPoint("CocoaPods 缓存", ("~/Library/Caches/CocoaPods",)),
    ScanPoint(
        "Go 构建缓存",
        ("~/Library/Caches/go-build",),
        env_paths=("GOCACHE",),
        running_process_markers=("/bin/go ", "go build", "go test", "gopls"),
    ),
    ScanPoint(
        "Go module cache",
        ("~/go/pkg/mod",),
        "confirm",
        "可能包含项目锁定的模块与工具链，清理前请确认依赖源可用。",
        env_paths=("GOMODCACHE",),
        requires_explicit_selection=True,
        running_process_markers=("/bin/go ", "go build", "go test", "gopls"),
    ),
    ScanPoint("Deno 缓存", ("~/Library/Caches/deno",)),
    ScanPoint("Bun 缓存", ("~/.bun/install/cache",)),
    ScanPoint("mise 缓存", ("~/Library/Caches/mise",)),
    ScanPoint("Homebrew 缓存", ("~/Library/Caches/Homebrew",), env_paths=("HOMEBREW_CACHE",)),
    ScanPoint(
        "Homebrew Cask 旧版本",
        (), "critical",
        "按 INSTALL_RECEIPT 版本核对 Caskroom 版本目录；仅严格更低的目录成为候选",
        scanner="caskroom-versions", default_selected=False,
        running_process_markers=("brew", "brew.rb", "brew.sh"),
    ),
    ScanPoint("Cargo 注册缓存", ("~/.cargo/registry/cache",)),
    ScanPoint(
        "Cargo Git 缓存",
        ("~/.cargo/git/checkouts", "~/.cargo/git/db"),
        "confirm",
        "Git dependency checkout/database；清理后需要重新获取依赖",
        requires_explicit_selection=True,
    ),
    ScanPoint("Rustup 下载", ("~/.rustup/downloads",)),
    ScanPoint("Gradle 构建缓存", ("~/.gradle/caches/build-cache-1",)),
    ScanPoint("Maven 本地仓库", ("~/.m2/repository",), "confirm",
              "可能包含仅在本机安装的构件和私有依赖。请先确认能否恢复。",
              requires_explicit_selection=True),
    ScanPoint(
        "Docker 资源",
        (),
        "confirm",
        "通过 Docker CLI 读取 daemon 报告，不猜测 Docker Desktop 内部路径",
        scanner="docker",
    ),
    ScanPoint("JetBrains 日志", ("~/Library/Logs/JetBrains",), "confirm"),
    ScanPoint("VSCode 缓存", tuple(
        f"~/Library/Application Support/Code/{p}" for p in (
            "Cache", "CachedData", "CachedExtensions", "CachedExtensionVSIXs",
            "Code Cache", "GPUCache", "DawnGraphiteCache", "DawnWebGPUCache")),
        running_process_markers=(
            "Visual Studio Code.app",
            "Code Helper",
        )),
    ScanPoint(
        "VSCode 网页存储",
        ("~/Library/Application Support/Code/WebStorage",
         "~/Library/Application Support/Code/Service Worker/CacheStorage"),
        "confirm", "可能包含扩展的本地状态或离线资源。请逐项核对。",
        running_process_markers=("Visual Studio Code.app", "Code Helper"),
        requires_explicit_selection=True,
    ),
]

# ── 域 A · 系统/用户缓存与日志（通用骨架，知识库前）──────────────────
SYSTEM_JUNK: list[ScanPoint] = [
    ScanPoint("用户缓存", ("~/Library/Caches",), "confirm",
              "按一级子项逐项审阅；通用缓存不默认选择",
              expand_children=True,
              process_owner_protection=True,
              updater_protection=True),
    ScanPoint(
        "Lark 更新缓存",
        ("~/Library/Application Support/LarkShell/update",),
        "critical",
        "仅在版本状态可确认且 Lark 完全退出后精确审阅",
        running_process_markers=("Lark.app", "Feishu", "Lark Helper"),
        updater_protection=True,
    ),
    ScanPoint(
        "系统缓存",
        ("/Library/Caches",),
        "confirm",
        "按一级子项只读报告；清理需要特权帮助器",
        expand_children=True,
        requires_privilege=True,
    ),
    ScanPoint(
        "沙盒容器缓存",
        (),
        "confirm",
        "按容器缓存的一级子项逐项审阅；通用缓存不默认选择",
        path_globs=("~/Library/Containers/*/Data/Library/Caches",),
        expand_children=True,
    ),
    ScanPoint(
        "Darwin 用户缓存",
        (),
        "confirm",
        "由 getconf 发现当前用户路径，并按一级子项逐项审阅",
        expand_children=True,
        path_provider="darwin-user-cache",
        process_owner_protection=True,
    ),
    ScanPoint(
        "用户日志",
        ("~/Library/Logs",),
        "confirm",
        "按一级子项逐项审阅；通用日志不默认选择",
        expand_children=True,
    ),
    ScanPoint(
        "日志/runtime 保留期",
        (),
        "critical",
        "只按物理块、mtime、文件数量、进程和打开句柄生成 7/14/30 天诊断",
        scanner="retention-diagnostics",
    ),
    ScanPoint(
        "Darwin updater 临时副本",
        (),
        "critical",
        "通过 DARWIN_USER_TEMP_DIR 只读发现 Qoder ShipIt 完整应用副本",
        scanner="darwin-temp-updater",
    ),
    ScanPoint(
        "已删除但仍打开的文件",
        (),
        "critical",
        "按卷报告 lsof 可见的 deleted-open 逻辑大小；只能退出应用或重启释放",
        default_selected=False,
        scanner="open-unlinked",
    ),
    ScanPoint(
        "系统日志",
        ("/Library/Logs",),
        "confirm",
        "按一级子项只读报告；清理需要特权帮助器",
        expand_children=True,
        requires_privilege=True,
    ),
    ScanPoint(
        "诊断报告",
        ("~/Library/Logs/DiagnosticReports",),
        expand_children=True,
        child_extensions=(".ips", ".crash", ".panic", ".diag", ".hang"),
    ),
    ScanPoint(
        "系统诊断报告",
        ("/Library/Logs/DiagnosticReports",),
        "confirm",
        "只读报告；清理需要特权帮助器",
        expand_children=True,
        child_extensions=(".ips", ".crash", ".panic", ".diag", ".hang"),
        requires_privilege=True,
    ),
    ScanPoint(
        "系统迁移残留",
        ("/Library/SystemMigration/History",),
        "confirm",
        expand_children=True,
        requires_privilege=True,
    ),
    ScanPoint(
        "Xcode DerivedData",
        ("~/Library/Developer/Xcode/DerivedData",),
        running_process_markers=("Xcode.app/Contents/MacOS/Xcode",),
        expand_children=True,
    ),
    ScanPoint(
        "Xcode 设备支持",
        ("~/Library/Developer/Xcode/iOS DeviceSupport",),
        "confirm",
        running_process_markers=("Xcode.app/Contents/MacOS/Xcode",),
        expand_children=True,
    ),
    ScanPoint(
        "Xcode 文档缓存",
        ("~/Library/Developer/Xcode/DocumentationCache",),
        running_process_markers=("Xcode.app/Contents/MacOS/Xcode",),
        expand_children=True,
    ),
    ScanPoint(
        "Xcode 设备日志",
        ("~/Library/Developer/Xcode/iOS Device Logs",),
        "confirm",
        running_process_markers=("Xcode.app/Contents/MacOS/Xcode",),
        expand_children=True,
    ),
    ScanPoint(
        "Xcode Archives",
        ("~/Library/Developer/Xcode/Archives",),
        "critical",
        "可能包含不可重建的发布归档，永不默认选择",
        requires_explicit_selection=True,
        running_process_markers=("Xcode.app/Contents/MacOS/Xcode",),
        expand_children=True,
    ),
    ScanPoint(
        "CoreSimulator 缓存",
        ("~/Library/Developer/CoreSimulator/Caches",),
        running_process_markers=("CoreSimulator", "Simulator.app"),
        expand_children=True,
    ),
    ScanPoint(
        "失效启动项",
        (
            "~/Library/LaunchAgents",
            "/Library/LaunchAgents",
            "/Library/LaunchDaemons",
        ),
        "confirm",
        "仅报告 Program 或 ProgramArguments[0] 可确认不存在的 launchd plist",
        scanner="broken-startup-items",
    ),
    ScanPoint(
        "下载与磁盘镜像", ("~/Downloads",), "critical",
        "用户文件仅分类审阅，不推断已不使用", scanner="downloads", default_selected=False,
    ),
    ScanPoint(
        "应用旧版本组件",
        ("/Applications/Google Chrome.app", "~/Applications/Google Chrome.app"),
        "critical", "核对 Chrome 当前版本与旧 framework；只读",
        scanner="chrome-versions", default_selected=False,
    ),
    ScanPoint(
        "通用二进制文件",
        ("/Applications", "/System/Applications", "~/Applications"),
        "critical", "只读报告 Mach-O 架构，不裁剪或修改应用",
        scanner="application-binaries", default_selected=False,
    ),
    ScanPoint(
        "应用语言包",
        ("/Applications", "/System/Applications", "~/Applications"),
        "critical",
        "按首选语言和开发语言保留；嵌套及混合本地化资源只读审计",
        scanner="application-languages",
    ),
]

# ── 域 C · 项目构建产物（项目内匹配的目录名）─────────────────────────
PROJECT_ARTIFACT_NAMES: tuple[str, ...] = (
    # JS/前端
    "node_modules", ".next", ".nuxt", ".output", ".turbo", ".vite",
    ".angular", ".astro", ".svelte-kit", ".parcel-cache",
    ".rollup.cache", ".swc", ".wireit", ".expo", ".docusaurus",
    # Python
    ".venv", "venv", ".eggs", ".mypy_cache", ".pytest_cache", ".pyre",
    ".pytype", ".ruff_cache", ".tox", ".nox", ".pdm-build", "__pycache__",
    "pycache",
    # Swift/iOS
    ".build", ".swiftpm", "DerivedData",
    # JVM/其它
    "target", ".gradle", ".kotlin", ".bloop", ".metals", ".stack-work",
    ".ccls-cache", ".cpcache", ".cxx",
    # Zig：仅在相邻 build.zig 为普通文件时识别。
    ".zig-cache", "zig-out",
    # Infra
    ".terraform", ".dart_tool",
    # CocoaPods / PHP / CMake 等公开 CLI 文档列出的依赖与构建目录
    "Pods", "vendor",
)

PROJECT_ARTIFACT_GLOBS: tuple[str, ...] = (
    "cmake-build-*",
)

# 容器同时保存源码/配置，只识别其明确的一级生成目录。
PROJECT_ARTIFACT_SUBDIRECTORIES: dict[str, tuple[str, ...]] = {
    ".vitepress": ("cache", "dist"),
}


def project_artifact_note(name: str) -> str:
    """解释已识别产物的清理后果；不参与候选发现、分级或选择。"""
    if name in {"node_modules", "Pods", "vendor"}:
        return "依赖目录；清理后可能需要重新安装或下载，取决于项目配置、网络和依赖源"
    if name in {".venv", "venv", ".tox", ".nox"}:
        return "环境目录；清理后需要重建，未记录在项目配置中的手工安装内容不保证恢复"
    if name in {".terraform", ".swiftpm", ".gradle"}:
        return "工具工作目录；可能需要重新初始化或下载依赖，清理前确认其中没有需要保留的配置或状态"
    if name in {".ccls-cache", ".metals", ".mypy_cache", ".pyre", ".pytype"}:
        return "索引或分析缓存；下次索引、类型检查可能变慢，需重新生成"
    if name in {".zig-cache", "zig-out"}:
        return "Zig 本地构建缓存或默认安装产物；重新生成依赖 build.zig、源码和工具链，不包含自定义输出位置"
    if name in {".pytest_cache", ".ruff_cache", "__pycache__", "pycache"}:
        return "检查或运行缓存；可能丢失上次检查记录，下次运行需要重新生成"
    return "构建或工具产物；下次构建可能变慢，重新生成取决于源码、工具链及依赖是否齐备"

PROJECT_MARKER_NAMES: tuple[str, ...] = (
    ".git",
    "package.json",
    "pyproject.toml",
    "Cargo.toml",
    "build.zig",
    "Package.swift",
    "Podfile",
    "go.mod",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "settings.gradle",
    "CMakeLists.txt",
    "composer.json",
    "pubspec.yaml",
    "meson.build",
)

PROJECT_MARKER_GLOBS: tuple[str, ...] = (
    "*.csproj",
    "*.fsproj",
    "*.vbproj",
)

# CleanMyMac CLI v1.0.0 `purge` 的公开默认扫描位置。
DEFAULT_PROJECT_ROOT_NAMES: tuple[str, ...] = (
    "Projects",
    "Code",
    "dev",
    "GitHub",
    "Workspace",
)

# ── 域 D · AI 工具数据 ─────────────────────────────────────────────
def _browser_cache_points(
    category: str, paths: tuple[str, ...], *, running_process_markers: tuple[str, ...],
) -> tuple[ScanPoint, ScanPoint]:
    """同一分类下把离线存储单列为须逐项核对的扫描点，保留相同的进程保护。"""
    storage = tuple(path for path in paths if path.endswith("/Service Worker/CacheStorage"))
    caches = tuple(path for path in paths if path not in storage)
    return (
        ScanPoint(category, storage, "confirm", "可能包含站点离线资源，请逐项核对。",
                  default_selected=False, requires_explicit_selection=True,
                  running_process_markers=running_process_markers),
        ScanPoint(category, caches, default_selected=False,
                  running_process_markers=running_process_markers),
    )


AI_TOOL_JUNK: list[ScanPoint] = [
    ScanPoint(
        "Claude 缓存",
        (
            "~/.claude/cache",
            "~/.claude/debug",
            "~/.claude/telemetry",
            "~/.claude/stats-cache.json",
            "~/.claude/mcp-needs-auth-cache.json",
            "~/.claude/plugins/install-counts-cache.json",
        ),
        default_selected=False,
        running_process_markers=("claude",),
    ),
    ScanPoint(
        "WorkBuddy 已观察结构",
        (), "critical", "expired 后缀、Worker 整组 traces 和 Electron 精确缓存；只读",
        scanner="workbuddy-storage", default_selected=False,
    ),
    ScanPoint(
        "Codex 缓存",
        (
            "~/.codex/cache/codex_apps_server_info",
            "~/.codex/cache/codex_apps_tools",
        ),
        default_selected=False,
        running_process_markers=("codex",),
    ),
    ScanPoint(
        "Codex Electron 缓存",
        tuple(
            f"~/Library/Application Support/Codex/{prefix}{name}"
            for prefix in (
                "", "Default/", "codex-browser-app/", "Partitions/codex-browser-app/",
                "Default/Partitions/codex-browser-app/",
            )
            for name in (
                "Cache", "Code Cache", "GPUCache", "DawnGraphiteCache",
                "DawnWebGPUCache", "GraphiteDawnCache",
            )
        ) + tuple(
            f"~/Library/Application Support/Codex/{name}"
            for name in ("GrShaderCache", "ShaderCache", "component_crx_cache", "extensions_crx_cache")
        ),
        "confirm",
        "仅识别精确缓存子目录；保留登录、历史、会话和组件数据，Service Worker 另作只读诊断",
        default_selected=False,
        running_process_markers=("ChatGPT.app", "Codex.app", "Codex Helper"),
    ),
    ScanPoint(
        "Codex 浏览器 CacheStorage 保留期",
        (), "critical", "仅报告精确浏览器分区的占用与年龄，不提供删除执行器",
        scanner="codex-browser-storage", default_selected=False,
    ),
    ScanPoint(
        "Codex SQLite 内部空闲页",
        (),
        "critical",
        "使用 immutable read-only PRAGMA 报告 freelist，不执行 VACUUM",
        default_selected=False,
        scanner="sqlite-freelist",
    ),
    ScanPoint(
        "Codex 临时结构与 Crashpad 配对",
        (),
        "critical",
        "Git 空骨架与已验证 marketplace 暂存可精确选择；Crashpad 配对只读",
        default_selected=False,
        scanner="codex-storage-artifacts",
    ),
    ScanPoint(
        "Codex 用户目录材料审阅",
        (), "critical", "一级元数据与有界配置引用；额外材料不等于垃圾",
        scanner="codex-home", default_selected=False,
    ),
    *_browser_cache_points(
        "Gemini 临时",
        (
            "~/.gemini/tmp",
            *(f"~/.gemini/antigravity-browser-profile/{path}" for path in (
                "Cache",
                "Code Cache",
                "GPUCache",
                "DawnGraphiteCache",
                "DawnWebGPUCache",
                "Service Worker/CacheStorage",
                "GraphiteDawnCache",
                "component_crx_cache",
                "extensions_crx_cache",
            )),
            # 已支持的独立 Chrome 数据根；公开 Chromium 契约中的 Default profile。
            *(f"~/.gemini/antigravity-browser-profile/Default/{path}" for path in (
                "Cache", "Code Cache", "GPUCache", "DawnGraphiteCache",
                "DawnWebGPUCache", "Service Worker/CacheStorage",
            )),
        ),
        running_process_markers=("gemini", "antigravity"),
    ),
    ScanPoint(
        "OpenCode",
        ("~/.cache/opencode", "~/.local/share/opencode/log"),
        default_selected=False,
        running_process_markers=("opencode",),
    ),
    ScanPoint(
        "Cursor agent",
        ("~/.local/share/cursor-agent",),
        "confirm",
        default_selected=False,
        running_process_markers=("Cursor.app", "cursor-agent"),
    ),
    *_browser_cache_points(
        "chrome-devtools-mcp",
        tuple(
            f"~/.cache/chrome-devtools-mcp/chrome-profile/{prefix}{path}"
            for prefix in ("", "Default/")
            for path in (
                "Cache", "Code Cache", "GPUCache", "DawnGraphiteCache",
                "DawnWebGPUCache", "Service Worker/CacheStorage",
                "GraphiteDawnCache", "component_crx_cache",
                "extensions_crx_cache",
            )
        ) + (
            # Chromium 120 公开定义的旧 WebGPU 磁盘缓存名。
            "~/.cache/chrome-devtools-mcp/chrome-profile/Default/DawnCache",
            # Gr shader 缓存属于用户数据根，不是 Default profile。
            "~/.cache/chrome-devtools-mcp/chrome-profile/GrShaderCache",
        ),
        running_process_markers=("chrome-devtools-mcp",),
    ),
]

# ── 域 F · 废纸篓 ──────────────────────────────────────────────────
TRASH: list[ScanPoint] = [
    ScanPoint("废纸篓", ("~/.Trash",), "confirm"),
]

DOMAINS: dict[str, list[ScanPoint]] = {
    "system": SYSTEM_JUNK,
    "developer": DEVELOPER_JUNK,
    "ai": AI_TOOL_JUNK,
    "trash": TRASH,
    # project 域走目录名匹配，单独处理
}

SAFETY_ORDER = {"safe": 0, "confirm": 1, "critical": 2}
