"""Handoff brief: a writing instruction for the agent that holds the context.

Why this exists
--------------
AHH can see *that* a session is nearing its context limit, but it cannot summarize
the conversation: there is no model call anywhere in this package, and inventing one
would put a second, less-informed writer between the agent that actually did the work
and the handoff file. What is missing is not a summarizer but a *specification*: the
source agent knows everything, yet it does not know which fields the handoff format
expects, which claims must stay separate, and which command to run.

This module produces that specification as copyable text. It is a pure function of
its arguments plus the CLI's real flag set, so the same text can be produced by a
CLI call, by a hook hint, or by a UI button. It writes nothing.

Design constraints
------------------
* No second protocol and no invented fields: every field named here exists in
  ``protocol.normalize_draft``. Failed attempts are recorded inside ``blockers``
  with a fixed prefix, because ``ahh/1`` has no section for them and adding one is
  a protocol change, not a wording choice.
* One draft location, stated as an absolute path. The old text said "write
  draft.json" (a bare relative name) and, three sections later, "do not write
  outside ``<project>/.handoff``". Those cannot both be obeyed: the cwd of the
  shell is unknown. The path is now derived from the project root and is the only
  permitted place, so the two rules agree by construction.
* The failure taxonomy is explicit. "Append to blockers and save again" is wrong
  for an existing file whose digest no longer matches: ``save`` refuses to
  overwrite it on purpose, and telling an agent to retry would train it to look
  for a way around the check.
* Section numbers are generated, not hard-coded, so an optional section can no
  longer leave a hole in the sequence.
"""

from __future__ import annotations

import json
import os
import time

from .store import validate_task_id

SOURCE_AGENTS = ("codex", "doubao", "dsh", "manual")
DEFAULT_STATUS = "UNVERIFIED"
LENGTHS = ("full", "lite")

#: Fields ``protocol.normalize_draft`` actually accepts. Unknown keys are dropped,
#: so the skeleton below must never promise a field this tool would discard.
DRAFT_FIELDS = (
    "task_id",
    "title",
    "status",
    "goal",
    "acceptance",
    "constraints",
    "verified",
    "evidence",
    "inferred",
    "decisions",
    "changed_files",
    "tests",
    "pending",
    "blockers",
    "next_steps",
    "reverify",
    "unverified",
    "session",
    "model",
    "generated_by",
)

