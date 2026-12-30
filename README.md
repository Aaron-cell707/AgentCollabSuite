# AgentCollabSuite

> **One repo, three building blocks for multi-agent collaboration on a single machine.**
> 纵向无损交接 + 横向多 CLI 派单总线 + 桌面透明悬浮窗 —— 把「换会话就失忆、多 CLI 各干各的、看不到进度」三件事一次解决。

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.9%2B-blue.svg)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/Platform-Windows-lightgrey.svg)](#适用场景--use-cases)

[中文](#中文说明) · [English](#english-overview)

---

## 中文说明

### 这是什么

**AgentCollabSuite** 是一个本地优先（local-first）、零云端依赖的多智能体协作工具套件。它把三个原本独立演进、但彼此严丝合缝的组件收进同一个 Monorepo：

| 模块 | 目录 | 一句话定位 | 技术栈 |
| --- | --- | --- | --- |
| **AgentHandoffHub (AHH)** | [`packages/agent-handoff-hub`](packages/agent-handoff-hub) | 纵向**无损交接**：上下文压力监测 + 统一交接文件 `CURRENT.md`，换 Agent / 换会话不丢事实 | Python 标准库（零三方依赖）+ 最小 Node 适配器 |
| **CollabBus** | [`packages/collab-bus`](packages/collab-bus) | 横向**多 CLI 派单总线**：文件持久化的派单 / 接单 / 回单 / 复核，浏览器 HUD 实时看板 | Python 标准库 + 单文件 HTML/JS |
| **CollabWidget** | [`packages/collab-widget`](packages/collab-widget) | 桌面**透明悬浮窗**：把 CollabBus HUD 以迷你卡片常驻桌面边缘，三边磁吸、置顶、展开 | Tauri 2（Rust + WebView2） |

三者组合形成的完整闭环：

- **纵向**：同一个任务跨越多个会话 / 多个模型时，用 AHH 的 `CURRENT.md` 把「已验证事实、推断、未验证项、下一步」逐段交下去，并用哈希与独立 `verify` 复核，避免上一会话的自评被下一会话当成结论。
- **横向**：多个 CLI / Agent 同时在线时，用 CollabBus 以文件事件派单，任务编号、状态机、回单全文都可追溯，任何执行端都能独立接单。
- **可见**：用 CollabWidget 把总线状态钉在桌面边缘，不切窗口也能看到谁在跑、谁已完成、卡在哪一步。

### 核心卖点

- **纯文件、可审计**：没有数据库、没有守护进程、没有云服务。所有状态落盘为人类可读的 Markdown / JSONL，可 `git diff`、可离线备份。
- **零第三方依赖的核心**：AHH 与 CollabBus 仅用 Python 标准库，Windows 开箱即用；CollabWidget 只提供窗口外壳，界面直接复用总线自带的 `web_hud.html`。
- **结论必须独立验证**：AHH 的 `verify` 把 `[ok]` / `[fail]` / `[??]` 三态分开，`status=PASS` 只是上一会话的自评，不算验收；正文篡改可被 `body_hash` 发现。
- **默认安全**：写宿主配置默认 dry-run；HTTP 只绑定回环地址；写入前对 Key / Token / 私钥 / Bearer 做模式脱敏；路径穿越被拒绝。
- **开源可复现**：MIT 许可，方法论沉淀在 [`docs/METHODOLOGY.md`](docs/METHODOLOGY.md)。

### 架构图

```mermaid
flowchart LR
    subgraph USER["你（开发者 / 派单端）"]
        U1["下发目标 / 审核 / 确认高风险操作"]
    end

    subgraph VERTICAL["纵向：AgentHandoffHub（上下文无损交接）"]
        P["压力策略 65 / 75 / 85<br/>同档位只提醒一次"]
        C["CURRENT.md<br/>ahh-meta + 14 段正文 + body_hash"]
        V["verify / resume<br/>独立复核三态 ok / fail / ?? "]
        H["宿主适配器<br/>Codex · DSH · 通用 Skill"]
        P --> C --> V
        H --> P
    end

    subgraph HORIZONTAL["横向：CollabBus（多 CLI 派单总线）"]
        BUS["bus.py 单文件核心"]
        EV[(".collab/events.jsonl<br/>只追加事件日志")]
        TK[(".collab/tasks/T###/<br/>in.md · out.md")]
        HUD["web_hud.html<br/>127.0.0.1 HUD"]
        BUS --> EV
        BUS --> TK
        EV --> HUD
    end

    subgraph DESKTOP["桌面：CollabWidget（透明悬浮窗）"]
        W["Tauri 2 窗口外壳<br/>无边框 · 置顶 · 三边磁吸"]
        W -->|"加载 ?mode=mini&desktop=1"| HUD
    end

    A1["CLI / Agent A"] <-->|"派单 / 接单 / 回单"| BUS
    A2["CLI / Agent B"] <-->|"派单 / 接单 / 回单"| BUS
    A1 -.->|"换会话前 save"| C
    C -.->|"新会话 resume / verify"| A2
    U1 --> BUS
    U1 --> V
    HUD -.->|"只读 /api/state"| W
```

### 目录导航

```text
AgentCollabSuite/
├── .gitignore
├── LICENSE                      # MIT, Copyright (c) 2026 Aaron-cell707
├── README.md                    # 本文件
├── docs/
│   └── METHODOLOGY.md           # 通用多智能体协作工程纪律（脱敏版）
└── packages/
    ├── agent-handoff-hub/       # AHH：交接协议 / 存储 / 压力 / 脱敏 / CLI / 宿主适配 / 测试
    ├── collab-bus/              # 总线：bus.py · cb.cmd · SKILL.md · web_hud.html · test_bus.py
    └── collab-widget/           # 悬浮窗：Tauri 2 外壳 src/main.rs · tauri.conf.json · 权限清单
```

### 模块 30 秒 Quickstart

> 以下命令在仓库根目录执行（Windows PowerShell）。所有运行态数据目录（`.handoff/`、`.collab/`、`app-data/` 等）已在 `.gitignore` 中排除。

#### 1) AgentHandoffHub — 交接一次任务

```powershell
cd packages\agent-handoff-hub

# 在目标项目里初始化（只会创建 <项目>\.handoff）
.\ahh.cmd "<你的项目目录>" init

# 查看该项目的交接任务
.\ahh.cmd "<你的项目目录>" tasks

# 保存交接草稿并独立复核（草稿格式见 examples\draft.example.json）
.\ahh.cmd "<你的项目目录>" save --task T001 --input draft.json
.\ahh.cmd "<你的项目目录>" verify --task T001

# 新会话恢复（校验失败返回 rc=1）
.\ahh.cmd "<你的项目目录>" resume --task T001
```

更多协议与边界见 [`packages/agent-handoff-hub/README.md`](packages/agent-handoff-hub/README.md) 与 [`PROTOCOL.md`](packages/agent-handoff-hub/PROTOCOL.md)。

#### 2) CollabBus — 派一单并接单回单

```powershell
cd packages\collab-bus

# 启动 HUD（保持窗口，Ctrl+C 退出；自动打开默认浏览器）
.\cb.cmd hud --project . --open

# 另开一个终端：派单
.\cb.cmd dispatch --project . --from Codex --to Doubao --title "核对说明" --body "阅读 README.md，告诉我如何关闭 HUD。"

# 执行端接单（编号以派单输出为准，例如 T001）
.\cb.cmd read --project . T001

# 执行端回单（多行正文一律用 UTF-8 文件，临时文件放在 .collab\tasks\T001\ 内）
.\cb.cmd reply --project . T001 --from Doubao --status done --summary "已核对" --body-file ".collab\tasks\T001\reply-body.md"

# 派单端等待并回读全文
.\cb.cmd wait --project . T001 --timeout 600
```

运行副本单测（只读、不改真实 `.collab\`）：

```powershell
$env:CB_NO_REGISTER='1'; $env:CB_NO_CLIP='1'
python -B -m unittest discover -s . -p "test_*.py" -v
```

更多命令与安全边界见 [`packages/collab-bus/README.md`](packages/collab-bus/README.md) 与 [`SKILL.md`](packages/collab-bus/SKILL.md)。

#### 3) CollabWidget — 把 HUD 钉到桌面

```powershell
# 前置：CollabBus 的 HUD 服务已在运行（默认端口 18765）
cd packages\collab-widget

# 从源码构建（需 Rust MSVC 工具链 + Tauri CLI 2 + WebView2）
cargo install tauri-cli --version "^2"
cargo tauri build
# 产物在 target\release\，运行后默认停靠主屏左侧
```

悬浮窗只做窗口管理，界面状态由 CollabBus 的 `web_hud.html` 在 `?mode=mini&desktop=1` 模式下驱动；权限仅放行 `127.0.0.1:18765`。详见 [`packages/collab-widget/README.md`](packages/collab-widget/README.md)。

### 方法论亮点

工程纪律全文见 [`docs/METHODOLOGY.md`](docs/METHODOLOGY.md)，四条主线：

1. **轻主脑、禁手令**：主控 Agent 只做拆解、路由与验收，不越权直接改被委托方的文件；重活交给执行节点。
2. **只读调研 2 步熔断**：只读调研最多两步，拿不到证据就停下报告，禁止无限试探和越权探测。
3. **多引擎成本最优路由 + 并发防撞**：按任务难度 / 成本 / 时效把任务分给不同引擎；同一文件同时只允许一个写入方，用分支 / 工作树 / 独立任务目录隔离。
4. **4 条反防御性编程红线**：不伪造成功、不放宽门禁换通过、不隐瞒失败与未验证项、不越权触碰工作范围外的文件与真实数据。

### 适用场景 / Use cases

- 同时使用多个 AI CLI / Agent（例如 Codex、Claude 系、国产大模型 CLI、桌面 AI 助手）协作完成一个本地项目。
- 长任务跨会话接力，需要把已验证事实与未验证假设分开交给下一个会话。
- 需要把任务流、回单全文、进度以纯文件形式留痕、可审计、可离线恢复。
- 仅建议在**可信本机**使用：CollabBus 的身份由命令行参数声明，不做认证鉴权，请勿暴露到公网或多人共用主机。

### License

[MIT](LICENSE) © 2026 Aaron-cell707

---

## English Overview

**AgentCollabSuite** is a local-first, zero-cloud toolkit for multi-agent collaboration on one machine. It bundles three complementary components into a single Monorepo:

| Module | Path | Role | Stack |
| --- | --- | --- | --- |
| **AgentHandoffHub (AHH)** | [`packages/agent-handoff-hub`](packages/agent-handoff-hub) | **Vertical lossless handoff**: context-pressure monitoring + a unified `CURRENT.md` so facts survive switching agents or sessions | Python stdlib (zero third-party deps) + tiny Node adapter |
| **CollabBus** | [`packages/collab-bus`](packages/collab-bus) | **Horizontal multi-CLI dispatch bus**: file-persisted dispatch / claim / reply / review with a live browser HUD | Python stdlib + single-file HTML/JS |
| **CollabWidget** | [`packages/collab-widget`](packages/collab-widget) | **Desktop transparent overlay**: docks the CollabBus HUD as an always-on-top mini card with three-edge snapping | Tauri 2 (Rust + WebView2) |

**Why it matters**

- **Vertical handoff** — AHH separates verified facts, inferences and unverified claims into fixed sections, protects the body with `body_hash`, and makes `verify` return a three-state result (`ok` / `fail` / `??`). A previous session's `status=PASS` is never treated as acceptance.
- **Horizontal dispatch** — CollabBus keeps the whole state machine (`queued → running → done/failed`) in an append-only JSONL log plus per-task Markdown files, so every dispatch and reply is auditable and recoverable offline.
- **Always visible** — CollabWidget is a thin Tauri 2 shell that loads the bus HUD in `?mode=mini&desktop=1` mode, snaps to the left / right / top screen edge, and expands into the full panel on click.

**Architecture** (see the Mermaid diagram above): AHH handles time-axis continuity, CollabBus handles agent-to-agent messaging, and CollabWidget is a read-only desktop view over the bus.

**Quickstart (30 seconds each)**

```powershell
# AHH: initialize, verify and resume a handoff in any project
cd packages\agent-handoff-hub
.\ahh.cmd "<your-project>" init
.\ahh.cmd "<your-project>" tasks

# CollabBus: start the HUD, dispatch a task, reply with a UTF-8 body file
cd ..\collab-bus
.\cb.cmd hud --project . --open
.\cb.cmd dispatch --project . --from Codex --to Doubao --title "Check README" --body "Read README.md and tell me how to stop the HUD."
python -B -m unittest discover -s . -p "test_*.py" -v

# CollabWidget: build the Tauri 2 shell (HUD must already be running)
cd ..\collab-widget
cargo install tauri-cli --version "^2"
cargo tauri build
```

**Methodology** — [`docs/METHODOLOGY.md`](docs/METHODOLOGY.md) captures four general engineering disciplines: a lightweight orchestrator that does not touch delegated work directly, a two-step circuit breaker for read-only investigation, cost-optimal routing across engines with concurrency collision avoidance, and four anti-defensive-programming red lines (never fake success, never weaken gates, never hide failures or unverified items, never write outside scope).

**License** — [MIT](LICENSE) © 2026 Aaron-cell707