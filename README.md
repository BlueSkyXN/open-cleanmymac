<div align="center">

# open-cleanmymac

macOS 磁盘清理 CLI · 安装后的命令名为 **`openclean`**

[![CI](https://github.com/BlueSkyXN/open-cleanmymac/actions/workflows/ci.yml/badge.svg)](https://github.com/BlueSkyXN/open-cleanmymac/actions/workflows/ci.yml)
[![GitHub Releases](https://img.shields.io/badge/GitHub-Releases-blue)](https://github.com/BlueSkyXN/open-cleanmymac/releases)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![macOS](https://img.shields.io/badge/platform-macOS-111111?logo=apple&logoColor=white)](docs/PREVIEW.md)
[![License: GPL-3.0](https://img.shields.io/badge/license-GPL--3.0-blue.svg)](LICENSE)

[功能预览](docs/PREVIEW.md)
· [能力地图](docs/CAPABILITIES.md)
· [架构](docs/ARCHITECTURE.md)
· [安全政策](SECURITY.md)
· [Agent 调用](docs/AI_USAGE.md)
· [贡献指南](CONTRIBUTING.md)
· [规格索引](specs/_index.md)

</div>

独立实现 CleanMyMac CLI 的开源平替：对齐核心流程与具体功能，增加自有识别和存储诊断特色，
并方便脚本和 Agent 调用。依据仓库内的功能规格做净室实现，不复用参考软件的代码、私有规则库或商业数据。
用户可以只给出目标与授权范围，由 Agent 完成 JSON 扫描、解释、精确预览、授权内执行和结果核对；
已有个人经验与不能泛化的条件见 [自有经验](docs/EXPERIENCE.md)。
默认只扫描和预览；显式 `--yes` 才会移动或删除文件。缺少安全公开接口的能力保持
fail-closed，不会伪报成功。

> **会操作文件。** 扫描与清理预览不修改候选；`inspect` 写入本机 Run Store，显式配置命令也可能写入。
> 清理、清空 Trash 和 Docker prune 可能永久删除数据。请先跑隔离预览，再阅读 [安全](#安全)。

用户态扫描、预览、选择、同卷 Trash、空间分析和 TUI
已实现；并新增面向 AI Agent 的 **Agent Runtime** 命令面（`inspect`/`show`/
`clean --run --finding`/`strategy`，首个策略包 `codex`），与既有命令**并存**。Docker prune 仅有受限代码路径与隔离验证，真实 daemon 尚未验收。特权帮助器和
`optimize ram / purgeable` 执行器不可用。[GitHub Releases](https://github.com/BlueSkyXN/open-cleanmymac/releases)
是唯一发行渠道，已发布版本和附件以发行页为准；不通过 PyPI、Homebrew 或其他包管理器分发。

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/tui-clean-review-light.svg">
    <img src="docs/assets/tui-clean-review.svg" alt="Clean TUI 候选审阅，使用固定合成数据" width="920">
  </picture>
</p>

上图由当前 Clean TUI 的生产绘制函数生成，使用固定合成候选。更多画面见
[docs/PREVIEW.md](docs/PREVIEW.md)。

> 当前源码版本为 `0.25.0`。下载稳定版请查看 [GitHub Releases](https://github.com/BlueSkyXN/open-cleanmymac/releases)。下文标注“未发布”的功能需要从当前源码运行。
> 升级前请查看[清理保护的变化](#清理保护)。
> 完整范围与 JSON/Run 版本见 [Agent Runtime 当前状态](docs/AGENT_RUNTIME_STATUS.md)。

`scan --domain system` 和 `clean junk` 可以发现 ZCode Bash 输出。
每个 `zcode-bash-*` 目录显示匹配日志的数量、占用和最近写入时间，以及目录下的打开句柄数。
结果为只读诊断。

`scan --domain ai --details` / `clean ai --details` 支持 Codex HOME
一级材料审阅：区分 Finder 元数据、备份/示例、命名 profile、配置引用、额外资料和归属待确认项。
只读检查有界元数据与配置中的模型路径，不将小文件或非标准名称当垃圾，不提供这些对象的清理动作。
`scan --domain ai` / `clean ai` 还增加两类精确清理候选：静置满 24 小时的 Git 临时空骨架，
以及静置满 7 天的 marketplace 升级暂存。暂存须为空，或与配置对应的正式安装具有相同
来源、revision 和内容。候选为 critical、默认不选，使用扫描返回的路径和 `--include-critical`
精确选择；执行带 `--yes` 后移入同卷 Trash。Codex 运行中、句柄占用或状态未知时阻断。
工作树、example、个人材料、回滚备份和 daemon 安装包不在这两条规则内。
Git 一次最多检查 32768 个候选；超限保留已检查子集并阻断该组动作。
经典 `clean/purge` 可用 `--select-file FILE` 导入精确路径/identifier 的 JSON 数组，
支持大量目标的审阅与执行；最多 50000 项、8 MiB，沿用风险授权和逐项复核。
Codex 的阻断原因细分为骨架缺项、HEAD 异常、已有 Git 数据、安装元数据缺失、revision/内容不同等，
文本和 JSON 均提供原因计数。格式与操作示例见[实现说明](implementation/README.md#批量精确选择清单)。

Caskroom 是 Homebrew 为 `brew install --cask` 安装的软件保存版本文件和安装记录的目录。
developer 域可识别 Caskroom 中的旧版本目录。回执、最新安装元数据、
当前版本目录及支持的安装入口一致时，严格更低版本才可经 critical 精确选择移入同卷 Trash。
目前支持可核实的 binary、manpage 和 shell completion 链接；其它安装类型仅报告。
执行前重查安装状态、brew 活动和打开句柄；保留当前版本和 `.metadata` 安装记录，不调用 brew。
Analyze 同样保护整个 Caskroom 及包含它的父目录；历史 manpage、补全和自定义 binary
入口经多层链接仍引用旧版本时也阻断清理，文件自身的大小写别名同样检查打开句柄。
其它 Homebrew 软件的链接经核实无关后，不影响当前软件的旧版本清理。
真实安装、升级与回滚的专用验收范围见 [TODO](implementation/TODO.md)。

`0.24.0a4` 新增应用架构、嵌套语言资源、Chrome 旧组件和下载/镜像只读识别，支持保存
文件审阅目录及文本/TUI 逐项查看证据。它也包含扫描暂停/取消、Analyze 浏览、项目范围选择
和 Purge/Homebrew 保护改进，并修复诊断脱敏、同路径选择、Chrome 版本核对和跨文件系统边界。
版本变化不启用只读诊断的清理动作；完整内容见 [CHANGELOG](CHANGELOG.md)。

`0.24.0a3` 补充了通用缓存的动态应用归属保护，细化 Purge 的清理后果说明，
并补齐已有 Antigravity/chrome-devtools-mcp 数据根中的精确浏览器缓存路径。
WorkBuddy 两代 BundleMigration ID 均纳入版本保护，待安装更新不会因应用退出而成为普通缓存。
Codex Electron 精确缓存以 confirm、默认不选展示，浏览器 CacheStorage 单独作只读诊断。
`GOCACHE`、`GOMODCACHE`、`HOMEBREW_CACHE` 纳入环境路径识别，但仍仅接受可信用户缓存根，
不代表已经支持外置卷缓存迁移。具体范围见 [实现说明](implementation/README.md)。
新增 `large [path]` 递归发现大文件，按表观大小筛选/排序，另报已分配空间；始终只读。
CLI 文本报告将候选与完整路径分行，并区分发现、可操作、选择和阻断量；TUI 增加整行焦点、
中文列宽对齐、窄屏快捷键换行及空间占比条。默认 `OPENCLEAN_THEME=auto` 使用终端自己的
前景/背景和反白焦点，适配 iTerm2、Terminal 的白底或深色配置；不使用粗体颜色或淡化提示。
256 色终端可用 `OPENCLEAN_THEME=light|dark` 显式启用对应底色的状态配色，`NO_COLOR` 优先。
这里的图形交互是终端内 TUI，项目没有独立桌面 GUI。
未知归属不等于可安全删除；Purge 的年龄表示产物及其内容的修改时间，不代表项目闲置。
命令、JSON schema v2、默认选择和既有静态规则保持兼容，详见 [CHANGELOG](CHANGELOG.md)。

`0.24.0a3` 同时修复清理保护与计量问题：Purge 只识别 `.vitepress/cache`、`.vitepress/dist`，
不再移动整个配置/源码目录；Clean/Purge/Analyze 与执行器共用应用和 updater 范围保护，
包含保护对象的父目录、子目录及环境变量入口不能绕过，执行前重新检查扫描后新增的状态。
updater 根及同路径合并保留版本复核和 `critical` 确认；硬链接共享容量只计一次，
保留各路径的独立选择。规则编码错误和规则/配置 JSON 嵌套过深均返回结构化错误回执。
旧发行包不包含这些修复。

`0.24.0a3` 还修复了 Analyze 漏报：已列出的文件或目录在计量前消失时，保留其它结果并返回
不完整状态与非零退出码。应用保护范围比较减少重复路径解析，不增加状态缓存；
清理回执区分操作计量与实际腾出的空间，不再将永久删除计量称为“永久释放”。

## 快速开始

要求：macOS、Python 3.11+。CI 配置为 macOS 15 / 26 双版本，Python 保持 3.11；
实际通过情况以对应提交的 GitHub Actions 为准，不代表其它系统或 Python 版本已验证。

### 安装 GitHub 发行包

在 [GitHub Releases](https://github.com/BlueSkyXN/open-cleanmymac/releases) 确认版本，
然后在空目录使用 GitHub CLI 下载发行包和校验文件。以下命令以 `0.25.0` 为例。

```bash
gh release download v0.25.0 --repo BlueSkyXN/open-cleanmymac --pattern '*.whl' --pattern '*.tar.gz' --pattern SHA256SUMS
shasum -a 256 -c SHA256SUMS
python3 -m venv .venv
.venv/bin/python -m pip install --no-deps ./open_cleanmymac-0.25.0-py3-none-any.whl
.venv/bin/openclean --version
.venv/bin/openclean strategy list --json
```

也可从发行页下载同名附件。运行时零第三方依赖；包文件包含 Python CLI，不包含需要签名的特权 helper。

### 从源码运行与隔离预览

```bash
git clone https://github.com/BlueSkyXN/open-cleanmymac.git
cd open-cleanmymac
make preview
```

`make preview` 不扫描真实 `HOME`。它在临时目录里演示全部非交互命令，并报告
`real_user_data_modified=false`。说明见 [docs/PREVIEW.md](docs/PREVIEW.md)。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install ./implementation
.venv/bin/openclean --version
.venv/bin/openclean scan --json
.venv/bin/openclean clean dev --no-interactive
.venv/bin/openclean large ~/Downloads --min-size 100MiB --top 50 --json
# Agent Runtime（附加命令面，与上面命令并存）：
.venv/bin/openclean inspect codex --json
.venv/bin/openclean inspect workbuddy --json
.venv/bin/openclean strategy list
```

这些命令不会执行清理。不要在尚未审阅候选时加 `--yes`。

## 功能

| 能力 | 预览 | 执行 | 当前边界 |
|---|---|---|---|
| 无参数主菜单 | 是 | 审阅后授权 | Clean/Purge/Analyze 可复用刚提交的选择。 |
| 五域扫描（system / developer / ai / trash / project） | 是 | 只读 | `scan` 始终只读 |
| `clean junk / dev / ai` | 是 | 用户态 | 默认预览；`--yes` 才执行当前选择 |
| `clean trash` | 是 | 永久删除 | 清空内容，保留 Trash 根 |
| `purge [path]` | 是 | 用户态 | 符合识别与年龄条件的旧产物可预选，移入同卷 Trash |
| `analyze [path]` | 是 | critical 精确选择 | 占用不等于垃圾；不跨候选所在卷 |
| `large [path]` | 是 | 只读 | 递归发现普通大文件，默认 ≥100 MiB、前 50 项；零预选，不读取正文、不跨卷 |
| Docker daemon 容量 | 是 | 受限 | 三类 prune 需精确选择；Volumes 拒绝；真实 daemon 待验收 |
| 日志 / 缓存 / updater / WorkBuddy 经验结构等诊断 | 是 | 否 | 只读报告；不提供通用删除器 |
| 应用架构、语言资源、Chrome 旧组件 | 是 | 否 | 当前源码新增或扩展的只读识别，不修改应用；详见 [类型识别](docs/RECOGNITION.md) |
| 下载与磁盘镜像审阅 | 是 | 否 | 默认 Downloads；可保存自定义范围或用 `scan --file-root` 临时覆盖；未挂载不代表不使用 |
| `optimize ram / purgeable` | 命令面 | 否 | `status=unavailable`，退出码 1 |
| 特权系统清理 | — | 否 | 需要尚未实现的签名 helper |
| Agent Runtime（`inspect`/`show`/`clean --run`/`strategy`） | 是 | 当前不启用生产动作 | Codex/WorkBuddy 包均只读；见 [当前状态](docs/AGENT_RUNTIME_STATUS.md) |

扫描域：system（用户缓存、日志、updater、Xcode）、developer（语言与包管理器缓存、
Docker 报告）、ai（AI 工具缓存）、project（可重建产物）、trash（当前用户与挂载卷
Trash）。逐项状态、来源和有意排除项见
[docs/CAPABILITIES.md](docs/CAPABILITIES.md)。

当前不在范围内：Desktop GUI、菜单栏、后台 agent、应用卸载、恶意软件扫描。

当前源码的 JSON 可附带 `diagnostics`，分别解释架构、资源、版本、文件类型和访问失败。
应用架构等专项计量单列，不能与清理候选总量直接相加；新诊断全部默认不选。
只读诊断与已有清理候选同路径时，`--select` 仍解析普通候选并检查其执行资格。
`--redact-paths` 同时隐藏镜像格式描述内嵌的原始路径；Chrome 当前组件证据缺失时报告未知。

## 命令

直接运行 `openclean`，TTY 下使用方向键和 Enter 进入主流程，`M` 打开 More/Cat。
Clean、Purge 和 Analyze 在主菜单中保留本次全屏勾选。提交完整预览后，直接回车可返回，
输入 `--yes` 可执行列出的选择，含 critical 项还需输入 `!`。命令行直接调用仍按启动参数授权。
Optimize 显示两项维护任务的可用性。非 TTY 无参数启动输出帮助。

### 清理保护

以下是 `0.25.0` 相对 `0.24.0a5` 的清理保护变化。

- **别把很久没更新的依赖当成闲置项目。** 项目本周仍在开发，`node_modules` 却可能一个月没变。
  只读预览 `openclean purge ~/Projects --activity-guard codex --json` 可额外保护有近期活动的
  工作树。支持 `codex`、`claude` 或 `both`，默认关闭。命中则保留，无法核实则阻断；
  没有命中也只能逐项确认。原件须在清空废纸篓之前取回，重装依赖不等于恢复原件。
  详见[活动保护和隐私边界](implementation/README.md#项目活动保护)。
- **分开移动与清空。** 全分类 Clean 的批选跳过废纸篓。清空请单独用 `clean trash`，
  执行前核对卷与内容。清空会永久删除其中的文件，包括此前移入的文件。执行中发现文件
  已变化时会跳过该文件，请查看逐项回执。
- **确认前看全选择。** Clean、Purge、Analyze 的汇总页支持 ↑↓ 滚动、PgUp/PgDn 翻页。
  执行前重读保护规则，普通文件与目录在本次审阅后发生变化时须重新核对。
- **不完整扫描限制执行。** 全屏审阅只预览，批量清理停止。命令行精确选择仅可移动独立
  核实且与漏扫范围无关的普通目标。即使移动成功，扫描仍返回退出码 1，脚本应核对
  `cleanup.outcomes` 后再决定是否重试。
- **逐项核对用途。** Purge 对缺少工具标记的 `vendor`、`target` 等同名目录取消预选。
  Maven 本地仓库、uv、pnpm、Go 模块、Cargo Git、npx 环境和 VS Code 网页存储也需逐项选择。
  详见[选择与执行](implementation/README.md#选择与执行)。

### 扫描与审阅

**Analyze 刷新对比（未发布）**。用 `openclean analyze PATH --interactive` 打开要观察的目录，完成构建或下载后按 `R`。列表会显示本层各项已分配空间的变化。按 `V` 查看[变化明细](docs/PREVIEW.md#analyze-空间浏览)，包括 `--top` 之外的变化、这次没再看到的项目和无法比较的原因。行式浏览用 `r` 刷新。默认退出即丢弃本次会话记录。

部分内容无法读取时，列表标出已测容量或“未测”。变化列中的“—”表示无法可靠比较。有未比较项时只显示可比项小计，不能据此判断整个目录的增减。全部跳过时净变化显示“未知”，两次确认目录都为空时显示 `0B`。目录占用减少可能来自移走文件或改名，卷可用空间的变化另列。

**跨次对比（未发布）**。例如，在项目根目录保存今天的计量，明天回到同一目录查看变化。

```bash
openclean analyze . --save-snapshot --yes   # 只保存计量，重复执行会一并报告与上次的差异
openclean analyze . --compare latest        # 重新扫描，与最近一次快照对比，不改写历史
openclean analyze . --list-snapshots        # 查看快照编号、时间和已测容量
openclean analyze . --diff BEFORE AFTER     # 用两个不同的快照编号离线比较，AFTER 可用 latest
```

快照只保存在本机，包含本层项目名称和计量元数据。每个目录最多保留最近 8 份、合计 16 MiB。扫描不完整时保留已有记录。遇到中断可用 `--list-snapshots` 核对编号；若提示已保存、报告中断，可用 `--diff` 补看差异，无需重复保存。快照功能与清理选择互斥，详见[存储和比较边界](implementation/README.md#跨会话空间快照)。

Purge 报告搜索深度和受限目录数。达到上限时保留已发现项，返回不完整状态和退出码 1，
可用 `purge PATH --max-depth N` 增加深度。Analyze 的文本报告会另列前 N 项之外的已选路径。
ExFAT 上需要移入废纸篓的候选在扫描时标为不可执行。预览列明同卷移动即时释放的文件数据为 0 B，
执行回执按本地卷列出操作前后可用空间的实测差值，包含同期其它活动。

`0.24.0a4` 的 Analyze 从主菜单进入时先选择家目录、当前目录、自定义目录或启动盘；
直接运行 `openclean analyze` 仍默认 `/`。扫描立即显示工作状态，`Q` 取消审阅、`Ctrl-C`
中断并恢复终端；返回已访问目录复用有界会话缓存，`R` 刷新。`I` 查看当前项详情，`E` 查看
全部问题，只读原因单独显示。提交选择前重新扫描相关层级，变化或不可执行项会撤销；
执行仍需 `--yes`、critical 二次确认和实时保护复核。历史安装包不会自动获得这些源码改进。

Clean/Purge 的逐项列表按 `I` 查看只读详情，方向键滚动、Esc 返回，选择保持不变。
Clean 的架构、语言、下载和镜像结果可按 `F` 浏览同次扫描的资源明细；Enter/I 查看单项，
不改变清理选择。文本 `scan/clean --details` 可展开相同证据，默认保留摘要。
详情显示已有年龄、句柄、保留期、SQLite、updater 等证据，不额外扫描。
只读诊断不是可清理对象；内部空闲页、年龄桶或逻辑上限也不是已经释放的空间。

```text
openclean scan [--domain DOMAIN] [--activity-guard codex|claude|both] [--json [--redact-paths]]
openclean clean [junk|dev|ai|trash] [selection options] [--yes]
openclean purge [PATH] [--activity-guard codex|claude|both] [selection options] [--yes]
openclean analyze [PATH] [--top N] [--select PATH] [--yes]
openclean optimize {ram,purgeable} [--json]
openclean ignore {list,add,remove}
openclean config [--analytics on|off]
openclean config --file-root ~/Downloads --file-root ~/Documents/Images
openclean config --clear-file-roots
openclean cat [--json]
```

连接 TTY 时，`clean`、`purge` 和 `analyze` 默认进入 curses 界面（含扫描页：Space
请求暂停/继续、Q 取消审阅）。JSON、管道、`--no-interactive` 或任何参数化选择 flag
走非交互流程；`--interactive` 显式要求全屏界面，需要 stdin/stdout 均连接终端。
模式矩阵与冲突规则见 [docs/MODES.md](docs/MODES.md)；完整参数、选择语义和 JSON
schema v2 以 `openclean <command> --help` 和
[implementation/README.md](implementation/README.md) 为准。

### 项目与 Homebrew 保护增强（0.24.0a4）

Purge 会阻断含 Git 索引跟踪内容、嵌套 `.git` 标记或 `*-keypair.json` 部署密钥文件名的产物；
检查失败、超时或预算不足也不会放行。Git 检查覆盖允许边界内的各级祖先仓库，并按文件系统
大小写语义查询，不因内层空索引或路径大小写变化放行。批量预检和逐项移动前重新检查，`--all`/`--yes` 不绕过。
显式扫描根不能位于依赖/产物目录内部；不敏感卷上的 `NODE_MODULES` 等大小写别名也不能绕过，
大小写语义未知时阻断。此内容策略只约束 Purge，不把 Analyze 的显式
critical 选择变成“所有 Git 项目都禁止清理”。

Homebrew 缓存增加运行状态、在途下载及锁保护，覆盖专用/通用缓存、Analyze、父子目录和
可信 `HOMEBREW_CACHE`。无法确认进程状态时阻断；发现 `.incomplete`、`.lock` 或锁目录时
保留原位，不按年龄推断已失效。识别执行程序及 shell/Ruby 脚本位置，不因查看 brew 文档、编辑脚本
或克隆 Homebrew 仓库而误报。覆盖 `/bin/bash -p …/Homebrew/brew.sh` 自动更新阶段，即使写入的是
普通 API 缓存文件也阻断。缓存/锁范围按文件系统大小写语义和 no-follow 身份识别，大小写别名不
解除保护；未知语义阻断。停止 Homebrew 不保证解除其它阻断。

主菜单 Purge 可选择默认项目根、Codex/Claude worktrees 或自定义目录；默认扫描根不变，
快捷入口不会创建缺失目录，也不删除 worktree 本身。Claude 会先要求输入项目根，再定位该项目内的
`.claude/worktrees`；配置过其它位置时使用自定义目录入口。显式预览示例（第二条在项目根运行）：

```bash
openclean purge ~/.codex/worktrees --json
openclean purge ./.claude/worktrees --json
```

Zig 新增 `.zig-cache`、`zig-out`，仅在相邻 `build.zig` 为普通非云占位文件并通过内容保护时
纳入候选；不跟随自定义输出路径，不新增无条件 `build/dist/bin` 或 Terragrunt 删除规则。

## 安全

| 操作 | 是否写入 | 可恢复性 |
|---|---|---|
| `scan`、不带 `--yes` 的 `clean` / `purge` / `analyze` | 否 | 不适用 |
| `analyze PATH --save-snapshot --yes` | 是 | 仅保存并轮换本机计量记录，不清理文件 |
| 普通 `clean` / `purge` / `analyze --yes` | 是 | 通常移到同卷 Trash |
| `clean trash --select EXACT_ROOT --include-confirm --yes` | 是 | 永久删除所选 Trash 内容 |
| Docker prune | 是 | 永久操作，不经过 Trash |
| `ignore add/remove`、`config --analytics/--file-root/--clear-file-roots` | 是 | 显式修改本地 `0600` JSON 配置 |
| `config --update-knowledge` | 网络 + 写入 | 验签后原子安装规则 |

`safe`、`confirm`、`critical` 是候选风险级别，不是数据价值保证。路径竞态、Trash
身份、Docker binding 和知识库安装细节见 [SECURITY.md](SECURITY.md)。

已发布 `0.24.0a1` 的 Agent `clean --redact-paths` 存在嵌套计划脱敏遗漏，不应直接公开其输出。
`0.24.0a2` 修复此问题，见 [CHANGELOG](CHANGELOG.md)；旧安装包不会自动更新。升级后重新 inspect，不沿用旧版本 Run 执行。

## 开发

```bash
make check
make test-focused TEST_PATTERN=test_agent_identifiers.py  # 按修改选择测试文件
```

本地默认使用 Python 3.11，无需安装开发依赖或其他 Python 版本。`make check` 仅检查语法和
CLI 启动；全量测试、Ruff、构建、归档和独立安装验证由 GitHub Actions 执行，结果以 exact-head CI 为准。
需要复现云端失败时才安装 `requirements-dev.txt` 并运行相应目标。文档分层见
[CONTRIBUTING.md](CONTRIBUTING.md)；缺口见
[implementation/TODO.md](implementation/TODO.md)。

## 仓库边界

| 路径 | 作用 |
|---|---|
| `implementation/` | Python 包、测试、隔离预览与发行检查 |
| `specs/` | OpenClean 行为与验收规格；参考依据、条件设计和未批准提案分别标注 |
| `docs/` | 架构、能力地图与功能预览 |
| `analysis/` | 受隔离的原始分析材料；禁止提交/读取 |
| `local/` | 本机过程材料；被 `.gitignore` 排除 |

本项目与 MacPaw 或 CleanMyMac **没有关联**，也不受其背书。产品名仅用于描述兼容目标
和研究背景。

## 许可证

本项目采用 [GNU General Public License v3.0](LICENSE)。当前公开的是源码与 CI 基线，
不是已签名的产品发布。
