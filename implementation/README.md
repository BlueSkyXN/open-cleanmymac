# implementation

[仓库 README](../README.md) · [能力地图](../docs/CAPABILITIES.md) ·
[功能预览](../docs/PREVIEW.md) · [架构](../docs/ARCHITECTURE.md) ·
[安全](../SECURITY.md) · [规格索引](../specs/_index.md)

`openclean` 的 Python 实现层。运行时只使用标准库，要求 macOS 和 Python 3.11+；
CI 配置为 macOS 15 / 26 双版本、Python 3.11；通过情况以对应提交的 Actions 为准。
许可证为随包 [GPL-3.0](LICENSE)。用户安装与安全默认见
[仓库 README](../README.md)；本页只记录 CLI、JSON、选择和规则契约。

## 安装与入口

```bash
python3 -m venv .venv
.venv/bin/python -m pip install ./implementation
.venv/bin/openclean --version
.venv/bin/python -m openclean --help
```

源码 checkout 也可直接运行：

```bash
cd implementation
PYTHONPATH=. python3 -m openclean --version
PYTHONPATH=. python3 openclean_cli.py --version
```

`openclean_cli.py` 是 checkout/sdist 便捷入口；wheel 的正式入口是 console script 和
`python -m openclean`。低于 Python 3.11 时 help/version 仍可读，业务命令返回
`unsupported_python`。

## 命令面

当前源码新增只读应用架构、Chrome 旧组件、嵌套语言资源和下载/镜像审阅，具体输出契约见
[类型识别](../docs/RECOGNITION.md)。`scan --file-root PATH` 可重复使用，覆盖保存范围或 Downloads
默认文件审阅根，要求扫描域包含 `system`；不改变缓存/应用根和清理权限。
JSON schema v2 的可选 `diagnostics` 提供专项证据；严格字段白名单消费者需允许该扩展。
`config --file-root PATH` 保存整组文件审阅根，`--clear-file-roots` 恢复默认；`scan` 的
system 域和经典 `clean junk/clean` 复用它。配置读写可用 `--config-path FILE` 隔离。
旧配置无需迁移；旧版严格读取器不能读取新 `file_roots` 字段，降级前清除或隔离配置。
`file_review_scope` 说明来源和请求根；离线保存根给出不完整结果，不静默回退。
新只读子集项计量单列，`potential_bytes=0` 不表示实际占用为零；查看 `resource_total_bytes`
和专项字段。Item/Run 持久化字段集合没有扩展。

以下示例默认只读：

```bash
openclean scan
openclean scan --domain developer --domain ai --json
openclean scan --domain project --project-root ~/Code
openclean clean                         # 四类候选预览
openclean clean dev --no-interactive
openclean purge ~/Projects --no-interactive
openclean analyze ~ --top 20 --no-interactive
openclean large ~/Downloads --min-size 100MiB --top 50 --json
openclean ignore list --json
openclean config --json
openclean optimize ram --json           # 预期 unavailable，退出 1
openclean cat
```

写操作示例仅用于说明契约，不应在未审阅候选时直接运行：

```text
openclean clean dev --yes
openclean clean trash --select EXACT_TRASH_ROOT --include-confirm --yes
openclean purge PATH --yes
openclean analyze PATH --select EXACT_CHILD --yes --no-interactive
openclean ignore add PATH
openclean config --analytics off
openclean config --update-knowledge HTTPS_URL --knowledge-public-key publisher-public.pem
```

前四条会修改文件；清空 Trash 和 Docker prune 是永久操作。验证写路径应运行
`make preview`。

## 批量精确选择清单

`clean` 和 `purge` 支持 `--select-file FILE`，读取 UTF-8 JSON 字符串数组，例如：

```json
["/absolute/path/from-scan/one", "/absolute/path/from-scan/two"]
```

路径或资源 identifier 从当前扫描结果中选取。清单最多 50000 项、8 MiB，每项最多 4096 字符，
重复项去重；空清单、非字符串、NUL、读取变化或格式错误在扫描前返回 exit 2。
清单文件须为普通文件，文件本身不能是 symlink。路径按 `--select` 的词法规范化匹配，
不展开 glob。与 `--select`、`--all`、`--force`、显式交互或 Agent Run/Finding 模式互斥。

```bash
openclean clean ai --select-file targets.json --include-critical --json
# 在已授权的范围内执行上面审阅的目标：
openclean clean ai --select-file targets.json --include-critical --yes --json
```

该入口从空选择集开始，默认预选和同等级其他候选不附带进入；confirm/critical 仍需对应 flag。
每次命令重新扫描并用索引匹配整个清单；任一目标未发现、歧义或不可执行，整份选择拒绝。
清单只保存 selector，前次预览的 inode 没有跨命令冻结；本次选出的 Item 携带当前身份，
进入既有整批预检和逐项复核。普通文件沿用同卷 Trash，清单不会生成父目录删除动作。

批量执行基准：`PYTHONPATH=. python3 scripts/benchmark_codex_cleanup.py --entries 100 1000`。
它只操作 TemporaryDirectory，真实执行同卷 Trash；进程/句柄是合成空闲快照，无 ps/lsof
子进程。输出分别记录扫描、选择、执行耗时及探测调用数，不能作为真实进程探测延迟的测量。

## 缓存保护与 Purge

通用用户缓存与 Darwin 用户缓存先使用静态进程归属；未命中的一级 bundle-ID 型子目录
通过系统 `mdfind -0` 查询，再核对实际 `.app/Contents/Info.plist` 的 `CFBundleIdentifier`，
并在 `/Applications`、`/System/Applications`、`~/Applications` 的一级应用中补查。
不推断 helper 后缀，不依赖更新器版本字段，不将查不到应用解释为卸载残留。
依据为 macOS `mdfind(1)` 的公开元数据查询接口及公开的 CFBundleIdentifier / bundle 结构。

同次扫描共享查询缓存：最多 8 个 ID，每次 Spotlight 超时不超过 0.5 秒，累计处理预算 4 秒；
标准安装目录最多检查 512 个一级条目，单次 Spotlight 最多处理 32 个结果。
预算在查询和条目之间检查，不是所有文件系统 I/O 的硬超时。拒绝符号链接和云占位元数据；
同 ID 多个已验证安装位置合并保护，不任意选一个。查询失败、未找到和预算不足在 note 中区分，
保留未知候选原有可执行性及不默认预选的行为，不表示已证明安全。
应用路径标记沿用 `running_process_markers`，执行前按当前进程复核；应用移动或重装后应重新扫描。
`--redact-paths` 隐藏路径型标记，普通进程名不变。

Purge 的 `note` 区分依赖重装、环境重建、索引和构建后果；恢复取决于项目配置、源码、工具链
和依赖源。`age_days` / 默认预选依据产物及其内容的最新 mtime，不评估整个项目是否活跃。
以下候选需有对应证据才参与按年龄预选和批选。证据不足时仍显示占用和原因，要求逐项选择
与 `confirm` 授权。检查失败、命中保护或含受保护状态文件时不可执行。

