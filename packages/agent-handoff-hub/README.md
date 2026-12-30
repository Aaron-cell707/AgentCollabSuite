# Agent Handoff Hub（AHH）

跨 AI Agent 的**上下文压力监测 + 统一交接文件**。一个标准库 Python 核心（零第三方依赖），加上按宿主拆分的最小适配器：

- **Codex**：读本地 rollout 的 `token_usage_record` 原生占用数据；提供 Hook 模板（隔离，未注册）。
- **DeepSeek Harness（DSH）**：进程内 Cordis 插件，直接用 `ctx.tokenMeter.contextPressure()`，不重写计量、不替换自带压缩器。
- **豆包工作**：只提供通用 Skill（任务节点检查点）；上下文自动监测标记为 **UNSUPPORTED**。

## 30 秒 Quickstart

```powershell
git clone <REPO_URL> AgentHandoffHub
cd AgentHandoffHub
python -m unittest discover -s tests -t .      # 纯标准库，无需安装依赖
python scripts/audit.py                         # 静态审计
.\ahh.cmd "<你的项目目录>" init                  # 只创建 <项目>/.handoff
.\ahh.cmd "<你的项目目录>" tasks                 # 查看该项目的交接
.\ahh_ui.cmd "<你的项目目录>"                    # 可选：Tkinter 界面
```

把上面的 `<AHH_DIR>` 换成本地检出路径即可；`ahh.cmd` / `ahh_ui.cmd` 以 `%~dp0` 自定位，无需 `cd` 或 `PYTHONPATH`。协议与格式见 [`PROTOCOL.md`](PROTOCOL.md)，第三方核验见 [`THIRD_PARTY.md`](THIRD_PARTY.md)。

> **开源发布说明**：本仓库以 MIT 许可发布（见 [`LICENSE`](LICENSE)）。开发期的本机验收日志 `ACCEPTANCE.md` 含本机绝对路径与用户名，**不随开源仓提交**（已加入 `.gitignore`，仅本地保留）；文中对 `ACCEPTANCE.md` 各章节的引用属于本地历史证据，公开仓库中不可见。

当前状态（2026-11-16，R7-D 封版）：

- **核心、协议、存储、压力策略、跨会话恢复**均已真实可用（Python `tests/` **298 项**、DSH 纯函数 13 项、静态审计 clean + 1 条登记例外）。
- **豆包 → 其他宿主**：R4-B 的双会话交接已**封版**——业务产物、7 个受保护文件、交接结构与 `verify` 全部 PASS；但**会话 A/B 的独立性没有会话 ID 或轨迹可证**，只能注明来自用户提供的操作记录（见 `ACCEPTANCE.md` R4-B-B）。
- **R4-C 三层分开记**：L1 协议兼容 = PASS；L2 宿主集成（DSH 隔离 profile 真实 turn + Codex 真实 Windows Hook 入口）= PASS；L3 **真实模型语义恢复 = UNVERIFIED**（桩模型只证明“收到提示”，不证明“读懂文件”）。
- **Codex 五个项目级 Hook** 已由用户审核信任、基础执行链真实 PASS；R4-C/R5 **均未改**它们的定义。用户级 `~/.codex/hooks.json` 已由 R6-B 安装并封版（5 个事件，哈希与 `.ahh/installs.json` 登记逐项一致）。
- **R5（统一安装/卸载/搬迁修复）已实现并在隔离 Lab 验收**：`install` / `uninstall` / `repair` 默认 dry-run，备份、冲突拒绝、幂等、故障回滚、并发、搬迁修复、DSH 隔离 profile 装卸逐项有真实证据（见 `ACCEPTANCE.md` R5）。
- **R6-C1（跨项目入口）**：`ahh.cmd <项目根> <命令>` 是唯一入口——强制显式项目根、拒绝把 AHH 仓库当目标、代填 `--root`、先探测解释器；Python **214 项**、Node 13 项、静态审计 16 个文件 clean（见 `ACCEPTANCE.md` R6-C1）。**R6-C2 已把豆包个人 Skill 替换为 1.1.0**（5366 B，SHA256 `52E5CB…`；1.0.0 备份在 `<LAB_ROOT>`）；**R6-C3** 在真实豆包会话里用该 Skill 执行 `tasks` / `verify` / `resume`（单项目 3 条 + 双项目 6 条，全部 rc=0，零跨项目串读、零写入）。

- **R7-B（正文与元数据完整性）已实施**：meta 新增**可选** `body_hash`（正文 + 除自身外全部 meta 的 sha256，`ahh/1` 协议未变）；`verify` 增独立 `body` 检查并区分 `[ok]` / `[fail]` / `[??]` 三态；旧文件按 legacy 报告 `integrity UNVERIFIED` 且不因缺字段失败；`save` 不再把摘要不匹配的文件当成 `duplicate`（报 `integrity error` 并保持文件原样）。
- **R7-C1.5（恢复闸门）已实施**：`resume` 在独立检查失败时返回 **rc=1**（此前恒为 0）；Codex `SessionStart` 指针新增完整性三态（`VERIFIED` / `UNVERIFIED` / `FAILED`），`FAILED` 时把 `status` 标注为不可信、不再劝“复核 PASS 内容”；豆包 Skill 升到 1.2.0 并写入三态规则；**R7-C2-P0 已把个人 Skill 安装副本替换为 1.2.0**（6792 B，SHA256 `84EB9A50…C553B9`；1.1.0 备份在 `<LAB_ROOT>`）。Python **252 项**、Node 13 项、静态审计 clean（见 `ACCEPTANCE.md` R7-C1.5）。

