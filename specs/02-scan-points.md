# 02 · 识别对象、范围与自有特色

> 文档 ID：OC-02 · 修订：2 · 更新：2026-09-08 · 状态：baseline
> 来源：SRC-GOAL、SRC-CODE、SRC-EXPERIENCE。不是参考产品的“扫描点全集”。

## 1. 规则如何进入产品

REQ-DETECT-001：新增识别对象必须说明定位根、结构/类型条件、排除条件、计量方式、
运行状态要求和动作边界。参考分类或个人怀疑是线索，不能单独成为删除依据。
VAL-DETECT-001：每个新增对象至少有对应正例、近似但不应命中的负例以及保护场景。

精确路径、模式、风险级、默认选择在 [scanpoints.py](../implementation/openclean/scanpoints.py)
与各专项 scanner 中维护，避免手抄另一份会漂移的删除字典。
本文保存用户功能和不能泛化的边界，不删除已有实现，也不因为旧规格列过路径就新增扫描点。

## 2. 经典五域

| 域与入口 | 当前识别主题与实现锚点 | 不能据此推出 |
|---|---|---|
| system / `clean junk` | 用户/系统缓存日志、Darwin 动态根、诊断报告、updater、启动项、语言资源；`SYSTEM_JUNK` 及动态发现 | 所有系统路径可删；root/FDA 可以替代 helper、SIP 或签名约束 |
| developer / `clean dev` | 包管理器/开发工具缓存、Docker 容量；`DEVELOPER_JUNK`、`docker.py` | 缓存名称证明无用户数据；Docker 所有资源都可 prune |
| project / `purge` | 项目标记发现与明确产物名，如 node_modules、.venv、构建缓存；`PROJECT_ARTIFACT_NAMES` 等 | 项目标记、源码、.git 或项目内任意 .Trash 都是产物 |
| ai / `clean ai` | Claude/Codex/Gemini/OpenCode 等既有工具路径、Codex 与 WorkBuddy 专项；`AI_TOOL_JUNK` | 整个工具 HOME、session、runtime 都是垃圾；只能服务 AI 软件 |
| trash / `clean trash` | 当前用户 Trash 和支持的挂载卷 Trash 根；`macos.py` | 清空所有用户或未选中的 Trash；可恢复的普通移动等于永久清空 |

REQ-DETECT-002：默认选择、风险门、精确选择与只读标记是不同维度。
AI 域默认不选；不可执行对象不因 `--all`、tier flag 或 `--yes` 获得动作能力。
VAL-DETECT-002：新增扫描点必须通过精确选择和默认选择回归，不附带选中同等级其它对象。

