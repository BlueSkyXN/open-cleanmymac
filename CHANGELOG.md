# Changelog

[README](README.md) · [能力地图](docs/CAPABILITIES.md) ·
[功能预览](docs/PREVIEW.md) · [架构](docs/ARCHITECTURE.md) ·
[安全](SECURITY.md) · [规格索引](specs/_index.md)

本文件记录用户可见变化，格式参考 Keep a Changelog。GitHub Releases 是唯一发行渠道；
项目不通过 PyPI、Homebrew 或其他包管理器分发。具体发布状态、tag 和附件以发行页为准。

## [Unreleased]

### Added

- Analyze 在同一会话中按 `R` 刷新后显示本层占用变化，按 `V` 查看包含列表外项目的只读明细。行式浏览用 `r` 刷新。分别显示可比项净变化和卷可用空间差值。
- Analyze 可用 `--save-snapshot --yes` 保存本机计量并比较上次结果，`--compare latest` 跨会话只读对比，`--list-snapshots` 与 `--diff BEFORE AFTER` 离线查询。普通分析不写历史，快照与清理选择互斥。
- 部分计量和无法计量的条目分别标出已测容量和“未测”。漏扫、硬链接归属变化及同名替换等情况单列，不推算清理收益。保留原有 JSON、选择和执行约束。

### Fixed

- JSON 脱敏按完整路径分配编号，避免 `a=~` 和 `b=~` 等不同文件共用同一编号。
- Analyze 拒绝快照自比，保存和列表的文本摘要区分未测与实测零字节。全部跳过时净变化显示未知。
- Analyze 核对可识别的跨层硬链接归属。部分项目无法比较时，明细和窄屏摘要明确标示可比项小计。
- Analyze 排除快照目录的大小写别名，拒绝晚到的旧计量覆盖较新快照。历史文件替换后，区分目录同步异常和保存完成后的报告中断，保留本次快照编号。

## [0.25.0]

稳定版保留 `0.25.0a1` 验证过的功能和清理保护。发行包以 `0.25.0` 重新构建；
除此之外，只更新版本标识、安装说明和打包检查，不增加清理范围或改动默认行为。

## [0.25.0a1]

此 Alpha 版本包含此前 `0.24.0a6` 准备稿的清理保护更新。批量清理范围已收紧，
脚本遇到退出码 `1` 时请先核对 `cleanup.outcomes[]`，确认哪些目标已处理，再决定是否重试。

### Added

- 经典 `purge` 和含 project 的 `scan` 新增可选的
  `--activity-guard codex|claude|both`。按工作树核对活动索引；只增加保护，不认定项目闲置。
  命中、索引不可确认或执行前身份变化时保留原件。默认关闭，不改原有预选逻辑。
- 项目产物 JSON 新增 `project_review`，文本和 TUI 说明同卷移动即时释放 0 B、
  清空后净释放量未知，并区分取回原件和重建产物。未新增删除范围、自动重装或会话回放。

### Fixed

- 分开普通移动与永久清空，阻止同批清空刚移入废纸篓的文件。
- 经典清理入口统一在执行前重读保护规则。普通文件和目录在同一次审阅后出现新增、替换
  或修改时停止处理变化的目标，预检发现变化时整批不启动。清空废纸篓时逐个复核文件，
  保留执行中发现已变化的文件。
- 进程检测排除当前 PID，并区分常见 OpenClean 审阅参数与应用启动命令。
- Clean、Purge、Analyze 汇总页可滚动和翻页核对完整路径。扫描不完整时提前提示。

### Changed

- 全分类 Clean 的批选跳过废纸篓。部分开发缓存、网页存储、Xcode 归档和缺少相应工具标记
  的项目产物需逐项选择。Purge 阻断含 Terraform 状态文件的 `.terraform` 及包含它的上级产物。