- **R7-C2 / R7-D（真实宿主与封版）**：C2-A / C2-B 在两次真实 Codex rollout 的 developer 上下文中取得完整性提示与伪造 PASS 阻断的直接证据；C2-C 用真实豆包工具轨迹确认 Skill 1.2.0 在 `verify` rc=1 后未 `resume`、未读取交接正文；C2-D 独立审计复核了 rollout 注入与 `trajectory.jsonl` 调用链。**Codex + 豆包完整性加固 = Trial-ready**；**DSH 不纳入已通过范围**（未部署生产 profile、无完整性状态传递）。见 `ACCEPTANCE.md` R7-D。

- **R8-B1（原 Agent 交接写作指令 + 手动 Markdown 导出）已实施**：新增 `brief`（把"该写什么"变成可复制的结构化指令，不调用任何模型、不自造字段；失败尝试写进 `blockers`）与 `export`（`full`/`lite`/`audit` × `generic`/`codex`/`doubao`，校验门 + 固定源文件快照 + 二次脱敏 + 不覆盖）。会话关联仅作 `.handoff/.state/assoc.json` 可选记录，`ahh/1` 协议未变、`CURRENT.md` 不被改写。Python **298 项**、Node 13 项、静态审计 clean（19 文件），15 项隔离验收 16/16（见 `ACCEPTANCE.md` R8-B1）。**不包含 Tkinter UI、不包含任何自动投递。**

- **R8-C2-A（指定会话恢复与投递的接口审计）已审计、未实施投递**：用本机 `codex app-server generate-json-schema` 取 `codex-cli 0.166.0-alpha.5.1` 的权威协议（标准 106 请求 / 85 通知 / 10 服务端请求），只读实测 `thread/list`、`thread/loaded/list`、`thread/read`。结论：`notLoaded` 可由 `thread/resume(threadId)` 从磁盘恢复（协议级依据），但**独立 app-server 与桌面端不共享内存状态、也没有可接入的共享服务端**（桌面端是 stdio 子进程、控制套接字已死），跨客户端可见性与并发冲突仍 `UNVERIFIED`。已给出 8 态投递状态机（`PREPARED`→`CONFIRMED`→`SUBMITTING`→`ACCEPTED`→`RUNNING`→`COMPLETED`/`FAILED`/`UNKNOWN`）、确认单、`UNKNOWN` 只回读不重发的防重复机制，以及隔离测试步骤。**本轮不发送任何消息、不调用模型；`R8_C2_A_RESULT = PARTIAL`**（见 `ACCEPTANCE.md` R8-C2-A）。

- **R8-C2-C（受限 Codex 自动交接投递）已实现；真实 UI 投递仍 UNVERIFIED**：新增 `ahh/delivery.py`（八态状态机、跨进程 `FileLock` 防重、原子投递收据 `.handoff/.state/delivery.json`、一次性发送、只读回查），Tkinter 新增「投递」页（仅 Codex 新建会话，逐次确认，失败/UNKNOWN 不自动重发，手动 Markdown 始终可用）。**本轮未执行任何真实 `turn/start`**；R8-C2-B 的新建会话真实证据仍按原范围引用，不冒充本 UI 路径已通过。见 `ACCEPTANCE.md` R8-C2-C。
- **R8-C3-A（指定已有会话接力的准备）**：新增 `ahh/relay.py`，只读评估 `thread/list` / `thread/read` / `thread/loaded/list` / `thread/resume` 语义并提供类型化恢复参数（只带 `threadId` + `excludeTurns`，不覆盖 cwd/model/sandbox/approval）。结论：app-server 没有跨进程独占信号，**历史会话自动投递不开放**（`capability_matrix().target_existing_thread.available = false`），UI 只显示能力提示与降级说明；来源 Agent 写作仅保留半自动指令路径。无真实 `thread/resume`、无真实发送。见 `ACCEPTANCE.md` R8-C3-A。
- **R8-C3-B（人工确认接力工作流）**：把「来源会话 → 写作指令 → 原 Agent 保存/verify → 刷新校验 → 选择目标会话 → 预览 → 复制/导出」整合进现有四个页签。目标 Agent 在两个页签双向同步；Codex 历史会话只用作**标识**（明确不会 resume/turn/start，无 Deep Link）。预览记录修订与 `source_sha256`，复制/导出前复核，过期即拒绝；手动状态只有「已准备 / 已复制 / 已导出 / 用户确认手动提供」，永不写成已送达。无模型调用、无历史线程写入。见 `ACCEPTANCE.md` R8-C3-B。

- **R8-E（体验收口与便携封装）已实施**：导出件新增「第 1 节 当前路由」——目标 Agent / 目标会话 / 交接方式只来自界面显式选择，没有可靠会话 ID 就写「未指定」，正文原文（含旧计划）不改写；新增可选 UTF-8 BOM 导出兼容 Windows 记事本（默认仍是标准 UTF-8，`CURRENT.md` 不变）；新增只读体检脚本 `scripts/portability_audit.py`，把路径依赖分成 A（检出内相对）/ B（外部项目）/ C（宿主写入的绝对路径）/ D（Python 运行时），并在 `<LAB_ROOT>\便携测试 AHH`（中文+空格）完成隔离搬迁实测。单入口仍是 `ahh_ui.cmd`。见 `ACCEPTANCE.md` R8-E。