全分类批选跳过废纸篓。标记为逐项选择的共享依赖、离线存储和归档不能由批选覆盖。
Purge 对有歧义的目录先核实相应的工具标记或内部结构，缺少证据时降为 confirm 且须逐项选择。
整根可能混有配置或状态的目录不按年龄预选，含 Terraform 状态文件的 `.terraform` 阻断。
对应条件见[实现说明](../implementation/README.md#缓存保护与-purge)，扫描和执行前均须核实。

`analyze` 是独立占用分析入口，不是第六套垃圾规则；大目录仍需明确选择和 critical 确认。

### 项目内容与 Homebrew 活动保护

Purge 对候选内部的 `.git` 标记、`*-keypair.json` 部署密钥文件名及 Git 索引跟踪内容保留原位；
检查失败、超时或预算不足不能视为无保护内容。显式扫描根位于依赖/产物树或 Git 元数据内时
拒绝发现其内部项目；不影响从所属项目识别整项依赖。扫描和执行前必须复核，此策略不等于
禁止 Analyze 经 critical 授权处理任意 Git 项目。检查允许边界内所有祖先仓库，内层空索引不能
遮蔽外层跟踪；Git 路径查询须保留字面含义并尊重文件系统大小写语义，未知语义不得放行。
扫描根的产物/依赖祖先判定也须尊重所在文件系统大小写语义；不得用大小写别名绕过，也不得
在敏感文件系统上一律把不同名称归为同一路径。查询前保留 no-follow、云占位与保护规则约束。

Zig 只将相邻普通、非云占位 `build.zig` 对应的 `.zig-cache`、`zig-out` 纳入现有产物流程；
不从自定义构建参数推导额外路径，不泛化 build/dist/bin。worktree 快捷入口只选择明确范围，
不扩大默认项目根、不把 checkout 自身、源码或 `.git` 文件当作清理对象。

Homebrew 缓存的运行状态保护必须覆盖专用/通用扫描点、Analyze、父子目录及可信环境缓存根。
进程未知、疑似在途下载与锁标记保留原位，不能通过停止进程或按年龄判断自动解锁；锁目录不
作为清理对象。识别 Bash 执行 brew.sh 的自动更新阶段，普通 API 文件没有在途标记也不能在活动时
清理。Homebrew 范围及锁后代的大小写别名需经文件系统语义和 no-follow 身份复核，未知则阻断。

Caskroom 旧版本目录须同时核对回执 `source.version`、最新带时间戳安装元数据、当前版本目录
及已安装入口；仅严格更低的顶层版本目录可成为 developer 域 critical 精确选择可执行候选。
当前支持 binary、manpage、shell completion 的直接链接；生成式补全只核对当前源及独立普通
输出文件，`zap` 声明不作为安装证据且不访问其目标。app/pkg、脚本钩子及无法核实的入口保持只读。
当前声明的安装入口逐组件验证，要求直接链接；含 `..` 的目标仅在中间组件均为真实目录时
逐层回退解析，穿过符号链接的回退拒绝。prefix 链接目录有界枚举覆盖 manpage 章节及嵌套 binary。
残留入口按最终目标所属 token 判定：逐组件核实中间及末级链接，先展开链接再处理 `..`，
覆盖正常 Homebrew `opt` 链接及 prefix 外转回旧版的链路；指向本 token 非当前版本时阻断。
核实为其它软件的入口或已失效入口不影响当前 token；循环、预算超限、路径变化或保护检查失败仍阻断。
历史 JSON 中记录的绝对 target 也须核对，
已移除入口可通过，无法核实的历史 Ruby/未知类型保持只读。链接归属须核对大小写别名的
文件系统语义和对象身份；安装检查、枚举、解析与句柄快照在整次扫描内复用，覆盖 scanner
到共享 guards 的调用链；新扫描与执行复核重新读取。
Caskroom 子路径（含 Analyze 入口）按 token/版本 槽位重判并复核句柄；句柄匹配按组件核对大小写
别名的对象身份，覆盖候选自身及后代路径；Caskroom 根、包含它的祖先、token 根与安装证据目录不可清理。
不存在的 Caskroom 和名称近似 sibling 不扩大保护范围。已安装定义支持 `.json`、
`.internal.json` 与 `.rb`。同版、更高、不可比较、证据缺失或相互矛盾均阻断，不因回执单一字段放行。
安装证据及祖先须先经过 ignore/protect、no-follow、云占位、属主与文件系统检查，再做有界读取；
不得执行 Ruby 定义。仅绝对环境 prefix 可追加扫描根。
执行前经 `homebrew-caskroom` 范围重发现根、复核身份和版本四元组，并重查进程与打开句柄；
brew 活动、句柄存在或必要状态未知均拒绝。`.metadata` 与 token 本身不是清理对象，不调用 brew。
验收见 `test_caskroom.py`、`test_homebrew_guards.py`；测试须隔离默认根并断言实际移动来源和目的地。

## 3. 承接个人经验与已有诊断

REQ-DETECT-003：复用下表能力和 [EXPERIENCE](../docs/EXPERIENCE.md) 的来源映射；
缺少某个 pack 不等于该能力不存在。只读识别有产品价值，但不是动作完成。

| 主题 | 应当解释的证据 | 识别/处理边界 |
|---|---|---|
| 多工具 retention | 文件数、已分配/逻辑容量、7/14/30 天桶、句柄与测量限制 | 桶可重叠；年龄不直接授予整根删除 |
| Codex staging | 精确 marketplace 子目标、空目录或配置/正式安装相同副本、静置期、完整性 | 经典 CLI 逐目标 critical 选择；.tmp/.staging 父目录、恢复备份和未知布局保护，Agent 动作仍关闭 |
| Codex Git 空壳 | 临时根下已验证空骨架、所有节点 mtime/ctime、运行与句柄 | 普通仓库、有内容/工作状态的近似结构排除；经典 CLI 逐目标 critical 选择 |
| Codex HOME 材料 | 一级元数据、备份/示例名称线索、支持的 profile、配置中的模型路径引用与未知归属 | 目录不递归；不读材料、凭据或数据库正文；额外/小文件/未发现引用均不等于可删 |
| Codex SQLite | page/freelist、内部空闲、WAL/SHM/journal | 不读业务行、不在线 VACUUM、不删除 DB/sidecar |
| Crashpad | sidecar 与同名 dump 配对、近期项、数量 | 不删除配对 .dmp；聚合证据不等于动作目标 |
| Qoder/updater | staged/installed 版本与应用存在性、Darwin 临时副本 | 当前/待升级/未知版本不能作旧版本残留；临时副本诊断保持只读 |
| 浏览器 CacheStorage | 已支持浏览器的 Default/Profile 范围内占用与年龄 | 不读取 origin 数据或删除 Cookies、Login Data、IndexedDB、整个 profile |
| deleted-open | device/inode 去重、进程/句柄、逻辑大小上限 | 已解除链接，无可直接删除路径；potential/reclaimable 为 0 |
| Darwin 临时副本 | 动态根、已知结构、年龄及归属 | 不把整个临时根视为可删 |
| WorkBuddy | expired 后缀、numeric Worker 整组年龄、精确 Electron 缓存 | 以下专项要求，全部只读 |

VAL-DETECT-003：专项 JSON/文本/详情解释使用本次 Item 证据，不额外读取正文，不把诊断字节计入可回收。

ZCode Bash 输出由 `DARWIN_USER_TEMP_DIR` 定位。只统计 `zcode-bash-<六位字母数字>` 一级目录下，
位于 `sess_<UUID>` 或 `sess_subagent_agent_<UUID>` 内的普通 `call_*-stdout.log` 文件。
文件数量、占用、最近写入时间和保留期桶均按匹配文件计算。打开句柄计数覆盖该目录及其后代。
扫描跳过其它属主、符号链接、云占位与跨文件系统对象，单目录最多检查 10000 个条目。
在 `scan --domain system` 和 `clean junk` 中复用只读 retention 结果，验收见 `test_storage_diagnostics.py`。

Codex HOME 材料只读审阅使用现有子集诊断；最多 512 个一级项、32 个配置、每配置 1 MiB。
配置只提取用户 config/profile 的模型目录与指令路径，解析失败或预算耗尽必须报告不完整；
不推断项目、脚本、CLI 或内嵌模板是否仍使用材料。Git 空骨架超出结构检查预算时保留已确认
部分结果并报告不完整，不能因数量大就显示为空。验收：`test_codex_home.py`、`test_storage_diagnostics.py`。

REQ-DETECT-003b：经典 Codex 精确候选仅限默认 HOME 的 `.codex/.tmp/git-*` 和
`.codex/.tmp/marketplaces/.staging/marketplace-upgrade-*` 直接子目录。Git 检查默认 HEAD、
空 objects/refs，允许普通 `.DS_Store`；所有节点最新 mtime/ctime 满 24 小时。
staging 满 7 天且为空，或有受支持 manifest、安装元数据、相同配置来源和正式安装的相同
目录/普通文件内容（SHA-256 比较，普通 `.DS_Store` 除外）。正式安装或来源未知时不执行。
两类要求同用户、同设备、无链接/云占位/保护项，Codex 退出且句柄状态已知为零；
critical、默认不选，精确选择后经 `codex-transient` 范围及根身份复核移入同卷 Trash。
执行期重新检查以上事实；父容器、内部文件和脱离专用 scope 的泛化候选不能绕过。
Git 目标预算 32768、staging 2048；超限保留已检查前缀且阻断该组动作，取消保留并阻断已检查项。
根枚举超过 65536 项时报告检查失败。逐目标容量与 diagnostics 汇总分开，避免重复计量。
同次 `diagnostics[].block_reasons` 按 `code`/`message` 汇总 `count`，区分结构缺项、HEAD、
真实 Git 数据、安装/配置/revision/内容和运行条件；单项仍使用现有 `action_block_reason`。
取消时所有已检查项不可执行、摘要可执行数归零。Codex 执行期保留整批预检以及每项进入动作和
源/Trash fd 打开后的两次完整复核；后者覆盖 Trash 准备期间变化，不复用此前进程/句柄快照。
VAL-DETECT-003b：`test_codex_artifacts.py` 覆盖正/负结构、配置/安装关系、状态未知、变化复核、
精确选择、临时 Trash、两万目录、部分结果、取消；`test_agent_clean_exec.py` 覆盖合成审批不能绕过。

Codex Electron 补充精确缓存子目录时沿用运行保护、confirm 与默认不选；不递归扩展任意
profile/partition，不包含登录、历史、会话和组件目录。Service Worker/CacheStorage 保持
retention 只读诊断，年龄不构成删除依据；测试须覆盖近似名称、symlink、ignore、应用运行
和扫描后启动，以及已退出时仍无法执行 CacheStorage 清理。

## 4. WorkBuddy 的具体经验约束

REQ-DETECT-004：expired 日志只匹配有效日期的
`logs/YYYY-MM-DD.expired-<13位毫秒时间>-<8位小写hex>/`，不是 `.expired-*` 前缀。
正常日期日志、sandbox/update、symlink 和近似名称不因相似而命中该结构。

REQ-DETECT-005：numeric Worker 按整组文件及目录最新 mtime 判断年龄；
跳过保护/云占位/跨卷对象或发生错误时，整组年龄为未知，不拿剩余旧文件推断完整组。

REQ-DETECT-006：Electron 只识别 `app/session` 和 `Partitions/*` 下的
`Cache`、`Code Cache`、`GPUCache`、`DawnGraphiteCache`、`DawnWebGPUCache`。
保留 Cookies、IndexedDB、Local Storage、binaries、plugins、skills、项目、会话和历史。
已有两个 BundleMigration ID 的归属保护继续有效，不泛化名称相似目录。
两个 ID 的已知暂存 app/ZIP 还须分别通过 updater 版本判定；运行进程已退出不代表暂存
更新已安装。不得用另一代 ID 的安装应用、最高版本或应用名称替代缺失的版本归属证据。

VAL-DETECT-004/005/006：[test_workbuddy.py](../implementation/tests/test_workbuddy.py)
覆盖正反名称、整组年龄、跳过与预算、session/Partitions 范围、经典/inspect 共用和拒绝执行。
新增清理动作需要新的对象与前后证据，不能把此只读规格改成执行授权。

## 5. 大文件只读扫描

`large [path]` 是用户批准的文件级占用发现增强，与五域垃圾扫描和一级目录 Analyze 并存。
默认扫描家目录、表观大小至少 100 MiB、显示最大的 50 个普通文件；支持显式目录、大小
阈值、显示数量、扫描项预算、已有 ignore/protect、JSON 和路径脱敏。不提供选择或删除参数。

REQ-DETECT-007：只读取元数据，逐级排除 symlink、云占位和保护路径，限制在扫描根所在
设备与文件系统；不能因文件很大而把它归为垃圾。包含所选范围内普通应用/缓存文件，
不默默排除五域扫描点。硬链接按 device/inode 保留一个已发现路径、容量只计一次。
单文件表观大小用于筛选和排序，已分配块独立报告；mtime 仅表示修改时间，不冒充访问日期。

REQ-DETECT-008：所有结果零预选、不可执行、reclaimable 为 0。默认最多检查 200000 个
目录项，权限/元数据失败或预算耗尽保留部分结果并返回 complete=false/exit 1；取消返回
exit 130。显示 top 截断与扫描不完整分开，合计覆盖全部已匹配文件，不只当前显示列表。
有意跳过的类别与数量必须可见，complete 仅表示已完成该边界内的遍历，不承诺全盘可访问。

VAL-DETECT-007/008：临时夹具覆盖递归、阈值/排序/top、物理/逻辑计量、硬链接、ignore、
symlink、dataless 根与后代、跨文件系统、消失/权限、预算/取消、JSON 脱敏和拒绝执行参数。

## 6. 应用与文件类型识别

经典 system 域新增只读应用架构、Chrome 旧 framework 组件、Downloads 文件和镜像审阅，
语言审计扩展至嵌套及混合本地化资源。注册、计量和输出以 [类型识别契约](../docs/RECOGNITION.md)
为准。新增只读对象不可因风险参数、同路径合并或聚合锚点获得执行资格。

`scan --file-root` 明确覆盖保存范围或默认文件审阅根，要求 system 域；不改变其它扫描根。
保存范围由 config 管理，供 scan system 与经典 clean junk/clean 共用；离线根报告不完整，
不静默回退。镜像与普通
下载一次遍历、唯一归属。未挂载不等于不使用，mtime 不等于下载或最后使用时间。

应用架构须校验 header、slice 边界与 CPU 信息；语言未知保留未知；Chrome 旧组件须核对
已安装版本、组件元数据和 Current，不凭版本目录名或目录年龄决定旧更新。
验证入口：`test_application_resources.py`、`test_recognition_gaps.py`，并保留既有保护回归。

## 7. 实现与测试

- 经典发现：[test_scan_point_expansion.py](../implementation/tests/test_scan_point_expansion.py)、[test_system_junk_discovery.py](../implementation/tests/test_system_junk_discovery.py)、[test_project_purge.py](../implementation/tests/test_project_purge.py)。
- 专项诊断：[storage_diagnostics.py](../implementation/openclean/storage_diagnostics.py)、[workbuddy.py](../implementation/openclean/workbuddy.py)、[test_storage_diagnostics.py](../implementation/tests/test_storage_diagnostics.py)。
- updater/进程：[test_updater.py](../implementation/tests/test_updater.py)、[test_process_protection.py](../implementation/tests/test_process_protection.py)。
- WorkBuddy 两代 updater、Codex 缓存及受限环境路径：[test_cache_gap_regressions.py](../implementation/tests/test_cache_gap_regressions.py)。
- 大文件只读发现：[test_large_files.py](../implementation/tests/test_large_files.py)。
- 动作边界：[06](06-system-flow.md)、[07](07-predicate-engine.md)。

不在本文设“每个软件都建包”的目标，也不保留未经证实的厂商私有路径字典。
具体覆盖与未实现项仍由能力地图和 TODO 维护。