| 产物 | 参与批选的条件 |
|---|---|
| `node_modules` | 相邻 `package.json` 或目录中的 `.package-lock.json`、`.modules.yaml`、`.yarn-integrity` 之一 |
| `vendor` | 相邻 `go.mod` 与内部 `modules.txt`，或相邻 `composer.json` 与内部 `composer/installed.json` |
| `target` | 相邻 `Cargo.toml`、`pom.xml` 或 `build.sbt` |
| `.venv`、`venv` | 内部 `pyvenv.cfg` |
| `Pods` | 相邻 `Podfile` 与内部 `Manifest.lock` |
| `.build`、`DerivedData` | 相邻 `Package.swift`，或 DerivedData 内部有 `info.plist` |
| `cmake-build-*` | 内部 `CMakeCache.txt` |
| `pycache`、`__pycache__` | 只含普通 `.pyc` 文件 |

标记按普通文件核对，不运行工具或尝试重建。`.terraform`、`.swiftpm`、`.gradle` 整根须逐项确认。
候选中的 `.terraform` 目录下若有 `*.tfstate` 或 `*.tfstate.backup`，即使该目录嵌在上级产物内，整项也会阻断。

后续内容保护会检查产物内部 `.git`（目录或文件）、`*-keypair.json` 文件名及所属仓库索引。
Git 跟踪包含仅 staged 的内容；检查允许边界内的每个祖先仓库，不能因最近仓库索引未命中便停止。
linked worktree 支持 `.git` 定位文件。使用 Darwin `pathconf(_PC_CASE_SENSITIVE)` 查询路径组件所在
文件系统：全程大小写敏感时使用 `top,literal`，存在不敏感组件时加入 `icase`；不能仅依赖 Git
`core.ignoreCase`。查询失败/未知则阻断，不创建探测文件；不继承会禁用 pathspec magic 的
`GIT_LITERAL_PATHSPECS`。路径中的方括号等字符仍按字面处理。
Git 查询隔离环境配置并关闭 fsmonitor、可选锁与 hooks，不执行构建、不读取密钥正文，输出只需
确认是否存在跟踪项。每个候选的内容检查最多 200000 次路径/条目检查和 5 秒活动时间；暂停时间
不计入预算，文件系统 I/O 不是硬超时；Git 子进程结束前仅可显示“暂停已请求”，不假报已暂停。
检查失败以 `project_content_check_failed` 标记不完整；阻断原因进入现有 `action_block_reason` 和
`note`，不新增 JSON schema。确认受保护但检查完整的候选可只读展示；批量参数不能重新选中。

显式项目根位于产物/依赖目录或 `.git` 内时返回 `unsafe_project_search_root`，不深入包内识别项目。
扫描根限制按各祖先目录所属文件系统的大小写语义匹配产物精确名、glob 和限定子目录；
不敏感卷上的 `NODE_MODULES/pkg`、`.VITEPRESS/DIST` 不能绕过，敏感卷的不同名称不一律封禁。
查询前沿用 ignore/protect、云占位和 no-follow 保护；查询失败返回阻断，不调用 resolve 跟随链接。
正常无 Git 项目不要求 Git；有 `.git` 但 Git 不可用、索引损坏或定位不可信时保留产物。
执行前复用同一检查，整批预检失败保持 all-or-nothing，开始执行后的新阻断如实报告部分结果。
此内容策略仅针对 project/Purge 候选，不扩张成 Analyze 的全局 Git 禁删规则。

Zig 仅识别相邻普通 `build.zig` 对应的 `.zig-cache`、`zig-out`，执行前复核标记；不跟随 `-p` 或
`--cache-dir` 自定义位置。主菜单 Purge 增加默认根、Codex/Claude worktree、自定义目录选项，
均不自动加 `--yes`；Codex 定位 `~/.codex/worktrees`，Claude 先输入项目根再定位其 `.claude/worktrees`，
不查询或假设 HOME 下的 Claude worktree。自定义 worktree 位置通过自定义目录入口选择，缺失不创建。
显式 `purge [path]` 与默认五个根保持不变。

### 项目活动保护

经典 `purge` 和包含 `project` 域的 `scan` 可显式指定 `--activity-guard codex|claude|both`。
默认关闭，不为活动判定读取索引。主菜单的工作树快捷入口只选择目录，不隐式开启此选项。
活动是额外的保护证据，不是删除资格；原有 Git、忽略规则、内容、占位、进程、同卷等约束继续生效。

| 来源 | 只读边界 | 命中条件 |
|---|---|---|
| `codex` | `~/.codex/state_5.sqlite` 的 `threads` 普通表，仅读 `cwd` 与现有的 `updated_at`（秒）、`updated_at_ms`、`recency_at_ms`（毫秒） | 最新有效时间在近 30 天内，含边界；不以会话创建日或标题判断 |
| `claude` | `~/.claude/sessions/<数字>.json` 只解析小型会话登记文件，匹配字段仅为 `cwd` | 有匹配登记即保护，可能有过期登记，不代表进程仍在运行，也不是 30 天历史 |
| `both` | 同时检查以上两处 | 任一命中即保护；任一不可核实也不允许移动 |

以最近的 `.git` 目录或文件所处目录为工作树根，非 Git 项目用项目根。仅核实该根及其子目录的
活动记录，按设备、inode 和属主复核，嵌套仓库与 linked worktree 分开。不会按同名文件夹、
同一远程仓库或路径前缀关联，不访问其它项目的离线卷。路径被搬迁或替换后，不能据旧记录证明闲置。

不读取终端历史、会话正文或凭据，不写回索引，不上传或另存活动记录。Codex 最多检查 50,000 行、
8 MiB 目录名，使用只读 immutable 连接，要求支持 `PRAGMA table_list`。为避免遗漏最近更新，
发现非空 WAL/回滚日志就停止，不执行 checkpoint。Claude 登记目录至多检查 128 个条目，
每个登记文件至多 64 KiB。来源格式属于版本相关的本地实现，不是客户端提供的稳定 API。
索引缺失、格式不支持、自定义配置根、路径或身份不可靠、超限时，报告
`project_activity_unavailable`、`complete=false`，保留相关产物。不要为通过检查而删除日志或登记。

启用后项目产物一律不预选、不批选（含 `--all`、`--force`）。没有匹配证据不代表闲置；
原本可执行的目标至少需要 `--select` 精确选择及 `--include-confirm` 确认，写入仍需 `--yes`。
TUI 允许手动逐项勾选。下一次命令需要显式保留同一选项；保护不会写入配置、
`--select-file` 或 Run。扫描时说明已核对的工具标记，如 `package.json`。执行前按批次和移动前复查
活动、工作树身份及工具标记；标记变化须重新审阅。复查与文件系统移动不是原子事务。

### Homebrew 与其它缓存保护