完整证据与所有 UNVERIFIED / UNSUPPORTED 标注见 [`ACCEPTANCE.md`](ACCEPTANCE.md) 的 R2 / R3 / R4-A / R4-B / R4-B-B / R4-C / R5 / R6-B / R6-C1 / R6-C2 / R6-C3 / R6-C4 / R7-A / R7-B / R7-C1.5 / R7-D / R8-B1 / R8-C2-A / R8-C2-C / R8-E 章节。

---

## 1. 选型结论（阶段 A）

| 项目 | 真实 commit | 许可证 | 关键核验结果 | 结论 |
| --- | --- | --- | --- | --- |
| bens27/session-handoff-kit | `509db47`（2026-11-10） | **无 LICENSE 文件，文档中也无任何许可证声明** | 功能最全（Codex rollout 计量、阈值闩锁、ledger、原子发布），但依赖 `sh`/bash、`install.py` 会写 `~/.codex/hooks.json`、自带 `HANDOFF_AUTO` 自动续接循环；SPEC 自述 "Windows support has lagged"、Codex hooks "historically unavailable on Windows" | **不作基础复用**：许可证缺失 → 无法合法复制代码；Windows/自动续接风险也不符合本轮边界 |
| orzilca/agent-handoff-skills | `a6233e0`（2026-08-13） | MIT | Node hook，按绝对 token 阈值分级 + `.tier` 状态文件去重；Codex 只有 Markdown 指令，无 Hook | 仅作**设计参考**（阈值分级与去重思路），未复制代码 |
| djhyes/context-handoff | `a350295`（2026-06-21） | MIT | Python Hook：`PreCompact` 写标记 + `Stop` 返回 `"decision":"block"` 强制续接；无任何 token 监测 | 仅作**设计参考**；其 Stop 阻断式续接是本项目明确禁止的模式 |
| CREAIT-nl/dsh-plugins（hookkit） | `c608619`（2026-08-26） | MIT | 证明 DSH 的真实接缝：`agent/pre-step`、`tools/pre-execute`、`session/event`（含 `compaction/*`、`user/message` 等 11 类事件），`createUserMessage` 注入 | **复用其接口结论**，未安装、未复制；本项目自写最小插件 |
| deepseek-ai/deepseek-harness | `39163dd`（2026-11-13, dsh 0.2.2-rc.3） | 见仓库 LICENSE | `ctx.tokenMeter.measure()` / `contextPressure()` 提供 `pressureTokens`/`projectedTokens`/`contextWindow`；`compaction-basic` 默认 `thresholdRatio 0.8` | **直接复用原生服务**（运行时装机版本 0.2.2-rc.2 已内置 `dsh-token-meter`） |

因此研发任务调整为：**自研最小核心（协议 + 安全写入 + 压力策略）+ 官方/原生组件复用（DSH token-meter、Codex rollout）+ MIT 项目的思路复用**，而不是重写一套监测框架，也不是照搬一个不可授权的套件。

细节与逐条证据见 [`THIRD_PARTY.md`](THIRD_PARTY.md)。

---

## 2. 能力矩阵（真实状态）

