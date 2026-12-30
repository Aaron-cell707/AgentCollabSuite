# Codex 适配器

## 计量来源（已在本机核实）

`$CODEX_HOME/sessions/YYYY/MM/DD/rollout-*.jsonl`（本机 `<USER_HOME>\.codex\sessions\`）：

```json
{"type":"token_usage_record","payload":{
  "usage":{"input_tokens":182092,"cached_input_tokens":181504,"output_tokens":570,"total_tokens":182662},
  "turn_token_usage":{"total_tokens":11955987},
  "thread_token_usage":{"total_tokens":11955987}}}
```

占用率取**最后一条** `payload.usage` 的 `input_tokens + output_tokens`。
`turn_token_usage` / `thread_token_usage` 是累计计费值，代码里显式拒绝（`CumulativeTokenError`）。
旧版本写入的 `event_msg / token_count / info.last_token_usage` 也兼容。

实测对照（2026-11-14，真实 `codex exec`）：

| 位置 | 取值 | 语义 |
| --- | --- | --- |
| rollout 最后一条 `token_usage_record.usage.input_tokens` | 182092 | **单次请求**的真实上下文占用 |
| rollout `thread_token_usage.total_tokens` | 11955987 | 累计，不能当占用 |
| `turn.completed.usage.input_tokens` | 20404 / 580536 | **整轮所有请求累计（含 cached）**，同样不能当占用 |

上下文窗口来源优先级：`ahh.config.json` 的 `models.<model>.context_window` → `windows.by_model` → `$CODEX_HOME/models_cache.json` 中该模型的 `context_window` → 都没有则 **UNKNOWN**（不猜）。

## Hook 事件（本机 0.166.0-alpha.5.1 二进制中确认存在）

`SessionStart`、`SessionEnd`、`UserPromptSubmit`、`PreToolUse`、`PostToolUse`、`PermissionRequest`、`PreCompact`、`PostCompact`、`Stop`、`SubagentStart`、`SubagentStop`、`PostModelRequest`、`Interrupt`；`codex features list` 中 `hooks` 为 `stable true`。

本适配器只注册 5 个，且互不重复（R2 按官方契约修正后的行为）：

| 事件 | 行为 |
| --- | --- |
| `SessionStart` | 有 `.handoff/*/CURRENT.md` 时注入“先读它并独立复核”；`source=="compact"` 时改注入“刚压缩，请更新 CURRENT.md” |
| `UserPromptSubmit` | 评估占用；仅当档位首次跨过阈值时注入一次提醒。**这是唯一的模型可见注入点** |
| `PreCompact` | 静默重置闩锁（压缩后早期细节会丢，需重新提醒），无输出 |
| `PostCompact` | 只回 `systemMessage`（界面可见、模型不可见），提示更新交接 |
| `Stop` | **空输出、exit 0**：不阻断、不续写、不依赖未实现的 `suppressOutput` |
| `PostModelRequest` | **只记录** `payload.token_usage` 到 `.handoff/.state/postmodel-<session16>.json`，绝不注入（官方：该事件输出仅诊断） |

所有失败路径返回空字符串、退出码 0：监测不得破坏宿主会话。`--log` 会把每次决策以 JSON 行追加到指定文件，stdout 永远是合法响应或空。

## Hook 入口

`ahh/hook_entry.py` 从 **cwd 逐级上溯**找带 `.git` 或 `.handoff` 的目录作为项目根，日志写 `<root>/.handoff/.state/hook.log`，再调用 `cli hook`。因此：

- Hook 配置里不必写死项目路径；
- 在子目录、带空格或中文的目录里启动都能正确定位；
- 只有一个可执行入口，不会和 CLI 产生两套逻辑。

## 注册（需要授权，本仓库未做）

1. 复制 `hooks.example.json`，替换两个占位符：
   - `<AHH_DIR>` → AHH 仓库路径（POSIX 用正斜杠）；
   - `<PYTHON_EXE>` → **解释器的绝对路径**。不要用 `py -3`：受限环境下 py launcher 枚举不到安装（真实报错 `No Installed Pythons Found!`）。
2. 放到项目 `.codex/hooks.json`（推荐先验证），或 `~/.codex/hooks.json`。
3. 项目必须在 Codex 里被**信任**，否则项目层 `.codex/` 整体不加载。
4. 在 `codex` TUI 里 `/hooks` 逐条审核信任（桌面版 Settings > Hooks）。不要用 `--dangerously-bypass-hook-trust`。
5. 验证：提问后看 `<项目>/.handoff/.state/hook.log` 是否出现行；`python -m ahh --root <项目> doctor` 看 `rollout_found`。

Windows 建议用一层 `.cmd` 包装器（见测试项目 `<LAB_ROOT>\.codex\hooks\ahh-hook.cmd`）：解释器路径集中在一个文件里，`hooks.json` 保持可搬迁；包装器同时设 `PYTHONIOENCODING=utf-8`，否则中文注入在宿主侧按 UTF-8 解码时会乱码。

## 本机已知限制（2026-11-14 实测）

- Codex 默认沙箱（`read-only` / `workspace-write`）在本机**拒绝访问 `%LOCALAPPDATA%`**（`Test-Path` 报 `Access is denied`），因此装在用户目录的 Python 在沙箱内无法调用；`danger-full-access` 可跑通。Hook 由宿主在沙箱外启动，是否受此限**未验证**。
- 项目级 `.codex/config.toml` 只有在项目被信任后才进模型上下文（信任前 `codex debug prompt-input` 命中数为 0）。
- 未审核的 Hook 会被静默跳过，不产生错误也不产生写入——因此“没执行”与“没发现”在 CLI 侧不可区分，除非在 TUI `/hooks` 里看列表。
