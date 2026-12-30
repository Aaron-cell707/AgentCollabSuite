# CollabBus

一个零第三方依赖的本地多 Agent 协作总线：用文件记录任务，用命令行派单 / 接单 / 回单，用浏览器 HUD 实时查看进度与对话链。

- **运行环境**：Windows + Python 3.9 及以上（仅用标准库；`cb.cmd` 是 Windows 批处理启动器，自动优先使用 `py -3`，否则回退 `python`）。
- **设计前提**：协作的 Agent 必须能访问同一个本地项目目录并执行命令；仅供可信本机使用。
- **配套桌面悬浮窗**：CollabWidget（独立仓库的 Tauri 透明悬浮窗，可把 HUD 停靠在桌面边缘；本仓库不包含其源码）。

## 架构

```
cb.cmd ──► bus.py（单文件核心，Python 标准库）
             ├─ .collab/events.jsonl   只追加事件日志（派单/接单/回单/复核）
             ├─ .collab/tasks/T###/     每个任务的 in.md（派单正文）与 out.md（回单正文）
             ├─ .collab/projects.json   多项目登记表（HUD 聚合用）
             └─ http://127.0.0.1:18765/ HTTP 服务：web_hud.html + 只读 API
```

- **纯文件持久化**：没有数据库和守护进程，状态完全来自 `.collab/events.jsonl`；Windows 下用 `msvcrt` 文件锁保证并发写入安全。
- **任务状态机**：`queued`（已派单落盘）→ `running`（执行端 `read` 后）→ `done` / `failed`（仅 `reply` 可写）。超时不会改变状态。
- **防覆盖**：任务一旦 `done` / `failed` 即拒绝再次回单；`note` 只能追加复核意见，不改状态。
- **路径校验**：回单正文只接受 `.collab/tasks/T###/` 下的文件；HTTP 的 `api/body` 仅允许 `T###` 编号和 `in` / `out` 两侧，拒绝路径穿越。
- **本机回环**：HTTP 服务只监听 `127.0.0.1`，并校验 `Host` 头必须是 `127.0.0.1` 或 `localhost`。
- **基础脱敏**：写入事件和正文前，`clean()` 会把 `token` / `password` / `secret` / `api_key` / `Bearer` 等键值以及 `sk-`、`ghp_`、`github_pat_` 形式的密钥替换为 `***`。这只是兜底，**仍请不要在任务正文里提交任何凭据**。
- **HUD**：单文件 `web_hud.html`（无外链、无构建步骤），通过 `/api/state`、`/api/body`、`/api/usage` 读取数据；若本机装有 Antigravity CLI（`agy usage`）则顺带显示其额度，没有也不影响其他功能。

## 30 秒 Quickstart

```powershell
git clone <本仓库地址> CollabBus
Set-Location .\CollabBus

# 1) 启动 HUD（保持窗口打开，Ctrl+C 退出；自动打开默认浏览器）
.\cb.cmd hud --project . --open

# 2) 另开一个 PowerShell 窗口，派单给执行端
.\cb.cmd dispatch --project . --from Codex --to Doubao --title "核对说明" --body "阅读 README.md，告诉我如何关闭 HUD。"

# 3) 执行端接单（按派单输出编号，例如 T001）
.\cb.cmd read --project . T001

# 4) 执行端回单（正文用 UTF-8 文件；临时正文放在 .collab\tasks\T001\ 内）
.\cb.cmd reply --project . T001 --from Doubao --status done --summary "已核对" --body-file ".collab\tasks\T001\reply-body.md"

# 5) 派单端等待并回读完整回单
.\cb.cmd wait --project . T001 --timeout 600
```

`dispatch` 会在终端打印一行口令，Windows 下还会尝试写入剪贴板（可用环境变量 `CB_NO_CLIP=1` 关闭）；总线不会主动操作聊天客户端，需要你把这行口令发给执行端。`SKILL.md` 是给执行端 Agent 阅读的接单 / 回单规范，可直接配置给执行端。

## 命令速查

所有命令都用 `--project <目录>` 指定项目（默认当前目录），换项目时派单端、执行端、HUD 必须指向同一个已有目录。

| 命令 | 作用 | 关键参数 |
| --- | --- | --- |
| `hud` | 启动 HTTP 服务与 HUD 页面 | `--port`（默认 18765）、`--open`、`--all`（聚合所有已登记项目） |
| `dispatch` | 派单，分配下一个任务编号 | `--from` `--to` `--title`，正文 `--body` 或 `--body-file`；可选 `--model` `--thread` |
| `read` | 执行端接单，状态变为 `running`，打印 `in.md` | `--project` 任务编号 |
| `reply` | 回单，写入 `out.md` 并结束任务 | `--from` `--status`（`done` 或 `failed`）`--summary`，正文 `--body` 或 `--body-file`；可选 `--model` `--thread` |
| `note` | 追加复核 / 审查意见，不改任务状态 | `--from` `--summary`；可选 `--model` `--thread` |
| `list` | 列出任务编号、状态、收发双方与标题 | `--project` |
| `wait` | 阻塞等待回单完成并输出全文 | 任务编号、`--timeout`（秒，默认 600） |

### 关于正文的约定

- **多行正文一律用 `--body-file`**（UTF-8 文件），不要把多行文本直接传给 `--body`：经 `cmd` 转发会在换行处截断。
- 临时正文文件放在对应任务目录 `.collab\tasks\<任务编号>\` 内，回单后用 `wait` 回读核对全文，核对无误再清理临时文件。
- 正文写入 `.collab\tasks\<任务编号>\in.md` / `out.md`，事件写入 `.collab\events.jsonl`。

## HUD 独立小窗（可选）

去掉 `hud` 的 `--open`，另开 PowerShell 用 Edge 的 app 模式打开（不会自动置顶）：

```powershell
Start-Process "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe" '--app=http://127.0.0.1:18765/ --window-size=1040,720'
```

需要常驻桌面的透明悬浮窗时，可使用配套的 CollabWidget（同样监听 `127.0.0.1:18765` 的 HUD 页面，以 `?mode=mini&desktop=1` 方式加载）。

## 多项目聚合

`dispatch` 默认会把调用时的项目目录登记到 `.collab\projects.json`；`hud --all`（或在总线目录自身启动 HUD）会聚合所有已登记项目的任务。设置 `CB_NO_REGISTER=1` 可禁止登记。`api/body` 对聚合任务使用 `项目名:T###` 形式的编号，未登记项目的请求一律 404。

## 测试

```powershell
py -3 -m unittest test_bus.py
# 或
python -m unittest discover -s . -p "test_*.py"
```

测试覆盖派单 / 接单 / 回单 / 复核 / 等待、拒绝覆盖、HUD 的 HTTP 接口、路径穿越防护、多行中文正文完整性与多项目聚合。测试临时目录建在总线目录内（`.cb-test-*`）并自动清理，不会触碰 `.collab\` 下的真实数据。

## 安全边界

- 本工具**仅供可信本机使用**，身份完全由命令参数声明（`--from` / `--to`），不做认证和鉴权，请勿暴露到公网或多人共用主机。
- HTTP 服务只绑定回环地址且只读，不提供任何写接口。
- 内置脱敏只是模式匹配兜底，不能识别所有敏感信息；派单前请自行确认正文与仓库中不含凭据、私人路径或隐私数据。

## License

[MIT](LICENSE)