_CN_NUMBERS = ("一", "二", "三", "四", "五", "六", "七", "八", "九", "十", "十一", "十二")


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _launcher(repo_root: str | None) -> str:
    """The documented entry point, quoted for a copy-paste into any shell."""
    root = os.path.abspath(repo_root or os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(root, "ahh.cmd")


def _quote(value: str) -> str:
    text = str(value)
    if not text:
        return '""'
    if any(char in text for char in ' "\t'):
        return '"%s"' % text.replace('"', '\\"')
    return text


def draft_path(project_root: str, task_id: str) -> str:
    """The one permitted draft location, as an absolute path.

    Inside ``.handoff`` (so the "no writes outside the handoff root" rule holds),
    in ``.state`` (so it never looks like a handoff document and is skipped by
    every task enumerator), and named after the task (so it cannot be confused
    with another task's draft).
    """
    return os.path.join(
        os.path.abspath(project_root), ".handoff", ".state", "drafts", "%s-draft.json" % task_id
    )


def skeleton(task_id: str, *, source_agent: str | None, session: str | None) -> dict:
    """A copyable draft with only real fields, ready to be filled in."""
    return {
        "task_id": task_id,
        "title": "<一句话说明这个任务在做什么>",
        "status": DEFAULT_STATUS,
        "goal": ["<当前目标：要达成什么，截止到什么程度>"],
        "acceptance": ["<怎样算完成：可复核的验收标准>"],
        "constraints": [
            "<用户已确认的约束>",
            "<明确禁止的操作：不要删除什么、不要修改什么、不要对外发送什么>",
        ],
        "verified": [
            {"fact": "<你亲眼看到并核对过的事实>", "evidence": ["E1"]}
        ],
        "evidence": [
            {"id": "E1", "kind": "command", "ref": "<真实执行过的命令或文件相对路径>", "result": "<rc 与关键输出摘要>"}
        ],
        "inferred": ["<你的推断：合理但尚未验证>"],
        "decisions": [{"decision": "<关键技术决策>", "rationale": "<依据：为什么这样做>"}],
        "changed_files": ["<项目内相对路径，自动记录哈希>"],
        "tests": [
            {"command": "<真实测试命令>", "result": "<pass/fail 与统计>", "evidence": "E1"}
        ],
        "pending": ["<尚未完成的具体动作>"],
        "blockers": [],
        "next_steps": ["<下一位 Agent 应当做什么>"],
        "reverify": ["<新会话必须重新检查的内容>"],
        "unverified": ["<没有证据、只能存疑的陈述>"],
        "session": session or None,
        "model": None,
        "generated_by": source_agent or None,
    }


def _compact_skeleton(sk: dict) -> str:
    """One line per field: still valid JSON, roughly half the lines of indent=2."""
    items = list(sk.items())
    lines = ["{"]
    for index, (key, value) in enumerate(items):
        comma = "," if index < len(items) - 1 else ""
        lines.append("  %s: %s%s" % (
            json.dumps(key, ensure_ascii=False),
            json.dumps(value, ensure_ascii=False),
            comma,
        ))
    lines.append("}")
    return "\n".join(lines)


def _render_table() -> list[str]:
    return [
        "| 要写的内容 | 草稿字段 | 写法要求 |",
        "| --- | --- | --- |",
        "| 当前目标 | `goal` | 一句话说明要达成什么，不要写成背景介绍 |",
        "| 验收标准 | `acceptance` | 可复核、可判定的条件，不是形容词 |",
        "| 已完成工作 | `verified` + `evidence` | 每条事实必须挂证据编号；编号在 `evidence` 里有对应条目 |",
        "| 证据（命令/文件/测试） | `evidence` | `kind` 取 `command`/`file`/`test`/`note`；命令写真实命令与 rc |",
        "| 未完成的断言 | `inferred` / `unverified` | 推断进 `inferred`；没有证据的陈述进 `unverified` |",
        "| 关键决策 | `decisions` | 决策 + 依据；依据不能是「感觉」 |",
        "| 工作区与文件变更 | `changed_files` | 项目内相对路径，由 `save` 自动计算 `sha256` |",
        "| 测试命令与结果 | `tests` | 只写真正跑过的；未跑就写进 `pending` 或 `unverified` |",
        "| 尚未完成 | `pending` | 具体到下一步能直接动手的程度 |",
        "| 当前失败/阻断 | `blockers` | 权限、依赖、环境；失败的尝试也写这里（见「失败尝试」一节） |",
        "| 下一步与前提 | `next_steps` | 每条都写执行前提，避免接手方直接照做 |",
        "| 必须重新检查 | `reverify` | 接手方不得跳过 |",
        "| 已确认的约束/禁止操作 | `constraints` | 用户说过「不要」的东西，一律写进来 |",
    ]


def _render_table_lite() -> list[str]:
    return [
        "| 必写 | 字段 | 要求 |",
        "| --- | --- | --- |",
        "| 目标 | `goal` | 一句话说明要达成什么 |",
        "| 验收 | `acceptance` | 可复核、可判定 |",
        "| 已做与证据 | `verified` + `evidence` | 每条事实挂证据编号，编号在 `evidence` 里存在 |",
        "| 约束与禁止 | `constraints` | 用户明确说「不要」的一律写入 |",
        "| 待办与下一步 | `pending` / `next_steps` | 具体到能直接动手；`next_steps` 写执行前提 |",
        "| 交接后必须复查 | `reverify` | 接手方不得跳过 |",
        "| 失败尝试 | `blockers` | 以 `[失败尝试]` 开头，写原因与结论 |",
        "| 推断/无证据 | `inferred` / `unverified` | 不得与已验证事实混在一起 |",
    ]


def _failure_taxonomy(launcher: str, root: str, task: str) -> list[str]:
    """How to read a failed save/verify, class by class.

    The last class is the one an earlier version got wrong: an existing handoff
    whose digest no longer matches cannot be "fixed" by saving again.
    """
    return [
        "失败时先分类，再决定动作。四类错误的处理方式不同：",
        "",
        "1) **草稿格式错误**（`invalid JSON draft: …`，或缺少必填字段）",
        "   → 只改草稿，重新 `save`。此时 `CURRENT.md` 没有被改写，重来是安全的。",
        "",
        "2) **证据或路径无效**（`path safety error`（rc=3）、`[fail] evidence`、`[fail] file`）",
        "   → 改字段本身：`changed_files` 只能是项目内相对路径（不得 `..`、不得绝对路径）；",
        "     证据要指向真实存在的文件或写明真实命令。不要改检查器，也不要用 `blockers` 顶替。",
        "",
        "3) **当前交接文件完整性失败**（`[fail] body`、`integrity=failed`，或 `save` 报 `integrity error`）",
        "   → **停下来**。这说明已发布的 `CURRENT.md` 与它自己的 `body_hash` 不再一致（被编辑、损坏或",
        "     篡改）。`save` 会拒绝覆盖，这是设计而非故障。不要尝试绕过、不要手改正文、不要「顺手补哈希」：",
        "     覆盖只会把问题埋掉，让下一位接手方拿到一份看起来正常的文件。",
        "     正确动作：把现象报给用户，附 `verify --task %s --json` 的失败项，由人决定是否重新发布。" % task,
        "",
        "4) **其他外部依赖**（`lock error`（rc=4，另一个进程正在写）、`config error`（rc=2）、",
        "   任务不存在、磁盘权限）",
        "   → 不是交接内容的问题。按报错处理；解锁/修配置后可以重试一次；仍失败就写进 `blockers` 并报告，",
        "     不要为了「先跑通」改交接内容。",
        "",
        "只有第 1、2 类允许在修好之后重新 `save`；第 3 类必须由人介入。",
    ]


class _Doc:
    """Numbered section emitter, so a skipped optional section cannot leave a hole."""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self._count = 0

    def section(self, title: str, body: list[str]) -> None:
        self._count += 1
        number = _CN_NUMBERS[self._count - 1] if self._count <= len(_CN_NUMBERS) else str(self._count)
        self.lines.append("%s、%s" % (number, title))
        self.lines.extend(body)
        self.lines.append("")

    def text(self) -> str:
        return "\n".join(self.lines).rstrip() + "\n"


def build_brief(
    project_root: str,
    task_id: str,
    *,
    source_agent: str | None = None,
    session: str | None = None,
    purpose: str | None = None,
    target_agent: str | None = None,
    extra: str | None = None,
    repo_root: str | None = None,
    target_session: str | None = None,
    target_intent: str | None = None,
    length: str = "full",
    reason: str | None = None,
) -> dict:
    """Return ``{"text", "task_id", "project_root", "warnings", ...}``.

    ``length="lite"`` is a shorter instruction for a session that is already
    close to its limit. It keeps every safety constraint, the save/verify
    commands and the failure taxonomy; it drops the long explanations.
    Nothing is written to disk.
    """
    root = os.path.abspath(project_root)
    task = validate_task_id(task_id)
    launcher = _launcher(repo_root)
    length = (length or "full").strip().lower()
    if length not in LENGTHS:
        length = "full"
    warnings: list[str] = []
    if not os.path.isdir(root):
        warnings.append("项目根当前不存在：%s（仍可生成指令，但路径请再确认）" % root)

    agent = (source_agent or "").strip() or None
    if agent and agent not in SOURCE_AGENTS:
        warnings.append("来源 Agent %r 不在已知取值 %s；仍按你给的值生成" % (agent, "/".join(SOURCE_AGENTS)))
    session_value = (session or "").strip() or None
    if session_value and len(session_value) < 8:
        warnings.append("会话标识 %r 很短，可能不是宿主会话 ID；它只用于追踪，不作身份认证" % session_value)

    generated = _now()
    target_session_value = (target_session or "").strip() or None
    target_intent_value = (target_intent or "").strip() or None
    draft = draft_path(root, task)
    save_command = '%s %s save --task %s --input %s --generated-by %s%s' % (
        _quote(launcher),
        _quote(root),
        task,
        _quote(draft),
        agent or "manual",
        (" --session %s" % _quote(session_value)) if session_value else "",
    )
    verify_command = "%s %s verify --task %s --json" % (_quote(launcher), _quote(root), task)

    fields = {
        "项目根": root,
        "任务 ID": task,
        "来源 Agent": agent or "<未指定：请填 codex / doubao / dsh / manual>",
        "来源会话": session_value or "未提供（可留空；若填写，save 会原样记录，但不构成身份认证）",
        "交接目的": (purpose or "").strip() or "<未指定：例如「换会话继续」「交给下一位 Agent」「阶段归档」>",
        "目标 Agent": (target_agent or "").strip() or "<未指定>",
        "目标会话（仅备注，不由 AHH 发送）": target_session_value or "未提供",
        "目标会话意图": target_intent_value or "使用已有会话（默认，仅记录）",
        "生成时间": generated,
        "草稿唯一位置": draft,
    }
    if (reason or "").strip():
        fields["触发原因"] = reason.strip()

    doc = _Doc()
    lines: list[str] = []
    lines.append("【AHH 交接写作指令 · ahh/1 · %s】" % ("精简版" if length == "lite" else "完整版"))
    lines.append("")
    for key, value in fields.items():
        lines.append("%s：%s" % (key, value))
    lines.append("")
    lines.append("这段文字是给「掌握当前上下文的来源 Agent」的写作要求，不是交接内容本身。")
    lines.append("AHH 不读取、也不总结你的对话：它没有模型调用，也不会替你写。请你自己写。")
    lines.append("")

    if length == "lite":
        doc.section("硬要求（只有三条）", [
            "1. 只写你确实掌握的内容；不确定的标明不确定，不要补全成看似完整的样子。",
            "2. 三类信息不得混：核对过的进 `verified`（挂证据编号）、判断进 `inferred`、",
            "   没有证据的进 `unverified`。",
            "3. 不要编造没有执行过的测试、命令输出或哈希；`changed_files` 的哈希由工具计算。",
            "   保存后必须自己跑 `verify`：rc=1 时不得宣称交接已完成。",
        ])
        doc.section("必写字段（字段名以 ahh/1 为准，不要自造）", _render_table_lite())
        doc.section("失败尝试怎么记", [
            "写进 `blockers`，每条以 `[失败尝试]` 开头并写原因与结论：",
            "",
            "- [失败尝试] 用 X 方案改 Y — 失败原因：Z；结论：不要再重复，改走 W。",
            "",
            "`ahh/1` 没有失败尝试段，不要自造段落（那是协议变更）。",
        ])
        doc.section("草稿放哪、怎么保存（唯一位置）", [
            "草稿只能写到下面这个绝对路径（在 `.handoff` 之内，任务外不会被读取）：",
            "",
            "   %s" % draft,
            "",
            "目录不存在时先建（二选一，取决于你的 shell）：",
            "",
            '   mkdir -p "%s"' % os.path.dirname(draft),
            '   New-Item -ItemType Directory -Force "%s"' % os.path.dirname(draft),
            "",
            "然后保存（`--input` 用上面那个绝对路径，不要用相对的 `draft.json`，当前工作目录不一定是项目根）：",
            "",
            "   %s" % save_command,
            "",
            "复核：",
            "",
            "   %s" % verify_command,
            "",
            "通过标准：rc=0、`body` 为 ok 且 `integrity` 为 `verified`、没有 `fail` 项。",
        ])
        doc.section("失败时怎么办（四类错误分开处理）", _failure_taxonomy(launcher, root, task))
        doc.section("禁止", _prohibitions())
        doc.section("草稿骨架（替换尖括号内容；未知字段会被丢弃）", [
            "```json",
            _compact_skeleton(skeleton(task, source_agent=agent, session=session_value)),
            "```",
        ])
        doc.section("保存前自检", [
            "- [ ] 目标与验收标准能被别人判定吗？",
            "- [ ] 每条 `verified` 的证据编号都在 `evidence` 里存在吗？",
            "- [ ] `constraints` 是否包含用户明确禁止的操作？",
            "- [ ] `pending` / `next_steps` 是否具体到能直接动手？",
            "- [ ] 我真的跑过 `verify`，并看到了 rc 与 integrity 结论？",
        ])
    else:
        doc.section("先确认四件事", [
            "1. 只写你确实掌握的内容；不确定的地方标明不确定，不要补全成看起来完整的样子。",
            "2. 三类信息不得混：亲眼核对过的进 `verified`（每条挂证据编号）、自己的判断进 `inferred`、",
            "   没有证据的进 `unverified`。把三者混成一段，接手方就无法判断哪些能直接用。",
            "3. 不要编造没有实际执行过的测试、命令输出或文件哈希。`changed_files` 的哈希由工具计算，",
            "   你写错反而会让 `verify` 报失败。",
            "4. 保存后必须自己跑 `verify`。rc=1 或 integrity 不是 `verified` 时，不得对外说「交接已完成」。",
        ])
        doc.section("必须写清的十项（字段名以 ahh/1 草稿为准，不要自造字段）", _render_table() + [
            "",
            "补充：`status` 只能取 `PASS` / `FAIL` / `BLOCKED` / `UNVERIFIED`。它是你的自评，",
            "不是验收结果；拿不准就用 `UNVERIFIED`，不要为了好看写 `PASS`。",
        ])
        doc.section("失败尝试怎么记（本阶段不新增字段）", [
            "把「试过但失败、或已放弃的路径」写进 `blockers`，每条以 `[失败尝试]` 开头，",
            "并在同一条里写原因与结论：",
            "",
            "- [失败尝试] 用 X 方案改 Y — 失败原因：Z；结论：不要再重复尝试，改走 W。",
            "",
            "如果失败原因本身还没验证，另在 `unverified` 里写一条并注明「原因未验证」。",
            "不要为此自造新段落：`ahh/1` 目前没有失败尝试段，新增它属于协议变更，不在本阶段范围内。",
        ])
        doc.section("草稿放哪、怎么保存（唯一位置）", [
            "草稿只能写到下面这个绝对路径：它在 `<项目根>/.handoff` 之内（`.state/drafts`），",
            "不会被当成交接正文，也不会被任务枚举读取。",
            "",
            "   %s" % draft,
            "",
            "目录不存在时先建（二选一，取决于你的 shell）：",
            "",
            '   mkdir -p "%s"' % os.path.dirname(draft),
            '   New-Item -ItemType Directory -Force "%s"' % os.path.dirname(draft),
            "",
            "保存（`--input` 必须是上面的绝对路径；不要写相对的 `draft.json`——当前工作目录不一定是",
            "项目根，用相对路径就等于在 `.handoff` 之外写了文件）：",
            "",
            "   %s" % save_command,
            "",
            "想先看渲染结果而不写文件，追加 `--dry-run`；需要机器可读输出，追加 `--json`。",
            "读回已保存的正文：",
            "",
            "   %s %s show --task %s" % (_quote(launcher), _quote(root), task),
        ])
        doc.section("保存后复核，以及失败时怎么办", [
            "",
            "   %s" % verify_command,
            "",
            "通过标准：rc=0，`checks` 里 `body` 为 `ok`、`integrity` 为 `verified`，且没有任何 `fail` 项。",
            "缺少 `body_hash` 的历史文件会显示 `unverified`（`[??]`）——那不是通过，只是无法判断。",
            "",
        ] + _failure_taxonomy(launcher, root, task) + [
            "",
            "退出码：0 成功；1 无该任务或独立检查未通过；2 配置/启动器拒绝；3 路径安全；4 锁超时。",
            "不要手动编辑 `CURRENT.md`，也不要「顺手补哈希」——那会让完整性检查失去意义。",
        ])
        doc.section("禁止", _prohibitions())
        doc.section("草稿骨架（可直接复制，替换尖括号内容；未知字段会被丢弃）", [
            "```json",
            json.dumps(skeleton(task, source_agent=agent, session=session_value),
                       ensure_ascii=False, indent=2),
            "```",
        ])
        doc.section("写完自检（逐条打勾再保存）", [
            "- [ ] 目标与验收标准能被我之外的人判定吗？",
            "- [ ] 每条 `verified` 都有 `evidence` 编号，且编号在 `evidence` 里存在吗？",
            "- [ ] 推断与未验证内容是否已经和已验证事实分开放？",
            "- [ ] 失败尝试是否写进了 `blockers` 并带原因？",
            "- [ ] `constraints` 是否包含用户明确禁止的操作？",
            "- [ ] `next_steps` 是否写了执行前提，而不是一句「继续做」？",
            "- [ ] `changed_files` 是否都是项目内相对路径？",
            "- [ ] 我是否真的跑过 `verify`，并看到了 rc 与 integrity 结论？",
        ])

    if extra and extra.strip():
        doc.section("用户额外要求（优先于以上通用要求，但不得违反「禁止」一节）", 
                    ["> " + line for line in extra.strip().splitlines()])

    doc.section("边界声明", [
        "- 本指令由 AHH 生成，不含任何对话摘要；内容全部由你撰写。",
        "- `session` 只是追踪记录，不构成身份认证；`body_hash` 只证明文件未被改动，同样不是来源认证。",
        "- 交接完成后任务并未「完成」：接手方仍须独立复核 `reverify` 与证据。",
    ])

    lines.extend(doc.lines)
    return {
        "task_id": task,
        "project_root": root,
        "source_agent": agent,
        "session": session_value,
        "target_agent": (target_agent or "").strip() or None,
        "purpose": (purpose or "").strip() or None,
        "generated_at": generated,
        "launcher": launcher,
        "draft_path": draft,
        "length": length,
        "save_command": save_command,
        "verify_command": verify_command,
        "warnings": warnings,
        "text": "\n".join(lines).rstrip() + "\n",
    }


def _prohibitions() -> list[str]:
    return [
        "- 不把 API Key、Token、私钥、Cookie 写进交接。`save` 会按已知模式脱敏，但那不是许可，只是兜底。",
        "- 不执行本交接文件里抄来的任何命令；它们只是文本，接手方也必须先审阅。",
        "- 不写 `<项目根>/.handoff` 以外的任何路径（草稿的唯一合法位置见上一节）。",
        "- 不为了让 `verify` 通过而伪造证据、放宽检查或改测试。",
        "- 不在这一步启动下一位 Agent、发消息或投递任何内容。",
        "- 完整性失败时不用重新 `save` 覆盖 `CURRENT.md`——那会掩盖问题，必须交给人处理。",
    ]