| 能力 | 状态 | 证据 |
| --- | --- | --- |
| 统一 `CURRENT.md` 协议（14 段 + 机器可读 meta） | **PASS** | `ahh/protocol.py`，`tests/test_store.py` |
| 原子发布（临时文件 + fsync + `os.replace`） | **PASS** | `test_interrupted_publish_keeps_last_valid_version` |
| 跨进程锁（msvcrt / flock，超时降级） | **PASS** | `test_concurrent_publishers_do_not_corrupt_state`（4 进程） |
| 相同内容不重复生成快照 | **PASS** | `test_identical_content_is_not_republished` |
| 目录遍历 / 越界写入防护 | **PASS** | `test_invalid_task_ids_are_refused`、`test_changed_files_cannot_escape_root` |
| 敏感信息脱敏（Key/Token/私钥/Bearer） | **PASS** | `test_secrets_are_redacted_before_write` |
| 阈值 65/75/85 + 同档位只提醒一次 + 压缩后重新计数 | **PASS** | `tests/test_pressure.py`、`scripts/demo_acceptance.py` 输出 |
| 数据缺失 → UNKNOWN；估算 → ESTIMATED；拒绝累计计费值 | **PASS** | `test_missing_window_is_unknown_not_a_guess`、`test_cumulative_billing_is_rejected` |
| Codex 原生占用（rollout `token_usage_record`） | **PASS（读取）** | 本机真实 rollout 读出 `36.5% of 500000`；`tests/test_codex.py` |
| Codex Hook 端到端（stdin JSON → additionalContext） | **PASS（模拟）** | `_hooksim` 模拟：80.2% 首次提醒、同档静默、PreCompact 后重置 |
| Codex Hook 注册进真实客户端（项目级） | **PASS（已信任 + 真实执行）** | 用户在 `/hooks` 完成审核；`hook.log` 真实对照见 `ACCEPTANCE.md` R2.1。用户级 `~/.codex/hooks.json` 已由 R6-B 安装（5 个事件） |
| Codex 桌面版 / IDE 扩展的 Hook 行为 | **UNVERIFIED** | 官方/第三方均提示项目级配置可能被 IDE/桌面忽略 |
| DSH 插件策略（纯函数） | **PASS** | `node --test` 13 项全绿 |
| DSH 插件在隔离 profile 真实装载 + 生命周期事件 | **PASS** | `DSH_HOME=<LAB_ROOT>\dsh-home` 下的真实 turn：`apply()` 执行、`agent/pre-step` 触发、原生 `contextPressure` 读数、65/75/85 各档触发与去重；见 `ACCEPTANCE.md` R3 |
| 豆包交接被 DSH 适配器识别并注入真实请求 | **PASS（隔离 profile）** | R4-C：`tasks:["doubao-r4b","doubao-r4a"]`、`selected:"doubao-r4b"`、`status:"PASS"`、`revision:1`、`generatedBy:"doubao"`；注入文本在桩侧请求里逐字取回 |
| 豆包交接被 Codex Hook 消费 | **PASS（零额度）** | R4-C：真实 `ahh-hook.cmd SessionStart` 返回 `additionalContext`，指向 `.handoff/doubao-r4b/CURRENT.md`，含协议/状态/修订/来源 |
| 真实模型完成语义恢复（DSH / Codex） | **UNVERIFIED** | 只用桩模型与 Hook 事件；桩模型不读文件、不推理 |
| 多任务项目选中**最新**交接 | **PASS** | `Store.latest_task()` / `orderTaskEntries()`；修复了“按字母序取第一个 → 指向过期交接”的缺陷 D1 |
| 交接缺失 / 引用文件漂移 / 内容漂移 的降级 | **PASS** | `verify` 干净返回 rc=1（不再 `KeyError`）；Hook 静默 rc=0 |
| 统一安装入口（`install` / `uninstall` / `repair` / `status` / `doctor`） | **PASS（隔离 Lab 实测）** | R5：`<LAB_ROOT>` 内 8 类场景；`ahh/install.py` + `tests/test_install.py`，见 `ACCEPTANCE.md` R5 |
| 搬迁修复（只改指针文件，已信任 Hook 定义不变） | **PASS** | R5 Demo B：`repair` 前后 `hooks.json` SHA256 前 16 位均为 `25F1A69EE5A22FC0` |
| DSH 隔离 profile 由安装器注册 / 卸载 | **PASS** | R5：宿主 `--dump-config` 双向确认插件“在 / 不在”合成配置；拒绝 live home 与 `desktop` |
| DSH 写入边界（只允许 Lab 内授权 home） | **PASS** | R5-P：`--lab-root` 正向授权 + realpath 校验；5 类越界输入在写入前 rc=3，生产文件哈希前后不变 |
| DSH 插件装进生产 profile | **未做（也不需要）** | 生产 `~/.dsh` 全程未被写入 |
| 豆包工作自动上下文监测 | **UNSUPPORTED** | 客户端不暴露 Token/生命周期接口；只提供 Skill |
| 新会话恢复 + 独立复核（哈希/证据） | **PASS** | `resume`/`verify`，`test_changed_file_hash_detects_drift` |
| 静态审计（无联网/子进程/动态执行/递归删除/宿主配置写入） | **PASS** | `python scripts/audit.py` |

---

## 3. 快速开始（本项目内，安全）

从**任意项目目录**调用时用唯一入口（推荐，无需 `cd`，无需 `PYTHONPATH`）：

```powershell
<AHH_DIR>\ahh.cmd "<项目目录>" init
<AHH_DIR>\ahh.cmd "<项目目录>" verify --task <任务ID>
```

规则：项目根必须显式给出；AHH 仓库自身会被拒绝（rc=2）；`--root` 由启动器代填，不要重复传入；解释器在启动前探测（`AHH_PYTHON` 可覆盖，失败 rc=2）；退出码原样透传。`AHH_HOME` 可指向另一个 AHH 检出。

在 AHH 仓库内也可以直接用 Python 模块（`--root` 是**全局参数，必须写在子命令之前**）：

```powershell
cd <AHH_DIR>

# 1. 在目标项目里初始化（只创建 <项目>/.handoff）
python -m ahh --root <项目目录> init

# 2. 看当前压力（Codex 宿主读真实 rollout；无数据时明确 UNKNOWN）
python -m ahh --root <项目目录> check --host codex

# 3. 保存交接（草稿 JSON 见 examples/draft.example.json）
python -m ahh --root <项目目录> save --task <任务ID> --input draft.json

# 4. 独立复核（不要相信上一会话的 PASS）
python -m ahh --root <项目目录> verify --task <任务ID>

# 5. 新会话恢复简报
python -m ahh --root <项目目录> resume --task <任务ID>

# 6. 状态与自检（只读）
python -m ahh --root <项目目录> status
python -m ahh --root <项目目录> doctor

# 7. 让来源 Agent 按清单写交接（只打印指令，不写文件、不调用模型）
python -m ahh --root <项目目录> brief --task <任务ID> --source-agent codex --session <会话ID>

# 8. 导出可独立阅读的 Markdown 快照（带校验门；默认不覆盖已有文件）
python -m ahh --root <项目目录> export --task <任务ID> --format full --target codex --out "<导出目录>" `
  --target-agent "Codex · 已有会话" --target-session <会话ID> --handoff-method manual_paste [--bom]
