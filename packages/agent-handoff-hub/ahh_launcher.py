#!/usr/bin/env python3
"""Cross-project entry point for AHH: one launcher, one explicit project root.

Why this exists
---------------
``python -m ahh`` only resolves the package when the current directory is the
AHH checkout, and the raw CLI takes the working directory as the project root
when ``--root`` is omitted. An agent sitting in another project therefore either
fails to import ``ahh`` or silently operates on the AHH repository itself. This
launcher closes both gaps without adding a service, a dependency or a second
copy of the core:

* the project root is the first argument and is mandatory (never guessed from
  the current directory);
* the AHH repository is refused as a target project;
* ``--root <project>`` is prepended so the unchanged CLI sees a global argument
  in a valid position;
* every existing CLI argument and exit code is passed through untouched.

Usage::

    ahh.cmd <project-root> <command> [args...]

``AHH_HOME`` selects another AHH checkout (default: this file's directory).
Exit code 2 means the launcher refused to start; the CLI keeps its own codes
(0 ok, 1 not found / verification failed, 2 config, 3 path safety, 4 lock).
"""

from __future__ import annotations

import os
import sys

USAGE = """\
usage: ahh.cmd <project-root> <command> [args...]

  <project-root>  the project you want to hand off (required, never guessed)
  <command>       one of: init check status tasks show save resume verify brief export doctor

examples:
  ahh.cmd "E:\\work\\my project" tasks
  ahh.cmd "E:\\work\\my project" resume --task my-task
  ahh.cmd "E:\\work\\my project" brief --task my-task
  ahh.cmd "E:\\work\\my project" export --task my-task --out "E:\\work\\exports"
  ahh.cmd "E:\\work\\my project" save --task my-task --input draft.json

environment:
  AHH_HOME     another AHH checkout to run (default: directory of this launcher)
  AHH_PYTHON   interpreter selected by ahh.cmd (checked before it is used)

exit codes:
  0 ok, 1 command/verification failed, 2 launcher refused or config error,
  3 path safety error, 4 lock timeout
"""

REFUSED = 2


def _fail(message: str) -> int:
    print("ahh: %s" % message, file=sys.stderr)
    return REFUSED


def _ahh_home() -> str:
    home = os.environ.get("AHH_HOME") or os.path.dirname(os.path.abspath(__file__))
    return os.path.realpath(os.path.abspath(home))


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print(USAGE, file=sys.stderr, end="")
        return REFUSED
    if args[0] in ("-h", "--help", "help", "/?"):
        print(USAGE, end="")
        return 0

    ahh_home = _ahh_home()
    if not os.path.isdir(ahh_home):
        return _fail("AHH_HOME does not exist: %s" % ahh_home)

    project_arg = args[0]
    rest = args[1:]
    if project_arg.startswith("-"):
        return _fail("the project root must be the first argument, got %r\n\n%s"
                     % (project_arg, USAGE.rstrip()))
    if "--root" in rest:
        return _fail("do not pass --root; the launcher adds it for <project-root>")

    project = os.path.realpath(os.path.abspath(project_arg))
    if not os.path.isdir(project):
        return _fail("project root is not a directory: %s" % project_arg)
    if project == ahh_home:
        return _fail("refusing to use the AHH checkout as the target project: %s" % project)

    if not rest:
        return _fail("missing <command>\n\n%s" % USAGE.rstrip())
    if sys.version_info < (3, 9):
        return _fail("Python >= 3.9 required, found %s" % sys.version.split()[0])

    if ahh_home not in sys.path:
        sys.path.insert(0, ahh_home)
    from ahh import cli

    return cli.main(["--root", project] + rest)


if __name__ == "__main__":
    raise SystemExit(main())
