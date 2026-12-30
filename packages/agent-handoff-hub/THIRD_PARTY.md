# 开源方案核验记录（阶段 A）

核验方式：`git clone` 真实仓库 → 读 `git log -1`、LICENSE、源码、SPEC/README → 与本机实际安装版本对照。
所有结论都来自本机真实命令输出，不是只读 README。

核验时间：2026-11-14。克隆位置（临时，交付前删除）：`<AHH_DIR>\_research\`。

---

## 1. bens27/session-handoff-kit

| 项 | 结果 |
| --- | --- |
| 仓库存在 | 是，克隆成功 |
| commit | `509db47b8d89ab86fe64caf3ead7d3d286e3b661`（2026-11-10，"docs(spec): apply G5 approval [G5]"） |
| 许可证 | **无 LICENSE 文件**；`README.md` / `SPEC.md` / `AGENTS.md` / `CONTEXT.md` / `DOCTRINE.md` 中检索 `license` **0 命中** → 默认版权保留，不可复制代码 |
| 规模 | `hooks/` 下 Python 约 400KB（`handoff_protocol.py` 152KB、`context_watch.py` 113KB） |
| 支持的宿主 | Claude Code、Codex、Cowork、Chat（+ Chrome 扩展） |
| 原生 Token 监测 | 有。Codex：读 rollout JSONL 最后一个 `payload.type == "token_count"` 的 `payload.info.last_token_usage`（SPEC 4.2）；Claude：transcript usage |
| 自动生成/恢复 | 有（ledger + prepare/resume/auto 模式） |
| 安装脚本是否改宿主配置 | **是**。`install.py` 写 `~/.codex/hooks.json`（`SessionStart`/`UserPromptSubmit`/`PostToolUse`）与 `~/.claude/settings.json`，并需 `[features] hooks = true` |
| Windows 兼容 | 差。Hook 命令全部是 `sh -c ...` / `git rev-parse --path-format=absolute`；SPEC 第 2056 行自述 Codex hooks "historically unavailable on Windows"；第 2114–2116 行 "Windows support has lagged" |
| 自动续接 | 有 `HANDOFF_AUTO=1`/`AUTORESUME=1`/`codex-auto`（`os.execvpe` 拉起新会话，`HANDOFF_AUTO_MAX` 上限） |
| 常驻服务/付费模型 | 无额外服务；依赖 npm 包 `pullboard`（`.codex/config.toml` 里配成 MCP） |
| 可原样使用 | 不能：许可证缺失 + bash 依赖 + 写入宿主配置 + Windows 支持滞后 |

**决定：不作基础库复用。** 只借用其**已公开记录的测量语义**（读 rollout 中单次用量、忽略累计值）作为设计参考；代码未复制。
同时核到一个与本机不符的事实：本机 Codex 0.166.0-alpha.5.1 的 rollout 已改用 `token_usage_record`（`payload.usage`），不再是 kit 文档里的 `token_count`。本项目两种都兼容。

## 2. orzilca/agent-handoff-skills

| 项 | 结果 |
| --- | --- |
| commit | `a6233e0feb05d0f44a90105bea56f93d2105a9df`（2026-08-13，"feat!: remove auto-continue, make handoff-continue never execute…"） |
| 许可证 | MIT（`LICENSE`，Copyright 2026 orzilca），`package.json` 也声明 `"license": "MIT"` |
| 语言/环境 | Node ≥（`.nvmrc`），ESM，`node --test` |
| 宿主 | Claude Code、Codex CLI、Cursor、Gemini CLI、Grok Build |
| 原生 Token 监测 | 有，但仅 Claude：`context-nudge.mjs` 读 transcript 最后一个 assistant `message.usage` 的 `input+cache_read+cache_creation` |
| 分级 | 绝对 token 阈值 `[200000, 400000]`（可配），`.tier` 状态文件，只在 tier 上升时提醒 |
| 交接/恢复 | 有（`handoff-prepare` / `handoff-continue` Markdown Skill） |
| Codex 支持程度 | **只有 Markdown 指令**，没有 Codex Hook（无 `codex/hooks.json`） |
| 改宿主配置 | 无安装脚本；插件通过 marketplace 安装 |
| 风险 | 阈值是绝对值，不随模型窗口变化；依赖 Claude transcript 结构 |

**决定**：MIT 可用，但能力只在 Claude 侧闭环。**只参考其“分级 + 状态文件去重”的做法**，未复制代码（本项目用相对比例 + 按模型窗口 + 闩锁实现）。

## 3. djhyes/context-handoff

| 项 | 结果 |
| --- | --- |
| commit | `a35029596e3f56698d9d74a0d38ae4d091792069`（2026-06-21，"Add stale hook cache repair script"） |
| 许可证 | MIT（Copyright 2026 djhyes） |
| 语言 | Python（Hook，约 3KB）+ Markdown Skill |
| 宿主 | Codex（`.codex-plugin/plugin.json`）、Claude Code、Hermes、OpenClaw |
| 原生 Token 监测 | **无**（全文没有任何 token/usage 读取） |
| 交接/恢复 | 有模板与 Skill；`PreCompact` 写 `handoff-pending.json`，`Stop` 消费标记 |
| 改宿主配置 | 无安装脚本；数据目录 `~/.codex/plugin-data/context-handoff` |
| 关键风险 | `Stop` Hook 返回 `{"decision":"block","reason":...}` —— 用阻断强制模型继续，是本项目明确禁止的“无限续接”模式；标记虽只消费一次，但语义仍是强制续写 |
| Windows | 未针对 Windows 处理；`python3` 硬编码 |

**决定**：MIT，但功能太薄且 Stop 语义危险。**只参考“PreCompact 打标记 / 一次性消费”的降级思路**；本项目 Stop 永远返回 `continue: true`，从不 block。

## 4. CREAIT-nl/dsh-plugins（`hookkit`）

| 项 | 结果 |
| --- | --- |
| commit | `c6086194b046a24cdd782ddba46961151a1e5388`（2026-08-26） |
| 许可证 | MIT（根 `package.json` 与 `hookkit/LICENSE`） |
| 能力 | 把 DSH 生命周期接缝变成 YAML 声明：13 事件 × 3 处理器（tool/shell/http）× 3 结果（注入上下文 / 拒绝 / fire-and-forget） |
| 证明的 DSH 接口 | `ctx.on('agent/pre-step', async (payload, next) => …)`；`tools/pre-execute`、`tools/post-execute`；`session/event`（`turn/start`、`turn/end`、`step/start`、`step/end`、`tool/call`、`tool/result`、`compaction/start`、`compaction/summary`、`compaction/end`、`user/message`、`approval/asked`）；`createUserMessage` 注入（`source: {kind:'plugin'}`） |
| 安装方式 | `dsh plugin --profile <p> add @creait/dsh-hookkit`（写入 profile） |
| 与本项目关系 | 接口结论被复用（不装、不抄）；本项目不引入通用 hook 引擎，只写一个 ~150 行的专用插件 |

## 5. deepseek-ai/deepseek-harness（官方）

| 项 | 结果 |
| --- | --- |
| commit | `39163dd30f703a79079e2d2446545cff3c453738`（2026-11-13，merge dsh 0.2.2-rc.3） |
| 仓库规模 | 197MB，`packages/llm/token-meter` + `packages/compaction/compaction-basic` 均存在 |
| Token 计量 API | `ctx.tokenMeter.measure(session)` → `{totalTokens, surfaceTokens, nodes}`；`ctx.tokenMeter.contextPressure(session)` → `{pressureTokens, projectedTokens, contextWindow}`；`estimateMessage()` |
| 语义要点 | 重放会话日志、确定性、不发模型调用；provider usage 只在同一请求封装时复用；固定启发式 ≈ 4 字符/token（CJK 偏低） |
| 压缩 | `compaction-basic` 默认 `thresholdRatio 0.8`、`retainRatio 0.16`、headroom 65536，读 `measure()`；**本项目不替换它** |
| 本机实际安装 | `<DSH_INSTALL_DIR>`（Electron 应用），`resources/app/dsh/node_modules/@deepseek-ai/dsh` 版本 **0.2.2-rc.2**，随包内置 `dsh-token-meter@0.2.2-rc.2` |
| 本机 profile | `~/.dsh/profiles/desktop`（bundles：`dsh-base`、`dsh-web-app`；`node_modules` 为空，包由应用目录提供） |

**决定**：DSH 侧直接调用原生 `ctx.tokenMeter`，不重写计量、不替换压缩器。插件以 `inject: {optional:['tokenMeter']}` 方式降级——没有 meter 时不报错、不阻断。

---

## 6. 官方文档核验

| 参考 | 结果 |
| --- | --- |
| Codex Hooks（`learn.chatgpt.com/docs/hooks` / 第三方整理） | 事件集合：`SessionStart`、`SessionEnd`、`UserPromptSubmit`、`PreToolUse`、`PostToolUse`、`PermissionRequest`、`PreCompact`、`PostCompact`、`Stop`、`SubagentStart`、`SubagentStop`，另有 `PostModelRequest`、`Interrupt`；`stdin` 含 `session_id`/`cwd`/`transcript_path`/`model`；输出支持 `hookSpecificOutput.additionalContext`，`Stop` 可用 `decision: block` 续写 |
| 本机二进制核验 | `codex.exe`（0.166.0-alpha.5.1）中确认存在 `PostModelRequest`、`SessionStart`、`SessionEnd`、`UserPromptSubmit`、`PreToolUse`、`PostToolUse`、`PermissionRequest`、`PreCompact`、`PostCompact`、`Stop`、`SubagentStart`、`SubagentStop`、`Interrupt` 字符串；`codex features list` 显示 `hooks stable true` |
| 关键限制 | Hook 需客户端信任；项目级 `.codex` 配置在 IDE/桌面封装中可能被忽略（第三方实践明确记录） |
| `openai/codex` 的 `docs/hooks.md` 原始链接 | 抓取返回 "link dead"，因此以二进制字符串 + 第三方整理 + 本机行为三者交叉验证，未把该文档当作唯一依据 |
| 豆包开放平台《技能接入指南》 | 确认 Skill 打包规范：ZIP、`SKILL.md` 在根目录、`scripts/references/assets`；发布走企业专属/公开上架审核。**未提供 Hook/Token/会话生命周期接口** → 客户端侧自动监测判为 UNSUPPORTED |

## 7. 未被复用的内容（明确声明）

- 未复制 `session-handoff-kit` 的任何代码（无许可证）。
- 未复制 `context-handoff`、`agent-handoff-skills`、`hookkit` 的代码；仅参考公开的接口事实与设计思路。
- 未安装任何第三方包到本机 Agent profile。
- 未引入 npm/pip 依赖：核心为 Python 标准库，插件仅用 Node 内置模块 + DSH 自带的 `@deepseek-ai/dsh-llm`。
