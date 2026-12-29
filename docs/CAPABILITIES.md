# CLI 能力与边界地图

[README](../README.md) · [功能预览](PREVIEW.md) ·
[架构](ARCHITECTURE.md) · [安全](../SECURITY.md) ·
[规格索引](../specs/_index.md) · [实现说明](../implementation/README.md)

本文把“材料里出现过的能力”和“当前 `openclean` CLI 承诺交付的能力”分开。内部组件或
Desktop 背景事实不会自动变成 CLI backlog；高风险能力可以有意保持只读或 fail-closed。
用户入口见 [README.md](../README.md)；本页是范围与验证的权威表。

> **两套命令面并存**：经典五域面（`scan`/`clean <category>`/`analyze`/`purge` + TUI）
> 与 **Agent Runtime**（`inspect`/`show`/`clean --run --finding`/`strategy`，当前内置
> `codex` 和 `workbuddy` pack）同时可用，共享同一套底层探测器、计量、保护闸与同卷 Trash 执行器。
> Agent Runtime 契约见 [specs/agent-runtime/](../specs/agent-runtime/_index.md)。

## 状态定义

| 状态 | 含义 |
|---|---|
| `available` | 当前代码可执行，并有自动化验证 |
| `read-only` | 可发现或报告，没有写路径 |
| `guarded-unavailable` | 命令面存在，但明确拒绝并返回非零退出码 |
| `external-prerequisite` | 仍需签名、正式服务或真实外部环境，不能只靠 Python 代码完成 |
| `not-implemented` | 规格中有背景或候选设计，但当前没有可调用实现 |
| `out-of-scope` | Desktop/后台能力，不属于当前 CLI 范围 |

`origin_kind` 仅用于解释来源范围：`public-cli`、`internal`、`desktop-background` 或
`project-extension`，不表示复用参考实现代码或私有数据。
这些既有标签不证明参考行为已逐条核实；内部名称与历史材料仅能提供研究线索。
规格重写后保留能力状态与标签，不把来源重新分类当成运行时能力变更。

## 用户能力矩阵

### 核心流程对照

对标版本为 CleanMyMac CLI v1.0.0 Public Beta。五项主入口及其用途依据该版本公开菜单；
OpenClean 的实现与验收要求见 [00](../specs/00-architecture.md)、
[02](../specs/02-scan-points.md)、[06](../specs/06-system-flow.md) 和本项目源码；
这些自有契约不替代参考产品细化功能的公开来源或同状态实验。
菜单只能证明入口及用途，不能证明扫描覆盖或清理效果等效；尚无同状态对比实验的部分保留待核实。

| 参考流程 | OpenClean 入口与实现 | 对齐状态及具体差距 | 自有增强与验证入口 |
|---|---|---|---|
| Clean：扫描、审阅并处理垃圾 | `clean [junk/dev/ai/trash]`；`engine.py`、`cleanup.py`、`tui.py` | 部分对齐：用户态流程可用，扫描点为保守子集，特权系统清理未实现；逐对象识别效果待核实 | 精确选择、运行应用/updater 保护、只读诊断；`test_cleanup_cli.py`、`test_cleanup.py`、`test_tui.py` |
| Purge：扫描并审阅开发产物 | `purge [path]`；项目发现、按项目分组、同卷 Trash | 部分对齐：公开产物字典可用；参考产品逐类型覆盖与默认选择差异待核实 | 年龄/嵌套/精确选择保护；`test_cleanup_cli.py` 和项目扫描测试；Docker 是另有真实环境前提的扩展 |
| Analyze：可视化存储占用 | `analyze [path]`；`analyzer.py`、`space_tui.py`、`navigator.py` | 部分对齐：空间浏览、排序与精确选择可用；完整参考交互及扫描效果待核实 | 按卷边界、云占位保护，不将占用视作可回收；`test_space_tui.py`、`test_analyze_cleanup.py` |
| Optimize：维护任务 | `optimize ram/purgeable`；CLI refusal | 执行能力未实现：命令可调用但返回 unavailable/exit 1，不算优化功能等效 | 原因透明，不以制造内存压力冒充优化；`test_optimize_cli.py` |
| Config：CLI 偏好 | `config`、`ignore`；`config.py`、`knowledge_base.py` | 部分对齐：配置与忽略生命周期可用；参考产品全部偏好项待核实 | 独立 JSON 规则与签名更新客户端；`test_config_cli.py`；正式发布 channel 未配置 |

