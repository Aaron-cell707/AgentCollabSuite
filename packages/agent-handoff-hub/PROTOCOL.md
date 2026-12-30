# AHH 交接协议 v1（`ahh/1`）

目标：一个文件、一个格式，任何 Agent 都能写、都能读、都能独立复核。

## 1. 位置与命名

```
<项目根>/.handoff/<任务ID>/CURRENT.md          # 唯一权威版本
<项目根>/.handoff/<任务ID>/history/<YYYYMMDDTHHMMSSZ>-r<修订>.md
<项目根>/.handoff/.state/                      # 闩锁、上次检查结果（非交接内容）
<项目根>/.handoff/ahh.config.json              # 可选配置
```

- 编码 UTF-8（无 BOM），换行 LF。
- 任务 ID：字母/数字/CJK/`.`/`-`/`_`，1–64 字符，禁止路径分隔符、`..`、以 `.` 开头、Windows 保留名（`CON`/`NUL` 等）。解析后必须仍在 `.handoff` 之内。
- 不写数据库、不做向量检索；一个任务一个目录，便于人工审阅与搬迁。

## 2. 文件结构

```markdown
<!-- AHH/1 -->

```ahh-meta
{ ...机器可读元数据（JSON）... }
```

# Handoff — <标题>

## goal | 原始目标
## acceptance | 验收标准
## constraints | 用户已确认的约束
## verified | 已验证事实（每条附证据编号）
## evidence | 证据（命令 / 文件 / 测试）
## inferred | 原 Agent 的推断（未验证）
## decisions | 关键技术决策及依据
## changed_files | 实际修改过的文件（含哈希）
## tests | 测试命令与结果
## pending | 尚未完成的任务
## blockers | 当前失败或权限阻断
## next_steps | 下一步建议及执行前提
## reverify | 新会话必须重新检查的内容
## unverified | 未经验证的陈述
```

正文段落只允许 `- ` 开头的条目；空段落写 `- (none)`。解析方只依赖 `^## <key> | ` 这个标题前缀，不依赖中文标签。

## 3. `ahh-meta` 字段

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `protocol` | string | 固定 `ahh/1` |
| `task_id` / `title` / `status` | string | `status ∈ {PASS, FAIL, BLOCKED, UNVERIFIED}` |
| `generated_at` | string | UTC `YYYY-MM-DDTHH:MM:SSZ` |
| `generated_by` | string | `codex` / `dsh` / `doubao` / `manual` |
| `host` | object | `{os, python}`，不含个人路径 |
| `session` / `model` | string\|null | 宿主提供时记录 |
| `context` | object\|null | 最近一次压力快照 `{ratio, percent, source}` |
| `files` | array | `{path, exists, size, sha256}`，路径为项目内相对 POSIX 路径 |
| `content_signature` | string | **规范化草稿**（渲染前的 16 个内容字段 + `files`）的 sha256。**唯一的用途是写时去重**：它不由磁盘上的文件生成，也不由文件重算，因此不能当正文校验和 |
| `body_hash` | string，可选 | 正文 + 除本字段外全部 meta 的 sha256（定义见 §5.8）。`verify` 用它发现正文或元数据被改写。R7-B 之前发布的文件没有该字段 |
| `revision` | int | 从 1 递增 |
| `redactions` | int | 发布前脱敏命中数 |
| `prev` | string\|null | 上一版本在 `history/` 中的相对路径 |

## 4. 状态语义

| 状态 | 含义 |
| --- | --- |
| `PASS` | 当前 Agent 认为验收标准已满足（**只是自我评价**，需复核） |
| `FAIL` | 已确认不满足 |
| `BLOCKED` | 被权限/依赖/环境阻断，需要外部动作 |
| `UNVERIFIED` | 未验证或验证不完整（默认值） |

`verify` 会在独立检查失败时明确写出 “recorded status PASS is not reproduced by independent checks”。

`verify` 对完整性只有三种结论，文本输出分别用三个记号，三者不可混读：

| 记号 | `integrity` | 条件 | 对以上就是“已验证”吗 |
| --- | --- | --- | --- |
| `[ok]` | `verified` | 有 `body_hash` 且与当前正文 + meta 匹配 | 是（仅限篡改可发现性，见 §5.11） |
| `[fail]` | `failed` | 有 `body_hash` 但不匹配；或格式非法；或根本读不到 `ahh-meta` 块 | 否，`verify` 退出码非零 |
| `[??]` | `unverified` | 文件没有 `body_hash`（R7-B 之前的历史文件） | **否**。既不记为失败（退出码仍可为 0），也绝不是“全文已验证” |

## 5. 写入规则（实现契约）

