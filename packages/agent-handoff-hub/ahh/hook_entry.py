"""Portable hook entry point for Codex (and any host that can run a command).

Why this exists: a hook command runs with the *session* cwd, which may be a
subdirectory of the project, and Windows has no shell substitution that could
resolve a git root. This entry point walks up from cwd to the project root that
owns ``.git`` or ``.handoff`` and passes it as a fallback, so a handoff file is
never written outside the project and no project path is hard-coded anywhere.

The fallback is not the answer: the host's own payload carries the project it
believes it is working in, and a desktop shell or app-server may be started
anywhere. ``ahh.cli`` therefore prefers the payload's ``cwd`` and only falls back
to what this process resolved, and it decides *there* whether AHH state exists.

Usage from a host hook (event name is the only argument):

    python <AHH_DIR>/ahh/hook_entry.py UserPromptSubmit

stdin carries the host's JSON payload; stdout carries either nothing or one
JSON hook response. Debug lines go to <project>/.handoff/.state/hook.log, and
nothing at all is written when the project has no AHH state.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ahh.cli import main  # noqa: E402
from ahh.store import project_root  # noqa: E402


def run(argv: list[str]) -> int:
    event = argv[0] if argv else ""
    return main(["--root", project_root(os.getcwd()), "hook", "codex", event])


if __name__ == "__main__":
    raise SystemExit(run(sys.argv[1:]))