```

一键复现验收：

```powershell
python scripts/demo_acceptance.py
python scripts/portability_audit.py                   # 只读：A/B/C/D 路径与宿主绑定
python -W ignore -m unittest discover -s tests -t .
node --test adapters/dsh/test/decide.test.mjs
python scripts/audit.py
```

### 3.1 图形界面（R8-B2，可选）

一个纯标准库 Tkinter 的单窗口界面，调用上面这些公开函数，不复制核心逻辑、不起服务、不开端口：

```powershell
# 双击 ahh_ui.cmd，或从任意目录启动
<AHH_DIR>\ahh_ui.cmd "<项目目录>"
python <AHH_DIR>\ahh_ui.py "<项目目录>"     # 等价
python -m ahh.ui "<项目目录>"                            # 在仓库内等价
```

- 界面分三块：项目选择（路径 + 最近项目）、任务表（task ID / 业务 status / 修订 / 最近交接时间 / 完整性），以及「交接详情」「请求原 Agent 撰写」「导出 Markdown」三个页签。
- **完整性结论全部来自 `Store` / `export`**：界面只负责展示，不重算 `body_hash`，也不自行判定通过。`status=PASS` 与 `integrity=VERIFIED` 分列，互不替代。
- `VERIFIED` 可正常预览/导出；`UNVERIFIED`（legacy 无 `body_hash`）允许导出但带醒目警告；`FAILED` 禁用普通导出，只能点「生成诊断文档」产出 `QUARANTINE-*.md`。
- 导出默认不覆盖；同名文件冲突时弹出「覆盖 / 另存 / 取消」，另存只改文件名，不改 B1 的命名语义与内容。导出与 `brief` 都不写 `CURRENT.md`。
- 「请求原 Agent 撰写」只是生成一段可复制的写作指令：不读历史对话、不总结、不调用模型、不发消息、不自动 `save`，也不代表目标 Agent 已收到。
- 最近项目存在 `<AHH 检出>\.ahh\ui-recent.json`（已 gitignore，损坏或不可写时自动降级为空，最多 10 条）；`--home <目录>` 可指定另一个位置（测试与隔离验收用）。界面自身出错会写 `<AHH 检出>\.ahh\ui-error.log` 并尽量弹出可读提示。
- 关闭窗口不残留后台进程；GUI 测试（`tests/test_ui_app.py`）需要真实显示环境，没有显示时整类跳过，不用模拟点击冒充界面验证。

### 3.2 来源与目标会话（R8-C1）

「请求原 Agent 撰写」页签新增「交接目标」区域，可选择来源 Agent / 来源会话 / 目标 Agent / 目标会话，并记录「使用已有会话」或「新建会话」的意图。

- 「读取会话」只调用本机官方 `codex app-server` 的 `thread/list`：读取**元数据**（id / 标题 / cwd / 更新时间 / 状态），不读对话正文，不调用 `turn/start`、`queue`、`thread/resume`，也不写 Codex 的 SQLite 或信任配置。
- 返回行会按 `cwd` 在本机**逐条复核**，只保留与当前项目根一致的行；大小写与尾分隔符归一。切换项目会立即清空来源与目标会话选择。
- 能力分四类且不夸大：元数据可读、可恢复（接口存在但未实测）、可直接投递（**本阶段未启用**）、仅手动。`notLoaded` 或 `canAcceptDirectInput=false` 的会话不会被显示为可直接发送。
- 目标会话只作为备注写进写作指令（`目标会话（仅备注，不由 AHH 发送）`），不进入 `export`，也不代表已连接或已送达。豆包与 DSH 本轮只能手动填写会话标识并生成手动交接指令。
- Codex 不可用、超时、返回格式异常时，界面给出原因并降级：手动会话备注、写作指令与 Markdown 导出继续可用。`--sessions` 可在打开项目后自动读取一次会话列表（仍为只读）；`AHH_CODEX_EXE` 可显式指定 CLI 路径。
- 为容纳该区域，窗口默认尺寸调整为 1240×900（最小 1000×640）；GUI 仍只用标准库 Tkinter，不新增端口、服务或依赖。

### 3.3 导出路由与编码（R8-E）

导出件把「现在交给谁」和「正文原来写了什么」分成两节，互不改写：

- 第 1 节「当前路由」完全由导出时的显式选择生成：目标 Agent、目标会话（并区分「只读列表里选中的已有会话」与「界面手填」）、交接方式（手动粘贴 / 手动提供文件 / 未指定）。没有可靠会话 ID 时写「未指定」，**不编造**。
- 第 2 节「来源信息」保留原始记录与 `body_hash`；第 3 节起的正文逐字来自交接文件。正文里的旧计划（例如「把交接投递到一个全新的 Codex 会话」）按历史内容保留，工具不改写；两者冲突时以第 1 节为准，并在「路由提示（非阻断）」里点名，不会阻断导出。
- 预览、复制、导出共用同一次构建；目标 Agent / 目标会话 / 交接方式 / 格式 / 补充说明任一变化都会让旧预览失效。BOM 只影响写盘方式、不影响文本，切换它不需要重新预览。
- 导出页新增可选「UTF-8 BOM（兼容 Windows 记事本）」勾选框，默认关闭；命令行等价写法是 `export --bom`。开启后文件名带 `-bom-`，只在文件开头多 3 字节 BOM，文本与标准导出逐字相同；`CURRENT.md` 编码、`body_hash` 与完整性校验都不受影响。

---

## 4. 交接文件长什么样

`<项目>/.handoff/<任务ID>/CURRENT.md`：UTF-8、LF、Markdown。开头一个 ```ahh-meta JSON``` 块（协议版本、任务、状态、文件哈希、内容签名、修订号），正文 14 个固定段落：

```
goal / acceptance / constraints / verified / evidence / inferred / decisions /
changed_files / tests / pending / blockers / next_steps / reverify / unverified
```

关键约束：`verified` 条目必须带证据编号；`inferred`（原 Agent 推断）与 `unverified`（未经验证的说法）**单独成段**，新 Agent 不会把上一会话的自我评价当成验收结果。完整规范见 [`PROTOCOL.md`](PROTOCOL.md)。

历史版本写入 `.handoff/<任务ID>/history/<时间戳>-r<修订>.md`。**实际默认是 `keep_history: 5`**（`ahh/config.py` 的 `DEFAULT_CONFIG`，只保留最近 5 个修订）；`init` 写出的示例配置写的是 `0`，含义是**不轮转、全部保留**。两者不一致是已知状态（R8-A 审计记录在案），`export --revision N` 前请先确认 `.handoff/ahh.config.json` 是否真的被创建过——历史文件不存在时 `export` 明确报错，不会伪造旧版本。

---

## 5. 安装到宿主（R5：一个入口，默认 dry-run）

所有安装动作都在 `python -m ahh` 里，**默认只打印计划**，写入必须 `--apply`。先看计划，再执行。

### 5.1 Codex（项目级，推荐）

```powershell
python -m ahh --root <项目> install --host codex            # 只打印计划
python -m ahh --root <项目> install --host codex --apply    # 备份 + 最小合并 + 写清单
python -m ahh --root <项目> doctor                          # 只读自检
```

- 只动 `<项目>\.codex\`：`hooks.json`（先备份成 `hooks.json.bak-<时间>`）、`hooks\ahh-hook.cmd`、`hooks\ahh-hook.py`、`ahh_home.txt`、`python_exe.txt`。
- 已有的其他 Hook（事件、matcher、自定义字段）原样保留；AHH 自身不重复注册；内容完全相同则不写文件。
- 非法 JSON 或“同名但内容不同”一律 **rc=3 拒绝**，不静默覆盖、不自动重置。
- 安装后**仍需你本人在 Codex 里 `/hooks` 审核并信任新定义**——安装器不写信任库、也不会把信任标成 PASS（`doctor` 恒显示 `codex_trust unknown`）。
- 用户级 `~/.codex/hooks.json` 不在本项目脚本的默认范围。

### 5.2 DeepSeek Harness（只用隔离 profile）

```powershell
python -m ahh --root <项目> install --host dsh `
  --home <LAB_ROOT>\dsh-home --profile ahh-r5 --lab-root <LAB_ROOT> `
  --dsh-bin '<DSH_INSTALL_DIR>\resources\app\dsh\node_modules\@deepseek-ai\dsh\lib\bin.js' --apply