Homebrew 保护覆盖默认及可信 `HOMEBREW_CACHE` 根、子项和父项，识别 brew/brew.rb/brew.sh 执行程序以及
shell/Ruby 的脚本位置，覆盖 `/bin/bash -p …/Homebrew/brew.sh` 自动更新期间普通 API 缓存的写入，
不依赖在途后缀才能识别活动。有限解析 env 和 shell `-c` 的启动命令；不把任意参数中的 brew、查看文档、
编辑脚本、克隆仓库或 `/opt/homebrew/bin/python` 当作 Homebrew 活动。进程未知、在途 `.incomplete`、
`.lock` 和 `locks` 目录均阻断；不会删除锁或凭年龄判断陈旧。默认两个 Homebrew prefix 及显式
`HOMEBREW_PREFIX` 的 `var/homebrew/locks` 范围只保护、不作为新增扫描点。内容检查失败通过
`cleanup_guard_check_failed` 报告不完整，扫描与执行均重判；环境变化不丢弃已识别候选的归属标记。
Homebrew 的缓存/锁归属按组件比较：可能的大小写别名先查询父目录大小写能力，再以 no-follow
probe 核对同一 device/inode/owner，不全局 casefold 或 resolve；身份不同、敏感卷路径保持分离，
查询未知或链接/云占位/保护规则命中则阻断。锁和在途名称同样遵守所在文件系统的大小写语义。
不改变输出路径、默认扫描根、环境路径原有授权范围或其它软件的归属推断。
实际 Homebrew 下载/安装并发验收仍未完成；测试使用模拟进程与临时缓存，不调用真实 brew。

Homebrew Cask 旧版本目录使用 `homebrew-caskroom` 专用范围。默认 Caskroom 根之外，只接受
绝对 `HOMEBREW_PREFIX`。存在多个顶层版本目录时，核对 `.metadata/INSTALL_RECEIPT.json`
的 `source.version`、最新 `.metadata/<version>/<timestamp>/Casks/<token>.json|internal.json|rb`、当前版本
目录及安装入口；证据一致且目录版本严格更低时，才成为 developer 域 critical 可执行候选。
需要 `--select <精确路径> --include-critical`，执行还需 `--yes`；同版、更高版本、带后缀或
不可比较的版本、元数据缺失或矛盾均保持阻断。

安装入口来自已安装 JSON 的 `artifacts` 或回执 `uninstall_artifacts`，当前只支持 binary、
manpage、bash/zsh/fish/pwsh completion：每个目标必须是直接指向当前版本普通文件的链接，
相对目标按 Homebrew prefix 中对应目录定位，绝对 target 按记录核对。源路径不允许绝对路径或
`..`，支持已安装 JSON 的 `url_specs.only_path`。manpage 按章节目录定位，completion 按各 shell
命名规则定位；这两类当前只接受默认目标名称。生成式补全只核对当前源文件和独立普通输出文件，
不执行生成命令；`zap` 是卸载声明，不读取其目标也不把它当安装证据。app/pkg、脚本钩子、
缺少安装链接及未知结构仅报告。旧 Ruby 定义只核对文件路径，不执行或解析 Ruby；入口由回执提供。
当前声明的安装入口逐组件验证：中间组件必须是已验证的真实目录，含 `..` 的目标只在无符号链接
组件时逐层回退解析，穿过符号链接的回退拒绝。除声明的入口外，
prefix 已知链接目录会有界递归枚举，覆盖 manpage 章节目录和嵌套 binary，枚举不跟随链接。
残留入口的归属检查逐组件展开中间及末级链接，先核实链接目标再处理 `..`，兼容正常的
Homebrew `opt` 链接；每个链接经 no-follow 身份核验和保护检查。核实为其它软件或已经失效的入口
不阻断当前软件的清理；指向本 token 旧版、循环、超出跳数、路径变化或命中保护规则时阻断。
这项只读检查也覆盖先指向 prefix 外、再转回旧版文件的链接链；安装记录及清理目标继续拒绝链接组件。
无法核实时，阻断原因包含入口及失败组件路径，便于定位具体对象。
同时读取已有历史 JSON 定义，核对其记录的自定义目标（包括 prefix 外的绝对 binary target）；
已移除的历史入口允许通过，仍引用本 token 非当前版本的入口阻断。历史 Ruby 定义或未知安装
类型缺少可核实的入口记录时保持只读。链接归属按文件系统语义及对象身份核对大小写别名；
指向其它 token 的链接由目标 token 自己的扫描判定。Caskroom 扫描器与共享 guards 在同次
`scan/clean/analyze` 扫描内复用安装检查、prefix 枚举、目标解析及打开句柄快照，失败结论也复用。
链接归属检查复用共同祖先的元数据，并在整批解析后按祖先优先顺序复核对象身份、链接及文件修改时间；
共享祖先目录中无关条目的增减不改变当前链接的归属判定。
大量手册别名共享目录时无需重复消耗检查预算。
prefix 枚举、安装元数据核对和计量后的身份复核分别使用有界检查，前一阶段的耗时不占用后一阶段的预算。
全局 prefix 检查使用 20 秒时限，单个 token 元数据和身份复核各使用默认 5 秒时限；条目数及链接跳数仍受限。
新扫描和执行复核重新读取；预算超限、路径变化或保护范围无法读取时拒绝放行。

Caskroom 子路径按 token/版本 槽位重判，覆盖 Analyze 的父目录、当前版本子目录和任意入口：
当前版本不可清理，brew 运行或句柄检测失败拒绝执行；选中槽位存在打开句柄时阻断，
句柄匹配按组件核对大小写别名，包括候选文件或目录自身（dev/inode 相同才视为同一对象）。
token 根本身聚合全部版本与安装证据、`.metadata` 等安装证据目录均不可清理。Caskroom 根及包含已存在 Caskroom 的
祖先目录同样不可整体清理；不存在的根和名称相似的 sibling 不扩大保护范围。

扫描与执行前均对安装证据及祖先执行 no-follow、ignore/protect、云占位、属主和文件系统检查，
JSON 有大小上限，元数据检查有项数与时间预算，候选目录计量在检查点响应取消。执行时重新发现根、
复核 token/版本身份和版本四元组，重新获取进程及打开句柄快照；相关状态未知或打开句柄存在时
拒绝执行。通过后只移动精确旧版本目录到同卷 Trash，保留 token、`.metadata` 和当前安装入口，
不调用 brew。已安装定义支持 `.json`、`.internal.json` 与 `.rb`。用户显式忽略整个 Caskroom
根时静默跳过，不报告为文件系统故障。这是 OpenClean 的受限识别规则，不等同于 Homebrew
cleanup；专用 `acceptance.yml` 的 `caskroom` 套件使用本地自有 tap 验证真实安装、升级、失败
回滚、brew/lsof 并发保护及合成旧版本残留的清理，仅在一次性 GitHub macOS runner 上运行。
已编写的验收脚本不作为验收通过记录，结果以对应提交的运行日志为准。

### AI 浏览器缓存路径补齐

Codex 的 `~/Library/Application Support/Codex` 根、`Default`、`codex-browser-app`、
`Partitions/codex-browser-app` 和 `Default/Partitions/codex-browser-app` 仅识别精确
Cache/Code Cache/GPU/Dawn 缓存；根级另含 shader 和 CRX 下载缓存。它们为 confirm、
默认不选，运行中或进程检测失败不可执行，移动前再次核对进程。Cookies、History、
IndexedDB、Local Storage、会话、WidevineCdm、WasmTtsEngine 和整个 profile 不作为缓存候选。
上述精确根的 `Service Worker/CacheStorage` 复用 retention 诊断，归入 AI 域；即使应用已退出，
仍固定 `actionable=false`，不提供删除执行器。未识别的分区与近似目录名不自动扩面。