- 扫描不完整时批量清理停止，全屏界面只预览。精确指定且已独立核实的目标在不受漏扫影响时
  仍可移入废纸篓。范围与参数见[实现说明](implementation/README.md#选择与执行)。

## [0.24.0a5] - 2026-12-02

Purge 会披露搜索深度和跳过的目录，权限失败或深度截断时
返回不完整状态。Analyze 文本预览补全显示范围以外的选择。ExFAT 的同卷移动在预览阶段阻断。
经典预览区分可操作候选占用和预计即时释放量，执行回执增加各本机卷的可用空间变化。
从主菜单完整审阅后可直接输入 `--yes` 复用本次勾选。无参数 `optimize` 汇总两项维护任务的状态。

### Added

- `scan --domain system` 和 `clean junk` 新增 ZCode Bash 输出只读诊断。
  按匹配的会话输出日志报告占用、文件数和写入时间，另报目录下的打开句柄数。
- 经典 `clean/purge --select-file FILE`：从最多 50000 项、8 MiB 的非空 JSON 数组精确选择路径或
  资源 identifier，重新扫描后一次索引匹配；保留风险授权、预览和逐项复核，空清单或失效目标拒绝。
- Codex 临时对象的阻断说明细分为缺项、空/异常 HEAD、实际 Git 数据、安装元数据/配置/正式安装
  缺失及 revision/内容差异；JSON diagnostics 与文本提供按原因计数。
- Codex 临时对象接入经典 `scan/clean ai`：Git 空骨架静置满 24 小时，marketplace 升级暂存
  静置满 7 天且为空或有配置对应的正式相同副本时，提供 critical 精确选择和同卷 Trash 动作。
  执行前重新检查结构、mtime/ctime、安装来源/内容、配置引用、进程和句柄；新增
  `codex-transient` 清理范围，父目录及内部叶文件不能通过通用清理绕过。
  Git 精确候选预算 32768 个，超限和取消保留已检查项并阻断，汇总进入 diagnostics 以避免重复计量。
  工作树、个人材料、example、恢复备份和 daemon 发行包不纳入；Agent 生产策略保持只读。
- Codex HOME 一级材料只读审阅：`scan/clean ai --details` 和 TUI F 区分 Finder 元数据、
  备份/示例、命名 profile、配置引用、额外资料和待确认归属。复用有界 no-follow 遍历，
  只读有界 config/profile 的模型路径键，不递归材料目录或读取凭据正文；JSON schema v2
  增加只读 `codex_home` 诊断类型，不改变 Item 字段和清理资格。
- Homebrew Cask 旧版本目录识别：developer 域核对安装回执、最新带时间戳安装元数据、
  当前版本目录和安装入口。仅已核实的严格更低版本可经 critical 精确选择移入同卷 Trash；
  当前支持 binary、manpage 和 shell completion 链接，其它安装类型或证据不一致保持只读。
  `homebrew-caskroom` 范围限定 token/版本结构，保留 `.metadata`，不调用 brew 命令。

### Fixed

- 修复 `/var/folders` 与 `/private/var/folders` 混用导致的目录句柄漏报。
  核对目录身份后同时匹配两种写法。
- Codex 配置嵌套过深时保留 HOME 材料审阅并报告引用检查不完整，临时清理候选保持阻断；
  同次扫描复用解析失败结果，避免每个候选重复解析异常配置。
- 大量精确 selector 改用索引匹配，避免每个 selector 重扫整个候选列表。Codex 的两次准备后
  完整检查合并到源/Trash fd 打开后的最终检查，保留每目标新鲜进程/句柄和结构复核。
- Codex Git 临时空骨架超出 8192 个名称候选时保留有界部分结果并报告不完整，避免整组汇总消失。
- 修复无关 Homebrew `opt` 链接使全部 Cask 旧版本候选误阻断的问题：残留入口逐组件核实
  最终归属，先展开链接再处理 `..`；仍引用旧版、循环、保护检查失败或路径变化时继续阻断。
  链接核实失败时补充具体入口及组件路径；当前安装入口、安装记录和清理目标保留严格检查。
- 修复大量手册链接重复检查共同祖先而耗尽预算的问题：同批解析复用组件元数据，结束后
  重新核对身份、链接及文件修改时间；共享祖先目录中的无关活动不使检查失效。
  保留项数、时间、跳数与执行前复核限制。
- 修复全局链接检查或目录计量耗时较长时，后续软件目录身份复核误报超时的问题；
  prefix、安装元数据与计量后的身份复核分别计时，错误消息区分项数和时间预算。
  全局 prefix 使用 20 秒时限，单个软件证据复核保留 5 秒时限；验收工作流支持单独选择 Caskroom 套件。
- Analyze 选择整个 Caskroom 或包含它的父目录时阻断，避免整体移走当前安装与元数据；
  不存在的根和名称近似目录保持原有行为。
- Caskroom 历史入口核对覆盖 manpage 章节、嵌套 binary 和历史 JSON 记录的绝对 target；
  末级仍为符号链接时继续有界核实最终目标，避免清走多层入口仍在引用的旧版；循环和检查失败时阻断。
  链接目标大小写别名按文件系统语义与身份判断。目录枚举和解析跨 token 复用，执行时重查。
  新增一次性 runner 专用 `caskroom` 验收套件，覆盖真实安装、升级、失败回滚及合成残留清理。
- Caskroom 安装链接逐组件验证：含 `..` 的目标仅在无符号链接组件时逐层回退解析，
  穿过符号链接的折叠回退（如 `2.0/bridge/../bin/tool` 实际指向旧版）判为指向旧版本；
  prefix 链接目录全量核对残留链接，历史版本记录过且仍指向旧版的入口阻断清理。
- Caskroom 子路径（含 Analyze 生成的父目录与版本内子目录）按 token/版本 槽位重判，
  当前版本不可清理；token 根与 `.metadata` 等安装证据目录不可清理；选中槽位执行前
  重查打开句柄，检测失败拒绝。
- Caskroom scanner 与共享 guards 在同次扫描内复用安装检查、prefix 链接解析和句柄快照，
  避免普通 scan/clean/analyze 入口逐候选重复枚举或调用 lsof；新扫描和执行阶段重新检查。
  链接归属按目标 token 判定，单一 token 的残留链接不再
  阻断其它 token；扫描预算为链接解析单独配额，不再因 prefix 链接数量耗尽。
- 打开句柄匹配按组件核对大小写别名的对象身份（dev/inode 相同才视为同一对象），
  覆盖候选文件或目录自身及后代路径，修复 Analyze 精确选中文件时等长别名漏报句柄。
- Caskroom 候选目录计量在检查点响应取消；用户显式忽略整个扫描根时静默跳过，
  不再报告为文件系统故障；已安装定义补充支持 `.internal.json`。
- Caskroom 扫描和执行共用有界安装证据检查：回执及祖先经过 no-follow、ignore/protect、
  云占位、属主和文件系统校验；实际安装入口仍指向旧版时阻断。执行前重新获取打开句柄，
  句柄或进程状态未知均拒绝，版本变化使旧选择失效；相对 `HOMEBREW_PREFIX` 不作为扫描根。
- Caskroom 测试显式限制临时扫描根并核对移动来源和目的地，避免误选本机默认根中的同名版本；
  修复测试回执未关闭文件的告警。

## [0.24.0a4] - 2026-10-13

Alpha 功能与修复版：补齐应用资源和文件类型只读识别、保存审阅范围与资源明细，
完善扫描暂停/取消和 Analyze 浏览，并加固 Purge/Homebrew 保护。经典 JSON schema v2
和清理授权条件保留；新增类型诊断不可执行，Optimize 与生产 Agent 策略仍未启用。

### Added

- 文件审阅支持 `config --file-root` 保存整组目录、`--clear-file-roots` 恢复默认；
  scan system 与经典 clean 复用，显式 scan --file-root 优先。离线根报告不完整而不静默回退。
- 文本 `scan/clean --details` 与 Clean TUI 的 F 资源列表展示同次架构、语言、下载和镜像
  证据；可逐项查看和翻页，资源行不改变清理选择，未新增清理动作。
- 新增应用内 Mach-O 多架构只读扫描，校验 fat 表与 slice，报告其它 CPU 架构逻辑字节；
  扩展语言资源审计至嵌套框架与混合 `.lproj`，开发语言未知不再被误解为没有资源。
- 新增 Google Chrome 旧 framework 组件识别，核对应用版本、组件元数据和 Current 指针；
  仅诊断，不修改签名应用或启用旧组件删除。
- 新增 Downloads 普通文件和磁盘镜像审阅；`scan --file-root` 可重复指定只读根。
  镜像格式和挂载状态保留未知，开发文件上下文单独显示，不把未挂载或较旧当删除依据。
- JSON schema v2 增加可选 `diagnostics`，报告专项证据和扫描覆盖；保持 Item/Run 持久化字段。
  新子集诊断不互相覆盖，架构/旧组件/下载/镜像容量单列，原有清理选择与保护条件保留。
- 新增真实环境验收工作流 `acceptance.yml`（手动/每周触发，不进 PR 检查）：在一次性 macOS
  runner 上启动真实 `brew update`/`brew fetch` 验证并发阻断与恢复、在真实缓存验证在途文件保护，
  并挂载 case-sensitive APFS 与外置卷验证 Git 大小写分支及 `.Trashes` 跨卷移动。脚本带本机执行
  门禁，结论以运行日志为准，不写入文档。
- 验收工作流扩充四个真实套件：Zig 工具链真实构建产物、Xcode DerivedData（swift package +
  xcodebuild）、ExFAT 卷（含 Trash 移动分支的如实记录）与 APFS Unicode 规范化精确选择语义；
  另为 CI 增加每周 main 防漂移 schedule，并新增只记录不拦截的性能基准 job（artifact 保留 90 天）。
- Purge 增加有界内容保护：Git 索引跟踪内容、产物内部 `.git` 及 `*-keypair.json` 阻断清理；
  检查失败不放行，扫描与执行前均复核。无 Git 项目继续可用，支持 monorepo 和 linked worktree。
- Zig 识别 `.zig-cache`、`zig-out`，要求相邻普通 `build.zig` 并沿用内容保护；不扩大到任意 build/dist/bin。
- 主菜单 Purge 增加范围选择与 Codex/Claude worktree 快捷入口；显式命令和默认扫描根保持不变。
- `clean`/`purge`/`analyze` 新增 `--interactive` 显式进入全屏 TUI：需要 stdin/stdout
  均连接终端，不能与 `--json` 或参数化选择组合，冲突在扫描前以 `invalid_mode_options`
  拒绝（exit 2）；显式请求失败不静默改走其他模式。模式判定集中到
  `openclean.display_mode`，契约矩阵见新增 [docs/MODES.md](docs/MODES.md)。
- clean/purge/analyze 共用统一扫描页：`Space` 请求暂停/继续（“已暂停”仅在实际任务
  到达暂停点后显示），`Q` 取消审阅（exit 0）、`Ctrl-C` 中断（exit 130）；取消后等待
  扫描线程收尾。clean/purge 显示任务清单与任务进度，Analyze 显示已检查一级项数与
  当前处理对象；扫描转审阅边界清理过期按键，Q 优先、Space/Enter 不泄漏进审阅页。
- Analyze 浏览新增三态选择标记（`[ ]` 未选、`[x]` 已直接选择、`[-]` 目录内有独立选择、
  `[x] 随上级` 被祖先选择覆盖）与全局/当前目录两层选择汇总；目录整体或被上级选择时
  如实标注，不拆算父项计量。精确选择集合与执行语义不变。
- Clean/Purge 逐项列表显示本分类已选汇总；主菜单 More 新增“命令速查”（curses 与
  行式菜单均可用）。

### Changed

- 无 `--yes` 的汇总页标题改为“选择预览”；Analyze 执行确认明确写“移动到同卷废纸篓”。
- 面向用户的列表把 `safe/confirm/critical` 显示为“可选择/需确认/需重点确认”；内部
  枚举与 JSON 字段不变，详情页保留原始枚举。
- 文本空结果区分“扫描完成，没有发现候选”“扫描不完整，部分位置无法读取”“用户取消”；
  仅对完整扫描使用“未发现/没有发现”结论。Analyze 的 E 问题列表区分“问题”与“提示”。
- 主菜单 Analyze 先选择分析范围；显式 `analyze [path]` 的参数及默认 `/` 保持。
- Analyze 扫描在后台运行，先显示加载状态并分批反馈；Q/Ctrl-C 在等待线程收尾前传递取消，
  保留已完成候选，取消不显示为扫描成功。SIGINT 返回 130，curses 退出恢复终端。
- 返回目录复用有界会话缓存与光标，R 刷新；提交选择前重新分析来源，变化或不可执行项撤销，
  执行仍需既有授权、critical 二次确认和 live 复核。缓存不持久化。
- Analyze 新增 I 详情、E 全部问题及明确只读原因；补充仅浏览的零占用行，未知容量不伪装为零。
  正常提交承接当前及所选来源的完整性，部分结果返回 1；主动取消审阅保持既有语义。
- 同次保护上下文复用静态路径表；Analyze 采用有界批次调度，保留全局硬链接归属、云与文件系统
  边界。默认单 worker；内部基准支持并发对照，不新增 CLI 参数、依赖或清理范围。
- 新增临时 HOME 性能基准及异步/PTY 回归验证。JSON schema v2 与 top 的显示截断语义保持。
- 兼容期默认路由保持不变：TTY 下自动进入 TUI 的行为未迁移；相关迁移将单独决策。

### Fixed

- JSON 路径脱敏覆盖镜像格式描述中嵌入的原始路径，包含未出现在其它结构化字段中的路径。
- 保存的文件审阅根与普通清理候选同路径时，只读诊断不再造成 `--select` 歧义；普通候选的
  风险确认、阻断和重复匹配检查保留，诊断项仍不可选择执行。
- Chrome 旧组件判断验证 Current 指向的实体及 framework 元数据，扫描结束再次核对；
  悬空指针、链接替身、元数据矛盾或当前组件变化时保持未知和不完整。
- Chrome 资源遍历的主动暂停不消耗元数据检查时间预算；读取失败或超时不再误报为版本变化。
- 嵌套语言和 Chrome 版本目录在交给子遍历前检查文件系统边界，跨界对象跳过并报告。
- Homebrew 识别脚本执行位置上的 `brew.sh`，覆盖 Bash 自动更新阶段直接写入普通 API 缓存文件
  的情况，不依赖 `.incomplete`/`.lock` 才阻断；文档查看和脚本编辑仍不视为运行。
- Homebrew 缓存、锁范围及后代按文件系统大小写语义和 no-follow 身份判断；不敏感卷上的小写
  别名、父项、环境缓存及锁内部选择不能绕过，未知状态阻断，不全局小写化用户路径。
- Purge 的依赖/产物祖先限制按文件系统大小写语义匹配，阻断 `NODE_MODULES` 等别名；敏感卷、
  相似名称及限定子目录保持边界，扫描和执行前共享检查。
- Purge 在内层仓库索引未命中后继续检查允许边界内的外层仓库，防止外层跟踪源码被漏判；Git
  查询按文件系统大小写语义保留字面匹配，大小写能力未知时阻断，不因磁盘与索引名称差异放行。
- Claude worktree 快捷入口改为先选择项目根，再扫描其 `.claude/worktrees`；不再固定到 HOME，
  自定义 worktree 位置继续使用自定义目录入口。Codex 默认快捷位置保持。
- Homebrew 进程判定只匹配执行程序及 shell/Ruby 的脚本位置，不再因 `man brew`、编辑 brew 脚本
  或克隆 Homebrew 仓库而误报。Analyze 取消测试同步透传 checkpoint，保留已完成候选的原断言。
- 显式 Purge 扫描根位于 node_modules 等依赖/产物目录或其后代时拒绝深入，避免将包内产物作为独立项目清理。
- Homebrew 缓存补充运行状态、在途下载和锁范围保护，覆盖专用/通用扫描点、Analyze、父子目录及
  可信环境路径；扫描后启动和新增在途文件会阻断执行，不删除锁。探测失败如实报告不完整。
- 暂停确认等待所有活跃工作线程到达检查点，不因一个线程暂停而掩盖另一个线程的阻塞 I/O；
  协调线程等待子任务不计作文件操作，动态扫描器也在真正开始时报告 started。
- Analyze 当前处理路径来自实际候选/目录访问，不把排队的批次标成并行执行；
  已启动扫描后的界面失败明确返回错误，不再回退并重扫。
- 任务图在中断时先通知扫描取消，再等待线程，防止程序化 CLI 的 SIGINT 卡在收尾；
  任务提交阶段也覆盖取消，有限周期等待确保送达工作线程的 SIGINT 能由主线程及时处理。
  非交互扫描的信号处理器只记录请求，扫描检查点协作退出，收尾后再返回 130，避免异步
  KeyboardInterrupt 打断线程锁操作；扫描结束恢复原信号处理器。
  Analyze 本层批量选择一次性合并，避免逐候选重复遍历全部已有选择。
- Analyze 取消时，即使停止画面绘制失败或线程收尾期间再次收到 Ctrl-C，也等待工作线程的
  完成信号后退出；终端错误不掩盖原有中断，输入模式始终恢复。
- 子目录分析失败后，无论父目录能否命中会话缓存，都保留并显示失败原因。
- 大量问题记录不再导致每次按键重复逐行比对全部路径；问题详情按窗口需要增量排版，
  滚动复用已排版文本，窗口宽度变化时重新计算，保留完整问题内容。
- 终端缺少 TERM 环境变量时，扫描界面在初始化 curses 前即拒绝并回退文本流程；
  避免同进程内反复失败的 initscr 在 macOS 上直接中止进程。

## [0.24.0a3] - 2026-09-20

Alpha 功能版；新增只读大文件扫描与 Codex 浏览器缓存识别，打磨 CLI/TUI 终端呈现并适配
浅色与深色终端。生产清理策略、选择语义和 JSON schema v2 不变；新增扫描项默认不预选，
清理动作仍需 `--yes` 与既有保护条件。

### Added

- 新增 `large [path]` 只读递归大文件扫描：表观大小阈值/排序、独立已分配块计量、
  top 与扫描预算、硬链接去重、ignore/protect、云占位/链接/跨文件系统跳过和 JSON 脱敏。
  默认家目录、100 MiB、前 50 项；权限/元数据失败或预算耗尽报告部分结果，取消返回 130。
  修改时间不冒充访问日期；命中项零预选、不可执行，不提供删除参数。

### Fixed

- 新版 WorkBuddy `com.tencent.workbuddy.mac.BundleMigration` 接入现有 updater 状态机，
  应用未运行也会保护待安装更新；保留旧 ID 支持、版本不明/缺失阻断和执行前实时复核。
- Analyze 已枚举的子项在计量前消失时，保留其余结果，返回 `path_disappeared`、
  `complete=false` 和退出码 1，不再把不完整扫描报为成功；普通可选扫描点缺失行为不变。
- 清理结果不再把永久删除计量称为“永久释放”；文本回执说明操作计量不等于磁盘可用空间
  净增量，TUI 确认页同步准确描述不可恢复的删除操作，JSON 字段和执行权限不变。
- Purge 不再将整个 `.vitepress` 当作可重建产物，只识别其一级 `cache`、`dist`，
  保留配置、主题源码和相似名称目录；年龄预选与精确选择规则不变。
- Clean、Purge、Analyze 与执行器共用应用/updater 范围保护；静态归属、已注册扫描点和
  有界 bundle ID 查询覆盖精确根、后代及包含实际已知子项的父容器，不匹配相似名称。
  同路径分类合并保留运行保护和不可执行原因，不因环境变量或 Analyze 入口绕过保护。
- 含 updater 暂存区的父目录/子目录要求重新扫描并精确审阅受支持的 updater 根；
  同路径合并保留完整版本证据、`critical` 与精确选择要求。批量预检及逐项移动前重新判定，
  即使旧扫描没有进程标记或暂存状态，也能阻断新出现的运行对象、暂存包和版本变化。
  扩展范围探测不穿过 symlink、云占位或忽略/保护目录，普通缓存和已确认残留的动作保留。
- `ignore list/add/remove` 遇到非 UTF-8 规则文件时返回 `rules_error`/exit 2，
  JSON 与脱敏错误输出保持可解析，原文件不被覆盖。
- `scan`、`ignore` 和 `config` 读取嵌套过深的 JSON 时返回现有 `rules_error`/
  `config_error` 与 exit 2，不再泄漏 `RecursionError` 堆栈或覆盖原文件；脱敏输出同样可解析。
- 修复跨扫描点、顶层文件及普通域与项目域合并时的硬链接重复计量。
  共享容量只归入一个候选及其待扣除的父项，其它路径仍可独立审阅和选择；
  保留父子重叠计量与 JSON schema v2，不把 inode 计量当作实际释放空间承诺。

### Changed

- `large` 拒绝含符号链接的扫描路径时，错误信息附上解析后的真实路径提示
  （如 `/tmp` 可改用 `/private/...` 重试）；仍逐级拒绝，不自动跟随链接或放开保护。
- `large` 文本报告在阈值处同时显示精确字节数，区分十进制输入（KB/MB）与
  二进制缩写显示，避免两者基数混淆。
- 改善 CLI/TUI 视觉：文本候选与完整路径分行，摘要区分发现、可执行、选择和阻断量；
  终端界面使用整行焦点、文字状态、中文列宽对齐、长文本省略和快捷键换行。
  Analyze 显示文件名、占比条及首个阻断问题；主菜单与确认页统一层级。
  `OPENCLEAN_THEME=auto` 默认沿用终端前景/背景及反白，适配白底和深色 iTerm2/Terminal，
  避免粗体颜色与淡化提示影响可读性；light/dark 可显式启用 256 色状态配色，NO_COLOR 优先。
  补充浅色/深色合成预览与参考背景对比度检查；小于 48×14 时保留选择并暂停隐藏操作。
  JSON、执行保护和确认步骤保持兼容。
- Codex Electron 缓存补充已观察根和精确浏览器分区：confirm、默认不选、运行中不可执行；
  Service Worker/CacheStorage 单独复用只读 retention，不将登录、历史、会话或组件目录当缓存。
- 开发域增加 GOCACHE/GOMODCACHE/HOMEBREW_CACHE 环境路径识别，沿用可信用户缓存根、
  confirm 和精确选择限制；不扩展外置卷、自定义缓存根或按卷 pnpm store 的执行范围。
- 应用保护范围比较使用已有路径组件，减少逐候选重复解析路径；保持父子关系与相似名称
  判定，不新增文件或进程状态缓存，父容器和执行前复核仍检查当前状态。
- 通用用户缓存和 Darwin 用户缓存保留静态归属规则，并为精确 bundle ID 补充有界
  Spotlight / Info.plist 查询。同 ID 多个已验证安装位置合并进程保护，执行前复核当前进程；
  未找到、查询失败或达到预算不作为卸载或可删除证据，未知归属保持原有选择与执行行为。
- Purge 按依赖、环境、索引、构建等产物说明清理后果，明确预选年龄来自产物及其内容，
  不代表整个项目活跃度。复用现有 note，候选、默认选择、风险等级和 JSON schema v2 不变。
- 路径脱敏覆盖动态归属产生的应用进程路径标记，不改变内部执行目标和保护标记。
- 根据公开 Chrome profile 契约，补充已有 Antigravity 数据根下的六个 Default 缓存子目录；
  为 chrome-devtools-mcp 补充旧名 Default/DawnCache 和根级 GrShaderCache。
  保留登录、会话、未选缓存和整个 profile；不扫描相似名称、不扩展自定义数据根，AI 默认不选。
- Purge 普通文本预览也显示已有 note，与 JSON/TUI 的清理后果说明一致；执行结果不重复预选提示。
- 应用归属解析隔离深层嵌套 binary plist 引发的 RecursionError，将该应用标记为不可验证，
  不再因一个异常 Info.plist 中断整条通用缓存扫描；正常应用的运行保护继续生效。

目录依据与版本边界见能力地图；本节变化已随 0.24.0a3 发布，不代表所有安装版本的实机验收。

## [0.24.0a2] - 2026-09-08

Alpha 修复版；生产策略、经典选择和清理权限不变。旧版本 Run 不直接用于执行，升级后重新 inspect。

### Fixed

- 修复 Agent `clean --json --redact-paths` 跳过嵌套元组，导致计划中目标路径和 Finding ID
  未脱敏的问题；保持 JSON schema、未脱敏选择与清理权限不变。新增 CLI 回归和安装包脱敏断言。
- 修复 Python 3.11 下 `make test-focused` 零匹配仍成功的问题；只发现一次测试，零测试明确失败。
- 定向 runner 核心测试不再依赖仓库 Makefile；源码发行包可运行核心用例，仅跳过 checkout 专用接线检查。

`0.24.0a1` 的既有附件不包含这些修复，升级使用新版本，不覆盖旧 tag 或附件。

### Documentation

- 全面重写 `specs/` 为 OpenClean 产品行为与验收契约，保留文件路径；撤销 Agent 平台定位、
  全量模型迁移和经典/TUI 退役路线，区分当前接口、参考依据及未批准提案。
- 校准实际 pack/命令/字段与只读、预览、存储副作用边界，保留自有经验与执行保护；
  同步开发入口和文档分工，不改变运行时、schema、扫描对象或动作权限。

### CI

- 将已弃用的 `macos-14` runner 改为 `macos-15` / `macos-26` 双系统矩阵，Python 保持 3.11；
  两边均运行完整检查、构建和安装验证，关闭矩阵 fail-fast，上传产物按系统分别命名。
- 两个系统均从实际构建的 sdist 解压运行定向 runner 回归，补齐源码包布局验收。

## [0.24.0a1] - 2026-09-07

首个 GitHub Alpha 预发行。保留经典五域清理与 Agent 接口，不宣称已实现 Optimize、
特权 helper、正式知识库发布源或完成真实 Docker daemon 验收。

### Release validation

- 独立安装 wheel 的验收覆盖 Codex/WorkBuddy 的发现、详情、预览与只读拒绝，以及临时项目的精确清理和再次扫描。
- GitHub Release 提供 wheel、sdist 与 SHA256SUMS；产物来自通过 CI 的发行提交。

### Added / Changed — Agent 使用与个人经验

- 从项目历史及个人复核记录恢复 WorkBuddy 经验：识别日志 `.expired-` 后缀、numeric Worker
  整组 traces 年龄，以及 session/Partitions 中的精确 Electron 缓存；始终只读，支持有界发现/测量。
- Worker 整组有保护跳过、云占位、跨卷或测量错误时年龄标为未知；保留期 JSON 补齐已有云占位计数字段。
- 补齐 `com.tencent.workbuddy.mac.BundleMigration` 的 WorkBuddy 运行应用归属保护，不扩大相似名称匹配。
- 新增 `inspect workbuddy` 只读包，与经典 AI 域复用 detector；Codex hash、JSON schema、
  生产动作审批和经典执行边界不变，不把历史“安全”判断自动升级为删除权限。
- Agent 调用指南覆盖用户指挥、扫描、解释、精确预览、已有明确授权内的经典执行与结果核对；
  自有经验来源及不能泛化的条件记录在 `docs/EXPERIENCE.md`。

### Added / Changed — CLI 核心流程与特色展示

- 无参数 TTY 主菜单提供 Clean/Purge/Analyze/Optimize/Config，方向键与 Enter 导航、More/Cat，
  子任务结束后保留结果并返回；初始化失败退回行式菜单，非 TTY 无参数仍仅输出帮助。
- Clean/Purge 逐项列表新增 `I` 只读详情，支持长路径和证据滚动、未知值、阻断及子集说明；
  Clean 文本同步展示 retention/SQLite/updater/Codex/Crashpad/deleted-open 摘要。
- 主菜单不附加 `--yes`，Optimize 仍不可用；选择与执行保护、默认范围、JSON schema、
  Agent 接口和生产策略状态不变。
- 能力地图按五项用户流程列出对齐依据、具体差距和自有增强，不以命令存在代替功能等效。

### Development workflow

- 显式固定 Ruff 基础错误规则，避免工具默认变化引入额外风格门禁；功能测试和构建检查不变。
- `make check` 改为无需开发依赖的本地轻量检查；新增 `test-focused` 按文件选择测试。
- 原全量检查保留为 `make ci-check`，由 GitHub Actions 执行；云端增加已安装 wheel 的 Agent 预览链路验证。
- Python 3.11 基线不变，本地不强制额外 Python 版本或精确 Ruff 版本；清理保护和运行时依赖不变。

### Fixed / Performance — local cleanup follow-up (2026-09-05)

- 非 UTF-8 的配置和规则文件现在返回既有 `config_error` / `rules_error`，不再抛出未捕获异常或改写原文件。
- 路径脱敏每份文档只构建一次替换顺序；进程匹配每条命令只转换一次大小写。
- 复用空间分析 JSON 的总量，选择首个分析候选后停止查找，并合并批量等级选择的重复遍历；命令和数据格式不变。

### Performance — implementation-only optimization (2026-09-05)

- 普通路径的重叠计量改用最近已扫描父路径索引，避免全量两两比较；保留相对路径和双斜杠根路径的原有语义。
- 未注册进度回调时不再构造任务快照，显式快照、进度状态和回调顺序不变。
- 同一次对象解码复用字段与类型信息；不跨调用缓存，继续识别后续注解变化。
- 合并相同 JSON 汇总与重复成员查询，减少无用聚合对象、辅助包装和不可达分支；命令、字段、依赖和策略状态不变。

### Added / Fixed — 0.24.0a1 candidate (2026-09-05)

- 新增 Agent `inspect/show/clean --run/strategy` 命令与 P0a Codex 只读包；经典五域与 TUI 保留。
- Run bundle v2 严格绑定完整清单、策略版本、HOME、目标/证据/评估/计量；原子读写与容量上限，
  旧格式要求重新 inspect，不做隐式补造或重扫。
- 计划执行要求独立确认与上下文，实时重扫后使用新 Item；混合被阻止批次不启动且不声称成功。
- 修正 HOME/ignore 作用范围、外部 pack 执行隔离、类型/JSON 错误处理、脱敏错误中的 ID，
  并统一 `plan.plan_items` 与 CLI schema v2。
- 修正 staging 计量前后变化检测、根目录年龄、部分扫描处理及空过测试。
- 版本为候选版；P0b 的结构匹配器、真实 Observation 和生产策略审批仍未完成，内置 7 条策略均只读。
  候选开发阶段未开放生产动作；实际 tag、验证和发行产物以本版本发行页为准。

### Changed

- 文档按读者分层：根 README 收缩为用户首页；CLI/JSON/规则契约留在
  `implementation/README.md`；能力状态以 `docs/CAPABILITIES.md` 为准；规格去掉本项目
  实现附录，差异集中到 `specs/_index.md`。`HANDOFF.md` 并入 `AGENTS.md`，常驻文档不再
  写入过期的测试计数；隔离预览 transcript 与当前命令输出同步。SECURITY 只保留政策与
  威胁模型，实现细节下沉到架构说明。

### Planned

- 在具备完整 Xcode、签名身份和产品策略后，单独设计 native SMAppService/XPC helper。
- 仅在确认安全公开 macOS 接口后实现 `optimize ram|purgeable` executor。
- 配置项目自有的签名知识库 channel 和正式公钥。

## [0.23.0+] - 2026-08

0.23.0 基线之后、尚未切正式版本号的功能与加固。能力状态以
[docs/CAPABILITIES.md](docs/CAPABILITIES.md) 为准。

### Added

- Chrome、Brave、Edge、Comet 用户 Profile `Service Worker/CacheStorage` 只读保留期诊断。
- deleted-open 按卷诊断：`lsof +L1` 字段解析、device/inode 去重、逻辑大小上限；路径仅在
  内存中用于 protect/ignore。
- AI agent 只读调用指南；开发工具版本集中到 `requirements-dev.txt`。
- JSON `--redact-paths` profile：单文档 opaque refs，覆盖成功/失败和解析前错误。
- updater 版本状态机、per-volume JSON 汇总、Go/Cargo/npm 次级缓存。
- 日志/runtime/download 只读 retention、Codex SQLite freelist、Darwin `T/X` 临时副本、
  Codex 临时结构与 Crashpad 配对诊断。
- 由生产 TUI 绘制函数和固定合成数据生成的确定性 SVG。

### Changed

- AI 扫描点的安全等级与默认选择策略解耦；AI 缓存即使可重建也不再默认勾选。
- 仓库以 GNU GPL v3 作为公共许可证；包装元数据改用 SPDX，wheel/sdist 携带完整许可证文本。
- Docker Build Cache、Images、Containers 均要求 identifier 精确选择；prune 启动后的
  timeout 或非零退出返回 `partial`。
- `clean`/`purge --select` 成为独立精确模式，不继承默认预选；`--select` 与 `--all` 冲突。
- `analyze` 按一级候选的 device + filesystem 双边界遍历；`reclaimable_bytes` 固定为 `0`。
- Codex 不再把 `.tmp` 整根当作普通缓存；专项诊断取得同路径所有权。
- 扫描任务失败/取消不再伪装为 `100% complete`；文本报告区分预览、精确选择和特权项。

### Security

- Docker actionable 候选携带不序列化的 scan-time target binding；prune 前复核 CLI
  realpath、endpoint TLS mode 与 Engine ID。
- 普通 Trash 移动改用 Darwin `renameatx_np(RENAME_EXCL | RENAME_NOFOLLOW_ANY)`；目标目录
  必须属于当前用户并使用私有权限。
- 托管知识库用稳定 `0600` 锁把 sequence/key 检查和 `os.replace` 安装放进同一临界区。
- 扫描优先 Darwin `SF_DATALESS`，保留 zero-block 兜底；`EINTR` 透明重试。
- 已知应用归属保护覆盖通用 `~/Library/Caches`；updater 执行前重判版本状态。

## [0.23.0] - 2026-07-30

### Added

- system、developer、ai、trash、project 五域扫描，物理/逻辑大小、硬链接去重和云占位保护。
- `clean`、`purge`、`analyze` 的文本、JSON、参数化选择和 curses 全屏审阅。
- 显式 `--yes` 用户态执行、同卷 Trash、Trash 永久清空与结构化 cleanup report。
- 项目根识别、嵌套分组、公开产物字典和 7 天预选。
- Docker daemon 只读容量，以及 Build Cache/Images/Containers 固定 prune 白名单。
- Predicate 组合、JSON KnowledgeBase、用户 ignore、签名 HTTPS 更新、防回滚和公钥钉扎。
- 加权进度、通用任务 DAG、动态扫描并发、运行中进程保护。
- System Junk 一级候选、Darwin cache、broken startup items、Time Machine 快照只读提示。
- ApplicationLanguages 保守只读审计；修改执行保持锁定。
- 标准 Python 包装、`openclean` console script、wheel/sdist、macOS CI 和隔离功能预览。
- JSON schema v2：区分 potential/actionable/privileged/unsupported bytes，补充 scan/analyze 上下文，
  并为参数与运行时错误提供机器可读 envelope。

### Security

- 环境变量缓存路径限制在 `~/Library/Caches` 或 `~/.cache`，降级为 confirm 且要求精确选择。
- 扫描与执行拒绝 ancestor symlink；普通 Trash 操作使用逐组件 no-follow 目录 fd 和
  fd-relative rename/unlink/rmtree。
- TUI 批量选择不会纳入要求逐项确认的环境来源；准备 Trash 后会再次复核保护规则、
  云文件、后代和 owner，避免预检后的状态变化绕过保护。
- ApplicationLanguages 缺少或无效 metadata 时 fail-closed。
- 不可执行候选不再计入 `reclaimable_bytes`。

### Known limitations

- SMAppService/XPC 特权 helper 未实现。
- `optimize ram|purgeable` 只有明确的安全拒绝契约。
- Docker prune 尚需在用户自己的 daemon 上做单独验收；preview 不连接真实 daemon。
- 当时尚未选择公共许可证，也没有 PyPI / Homebrew / GitHub Release 渠道。