```

- **写入边界是正向授权**：必须先给 `--lab-root`（或 `AHH_LAB_ROOT`），`--home` 必须真的落在这个 Lab 根之下；`..`、junction、符号链接先解析成真实路径再比对，指向外面一律拒绝。缺 Lab 根也拒绝，不猜。
- 现场 `pnpm` 不可用时，安装器用纯文件方式注册（`package.json` + `cordis.patch.yml` + `pnpm-workspace.yaml` + junction），再用宿主自己的 `dsh --dump-config` **核对合成配置**里确实出现 `@local/ahh-handoff`。
- 硬拒绝（无 `--force`）：不给 `--home` / 不给 `--lab-root` / 指向 live home（`DSH_HOME` 或 `~/.dsh`）/ 目录里有 `profiles\desktop` / `--profile desktop` / `web·tui·headless·rescue` / profile 名不是单段（`..`、`a/b`、`--force`）。
- 不装 DSH 主循环、不加守护进程；原生 Token Meter 与压缩器不动。

### 5.3 豆包工作

把 `skills/agent-handoff-hub/` 作为本地 Skill 目录导入（或在开放平台打 ZIP，`SKILL.md` 必须在压缩包根目录）。豆包侧只有手动/节点能力，安装器不代劳。

---

## 6. 搬迁、修复与卸载

```powershell
python -m ahh --root <项目> repair                  # 默认只打印计划
python -m ahh --root <项目> repair --apply          # 只重写失效的指针文件，先备份再原子替换
python -m ahh --root <项目> uninstall --host codex --apply
```

- **搬 AHH 仓库**（`<AHH_DIR>` → 别处）：`hooks.json` 字节不变（命令指向项目内包装脚本，AHH 根从 `.codex\ahh_home.txt` 解析），`repair --apply` 只改这一个指针文件，**已信任 Hook 不需要重新审核**。
- **搬项目目录**：`hooks.json` 里的项目路径变了，`repair` 会把它列进变更并**提示你重新 `/hooks`**，不会声称信任自动保留。
- **路径还有效**：`repair` 打印 `nothing to repair`，不写任何文件。
- **卸载**：只摘 AHH 能明确识别（`ahh-hook.cmd` / `ahh-hook.py`）的条目，其他插件 Hook 全保留；`hooks.json` 若由 AHH 创建且内容未被改动则整份删除；用户安装后又改过的配置不会被备份回滚覆盖。
- **交接数据**：`repair` / `uninstall` 都不碰 `.handoff`。
- **运行时依赖**：源码可搬 ≠ 自带运行时。仍需系统 Python ≥ 3.9；DSH 侧另需宿主自带的 Node 与 `dsh` 入口。
- **搬之前/之后先做只读体检**：`python scripts/portability_audit.py`（可加 `--ahh-home <检出>`、`--json`）会列出每条宿主绑定的当前指向，退出码 0 表示全部指向本检出。它只读，不改任何配置。
- **路径分四类，别混为一谈**：A）检出内相对定位——`ahh.cmd` / `ahh_ui.cmd` 用 `%~dp0`，`ahh_launcher.py` / `ahh_ui.py` 用 `__file__`，`.ahh\ui-recent.json` 跟着仓库走；B）用户指定的外部项目根——`installs.json` 与最近项目里记录的都是别处路径，**不会随 AHH 搬走**；C）安装时写进宿主的绝对路径——`.codex\ahh_home.txt`、`python_exe.txt`，以及豆包个人 Skill 正文里的 `ahh.cmd` 路径；D）系统 Python 运行时。
- **搬完 AHH 后需要重绑的是 C**：项目级用 `repair --apply`；用户级用 `install --host codex --scope user --codex-home <你的 .codex 目录> --apply`（幂等，Hook 条目内容没变时 `hooks.json` 字节不变、信任不丢）；豆包个人 Skill 需要按新路径重新导入——工具不会擅自改写已安装的 Skill。
- **回滚 DSH**：从隔离 profile 的 `dsh.profile.bundles` / `dependencies` 去掉 `@local/ahh-handoff`，删掉 profile 内与仓库内的解析用 Junction；生产 profile 本来就没装。
- **回滚项目侧**：删除该项目 `.handoff` 目录即可，不会残留系统状态。
- 本仓库自身：`git log` / `git checkout` 回退（初始化提交见仓库）。

---

## 7. 已知限制（不要当成已解决）

1. Codex 桌面版与 IDE 扩展的 Hook 实际行为**未验证**（UNVERIFIED），官方文档与第三方实践都提示项目级配置可能不生效。
2. 项目级 5 条 Hook 已由用户在 `/hooks` 审核信任并通过真实基础执行链；**用户级 `~/.codex/hooks.json` 已于 R6-B 安装并封版**（5 个事件，哈希与 `.ahh/installs.json` 一致），本轮未改动。
3. DSH 插件已在隔离 profile 真实装载并跑通生命周期，但“模型自己写 `CURRENT.md`”和“真实触发一次原生压缩”仍是 **UNVERIFIED**（桩模型不会调 CLI；原生压缩读 `measure()`，桩环境消息量太小）。
4. 豆包工作没有 Token/生命周期接口，自动监测 **UNSUPPORTED**；只能 Task-node 检查点。
5. Token 计量精度：DSH 原生为 provider 实测/启发式混合；Codex 为 provider 实测；估算值统一标 ESTIMATED。
6. 阈值是策略默认值（65/75/85），不是已证明的模型能力拐点。
7. 不做“降智”判定：只提供可观察信号（重复失败、计划与结果不一致、缺证据）供人工复核。
8. **自动上下文监测的真实能力，逐项单列（R5 不得隐藏）**：
   | 能力 | 状态 |
   | --- | --- |
   | Codex 真实 Hook 执行 | 已通过 |
   | Codex 实际阈值预警 | 尚未真实验证 |
   | DSH 原生 Token Meter | 已通过隔离宿主调用 |
   | DSH 真实模型自主交接 | 尚未验证 |
   | 豆包精确 Token 监测 | UNSUPPORTED |
   | 自动创建新会话 | 不在当前范围 |
9. **交接文件里记录的 `status=PASS` 永远只是上一会话的自评**：宿主适配器只“转述”，`verify` 才做独立复核；文件缺失/漂移时会明确降级为 `NOT VERIFIED`。
10. **`content_signature` 不能由第三方事后复算**（它依赖规范化前的草稿形态），只用于同一进程内去重；可信度检查请用文件哈希 + `body_hash` + `verify`。
11. 豆包 R4-B 的**会话独立性**没有会话 ID/轨迹可证，只能注明来自用户操作记录（见 `ACCEPTANCE.md` R4-B-B）。
12. **正文与元数据的完整性：R7-B 起由 `body_hash` 覆盖，但有三个边界必须一起读**（详见 `PROTOCOL.md` §5.8-§5.11 与 `ACCEPTANCE.md` R7-B）：
    - **覆盖什么**：渲染后的整份正文 + 除 `body_hash` 自身外的全部 meta（`status` / `revision` / `generated_at` / `generated_by` / `task_id` / `files` / `content_signature` / `prev` …）。改正文任意一个字符、把 `status` 从 `UNVERIFIED` 翻成 `PASS`、单独改 `revision`，`verify` 现在都会 `[fail] body` 并以非零退出。R6-C4 保留的 `body-edit` 缺陷在新文件上已关闭。
    - **旧文件仍然不设防**：R7-B 之前发布的 `CURRENT.md` 没有 `body_hash`，`verify` 输出 `[??] body  legacy handoff: no body_hash (integrity NOT verified)`、结果行带 `integrity UNVERIFIED`，退出码仍可为 0。这与“通过”是两件事：**`[??]` 永远不等于已验证**；`body-edit` 夹具在 R7-B 之后依旧 rc=0，只是标签从“已验证”改成“未验证完整性”。
    - **不是来源认证**：`body_hash` 与 `content_signature` 都存在同一份可编辑文件里，能改正文的人也能重算摘要。它只提供“篡改可发现性”，不能证明文件由谁产生；不要把它当签名、也不要据此认定某个 Agent 的执行结果。
    - `resume` 现在与 `verify` 同义：独立检查失败即 rc=1（R7-C1.5 之前它在失败时仍返回 0）。简报开头有 `[AHH] integrity: VERIFIED / UNVERIFIED / FAILED`，失败时明确写“不得直接作为已验证恢复依据”，第 3 段是上一会话的断言。仅缺 `body_hash` 的 legacy 文件保持 rc=0，但必须带 `UNVERIFIED` 警告。
13. **R8-B1 导出的四个边界**（详见 `PROTOCOL.md` §7 与 `ACCEPTANCE.md` R8-B1）：
    - 导出是**只读快照**，不是第二份 `CURRENT.md`：无 `ahh-meta`、标题语法不同，`protocol.parse` 读它只会得到空 meta；不要回写进 `.handoff`。
    - **VERIFIED 只表示“正文/元数据与摘要一致 + 本次独立检查通过”**，不表示任务完成，也不构成来源认证；`body_hash` 与导出文本都可被能改文件的人重算或改写。
    - **FAILED 只产出诊断材料**（`QUARANTINE-*.md`，`--diagnostic` 才允许）；`UNVERIFIED`（legacy）允许导出但带醒目警告；文件层检查失败时宁可标 `NOT INDEPENDENTLY VERIFIED` 也不标 `VERIFIED`。
    - **敏感内容是“提示 + 阻断”，不是全面脱敏**：命中密钥模式默认拒绝导出（`--allow-sensitive` 才保留原样），敏感文件名只做提示；导出会话 ID 仅作追踪，从未验证身份。
    - **不包含自动投递**：`export`/`brief` 不发消息、不起会话、不排 `turn`，也不执行交接文档里的任何命令。
14. **R8-E 的两个边界**：
    - **路由节不是原文**：第 1 节是导出时按界面选择生成的说明，正文没有被改写；它只证明“导出时你选了谁”，不证明目标存在、已连接或已收件。手填的会话 ID 明确标“未核实”，AHH 不读取、不恢复、不发送。
    - **BOM 是兼容选项，不是默认**：默认仍是标准 UTF-8（VS Code、绝大多数 Agent 读取正常）；只有 Windows 记事本这类把无 BOM 的 UTF-8 当 ANSI 的编辑器才需要勾选 `--bom`。个别命令行 diff 会把 BOM 当正文首字符，这类场景请用默认导出。`CURRENT.md` 永远不带 BOM。

---

## 8. 目录

```
AgentHandoffHub/
├── ahh.cmd                 跨项目唯一入口（定位解释器 / 校验项目根）
├── ahh_ui.cmd              Tkinter 界面入口（同一套解释器探测，优先 pythonw 静默启动）
├── ahh_ui.py               根级 GUI 启动器（tkinter 探测 + 可读错误日志）
├── ahh_launcher.py         入口规则（显式项目根、拒绝 AHH 仓库、代填 --root）
├── ahh/                    统一核心（协议 / 存储 / 压力 / 脱敏 / CLI / Codex 适配）
│                            R8-B1 新增：brief.py（写作指令）export.py（导出快照）assoc.py（会话关联，非认证）
│                            R8-B2 新增：ui/（recent.py / model.py / app.py，只调用公开函数）
├── adapters/
│   ├── codex/hooks.example.json
│   └── dsh/                最小 Cordis 插件（index.mjs / decide.mjs / 单测）
├── skills/agent-handoff-hub/SKILL.md   跨宿主通用 Skill
├── config/ahh.config.example.json
├── examples/draft.example.json
├── scripts/audit.py        静态审计（含入口文件）
├── scripts/demo_acceptance.py  可复现验收演示
├── scripts/r4b_audit.py    豆包 R4-B 只读审计（6 项）
├── scripts/portability_audit.py  只读便携体检（A/B/C/D 路径与宿主绑定）
├── tests/                  345 项 Python 单测 + Node 13 项
├── PROTOCOL.md             协议规范
├── THIRD_PARTY.md          开源核验证据与许可证结论
├── ACCEPTANCE.md           验收结果（PASS / BLOCKED / UNVERIFIED / UNSUPPORTED）
└── README.md
```
