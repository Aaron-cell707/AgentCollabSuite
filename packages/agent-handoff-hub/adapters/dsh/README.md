# DeepSeek Harness 适配器（`@local/ahh-handoff`）

一个最小 Cordis 插件：**读原生占用 → 按档位提醒一次 → 注入交接文件指针**。
不重写 token 计量，不替换 `@deepseek-ai/dsh-compaction-basic`，不修改系统提示，不动 Agent 主循环。

## 依赖的 DSH 接口（0.2.2-rc.2 实测核验）

| 接口 | 实测结论 |
| --- | --- |
| `agent/pre-step` waterfall | 真实事件；payload 含 `agent`（`dsh-agent-loop/lib/index.js:704` 派发，原生插件同形解构）。返回 `{...decision, messages:[...decision.messages, 新消息]}` |
| `ctx.on('session/event', (session, event) => …)` | 回调签名是 `(session, event)`（`dsh-compaction-basic:874`、`dsh-goal:603` 同形）；`compaction/end` 是合法事件类型 |
| `ctx.get('tokenMeter').contextPressure(session)` | 存在（`dsh-token-meter/lib/index.js:818`），返回 `{pressureTokens?, projectedTokens?, contextWindow?}`，三字段可缺 |
| `createUserMessage({content, source})` | `@deepseek-ai/dsh-llm` 导出；`source.kind` **必须是本插件注册的生产者名**（`ahh-handoff`）。写成 `kind:'plugin'` 会被会话格式 v4 拒绝：`format v4 message requires a producer-owned source kind` |
| `inject` 声明 | 本版 Cordis 的 `inject` 是**硬依赖表**（`{name: config}`，数组或对象键即服务名）。写 `{optional:[...]}` 会被当成名为 `optional` 的服务，插件永久 pending。所以本插件**不声明 inject**，改用 `ctx.get('tokenMeter')` 机会式取用 |
| 会话目录 | 新会话第一次 `pre-step` 时 `session.cwd` 还是 `null`；必须回退到沙箱策略的 `workspaceRoot`（原生插件同款回退） |

## 行为

- 每个会话第一次 `agent/pre-step`：若 `<cwd>/.handoff/*/CURRENT.md` 存在，注入一条“先读 + 独立复核”的提示（一次性）。
- 每次 `agent/pre-step`：读 `contextPressure`；
  - `pressureTokens` 有值 → `native`；
  - 只有 `projectedTokens` → `ESTIMATED`；
  - 都没有 / 没有 `contextWindow` → 本次不提醒（UNKNOWN，不猜）。
- 档位上升才提醒，同一档位只提醒一次；跌破 `reset_below`（默认 0.55）解除闩锁；`compaction/end` 后重置闩锁。
- 闩锁状态写在 `<cwd>/.handoff/.state/dsh-<hash>.json`（含 `armed/tier/percent/source/tokens/window`，可当验收日志看）。
- 可选 `debugLog` 配置：把每次 `apply / pre-step / pressure / compaction` 判定追加成 JSONL；写不进去也不影响会话。
- 全程 try/catch：计量缺失、状态文件不可写、格式化失败都不允许打断 turn。

配置键（`cordis.patch.yml` 或 `config`）：`thresholds.{warn,handoff,protect}`、`latch.reset_below`、`taskHint`、`debugLog`。

## 安装（隔离 profile）

官方通道是 `dsh plugin --profile <profile> add <目录>`，它转发给 pnpm。本机桌面版自带 pnpm 但不在 PATH，
所以离线环境用等价的手工接线（只碰隔离 profile 与插件目录）：

```powershell
# 1) 隔离 home：DSH_HOME 指向实验目录，生产 ~/.dsh 完全不参与
$env:DSH_HOME = '<LAB_ROOT>\dsh-home'
node "<DSH 安装目录>\resources\app\dsh\node_modules\@deepseek-ai\dsh\lib\bin.js" `
  --profile ahh-lab --from-default-profile headless --dump-config

# 2) profile/package.json：dependencies 加 "file:<插件目录>"，
#    dsh.profile.bundles 追加 "@local/ahh-handoff"
# 3) profile 内建目录联接，让 loader 解析到插件本体
New-Item -ItemType Junction -Path "$env:DSH_HOME\profiles\ahh-lab\node_modules\@local\ahh-handoff" `
  -Target '<AHH_DIR>\adapters\dsh'
# 4) 插件本体 import '@deepseek-ai/dsh-llm'：Node 按 realpath 解析，
#    需要在插件目录上层能看见 DSH 包
New-Item -ItemType Junction -Path '<AHH_DIR>\node_modules\@deepseek-ai' `
  -Target '<DSH 安装目录>\resources\app\dsh\node_modules\@deepseek-ai'
```

第 4 步的联接只是离线解析垫片，`node_modules/` 已在 `.gitignore` 内，不属于交付物。

## 卸载

```powershell
# 从 dsh.profile.bundles / dependencies 去掉 @local/ahh-handoff，删掉上面的 Junction 即可；
# 已采证的 dump 对比：卸载后 387 行 / 0 处 ahh，恢复后 390 行 / 3 处 ahh。
```

## 测试（无需安装 DSH）

```powershell
node --test adapters/dsh/test/decide.test.mjs   # 10 项
node --check adapters/dsh/index.mjs             # 语法
```

真实 loader / 生命周期实证见 `ACCEPTANCE.md` 的 R3 节（含隔离 profile + 本地桩 LLM 的整轮运行记录）。
