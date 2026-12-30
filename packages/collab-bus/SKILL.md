---
name: collabbus
description: 根据用户提供的 CollabBus 项目路径和任务编号接单并回报。
---
在普通 PowerShell 中执行，按口令替换项目、编号和接收方。
先在 CollabBus 所在目录打开 PowerShell，再设置以下变量；`--project` 也可以直接填目标项目目录。
```powershell
$cb = '.\cb.cmd'   # CollabBus 所在目录下的 cb.cmd 实际路径
$p = '.'           # 总线目录；也可换成目标项目目录
$id = 'T001'
$agent = 'Doubao'
& $cb list --project "$p"
& $cb read --project "$p" $id
```
确认任务分配给自己（WorkBuddy 使用 WorkBuddy），已结束的任务不重复执行。
按 in.md 在用户授权范围内执行，记录实际改动、验证和遗留问题。

回单正文规范：
- 正式回单统一使用 `--body-file` 提交，正文使用 UTF-8 编码文件。
- 禁止把多行正文直接传给 `cb.cmd` 的 `--body`：经 cmd 转发会在换行处截断。
- 临时正文文件放在对应任务目录 `.collab\tasks\<任务编号>\` 内。
- 回单前检查正文是否完整（段落、空行、列表与末尾标记）。
- 回单后用 `wait` 回读并核对全文。
- 验证成功后清理自己的临时正文文件。

```powershell
$body = Join-Path $p ".collab\tasks\$id\reply-body.md"
# 用 UTF-8 写入完整正文并检查后：
& $cb reply --project "$p" $id --from $agent --status done --summary "实际结论" --body-file "$body"
& $cb wait --project "$p" $id --timeout 60
Remove-Item -LiteralPath $body
```
结束后只回单一次，失败或阻塞改用 `failed` 并明确原因，不要提交凭据。