“已对齐、部分对齐、未实现、有意不做”描述参考功能差距，不替换下表能力状态或 JSON 枚举。
Desktop 应用卸载、恶意软件扫描等有意不进入本 CLI 对齐范围。Cat 为原创彩蛋，不计入平替声明。
上述测试文件是验证入口，不是对当前工作区或真实环境已通过的声明。

以下是收紧预选规则之前的历史结果。Purge 的同状态只读对比使用 MacPaw CLI 1.0.0（10000.0.2607141452）。两个带
`package.json` 的项目各放置公开命令表列出的 12 类产物，每类含一个 12 KiB 普通文件。
8 天旧的一组，MacPaw 识别并预选 10 项，OpenClean 识别并预选 12 项。1 天新的一组，两者对
各自识别的项目均未预选。这个样本中只有 OpenClean 列出了字面目录 `pycache` 和 `vendor`。
这项对比覆盖发现与勾选，未测量删除结果。类型清单见 [官方命令说明](https://github.com/MacPaw/cleanmymac-cli/blob/599fd1cabeda2879ee2bc6ad6edfe4b0fb0d12aa/README.md#commands)。

预览时标出 ExFAT 上不能执行的同卷移动并取消预选。清空废纸篓和 Docker prune
使用各自的执行条件。真实镜像验收通过 `acceptance.yml` 的 `exfat` 套件运行。

| capability | command | status | boundary / exclusion |
|---|---|---|---|
| 五项主菜单 | 无参数 TTY | `available` | 方向键/Enter、More（命令速查/Cat）、Optimize 原因展示；子任务后暂停返回；初始化失败退回行式菜单；不附加 `--yes` |
| 扫描页交互 | clean/purge/analyze TTY | `available` | 统一扫描界面：任务状态（真实 started 反馈）、Space 暂停/继续（检查点确认）、Q 取消审阅 exit 0、Ctrl-C 130；模式契约见 [MODES.md](MODES.md) |
| 候选只读详情 | Clean/Purge TUI 的 `I` | `available` | 当前 Item 证据、长路径滚动、未知值与子集说明；不重新扫描、不改变选择；Clean 文本提供诊断摘要，JSON 不变 |
| Agent Runtime 探测 | `inspect <target>` | `available`（`codex`、`workbuddy`） | 只读探测，固化 Run/Finding 到本机 Run Store；未交付 target 返回 `pack_not_found`/exit 1 |
| Finding 审阅 | `show --run --finding` | `available` | 从 Run Store 读取完整证据；只读 |
| Finding 驱动清理 | `clean --run --finding` | `preview-only`（P0a） | 内置 Codex 7 条与 WorkBuddy 1 条策略均只读；P0b 结构匹配与生产审批未完成；见 [当前状态](AGENT_RUNTIME_STATUS.md) |
| 策略包查看/校验 | `strategy list/show/verify` | `available` | 只读；`codex`/`workbuddy` pack 随包分发，各自 hash 稳定 |
| 五域聚合扫描 | `scan` | `available` | `scan` 始终只读；扫描点是保守公开子集 |
| 分类清理 | `clean junk / dev / ai` | `available` | 默认预览；`--yes` 只执行当前已审阅选择 |
| Trash 审阅与清空 | `clean trash` | `available` | confirm，内容永久删除，根目录保留。全分类批选跳过，禁止与移动混选 |
| 项目产物清理 | `purge [path]` | `available` | 按工具标记和内容保护分级，普通项移到同卷 Trash，见[批选条件](../implementation/README.md#缓存保护与-purge) |
| 空间分析 | `analyze [path]` | `available` | 后台计量/暂停/取消、菜单范围选择、会话缓存、I 详情/E 问题、三态选择标记（`[ ]/[x]/[-]/随上级`）与全局/当前范围两层汇总、提交前复核；一级候选不跨文件系统，critical 精确选择；发行边界见 CHANGELOG |
| 空间变化（未发布） | Analyze 全屏 `R` 刷新、`V` 明细，行式 `r` | `read-only` | 同目录会话内比较已分配容量，单列卷可用空间变化、部分计量与未比较原因。见[实现说明](../implementation/README.md#同一会话内的空间变化)和 `test_analyze_changes.py` |
| 本机计量快照（未发布） | `analyze PATH --save-snapshot --yes`、`--compare ID`、`--list-snapshots`、`--diff BEFORE AFTER` | `available` | 显式保存，支持跨次对比和离线比较。无常驻监控、进程写入归因或新增清理动作。见[快照契约](../implementation/README.md#跨会话空间快照)和 `test_analyze_snapshots.py` |
| 精确参数选择 | `clean/purge --select` | `available` | 从空选择集开始；tier flag 只作风险 gate；拒绝 `--select + --all` |
| 文本/JSON/TUI 输出 | 全局 | `available` | 默认 JSON 保留精确路径；`--redact-paths` 生成不可 replay 的单文档 opaque refs；`--interactive` 显式进入 TUI，模式冲突在扫描前拒绝 |
| 用户 ignore | `ignore list / add / remove` | `available` | 写入用户 `0600` JSON；不内置私有规则 |
| CLI 配置 | `config` | `available` | analytics 仅是偏好；可保存/清除文件审阅根，整组替换，scan/clean 复用；当前没有遥测上传 |
| 签名托管知识库客户端 | `config --update-knowledge` | `external-prerequisite` | 客户端已完成；项目尚无正式 URL、公钥和发布流程 |
| Docker 容量与固定 prune | `scan/clean dev` | `external-prerequisite` | identifier 精确选择和 target binding 已完成；真实 daemon 验收待完成；Volumes 永远拒绝 |
| 失效启动项 | `scan/clean junk` | `available` | 仅可确认失效的用户项可执行；系统项需要 helper |
| ApplicationLanguages | `scan/clean junk` | `read-only` | 嵌套/混合本地化资源，开发语言未知单列；不修改签名 app |
| Mach-O 多架构识别 | `scan/clean junk` | `read-only` | slice 逻辑字节单列，未提供裁剪执行器 |
| Chrome 旧版本组件 | `scan/clean junk` | `read-only` | 应用、组件元数据与 Current 一致才判版本；不删除 |
| 下载与磁盘镜像 | `scan/clean junk` | `read-only` | 显式 scan --file-root > 保存范围 > 默认 Downloads；离线保存根报告不完整；未挂载不等于不使用 |
| 类型资源明细 | `scan/clean --details`、Clean TUI `F` | `read-only` | 同次架构文件、语言目录、下载/镜像明细；可翻页与查看详情，不改变选择、不重新扫描 |
| 扫描覆盖诊断 | JSON diagnostics | `read-only` | 访问失败原因未知时如实标记，不能据此推断未读取容量 |
| Time Machine 本地快照提示 | `analyze` | `read-only` | 只显示名称/数量；不宣称精确大小，不删除 |
| dataless/疑似占位保护 | 所有文件扫描/执行 | `available` | 不保证识别全部已 materialized cloud-synced 文件；真实 provider fixture 待验收 |
| 运行中应用缓存保护 | `scan/clean/purge/analyze` | `available` | 共享范围判定覆盖已知根、后代及包含对象的父项；运行中或所需进程状态未知时不可执行，执行前重新识别 |
| updater 版本状态保护 | `scan/clean/purge/analyze` | `available` | 新版/应用缺失/未知状态不可执行；同版/旧版仅限受支持根 critical 精确选择；扫描后新增暂存或版本变化也使旧选择失效 |
| WorkBuddy 两代 BundleMigration | `scan/clean junk` | `available` | 分别校验旧/新 bundle ID 的暂存 app 与 ZIP；待安装包、损坏 ZIP、安装缺失和版本冲突均阻断；不混用两代安装元数据 |
| Codex Electron 精确缓存 | `scan/clean ai` | `available` | 已知根与精确浏览器分区中的 Cache/Code Cache/GPU/Dawn、根级 shader/CRX 缓存；confirm、默认不选、运行保护及执行前复核 |
| Codex 浏览器 CacheStorage | `scan/clean ai` | `read-only` | 已知根与精确浏览器分区中的 Service Worker/CacheStorage，仅报告元数据与 retention；保留登录、历史、会话和组件数据 |
| Homebrew Cask 旧版本目录 | `scan/clean dev` | `available`（受限） | 回执、最新安装元数据、当前目录及 binary/manpage/completion 链接一致，历史入口的最终目标不再引用旧版时才允许 critical 精确清理；其它类型仅报告。无关 Homebrew 链接按实际目标判定。Analyze 同样保护 Caskroom 根、祖先和安装证据；句柄匹配包含候选自身的大小写别名。扫描内复用检查，执行前重查状态、进程与句柄，不调用 brew。专用真实验收与版本矩阵见 TODO |
| Go/Homebrew 环境缓存路径 | `scan/clean dev` | `available`（受限） | 跟随 GOCACHE/GOMODCACHE/HOMEBREW_CACHE，但仅限可信用户缓存根；要求精确选择，外置卷路径仍拒绝 |
| 按卷容量汇总 | JSON 扫描/预览 | `available` | 按运行时 device 分组系统盘与外置盘；非文件系统资源不归卷 |
| 递归大文件扫描 | `large [path]` | `read-only` | 表观大小阈值/排序、独立物理计量、top/预算、硬链接去重、忽略/云/跨卷边界；无访问日期推断、无清理执行器 |
| 日志/runtime/download 保留期 | `scan/clean junk` | `read-only` | WorkBuddy、Codex、Lark、Shadowrocket、TRAE、UURemote 的公开根；Codex 另按 `YYYY/MM/DD` 分区；不读取正文/包内容或批量删除 |
| WorkBuddy 个人经验结构 | `scan --domain ai` / `clean ai` / `inspect workbuddy` | `read-only` | expired 后缀、numeric Worker 整组年龄和精确 Electron 缓存；不触碰 binaries、插件、技能、会话历史；见 [经验依据](EXPERIENCE.md) |
| 浏览器 CacheStorage 保留期 | `scan/clean junk` | `read-only` | Chrome/Brave/Edge/Comet Default/Profile 根；不读取 origin、Cookies、Login Data、IndexedDB 或整个 Profile |
| SQLite freelist | `scan/clean ai` | `read-only` | immutable page/freelist/WAL/句柄；不 `VACUUM` 或删除数据库 |
| Codex Git 空骨架与升级暂存 | `scan/clean ai` | `available`（0.24.0a5 起） | Git 静置 24 小时；staging 静置 7 天且为空或与配置/正式安装内容一致；critical 精确选择、同卷 Trash、运行与句柄保护；执行前复核，父容器不可选 |
| 大批量精确选择 | `clean/purge --select-file FILE` | `available`（0.24.0a5 起） | 有界 JSON selector 数组，重扫后索引匹配；不附带默认项，任一无效目标拒绝，沿用风险授权/Trash/逐项复核 |
| Codex Crashpad 配对 | `scan/clean ai` | `read-only` | 仅报告无同名 dump 的 sidecar；保留配对 dump 与近期项 |
| Codex HOME 一级材料 | `scan/clean ai --details`、TUI F | `read-only`（0.24.0a5 起） | 元数据、备份/示例、profile、配置引用、额外材料与待确认归属；不递归目录，不读正文/凭据，不把名称、小体积或未发现引用当删除证据 |
| deleted-open 卷占用 | `scan/clean junk` | `read-only` | `lsof +L1` 字段模式、device/inode 去重和逻辑大小上限；路径只用于内存保护过滤，结果只显示进程名 |
| Darwin updater 临时副本 | `scan/clean junk` | `read-only` | getconf 动态根、Qoder ShipIt 版本状态；固定不可执行 |
| Darwin 临时/运行副本 | `scan/clean junk` | `read-only` | `T/X` 公开名称模式、7/14/30 天容量、进程/句柄；固定不可执行 |
| ZCode Bash 输出 | `scan --domain system` / `clean junk` | `read-only`（0.24.0a5 起） | 当前用户 Darwin 临时目录中的已知会话输出结构。按匹配日志计量，报告目录句柄 |
| RAM/purgeable 能力状态 | `optimize ram / purgeable` | `guarded-unavailable` | 没有已验证、安全、公开的等价执行接口 |
| 特权系统清理 | 候选只读可见 | `external-prerequisite` | 需 native host/helper、SMAppService、签名、entitlements、安装验收 |
| universal binary thinning | 无 | `not-implemented` | 当前不实现；修改签名/兼容性风险高 |
| Desktop GUI、菜单栏、后台 agent | 无 | `out-of-scope` | 当前产品只开发 CLI；curses TUI 属于 CLI |
| 应用卸载、恶意软件扫描等 Desktop 功能 | 无 | `out-of-scope` | 不属于当前公开 CLI 对齐目标 |

新增类型的计量与 JSON 边界见 [类型识别](RECOGNITION.md)。

## 实现与验证索引

| capability | origin_kind | implementation | validation |
|---|---|---|---|
| 主菜单与只读详情 | `project-extension` | `cli.py`、`tui.py` | `test_config_cli.py`、`test_tui.py`、`test_cleanup_cli.py`：调度/返回/终端失败、详情状态、诊断摘要与容量兼容 |
| WorkBuddy 经验结构 | `project-extension` | `workbuddy.py`、`storage_diagnostics.py`、`packs/workbuddy.json` | `test_workbuddy.py`：正反结构、整组年龄、边界/上限、经典扫描及 inspect→show→preview→拒绝执行 |
| Agent Runtime（P0 Codex 切片） | `project-extension` | `core/`、`strategies/`、`runtime/`、`actions/`、`packs/codex.json`、`cli.py` | `test_agent_*`：模型不变量、注册/hash、Run Store 权限/TTL、Item↔Finding 投影、inspect 编排、planner can_execute、Finding 驱动执行、命令面契约 |
| 五域聚合扫描 | `public-cli` | `cli.py`、`engine.py`、`scanpoints.py` | 单测 + `scan-all-domains` preview |
| 分类清理 | `public-cli` | `cleanup.py`、`tui.py` | 选择/执行单测 + 临时 Trash preview |
| Trash 审阅与清空 | `public-cli` | `macos.py`、`cleanup.py` | 两个合成 Trash 根的无扩面执行 preview |
| 项目产物清理 | `public-cli` | `engine.py`、`cleanup.py` | 项目发现/年龄/嵌套/执行测试 |
| 空间分析 | `public-cli` | `analyzer.py`、`filesystem.py`、`space_tui.py`、`navigator.py` | 单层排序、EINTR、device/filesystem 双边界、零 reclaimable、TUI/精确执行；`test_analyze_session.py` 与 `test_analyze_pty.py` 覆盖异步取消、缓存、选择变化和真实 PTY |
| 精确参数选择 | `project-extension` | `cleanup.py`、`cli.py` | no-collateral selection 单测 + preview |
| 文本/JSON/TUI 输出 | `public-cli` | `cli.py`、`redaction.py`、`tui.py`、`space_tui.py` | schema v2、opaque path refs、解析前错误、状态机及 SVG 资产测试 |
| 用户 ignore | `public-cli` | `knowledge_base.py` | lifecycle、权限、规范路径回执、原子写测试 |
| CLI 配置 | `public-cli` | `config.py` | analytics lifecycle/readback |
| 签名托管知识库客户端 | `project-extension` | `knowledge_update.py` | HTTPS/验签/跨进程防回滚/原子安装测试 |
| Docker 容量与固定 prune | `project-extension` | `docker.py` | parser/白名单/精确选择/CLI realpath-context-host-endpoint-Engine ID binding 隔离测试 |
| 失效启动项 | `internal` | `startup_items.py` | plist 解析、重判、用户态执行测试 |
| ApplicationLanguages | `internal` | `application_languages.py` | metadata/语言/签名风险测试 |
| Time Machine 本地快照提示 | `internal` | `macos.py`、`analyzer.py` | `tmutil` parser 与根卷分支测试 |
| dataless/疑似占位保护 | `project-extension` | `models.py`、扫描器、`cleanup.py` | `SF_DATALESS`、zero-block、禁止枚举/最终复核测试 |
| 运行中应用缓存保护 | `project-extension` | `application_ownership.py`、`cleanup_guards.py`、`engine.py`、`cleanup.py` | 跨入口/父子范围、进程探测失败、相似 sibling、新增保护对象和执行前复核测试 |
| updater 版本状态保护 | `project-extension` | `updater.py`、`cleanup_guards.py`、`engine.py`、`cleanup.py` | app/ZIP metadata、父子范围、缺失/损坏、新增暂存及执行前版本变化测试 |
| 按卷容量汇总 | `project-extension` | `cli.py`、`macos.py` | system/external device JSON 分组测试 + 实机 Trash readback |
| 日志/runtime/download 保留期诊断 | `project-extension` | `storage_diagnostics.py`、`processes.py` | 固定/动态根、mtime 桶、物理块、ignore、进程/句柄和不可执行测试 |
| 浏览器 CacheStorage 保留期 | `project-extension` | `storage_diagnostics.py` | 已知浏览器与 Default/Profile 发现、symlink 拒绝、运行态和不可执行测试 |
| SQLite freelist 诊断 | `project-extension` | `storage_diagnostics.py` | immutable URI、页统计、sidecar 不变和 malformed DB 测试 |
| Codex 临时结构与 Crashpad 配对 | `project-extension` | `codex_artifacts.py`、`storage_diagnostics.py` | `test_codex_artifacts.py`：精确候选、内容比较、scope 防绕过、变化复核、临时 Trash、两万目录与取消；原聚合和 Crashpad 继续只读 |
| deleted-open 卷占用 | `project-extension` | `processes.py`、`storage_diagnostics.py` | lsof 字段 parser、跨进程 FD 去重、按卷映射、未知 device 和不可执行测试 |
| Darwin updater 临时副本 | `project-extension` | `macos.py`、`updater.py`、`storage_diagnostics.py` | getconf、动态 root、版本状态和不可执行测试 |
| Darwin 临时/运行副本 | `project-extension` | `application_ownership.py`、`storage_diagnostics.py` | `T/X` 合成目录、未知名称排除、进程归属和不可执行测试 |
| RAM/purgeable 能力状态 | `public-cli` | `cli.py` | guard JSON/text/退出码测试 |
| 特权系统清理 | `internal` | 仅模型与 IPC 规格 | fail-closed 测试 |
| universal binary thinning | `internal` | 仅规格 | 无写路径 |
| Desktop GUI、菜单栏、后台 agent | `desktop-background` | 无 | 不适用 |
| 应用卸载、恶意软件扫描等 Desktop 功能 | `desktop-background` | 无 | 不适用 |

## 浏览器缓存补齐的公开依据

以下资料于 2026-09-09 只读核对；只借助公开目录契约独立实现，不复用参考软件代码或私人规则。

| 依据 | 可以支持的结论 |
|---|---|
| [Antigravity Separate Chrome Profile](https://antigravity.google/docs/ide/separate-chrome-profile) | 使用独立 Chrome profile，登录态跨运行保留；不能把整个 profile 当缓存 |
| [Chromium user data directory](https://github.com/chromium/chromium/blob/main/docs/user_data_dir.md) | profile 通常位于 Default；macOS 下不在 Library/Application Support 内的自定义 profile，其缓存目录与 profile 目录相同，适用于这里的两个已有根 |
| [Chrome DevTools MCP advanced usage](https://github.com/ChromeDevTools/chrome-devtools-mcp/blob/main/docs/advanced-usage.md#user-data-directory) | macOS 默认 chrome-profile 根及跨运行持久化语义；不据此遍历自定义或其它 channel 根 |
| [Chromium GPU cache types](https://github.com/chromium/chromium/blob/main/gpu/ipc/common/gpu_disk_cache_type.cc) / [120.0.6099.109](https://github.com/chromium/chromium/blob/120.0.6099.109/gpu/ipc/common/gpu_disk_cache_type.cc) | GPUCache、DawnWebGPUCache、DawnGraphiteCache 及旧名称 DawnCache 的公开用途 |
| [Chromium 120 browser client](https://github.com/chromium/chromium/blob/120.0.6099.109/chrome/browser/chrome_content_browser_client.cc) | GetGrShaderDiskCacheDirectory 将 GrShaderCache 放在用户数据根，而非 Default 下 |

当前源码补充 Antigravity Default 的六个已有类型缓存子目录，以及 chrome-devtools-mcp 的
Default/DawnCache、根级 GrShaderCache。未采纳来源线索中的 Default/GrShaderCache 层级，
也不新增 Cookies、Login Data、IndexedDB、会话、任意 Profile 或整个数据根扫描。
这些是既有根的精确兼容规则，不保证每个应用版本均生成这些目录；不存在时自然无候选。
`test_ai_browser_caches.py` 覆盖正反目录、进程/失败阻断、忽略、symlink、计量去重、
JSON 预览和临时 Trash 精确执行后保留未选数据；不将隔离测试包装成真实浏览器验收。

## Purge 与 Homebrew 保护

- `0.25.0` 的 `--activity-guard` 为经典项目产物附加工作树活动保护，默认关闭，详见
  [范围和上限](../implementation/README.md#项目活动保护)。[Codex 本地状态](https://github.com/openai/codex/tree/main/codex-rs/state)
  与 [Claude Code 登记示例](https://github.com/anthropics/claude-code/issues/87202) 只用于识别元数据格式，
  后者是公开问题记录，不是官方兼容承诺。`test_project_activity.py` 使用合成索引和临时 Git 工作树，
  不能代替用户设备上实际客户端版本、APFS 和同卷 Trash 的验证。
- Purge 的产物名称不再单独授予资格：内部 `.git`、部署密钥文件名、Git 索引跟踪内容均阻断；
  失败/超时/预算不足不视为阴性。检查允许边界内全部祖先仓库，字面 pathspec 尊重文件系统大小写
  能力；未知能力阻断。扫描根不得落入依赖或产物树，大小写别名不能绕过，扫描和执行前均复核。
- linked worktree 使用已有路径入口；主菜单 Codex 选择 HOME 下 worktrees，Claude 先输入项目根，
  选择项目内 `.claude/worktrees`，自定义位置用自定义目录入口；不扩大默认根。
  Zig 的 `.zig-cache`、`zig-out` 要求相邻普通 `build.zig`，不添加 Terragrunt 或通用 build/dist/bin 删除规则。
- Homebrew 运行状态、疑似在途下载和锁保护复用跨入口范围判定；未知进程状态阻断，锁不作为清理对象。
  只识别执行程序与解释器脚本位置，包含 Bash 执行 brew.sh 的自动更新阶段，任意参数提及 brew
  不是归属证明；可信环境路径仍需精确选择。Homebrew 大小写范围比较先查询文件系统能力并核对
  no-follow 身份；不因大小写别名跳过状态和在途保护，也不扩张成全路径小写化。

独立实现依据为 [Git ls-files](https://git-scm.com/docs/git-ls-files)、
[Git 环境变量](https://git-scm.com/docs/git#_environment_variables)、
[Zig Build System](https://ziglang.org/learn/build-system/) 和
[Homebrew manpage](https://docs.brew.sh/Manpage)。Claude 的项目内默认位置及可配置位置依据
[官方 Desktop 文档](https://code.claude.com/docs/en/desktop)；大小写能力使用 Darwin `pathconf(2)`
的 `_PC_CASE_SENSITIVE`，不由 `core.ignoreCase` 推断卷类型。Homebrew 启动形式与普通 API 缓存写入
依据 Homebrew `4bbad1d87619` 的公开 [bin/brew](https://github.com/Homebrew/brew/blob/4bbad1d8761976f8322bbefe3a482e8b83d299cc/bin/brew) 和
[update.sh](https://github.com/Homebrew/brew/blob/4bbad1d8761976f8322bbefe3a482e8b83d299cc/Library/Homebrew/cmd/update.sh) 的行为核实，
不复制其实现；API 文件名随上游版本变化，保护不限定某个 JSON 文件名。
Mole `1b6ac63` 的问题场景仅用作回归线索，
不复制其源码或翻译其执行器。`*-keypair.json`、`.incomplete`、`.lock` 采用保守的阻断命名规则，
不是新增删除字典，也不宣称覆盖所有密钥、锁或并发写入方式。

验证入口为 `test_project_content_guards.py`、`test_homebrew_guards.py` 和 `test_config_cli.py`；
只使用临时目录、合成数据和模拟进程。真实 Homebrew 并发（`brew update`/`brew fetch` 运行期阻断与
恢复、真实缓存在途文件）、特殊卷语义（case-sensitive APFS 的 Git 分支、ExFAT、外置卷 `.Trashes`
移动）、真实 Zig/Xcode 构建产物与 APFS Unicode 规范化精确选择均由 `acceptance.yml` 在一次性
macOS runner 上验收，结果以对应运行日志为准，不在文档复制历史结论。用户机器上的 Homebrew 及
worktree 清理验收仍未进行。文件系统预算为协作边界，不是每个系统调用的
硬超时；内容复查不提供同 UID 恶意竞态的原子隔离，也不证明剩余未命中内容都能重建。
具体实现契约见 implementation/README。


## 验证边界

大文件发现见 `test_large_files.py`，隔离预览及 wheel 安装验收也包含 `large`：递归阈值、
top 与预算区分、物理/逻辑计量、硬链接、保护/云/跨卷、部分失败/取消和 JSON 脱敏。
这些验证不把文件大小或 mtime 转为删除资格，也不证明能识别全部 File Provider 状态。

WorkBuddy 新 ID、Codex 精确缓存/CacheStorage 和 Go/Homebrew 环境路径的后续源码回归见
`test_cache_gap_regressions.py`：临时 app/ZIP 正反样本、父子保护、执行前版本/进程变化、
精确选择与未选数据保留、只读拒绝、symlink/ignore 和环境可信根限制。实机扫描仅证明
当前路径识别与保护状态，容量随应用运行变化，不代表新增缓存动作已做真实删除验收。

模式契约与统一扫描页的回归见 `test_display_mode.py`（模式矩阵、PTY/stdin 组合与冲突
前置）和 `test_scan_tui.py`（任务 started 状态、暂停/继续、取消收尾与过期输入清理）；
三态选择标记与两层汇总见 `test_space_tui.py` 与 `test_analyze_session.py`。

`0.24.0a3` 修复 Analyze 已枚举子项消失后仍报告完整成功的问题：返回 `path_disappeared`、
`complete=false` 和非零退出码，保留其它已测结果，普通可选扫描点缺失仍正常跳过。
应用保护范围改用路径组件比较以减少重复解析，保留父子边界、相似名称排除与实时探测；
清理文本/TUI 区分永久删除操作与实际空间净增量。回归见 `test_analyzer.py`、
`test_cleanup_guards.py`、`test_cleanup_cli.py` 和 `test_tui.py`。

`0.24.0a3` 修复 Purge 将 `.vitepress` 整根误列为产物的问题，仅识别一级 `cache`、`dist`；
所有文件系统清理入口共享应用/updater 范围保护，父目录/子目录、Analyze 和环境变量入口
不能绕过；批量预检及逐项执行重新识别扫描后新增的保护对象和暂存状态。同路径合并保留
阻断、版本证据及确认要求；修复跨扫描点/顶层文件硬链接重复计量，保留各路径候选。
非 UTF-8 规则及深层 JSON 规则/配置返回可解析的 `rules_error`/`config_error` 与 exit 2。
回归见 `test_project_purge.py`、`test_process_protection.py`、`test_updater.py`、
`test_file_sizing.py`、`test_rules_store.py`、`test_cleanup_guards.py`、`test_json_errors.py`，
均使用临时夹具；不表示真实用户清理或新发行版已验收。

`0.24.0a3` 为通用用户缓存/Darwin 缓存补充精确 bundle ID 的动态归属，保留静态规则，
验证后的应用路径复用现有运行状态和执行前复核链。未知归属不等于无应用；完整卸载残留判断、
通用 helper 关系解析、安装迁移追踪均未实现。见 `test_application_ownership.py`。
Purge 已细化清理后果说明，年龄仍为产物年龄，不是项目活跃度；未改变候选与选择。

本地 `make check` 仅做语法和 CLI 启动检查，修改相关逻辑时补充定向测试。
GitHub Actions 的 `make ci-check` 运行 lint、完整 unittest 和 `TemporaryDirectory` 隔离
预览，再单独构建、审计归档和验证安装。以 exact-head 结果证明相应逻辑、归档和合成写路径，
不能替代以下验收：

- 真实 iCloud Drive/第三方 File Provider 的 dataless 状态保持；
- 用户明确授权的 Docker 测试 daemon before/after；
- native XPC helper 的签名、安装、升级与回滚；
- 项目自有托管知识库服务、公钥和灾备流程；
- 不同 macOS/Python 版本的兼容矩阵。

这些外部边界不会在 preview 中伪造为成功。对应状态和原因会继续以结构化
`guarded-unavailable` 或 `external-prerequisite` 展示。
