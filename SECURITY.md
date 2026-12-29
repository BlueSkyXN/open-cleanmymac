# Security Policy

[README](README.md) · [能力地图](docs/CAPABILITIES.md) ·
[功能预览](docs/PREVIEW.md) · [架构](docs/ARCHITECTURE.md) ·
[规格索引](specs/_index.md) · [实现说明](implementation/README.md)

`openclean` 会枚举、移动，并在特定命令下永久删除文件。安全缺陷可能导致数据丢失。
请不要在公开 issue 中提交可利用细节、真实目录树、规则文件、用户名、token 或其他隐私数据。

当前源码版本为 `0.25.0`，许可证为 [GPL-3.0](LICENSE)。GitHub Releases 是唯一发行渠道，
具体发布状态以发行页为准；项目不通过 PyPI、Homebrew 或其他包管理器分发。
发行包应对应不可变 tag、通过检查的 commit 和随包 SHA-256，不以同版本号的本地修改包代替官方附件。

路径竞态、Trash 身份、Docker binding、知识库安装和只读诊断的实现细节见
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。CLI 选择语义与 JSON 字段见
[implementation/README.md](implementation/README.md)。

## 报告漏洞

优先使用 GitHub 仓库的 **Private vulnerability reporting / Security advisory**。在 private
report 中提供：受影响版本和 macOS 版本、最小复现步骤、预期/实际结果、是否需要
`--yes`、是否涉及 symlink/挂载点/并发替换，以及只含合成路径的日志。

如果 private reporting 尚未启用，请只创建一个不含技术细节的普通 issue，说明需要维护者
建立私密沟通渠道。仓库当前没有公布安全邮箱，不要把敏感材料发往猜测的地址。

## 当前支持范围

| 版本 | 状态 |
|---|---|
| `0.25.0` | 稳定版，已知限制见能力地图 |
| `0.25.0a1` | 历史 Alpha，建议升级到稳定版 |
| `0.24.0a5` | 此前的 Alpha，缺少 0.25.0a1 的附加项目活动保护 |
| `0.24.0a2`–`0.24.0a4` | 历史 Alpha，逐版变化见 CHANGELOG |
| `0.24.0a1` | 有嵌套清理计划脱敏遗漏；请升级，旧附件不回写 |
| `0.23.x` 及更早 | 历史基线；请先复现于当前版本 |

支持范围覆盖当前 Git 基线，不覆盖自行修改后的 fork 或未审阅的第三方构建。

## 威胁模型

默认信任当前用户明确授权的操作，不信任扫描与执行之间的文件系统变化、环境变量、
Docker context 元数据、未签名规则和未实现的特权路径。

| 威胁 | 默认对策 |
|---|---|
| 误删用户数据 | 扫描/预览只读；写操作必须 `--yes`；`confirm`/`critical` 需额外授权 |
| 扩大选择范围 | `--select` 从空集开始；不可执行项不能被参数解锁 |
| 项目活动误判 | 活动保护默认关闭；显式启用后只保守限制，不把无记录当作闲置。索引异常时阻断，执行前复核，不保留会话记录。见[来源与限制](implementation/README.md#项目活动保护) |
| Finding 驱动选择（Agent Runtime） | `clean --run --finding` 只接受 `inspect` 固化在 Run Store 的 `finding_id`，不接受任意路径；`confirm`/`critical` 需对应 `--include-*` |
| Run / Finding 重放 | Run Store 本机私有（`0700`/`0600`）、默认 24h TTL、过期拒绝且不自动重扫；`--redact-paths` 同时脱敏 `run_id`/`finding_id`，输出 `selection_replayable=false` |
| 策略降级执行 | 仅 `trusted` 策略可执行；执行前复核 pack hash、目标 identity、protect/ignore 与实时 guard，任一不成立整批 fail-closed |
| 路径替换 / symlink | 拒绝目标与 ancestor symlink；执行前复核 device/inode/owner/mount |
| 清空 Trash / Docker prune | 永久操作，不经过可恢复 Trash；prune 需精确 identifier |
| 云占位误删 | dataless/疑似占位不计入可回收量且不可执行 |
| 规则投毒 | 知识库只接受显式 HTTPS、钉住公钥、递增 sequence 和有效签名 |
| 信息泄漏 | 默认 JSON 含绝对路径；分享时用 `--redact-paths`；错误 envelope 不带 traceback |
| 特权越权 | 无 helper 时特权项 fail-closed；不用 sudo wrapper 冒充 XPC |

## 安全默认

- 默认扫描和预览只读；ignore/config 写入只由对应的显式配置子命令触发。
- `analyze --save-snapshot --yes` 仅写入本机私有计量历史，保留一级名称和文件身份。快照不是文件备份，内容未加密。所有快照操作均拒绝清理选择，历史数据不能授权文件操作。见[存储与保留条件](implementation/README.md#跨会话空间快照)。
- 用户态普通文件通常移动到同卷 Trash；清空 Trash 和 Docker prune 是永久操作。
- 移入与清空废纸篓须分批执行。扫描不完整时禁止批量清理和永久操作。
- KnowledgeBase 保护闸在扫描和执行前重复运行。
- 特权路径、Docker volumes、ApplicationLanguages 修改和 universal binary thinning
  保持 fail-closed。
- Full Disk Access、admin helper 和 SIP 是不同能力，不互相替代。

## 已知边界

- 当前没有 SMAppService/XPC helper，不能清理需要 admin helper 的系统项。
- Python 用户态进程无法对同 UID 恶意进程提供绝对竞态隔离。
- `SF_DATALESS` 和 zero-block 启发式不能识别所有已经 materialized 的 cloud-synced 文件。
- Docker CLI 的 identity probe 与 prune 是不同进程；即时复核缩小窗口，但不提供同一 API
  connection 的原子绑定。realpath 复核与 `exec` 也不是原子操作。
- `complete=true` 只表示没有 blocking issue；调用方还应检查所有 `issues`。
- Docker prune、Trash 永久清空和未来任何特权操作都需要独立风险评估。

## 安全测试要求

修复文件操作或规则边界时，至少覆盖：

- 根路径、home、home 祖先、挂载点和跨卷路径；
- 目标 symlink、ancestor symlink、扫描后替换和 inode 变化；
- 保护路径与保护后代、云占位和运行中进程；
- 未带 `--yes`、批量选择扩大、critical 二次确认；
- Trash 与 Docker 的可恢复性差异；
- JSON error envelope 不泄漏 traceback 或密钥内容。

不得使用真实用户数据作为公开 fixture 或测试快照。专项诊断、updater 和知识库安装的测试
面见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) 与仓库测试。