WorkBuddy 的 `com.workbuddy.workbuddy.BundleMigration` 与
`com.tencent.workbuddy.mac.BundleMigration` 各自校验对应 bundle ID 的 app/ZIP 元数据，
复用 staged/installed 版本状态机及执行前复核；两代 ID 不自动互相替代。
多个安装副本版本冲突继续报 `version_unknown`，不按最高版本或应用名称猜测目标。

已有 Antigravity 数据根增加 Default 下的 Cache、Code Cache、GPUCache、DawnGraphiteCache、
DawnWebGPUCache、Service Worker/CacheStorage；已有 chrome-devtools-mcp 数据根增加
Default/DawnCache（旧版名称）和根级 GrShaderCache。仅匹配精确路径，不新增 Profile *、
自定义根、Cookies、Login Data、IndexedDB、会话或整个 profile 扫描；根级旧规则保留。
进程快照同时能识别包含数据根名称的 Chrome 启动参数，因此 Agent 退出而 Chrome 仍运行时
继续阻断；进程探测失败也阻断。AI 候选仍不默认选，清理需要既有显式授权和执行前复核。
依据与版本见 [能力地图](../docs/CAPABILITIES.md#浏览器缓存补齐的公开依据)。

## Agent Runtime 命令面（附加）

当前版本内置 Codex 的 7 条策略及 WorkBuddy 的 1 条结构策略，均为 active/report_only，支持探测、
持久化展示和计划预览，不启用生产清理动作。与经典命令和 TUI 并存。

```bash
openclean inspect codex --json
openclean inspect workbuddy --json
openclean inspect all --json
openclean show --run RUN_ID --finding FINDING_ID --json
openclean clean --run RUN_ID --finding FINDING_ID --json   # 仅预览
openclean strategy list --json
openclean strategy verify --json
```

`inspect` 不修改候选，但写入本机 Run Store。未安装 pack 返回 `pack_not_found` / exit 1。
内置包的 `clean --run ... --yes` 返回 blocked / exit 1，不能绕过不可动作原因。
WorkBuddy 经典 AI 域与该包共用 expired/Worker/Electron 只读 detector，经验依据见
[EXPERIENCE.md](../docs/EXPERIENCE.md)。不要求经典可执行功能先迁入 Pack；Agent 授权内的经典调用见
[AI_USAGE.md](../docs/AI_USAGE.md)。

Run bundle schema 2 包含 HOME、策略版本和完整 Finding 清单；单文件 8 MiB、总计 64 MiB、
最多 64 Run，最早写入优先淘汰，最长 TTL 24h。旧格式/过期/损坏数据需重新 inspect，绝不自动重扫。
`--home` 同时控制 locator 展开、日志分区、默认规则和默认 Store；外部 pack 与自定义 Store 只作预览。
`--ignore` 与规则会在 Agent 探测和执行前重新应用。

CLI envelope 为 schema 2，计划数组仅为 `plan.plan_items[]`。混合阻止批次返回
`executed=false`、`complete=false`、逐项 `blocked/not_run`，不把空报告当成功。
执行前计划检查与实时检查分开；不保证多个文件移动具有事务回滚。
脱敏输出的 Run/Finding ID 不可回放。

详细契约、错误与仍未实现的能力见 [Agent Runtime 当前状态](../docs/AGENT_RUNTIME_STATUS.md)；
已有对象、接口与执行契约见 [specs/agent-runtime/](../specs/agent-runtime/_index.md)；
全量迁移与退役经典能力的旧路线已撤销，未批准扩展不作为当前开发任务。

## 大文件扫描

`large [path]` 递归扫描指定目录，省略路径时使用家目录。它与一级目录 `analyze`、垃圾
分类 `scan` 并存，包含所选范围内应用/缓存中的普通文件，不能把命中视为垃圾。

- `--min-size` 默认 `100MiB`，支持正字节数、十进制 KB/MB/GB/TB 和二进制 KiB/MiB/GiB/TiB，
  如 `1.5GiB`。按表观大小筛选和降序排列，实际分配块独立报告。
- `--top` 默认 50，0 显示全部；`--max-entries` 默认 200000，限制检查的文件/目录项总数。
- 复用 `--ignore`、`--rules`、`--json`、`--redact-paths`。跳过符号链接、云占位、保护路径、
  特殊文件及其它设备/文件系统。硬链接只保留一个已发现路径、容量只累计一次。
- `latest_mtime` / `age_days` 是修改时间和距今天数，不是最后访问/使用时间；本版不接入
  Spotlight，也不提供旧文件年龄过滤或文件删除参数。

JSON schema v2 新增 `command=large`，已有命令格式不变。`items` 复用文件元数据投影；
`size_basis=logical`、`min_size_bytes` 说明筛选口径，`logical_bytes` / `allocated_bytes`
是全部已匹配文件合计，`matched_file_count` / `returned_file_count` 区分发现和显示数量。
`truncated` 仅表示 top 截断；扫描预算耗尽、权限或元数据错误令 `complete=false` 并返回 1，
同时保留部分结果和 issues。取消返回 130。参数/根路径/规则无效返回 2。
`skipped` 明示忽略、读取失败、链接、云占位、跨文件系统、重复硬链接和特殊文件数量；
`complete=true` 只表示完成上述边界内的遍历。所有项 `actionable=false`、`preselected=false`，
`reclaimable_bytes` / `preselected_bytes` 为 0；分配块也不代表 APFS 独占或删除收益。

## 选择与执行

无参数 `openclean` 在 TTY 下打开五项主菜单：Clean、Purge、Analyze、Optimize、Config。
方向键移动、Enter 进入，`M` 打开 More（Cat/返回）。主菜单 `Q/Esc` 退出，次级菜单返回；
子任务完成后保留结果，按 Enter 返回原菜单。终端初始化失败退回行式菜单。
主菜单 Analyze 先选择家目录、当前目录、自定义目录或启动盘，再传递明确路径；其余任务默认范围不变。
直接运行 `analyze` 的默认路径仍为 `/`；菜单不附加 `--yes`，Optimize 只展示现有 refusal。
非 TTY 无参数仍输出帮助并退出 0，显式命令与 JSON 不进入菜单。

- 没有 `--yes` 时，`clean`/`purge`/`analyze` 即使带选择参数也只预览。
- 没有 `--select` 时，普通 `safe` 扫描点可默认预选；扫描点可以独立关闭默认选择，AI 域
  即使是可重建缓存也统一默认不选。`--all`/`--include-confirm`/`--include-critical`
  分别扩展对应批量层级。
- 一旦指定 `--select`，选择集从空开始，不继承默认预选；confirm/critical 精确目标仍需
  对应 `--include-confirm`/`--include-critical` 作为风险授权，但不会顺带选择同等级其他项。
- 同路径只读诊断不参与普通候选的选择歧义；普通候选自身仍需唯一并通过风险/阻断检查。
  只有诊断项的路径仍拒绝执行，不因该规则获得清理资格。
- Purge 对 `.vitepress` 只识别其一级 `cache`、`dist`，不把整个目录、配置或主题源码视为产物。
- 硬链接按 device/inode 跨扫描点合并计量；共享容量归属不改变其它路径的选择资格。
  被扣除共享容量的候选可能显示 0 字节，note 会解释原因；这不是其内容为空或无需审阅。
- `--select` 与 `--all` 语义冲突，CLI 在扫描前返回 exit 2。
- `requires_explicit_selection=true` 的项目只接受逐项勾选、精确路径或 identifier。
  批选键、`--all` 和风险等级批选均跳过这些项目。除环境来源、Docker prune 和 updater 外，
  当前还包括 Maven 本地仓库、uv、pnpm store、Go module cache、Cargo Git、整个 npm `_npx`、
  VS Code 的 WebStorage 与 CacheStorage、Antigravity 和 chrome-devtools-mcp 的可操作 CacheStorage
  （均为 `confirm`），以及 Xcode Archives（`critical`）。Codex 的 CacheStorage 仍为只读。
- `--force --yes` 只执行默认预选项，并拒绝与任何扩大选择参数组合。
- 普通用户态路径移动到同卷 Trash；`clean trash` 永久删除内容但保留 Trash 根目录。
- 全分类 `clean` 批选跳过所有废纸篓。单独的 `clean trash --include-confirm` 仍选择所有可操作
  的废纸篓，建议用 `--select` 限定具体卷。混合移动与清空会返回选择错误，执行器也会整批拒绝。
  清空时会在逐个删除前复核文件。已变化的文件会保留，如果部分内容已删除，回执为 `partial`。
- Docker Build Cache/Images/Containers 分别映射固定官方 prune 命令且均需 identifier
  精确选择；Local Volumes 始终不可执行。
- 特权系统项、ApplicationLanguages、云保护项、只读诊断和不支持资源无法被参数强制解锁。
- `analyze` 的一级候选统一为 `critical + requires_explicit_selection`；非交互执行必须精确
  `--select`，全屏执行在 `Y` 后还需按 `!` 完成 critical 二次确认。
- updater 候选统一为 critical 且要求精确选择；`pending_update`、`installed_app_missing`
  和 `version_unknown` 不可执行，同版/旧版残留在执行前仍会重新比较版本。

连接 TTY 时，`clean`、`purge` 和 `analyze` 默认进入 curses 界面（先扫描页后审阅页）。
JSON、管道、`--no-interactive` 和任何参数化选择 flag 不打开 TUI；`--interactive`
显式要求全屏界面，需要 stdin/stdout 均连接终端，且不能与 `--json` 或参数化选择
组合（冲突在扫描前以 `invalid_mode_options` 拒绝，exit 2）。TUI 的选择只是选择；
直接启动子命令时，执行要求 `--yes` 并在全屏汇总页按 `Y`。从主菜单进入时也可在提交完整预览后
输入 `--yes` 执行原勾选，critical 另需输入 `!`。按回车或取消只提交预览。模式矩阵与集中路由见
[docs/MODES.md](../docs/MODES.md)；快捷键见 [docs/PREVIEW.md](../docs/PREVIEW.md)。

清单汇总超过一页时可用 ↑↓ 和 PgUp/PgDn 核对完整路径。扫描不完整时，全屏界面只提交预览，
非交互批量请求被阻止。仅使用 `--select` 或 `--select-file` 的普通目标可在独立完整计量、
所有阻断问题均可排除影响、整批及实时复核通过时移动。Purge 的深度限制只影响项目发现与
产物搜索，已单独计量的产物可逐项处理。取消、无法定位影响范围或涉及永久清理时停止。
局部执行仍返回退出码 1 和顶层 `complete=false`，实际处理结果见 `cleanup.complete` 和逐项回执。

扫描页在 clean/purge/analyze 间复用同一交互：`Space` 请求暂停/继续（“已暂停”只在实际
工作线程全部到达暂停点后显示，阻塞 I/O 期间保持“暂停已请求”），`Q` 取消审阅（exit 0），
`Ctrl-C` 中断（exit 130）；取消后等待 worker 完成收尾，不重开扫描。

Clean/Purge 的逐项列表新增 `I` 只读详情：方向键滚动、Esc/左键返回原位置，`Q` 取消审阅。
Clean 的架构、语言、下载和镜像项支持 `F` 同次资源列表，Enter/I 查看单项详情，
PgUp/PgDn 翻页，Esc 返回；所有资源行不可选择。文本 `scan/clean --details` 显式展开，
默认摘要与已有 JSON 明细保持。UI 和文本共用 `diagnostic_review.py`，不重新访问文件。
Space/Enter 仍在逐项列表切换选择，详情页不改变选择。详情只读取当前 Item 的路径/identifier、
说明、年龄、句柄和诊断字段；未测数据标为未知。Clean 文本报告同步提供简短诊断摘要，
JSON 字段与容量口径不变。子集锚点不代表父目录可删除，retention 年龄桶有重叠、不可累加。

### 终端显示

CLI 的 scan/clean/purge 文本报告把候选信息、完整路径和阻断说明分行；摘要区分发现量、
当前可执行量、当前选择（scan 为默认预选）和只读/阻断量。文本输出保持无 ANSI 控制序列，
JSON schema、选择参数和执行资格不因显示方式改变。大文件表头按终端显示列对齐中文。

TUI 默认 `OPENCLEAN_THEME=auto` 使用终端自身的前景/背景，焦点整行反白，标题与危险提示
辅以下划线，选择/阻断保留文字标记。白底、深色的 iTerm2 和 Terminal 配置均沿用其默认色；
不使用可能受独立配置影响的粗体颜色或淡化提示，不猜测背景、不查询终端或读取终端偏好。

| 环境变量 | 显示行为 |
|---|---|
| 未设置 / `OPENCLEAN_THEME=auto` | 沿用终端默认色，无自定义状态配色；随终端默认色变化 |
| `OPENCLEAN_THEME=light` | 白色或浅色底使用深蓝、棕、红、绿状态色 |
| `OPENCLEAN_THEME=dark` | 深色底使用亮蓝、黄、红、绿状态色 |
| 设置 `NO_COLOR`（包括空值） | 优先禁用自定义状态配色，保留反白/下划线/文字状态 |

显式配色需要终端支持至少 256 色，使用 16 以上的色索引、保留默认背景，不改动终端调色板。
请按实际背景选择 light/dark；低颜色能力、`TERM=dumb` 或颜色初始化失败时沿用默认色，
未知主题值视作 auto。此变量仅影响 TUI，CLI 文本和 JSON 不受影响。

长文本按显示列省略，Clean/Purge 仍可按 I 查看完整路径；快捷键按整组换行。
窗口小于 48 列 × 14 行时保留选择并提示调整尺寸，只接受退出，不处理隐藏的确认按键。
Analyze 在扫描前显示加载页，后台分批计量；主线程处理按键，进度限频，不以启发百分比冒充实际完成率。
`Q` 取消审阅，`Ctrl-C` 中断返回 130；取消先传递到扫描检查点，再等待工作线程收尾。
不可中断的系统调用或已有外部查询仍需等待其返回/超时，不把发出取消显示为已经停止。
返回上级复用当前会话的目录视图与光标，`R` 重新扫描；缓存最多 16 个视图、累计 20,000 条，
超大结果可显示但不缓存，退出即丢弃。缓存不是新的执行凭证：提交前重新分析各选择来源，
身份、大小、风险或可执行性变化时撤销相应选择，最终执行仍由原有预检与实时保护负责。

`I` 查看当前项路径、容量、风险和说明；`E` 查看全部 issues，方向键滚动、Esc 返回。
不可执行项显示“只读”，焦点阻断原因和用户操作反馈分别显示；本页不可操作时标为仅浏览。
TUI 补充空目录/零占用浏览行，这些行不可选择，不改变非交互或 JSON 的候选集合。
权限失败的未知容量显示“未测”，不冒充真实 0 B。提交结果的完整性同时考虑当前页面和
所选项重新分析的来源；不完整正常提交返回 1。用户主动 Q 放弃审阅仍返回 0，不代表扫描完整。
Analyze 的既有参数、JSON schema v2、`--top` 显示截断和 critical 执行条件保持不变。

### 同一会话内的空间变化

这项功能尚未发布。全屏浏览按 `R` 重新扫描当前目录，按 `V` 打开只读变化明细，`I` 查看当前项的变化或跳过原因。明细按增加量、减少量分别降序排列，`↑/↓` 或 `PgUp/PgDn` 滚动，`Esc` 返回。行式浏览（`--line-interactive`）输入 `r` 直接显示明细。退出后记录丢弃，不新增历史文件或后台任务。

比较使用同一目录的全部一级项目，先比较再限制浏览列表的显示数量。只有两次都观察过的层级才能解释变化。刷新父目录后，再进入曾浏览过的子目录会重新计量。目录身份变化、缓存被淘汰或本层枚举超过 20,000 项时，不推算缺失的历史。扫描不完整时保留上次完整结果作为比较依据，显示两次实际计量的间隔。

“已测”标出部分结果，“未测”表示无法确认容量，完整计量的零占用项显示 `0B`。任一次读取不完整、跳过跨卷内容、存在云占位、硬链接归属变化、同名替换或疑似改名的项目不计入可比项净变化。单次扫描中，硬链接与一级项目的关联超过 20,000 条时，含硬链接的项目暂不比较。无法界定漏扫范围时停止本次比较。此处的“本次未见”只描述可见路径变化。

卷可用空间差值含同期其它活动，APFS 共享块和快照也会影响读数。比较不改变选择集合、清理资格、JSON 输出或执行前复核。

### 跨会话空间快照

这项功能尚未发布。普通 `analyze` 保持原有行为。只有 `--save-snapshot --yes` 会保存目录计量。它只记录当前目录的一级项目及其汇总占用，不创建 APFS 快照、不复制文件内容、不启动后台任务。若要跨次比较某个子目录内部的变化，需要单独保存那个子目录的快照。

| 命令 | 行为 |
|---|---|
| `analyze PATH --save-snapshot --yes` | 重新计量并保存。首次建立基线，以后同时报告与前一次的差异。遇到新的目录身份或不同规则时明确提示本次无法比较，当前完整计量可作为新基线。 |
| `analyze PATH --compare latest` | 实时计量并与最新快照比较，亦可用编号替换 `latest`。全屏按 `V` 看明细，`R` 仍与打开时的同一快照比较。下钻后只比较本次会话看过的层级。 |
| `analyze PATH --list-snapshots` | 最新在前，列出编号、本地时间、项目数和已测容量。保存和列表的文本摘要区分未测、部分计量、跳过与实测零字节。 |
| `analyze PATH --diff BEFORE AFTER` | 依时间先后给出两个不同编号，第二个可用 `latest`。解析后指向同一份快照时返回 1 和 `changes.available=false`。两次独立计量即使显示在同一秒也能比较。只读本机记录，原目录离线时仍可查询。 |

四种操作互斥，均拒绝 `--select`。仅保存需要并接受 `--yes`。保存、列表和历史对比输出一次性文本或 JSON。实时比较也支持 `--interactive`、`--line-interactive` 和 `--no-interactive`。只有实时计量和保存才接受扫描规则。相同目录按规范化绝对路径匹配，比较时再核对所在卷、目录身份、创建时间和实际忽略/保护规则。卷重新挂载或目录替换后可能需要建立新基线。

目录在绝对 `$XDG_STATE_HOME/openclean/analyze` 下，未设置或使用相对值时在 `~/.local/state/openclean/analyze` 下。目录模式为 `0700`，每个分析根使用独立 `0600` JSON 文件。历史保留最多 8 份，单份上限 8 MiB、每个分析根合计 16 MiB，超出份数或合计上限时从最早一份开始淘汰。只读查询不会推进基线。扫描取消、不完整、枚举超过 20,000 项、存储不安全或已有历史损坏时不替换记录。

快照时间取自开始枚举目录的时刻。并发保存时，如果已有快照的计量时间不早于本次，拒绝本次写入，保留较新的基线。扫描时按目录身份排除历史目录的大小写别名，受影响的上级项目按部分计量处理。区分大小写的卷上，名称近似的独立目录仍参与计量。

记录包含一级名称、计量时间、已分配字节、卷可用空间、计量覆盖状态、文件身份和硬链接归属。根路径、规则和跳过的名称使用摘要匹配。记录不含文件正文、进程、清理选择或执行权限。权限和校验用于保护本机记录及发现损坏，不提供加密。`--redact-paths` 仅脱敏 JSON 输出，不改变本机记录。

两次计量中跳过的一级项目按名称摘要去重，只计入一次 `skipped_count`。两端都没有明细的项目不生成 `rows`。没有可比项但有跳过项时 `net_bytes=null`，两个空目录读数仍得出 0。有可比项时，增减和净变化只汇总这些项目。一级文件的设备号和 inode 出现在另一端的硬链接记录中时，单列归属变化。子目录内的单链接文件没有独立身份记录，不按容量推断对应关系。

新选项的 JSON 仍用 schema v2。`mode` 分别为 `snapshot-save`、`snapshot-compare`、`snapshot-list`、`snapshot-diff`。列表返回 `snapshots`；其余报告使用 `saved`、`baseline`、`snapshot` 和 `changes`。首次保存时 `changes=null`，无法比较时 `available=false` 并说明原因。可比较时提供 `growth_bytes`、`decrease_bytes`、`net_bytes`、`volume_free_delta_bytes` 和逐项 `rows`，未能比较的行有 `reason` 且 `delta_bytes=null`。读取失败或比较不可用返回 1，参数冲突返回 2。保存完成时 `saved=true`、`complete=true`，即使与前次不可比较也返回 0。

替换历史文件前中断返回 130，原有记录不变。替换已生效但目录同步中断或失败时，报告 `executed=true`、`saved=true`、`complete=false` 和本次快照编号。此时新记录已可见，持久化尚未确认。中断返回 130（`snapshot_sync_interrupted`），同步失败返回 1（`snapshot_sync_failed`）。请先用 `--list-snapshots` 核对编号，避免重复保存。

如果保存和目录同步均已完成，生成差异或回执时中断，返回 130（`snapshot_report_interrupted`）。此时 `saved=true`、`executed=true`，`complete=false` 表示报告未完成。简化回执保留本次 `snapshot.snapshot_id` 和已有基线的编号，可用这两个编号执行 `--diff`，无需重复保存。

## JSON schema v2

成功结果包含 `schema_version=2`：

- `potential_bytes`：发现的物理占用；
- `reclaimable_bytes`：清理域中 `actionable=true` 候选占用；`analyze` 顶层及每个 entry
  固定为 `0`，因为空间占用本身不等于垃圾；
- `requires_privilege_bytes`：当前需要特权 helper 的占用；
- `unsupported_bytes`：既不可执行又非特权候选的占用。

`actionable_bytes` 和经典扫描的 `reclaimable_bytes` 都计量可操作候选的占用。
项目项的 `project_review` 是附加审阅信息，使用 `activity_guard`、`activity`
（`not_checked` 未启用、`protected` 命中、`unavailable` 无法核实、`unknown` 未命中），
`matched_sources` 和 `unavailable_sources` 仅列来源名。`unavailable_reasons` 按来源给出固定原因码，
如 `pending_journal`（索引有未合并日志），不含路径或会话内容。命中和异常可并存，优先显示命中。
`decision` 区分 `blocked`、`individual_review`、`eligible`，不是执行授权或回执。
`action_if_authorized` 表示获准后的动作；同卷移动时 `estimated_immediate_release_bytes=0`，
`estimated_after_empty_bytes=null`，硬链接、快照和共享数据块都可能影响最终增量。
`original_recovery` 区分原地保留与清空前从废纸篓取回；`rebuild_guidance` 说明重新生成的条件，
并不执行依赖安装，也不保证重建出原件。

Clean/Purge 的 `estimated_immediate_release_bytes` 仅针对当前选择。全为同卷移动或空选择时为 0，
选择含清空废纸篓或 Docker prune 时为 null。Analyze 在 `selection` 中返回该字段。
经典执行回执的 `cleanup.volume_space_changes` 按 device_id 提供 `free_before_bytes`、
`free_after_bytes` 和可为负数的 `free_delta_bytes`，读数不可用时为 null。远端 Docker 不归入本机卷。

Purge 及 project 域的 `diagnostics` 包含 `project_search_scope`，给出 `max_depth` 和
`depth_skipped_directories`。任一搜索阶段因深度上限跳过目录时返回 `project_depth_limit`、
`complete=false` 和退出码 1，同一路径只计一次。不可访问时另报具体原因。

`scan` 额外返回 `command`、`mode` 和 `requested_domains`。`analyze` 返回 `top`、
`truncated`、`entry_count_total`、`entry_count_returned`。已枚举的 Analyze 子项在计量前消失时，
返回 `path_disappeared`、`complete=false` 和退出码 1，同时保留其它已测结果；
普通扫描点对应的软件未安装、目录不存在仍正常跳过。路径候选的
`cross_device_paths` 表示递归时跳过的其它文件系统挂载点数量；非零候选不可执行。
`device_id` 是本次启动中的文件系统设备标识；顶层 `volumes` 按设备分别汇总
`mount_point`、`system_disk` 和容量。updater 项额外返回 `updater_status`、
`installed_version`、`staged_version` 与 `updater_external_install`。

只读诊断使用 `diagnostic_kind`，固定 `actionable=false`、`reclaimable_bytes=0`：

- `retention`：文件数、打开句柄以及 7/14/30 天物理容量；
- `sqlite_freelist`：page/freelist、内部空闲容量与比例、数据库总大小和 WAL/SHM/journal；
- `updater_temp`：动态 ShipIt app 的版本状态；
- `codex_transient`：`total_count`、`open_handle_count`；marketplace staging 另有
  `measured_count` 和 `measurement_complete`；
- `codex_home`：HOME 一级材料审阅，详细条目放在同次 `diagnostics[].files`，支持文本
  `--details` 和 TUI F 资源列表。分类为 Finder 元数据、备份/示例、命名 profile、配置引用、
  额外资料目录/文本、归属待确认；分类不授予清理资格。容量只计一级普通文件并去重硬链接，
  目录容量为未知，不递归会话、插件或用户材料。最多枚举 512 项，最多读取 32 个不超过
  1 MiB 的 config/profile，仅提取 `model_catalog_json` / `model_instructions_file` 路径；
  不读取被引用文件正文、凭据或数据库。未检查项目配置、命令行、脚本和内嵌模板，不声称未使用。
  配置读取失败或超限报告不完整；未知名称可能来自新版本，不视为违规或垃圾。
- `crashpad_pairing`：`paired_artifact_count`、`recent_artifact_count`；
- `open_unlinked`：`potential_bytes=0`，逻辑上限只进入 `logical_bytes`、`total_count`、
  `related_process_count` 和 `open_handle_count`。

`resource_kind=filesystem_subset` 的 `path` 只是聚合锚点，字节数仅覆盖命中子集。
Agent 保留的 Codex Git 聚合诊断最多检查 8192 个名称候选；超限仍返回已确认子集，
`total_count` 和容量只表示该子集，issue 为 blocking，扫描报告不完整。

经典 `scan --domain ai` / `clean ai` 按目录列出候选。

- `~/.codex/.tmp/git-*`：默认 HEAD，空 objects/refs（允许普通 `.DS_Store`），所有目录和文件
  的最新 mtime/ctime 静置满 24 小时；额外文件、Git 数据、链接或不完整骨架阻断。
- `~/.codex/.tmp/marketplaces/.staging/marketplace-upgrade-*`：静置满 7 天；须真空，或支持的
  marketplace manifest、安装元数据、用户 config/profile 来源与正式安装一致。非空暂存还
  逐文件比较 SHA-256 和目录集合，忽略普通 `.DS_Store` 内容差异；额外文件或不同 revision 阻断。
- 两类均为 `filesystem` Item，`cleanup_scope=codex-transient` 绑定默认 HOME 下的 `.codex`
  根及 inode。critical、默认不选、要求精确 `--select` 和 `--include-critical`；无 `--yes`
  只预览，执行移入同卷 Trash。执行前重读结构、ctime、配置、安装、进程和打开句柄。
  Codex 运行、状态未知、符号链接、硬链接、非当前用户、跨设备、云占位和忽略路径均阻断。
  `.tmp`、正式市场、备份、`.staging` 父目录与内部叶文件不能通过通用 Analyze/清理绕过。
- 汇总放在 `diagnostics[kind=codex_transient_targets]`：`total_count`、`checked_count`、
  `actionable_count`、`complete`、`minimum_age_days`、`age_basis`。容量只计逐目标 Item，
  不再同时加入 staging/Git 聚合字节；`latest_mtime` 仍为 mtime，`age_days` 按最新 mtime/ctime。
  `block_reasons[]` 提供 `code`、`message`、`count`，区分缺项/空 HEAD/非预期 HEAD、Git 数据、
  额外文件、缺安装元数据、未配置市场、正式安装缺失、revision/内容不同以及年龄/占用等原因。
  单项说明和文本摘要使用同次结果。取消时保留已检查项并阻断，摘要可执行数归零。

经典 Git 预算为 32768 个目标、staging 为 2048 个；超限保留前缀并阻断该组动作。
根枚举上限 65536 项，非空 staging 单树上限 20000 项、深度 32、内容比较每树 64 MiB，
单个 JSON/TOML 1 MiB、配置最多 32 个。超限、解析失败与读取失败报告检查不完整。
配置引用检查覆盖默认 HOME 下 config、managed_config、requirements 和命名 profile 的字符串值；
不解析项目配置、脚本和命令行覆盖，不支持把任意 `CODEX_HOME` 重定向目录加入动作范围。
Agent pack 的生产动作仍关闭；旧 Run 或 synthetic approval 不能绕过执行器的专项范围复核。

`optimize --json` 返回：

```json
{
  "schema_version": 2,
  "command": "optimize ram",
  "mode": "guard",
  "status": "unavailable",
  "executed": false,
  "reason": "..."
}
```

参数、规则、路径、选择和配置错误使用：

```json
{
  "schema_version": 2,
  "command": "scan",
  "status": "error",
  "executed": false,
  "exit_code": 2,
  "error": {"code": "usage_error", "message": "..."}
}
```

默认 JSON 包含精确绝对路径。所有 JSON 子命令可显式增加 `--redact-paths`，在最终
序列化阶段把同一文档内路径映射成稳定 opaque ref；输出声明
`selection_replayable=false`，不能直接用于后续 `--select`。`complete=true` 只表示
没有 blocking issue；仍应检查 `issues`。
镜像的 `format_description` 按自由文本脱敏，包含未登记为结构化路径的嵌入来源路径。

清理回执中的 `moved_to_trash_bytes` 与 `permanently_deleted_bytes` 是操作计量，
不是执行前后磁盘可用空间的净增量；文本与 TUI 不承诺等量释放空间。

Agent `clean` 的嵌套计划也应脱敏路径和 Run/Finding ID。已发布 `0.24.0a1` 在此处存在
元组遍历遗漏；`0.24.0a2` 已在源码修复，旧安装包输出不能因带有 `redaction.enabled=true` 就视为可公开分享。
升级后重新 inspect；不同 runtime version 的旧 Run 不能直接用于执行。

## 自建规则

默认规则路径是 `~/.config/openclean/rules.json`；`--rules FILE` 使用显式单文件。
规范格式只支持 JSON：

```json
{
  "schema_version": 1,
  "ignore": {
    "paths": ["~/Library/Caches/KeepMe"],
    "globs": ["**/CacheStorage/keep-*"],
    "regexes": ["/important-[^/]+$"]
  },
  "protect": {
    "paths": ["/System", "/usr"]
  },
  "applications": {
    "com.example.app": {
      "name": "Example",
      "protected": true,
      "additional_files": ["~/Library/Application Support/Example"],
      "deep_search": false
    }
  }
}
```

`paths` 必须是绝对路径或 `~` 路径，并匹配自身和后代。`globs`/`regexes` 匹配规范化
绝对路径。`protect` 和 `ignore` 都阻止扫描/执行，且 KnowledgeBase 保护闸最先求值。

## 签名托管知识库

项目不内置更新 URL、公钥或第三方私有规则。更新只由显式命令触发，接受的 envelope：

```json
{
  "envelope_schema_version": 1,
  "sequence": 42,
  "created_at": "2026-08-31T12:00:00+08:00",
  "signature_algorithm": "openssl-dgst-sha256",
  "rules": {"schema_version": 1},
  "signature": "<base64 signature>"
}
```

客户端限制 2 MiB、只接受 HTTPS、拒绝 URL 凭据，使用用户提供的 PEM 公钥调用系统
OpenSSL 验证 SHA-256 签名。成功后钉住公钥指纹和递增 sequence；`os.replace` 是安装
提交边界。托管 `knowledge.json` 与用户 `rules.json` 分层合并，远程更新不覆盖用户
ignore。

## 路径安全

扫描和执行拒绝候选或 ancestor symlink；环境变量缓存根只允许位于 `~/Library/Caches`
或 `~/.cache`，并强制精确选择。已知应用缓存、Darwin user cache 直接子项、updater
残留和只读诊断都在模型层标记不可执行或要求精确选择，不能被参数解锁。`analyze`
同时比较每个一级候选的 `st_dev` 与 `statvfs().f_fsid`。普通移动使用 no-follow 目录
fd 和 Darwin `renameatx_np(RENAME_EXCL | RENAME_NOFOLLOW_ANY)`。Docker prune 绑定
扫描时 CLI realpath、context/host、endpoint 和 Engine ID，执行前复核。细节见
[架构说明](../docs/ARCHITECTURE.md) 和 [安全政策](../SECURITY.md)。

`GOCACHE`、`GOMODCACHE`、`HOMEBREW_CACHE` 与已有的 `UV_CACHE_DIR`、`POETRY_CACHE_DIR`
共用以上限制，来源标记为 `environment`、至少 confirm、默认不选且必须精确选择。
内置默认路径继续扫描；环境变量增加候选，不证明工具正在使用该目录。外置卷、自定义 HOME
之外的缓存与按卷 pnpm store 仍未支持；路径被拒绝时报告 `unsafe_environment_path`，
不能把这项增强当作任意缓存迁移后的发现能力。

Clean、Purge、Analyze 与执行器共用应用/updater 范围判定。环境变量目标同样复用静态
归属、已注册扫描点（含 `.cache` 内工具）和有界 bundle ID 查询；精确根、后代及包含
实际已知子项的父容器都保留运行保护，相似名称不匹配。含 updater 暂存区的父目录/子目录
不支持整体或部分清理，须重新扫描并精确审阅受支持的 updater 根。
同路径的具体分类不能覆盖另一入口的运行保护或不可执行判定；updater 元数据、`critical`
及精确选择要求保留到执行前复核，版本证据不一致时要求重新扫描。普通缓存的通用分级仍
由具体分类细化，不因合并统一升级风险等级。
批量预检、创建 Trash 前及移动前分别重新识别适用保护；旧扫描没有进程标记或 updater
状态，也不会跳过实时检查。扫描后新增暂存包（包括同版包）、版本变化或运行中的保护对象
会使旧选择失效。探测先检查逐级路径，不穿过符号链接、云占位或忽略/保护目录。

规则读取错误（包括非 UTF-8、JSON 嵌套过深）统一返回 `rules_error`/exit 2；
`config` 的对应错误为 `config_error`/exit 2。JSON、脱敏 JSON 和文本错误通道保持原有格式，
不改写损坏的规则或配置文件。

## 退出码

| code | 含义 |
|---:|---|
| `0` | 命令按契约完成 |
| `1` | 有 blocking issue/outcome 失败，或能力明确 unavailable |
| `2` | 参数、规则、路径、选择或配置错误 |
| `130` | 用户中断 |

`ignore add/remove` 是幂等配置操作：目标已被覆盖或不存在时仍返回 `0`，JSON 中
`changed=false`。

## 开发检查

从仓库根运行：

```bash
make check
make test-focused TEST_PATTERN=test_agent_identifiers.py
```

本地不要求开发依赖，只运行轻量检查和受影响测试；GitHub Actions 负责 `make ci-check`、
`make package`、`make release-check` 和 wheel 安装验证。完整目标仍可按需在本机复现。

wheel 只含运行时包；sdist 有意包含 tests、preview、TUI 资产生成器、release checker、
`openclean_cli.py`、README 和 TODO。剩余工作见 [TODO.md](TODO.md)。检查结果以当前
checkout 的轻量结果和 exact-head CI 分别报告。

本包随仓库以 [GNU GPL v3](LICENSE) 许可。GitHub Release 是唯一正式发布渠道；
实际 tag、附件与未发布修复分别核对发行页和 CHANGELOG，不以源码版本号推断安装包已更新。
项目不通过 PyPI、Homebrew 或其他包管理器分发。