1. **原子**：临时文件 + `fsync` + `os.replace`；失败保留上一版本，临时文件清理。
2. **互斥**：`<任务目录>/.lock` 文件锁（Windows `msvcrt.locking` / POSIX `flock`），超时（默认 8s）报错而非覆盖。
3. **历史**：替换前把旧 `CURRENT.md` 原子复制到 `history/`；默认保留最近 5 份（`handoff.keep_history: 5`，见 `ahh/config.py`），设为 `0` 表示不轮转、保留全部。
4. **去重**：`content_signature` 相同直接返回 `duplicate`，不产生新修订。
5. **脱敏**：所有字符串先经 `ahh/redact.py`（私钥、`sk-`/`ghp_`/`AKIA`/`glpat-` Token、`Authorization: Bearer`、`key=value` 型密钥）。
6. **路径**：`changed_files` 只接受项目内相对路径；绝对路径、`~`、`..` 一律拒绝。
7. **不执行**：协议里记录的任何命令都只是文本；`resume`/`verify` 不执行它们。
8. **完整性摘要**：`body_hash = content_digest(meta, text)`，`text` 是**渲染后的整份文件**。正文以 `body_sha256` 的身份进入 JSON 信封——`{"body_sha256": <正文的 sha256>, "meta": {除 body_hash 外的全部字段}}`，`sort_keys=True`、紧凑分隔符、`ensure_ascii=False`——所以元数据与正文之间没有可挪动的字节边界。`body_hash` 字段自身被排除在信封外，这就是它不必描述自己取值的原因。覆盖范围包括 `status` / `revision` / `generated_at` / `generated_by` / `task_id` / `title` / `files` / `content_signature` / `prev` / `redactions` 以及正文全部文字。
9. **规范化边界**：只归一编码噪音——一个前导 BOM、`CRLF`、孤立 `CR` → `LF`。行尾空格、代码缩进、首尾空行、Unicode 组合形式（NFC/NFD）**一律不归一**：它们是内容，被改动就必须被发现，不能被“规范化”抹平。
10. **不自动修复**：已存在 `body_hash` 的文件若对不上，`save` 报 `integrity error` 并以非零退出，文件保持原样——既不当成 `duplicate`，也不重写、不补哈希。缺 `body_hash` 的旧文件不被静默升级：只有产生**新修订**时才获得该字段，旧字节进 `history/`。
11. **安全边界**：`body_hash` 与 `content_signature` 都是**存放在同一份可编辑文件里的普通 SHA256**，只能提供“篡改可发现性”。能改文件的人可以同时改正文和摘要，因此匹配的 `body_hash` **不构成来源认证**，也不能证明该文件由某个 Agent 或某个会话产生。

## 6. 跨宿主一致性

- 同一文件在 Codex / DSH / 豆包 / 手工之间互通，差异只在**谁产生内容**与**是否有原生 Token 数据**。
- 占用率来源必须标注：`native` / `ESTIMATED` / `UNKNOWN`。不得把累计计费 Token 当占用，不得用模型自述替代测量。
- 恢复时先跑独立检查（文件哈希、证据路径），再考虑采纳 `verified` 与 `decisions`。

## 7. 只读导出快照（`ahh export`，不属于 `ahh/1` 协议）

`export` 生成的是**供人或另一个 Agent 阅读的快照**，不是交接文件，也不改变协议：

- 首行固定为 `<!-- AHH-EXPORT v1 | read-only handoff snapshot | not CURRENT.md -->`；正文用 `## <序号>. …` 标题，不含 ```ahh-meta```，`protocol.parse` 读它得到空 meta 与空 sections —— 无法被误当成 `CURRENT.md`。
- 三种格式：`full`（全部 14 段 + 来源/状态）、`lite`（目标/约束/待完成/下一步）、`audit`（full + 逐条检查 + 历史修订 + 统计 + 诊断说明）。
- 三种目标外壳：`generic` / `codex` / `doubao`，只改首尾提示，不改正文语义。
- 快照里固定的分层：**第 0 节是工具能证明的（摘要、检查结果）；第 3/4 节明确标注“原 Agent 自述 / 未经复核”**。第 0 节的总体结论只有四种：`VERIFIED` / `UNVERIFIED`（legacy）`/ `NOT INDEPENDENTLY VERIFIED`（独立检查失败）/ `DIAGNOSTIC ONLY`（完整性失败）。
- 导出前读取一次固定快照并记住字节 SHA256，写出前再次比对；期间源文件变化即中止，不混用两个修订。
- 密钥模式命中默认拒绝；`--allow-sensitive` 才保留原样，且明确声明“不是全面脱敏”。
- 会话 ID 只作追踪：它写在元数据或 `.handoff/.state/assoc.json`（可选、按 `(task_id, revision)` 精确匹配、`authentication: "none"`），不构成身份认证。

## 8. 版本演进

- 只增不改：新增段落必须追加在末尾，解析方忽略未知段落。
- `body_hash` 是**可选字段**，不改变 `ahh/1`；`required_failures()` 不要求它存在，所以 R7-B 之前的历史文件不会因此变成失败（它们被报告为 `[??] unverified`）。缺少该字段不算损坏，但也不能算已验证。
- 破坏性变更使用 `ahh/2`，`protocol` 字段区分；`required_failures()` 会在协议不匹配时报告。

## 9. 投递收据（`.handoff/.state/delivery.json`，不属于 `ahh/1` 协议）

`ahh/delivery.py` 为「受限自动交接投递」写一份本地收据，用于**追踪与防重复**，不是交接文件、不改 `CURRENT.md`、不参与 `verify`：

- 八态：`PREPARED` / `CONFIRMED` / `SUBMITTING` / `ACCEPTED` / `RUNNING` / `COMPLETED` / `FAILED` / `UNKNOWN`。`turn/completed` 只表示模型轮次结束，不等于业务任务验收。
- 只存白名单字段（attempt、task/revision、来源摘要、目标 cwd/agent、`payload_fingerprint`、`thread_id`/`turn_id`、`client_user_message_id`、状态、时间、脱敏错误类别、note）；**不存交接正文、Token、推理文本**。
- 写入前必须持有 `.handoff/.state/delivery.lock` 的跨进程锁，采用 temp + `fsync` + `os.replace`；收据损坏直接报错，不得当空表；符号链接/junction 越界拒绝。
- 同一 `payload_fingerprint` 一旦进入 `ACCEPTED` / `RUNNING` / `COMPLETED` / `UNKNOWN`，不得自动重发；`UNKNOWN` 只允许只读回查，人工解除必须显式 `confirmed=True` 并写依据。
- 该文件可由用户删除以清理项目状态，但删除前应先只读核对，不能据此假装“从未发送”。
