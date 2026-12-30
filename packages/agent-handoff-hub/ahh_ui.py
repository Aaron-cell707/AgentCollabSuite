"""Double-click entry point for the AHH window (``ahh_ui.cmd`` runs this).

Nothing here imports the core until tkinter is known to exist, so a machine
without Tk gets one readable line instead of a silent exit. Runtime failures are
written to ``.ahh/ui-error.log`` and shown in a message box when Tk can still be
used, because ``pythonw.exe`` has no console to print to.
"""

from __future__ import annotations

import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


def _log_error(text: str) -> str:
    path = os.path.join(HERE, ".ahh", "ui-error.log")
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
    except OSError:
        return ""
    return path


def _report(title: str, detail: str) -> None:
    log = _log_error(detail)
    suffix = ("\n\n已写入日志：%s" % log) if log else ""
    try:
        from tkinter import Tk, messagebox

        root = Tk()
        root.withdraw()
        messagebox.showerror("AHH 启动失败", title + suffix)
        root.destroy()
    except Exception:
        print(title + suffix, file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        import tkinter  # noqa: F401 - availability probe only
    except Exception as exc:  # noqa: BLE001
        _report("此 Python 没有可用的 tkinter：%s" % exc,
                "请在「安装和卸载程序」里修复 Python，或设置 AHH_PYTHON 指向带 tkinter 的解释器。")
        return 2
    try:
        from ahh.ui.app import main as ui_main
    except Exception:  # noqa: BLE001
        _report("无法导入 AHH UI 模块", traceback.format_exc())
        return 1
    try:
        return ui_main(argv)
    except Exception:  # noqa: BLE001
        _report("AHH UI 运行时出错", traceback.format_exc())
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
