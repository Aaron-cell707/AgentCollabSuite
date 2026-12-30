"""R6-B1: global (user-scope) hook safety and the user-scope installer.

Everything here runs in a throw-away directory with its own ``CODEX_HOME``. No
test reads or writes the real host configuration: the host home is a temporary
directory and the AHH checkout a pointer names is a synthetic one (the two
end-to-end shim tests point at this very repository, read-only).
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from ahh import cli, install
from ahh.config import Config, DEFAULT_CONFIG
from ahh.store import Store
from tests.test_codex import usage_record, write_rollout
from tests.test_store import draft

WINDOWS = os.name == "nt"


def _text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def _json(path: str):
    return json.loads(_text(path))


def _write(path: str, text: str) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _snapshot(base: str) -> set:
    found = set()
    for dirpath, _dirs, files in os.walk(base):
        for name in files:
            found.add(os.path.relpath(os.path.join(dirpath, name), base))
    return found


def _make_config() -> Config:
    data = json.loads(json.dumps(DEFAULT_CONFIG))
    data["windows"]["default"] = 500000
    config = Config(data)
    config.validate()
    return config


def _make_checkout(base: str) -> str:
    """A directory the pointer verifier accepts as an AHH checkout."""
    os.makedirs(os.path.join(base, "ahh"), exist_ok=True)
    for name, text in (
        ("__init__.py", '__version__ = "test"\n'),
        ("hook_entry.py", "def run(argv):\n    return 0\n"),
    ):
        path = os.path.join(base, "ahh", name)
        if not os.path.isfile(path):
            _write(path, text)
    return base


FOREIGN_USER_HOOKS = {
    "description": "user hooks",
    "hooks": {
        "SessionStart": [{"hooks": [{"type": "command", "command": "echo hello", "timeout": 5}]}],
        "Notification": [{"hooks": [{"type": "command", "command": "echo notify", "timeout": 5}]}],
    },
}


def _count_ahh(data) -> int:
    total = 0
    for entries in (data.get("hooks") or {}).values():
        for wrapper in entries if isinstance(entries, list) else []:
            if install.wrapper_is_ahh(wrapper):
                total += 1
    return total


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ahh-r6b1-")
        self.repo = _make_checkout(os.path.join(self.tmp, "ahh-root"))
        self.project = os.path.join(self.tmp, "project")
        os.makedirs(os.path.join(self.project, ".git"))
        self.codex_home = os.path.join(self.tmp, "codex-home")
        os.makedirs(self.codex_home)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---------------------------------------------------------- invocation
    def hook(self, event: str, payload: dict, scope: str | None = None, root: str | None = None) -> str:
        out = io.StringIO()
        env = {"CODEX_HOME": self.codex_home}
        if scope:
            env[install.AHH_SCOPE_ENV] = scope
        argv = ([ "--root", root ] if root else []) + ["hook", "codex", event]
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
            with mock.patch.dict(os.environ, env):
                with redirect_stdout(out):
                    cli.main(argv)
        return out.getvalue()

    # -------------------------------------------------------------- setup
    def init_project(self, root: str | None = None) -> str:
        root = root or self.project
        with redirect_stdout(io.StringIO()):
            cli.main(["--root", root, "init"])
        return root

    def save_task(self, root: str | None = None, task: str = "task-global") -> str:
        root = root or self.project
        store = Store(root, _make_config())
        store.ensure_layout()
        store.publish(draft(task_id=task))
        return root

    def project_install(self, root: str | None = None) -> None:
        root = root or self.project
        plan = install.plan_codex_install(root, self.repo, "C:/python.exe")
        install.apply_plan(plan, repo=self.repo)

    def project_wiring_files(self, root: str | None = None) -> dict:
        """Project-layer files shaped exactly like a real install, minus the manifest."""
        root = root or self.project
        paths = install.codex_paths(root)
        _write(paths["cmd"], install.HOOK_CMD)
        _write(paths["shim"], install.HOOK_SHIM)
        _write(paths["home_txt"], self.repo + "\n")
        _write(paths["python_txt"], "C:/python.exe\n")
        return paths

    def write_project_hooks(self, data, root: str | None = None) -> dict:
        paths = install.codex_paths(root or self.project)
        _write(paths["hooks_json"], json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        return paths

    def log_lines(self, root: str | None = None) -> list:
        path = os.path.join(root or self.project, ".handoff", ".state", "hook.log")
        if not os.path.isfile(path):
            return []
        return [json.loads(line) for line in _text(path).splitlines() if line.strip()]


# ------------------------------------------------------------ zero writes


class ZeroWriteTests(Base):
    def test_untouched_project_creates_nothing(self):
        before = _snapshot(self.tmp)
        self.assertEqual(self.hook("SessionStart", {"session_id": "s-1", "cwd": self.project}), "")
        self.assertEqual(self.hook("UserPromptSubmit", {"session_id": "s-1", "cwd": self.project}, scope="user"), "")
        self.assertEqual(_snapshot(self.tmp), before)
        self.assertFalse(os.path.exists(os.path.join(self.project, ".handoff")))

    def test_project_subdirectory_resolves_to_the_root(self):
        nested = os.path.join(self.project, "src", "deep")
        os.makedirs(nested)
        self.save_task()
        out = self.hook("SessionStart", {"session_id": "s-1", "cwd": nested})
        self.assertIn(".handoff/task-global/CURRENT.md", out)
        self.assertTrue(os.path.isfile(os.path.join(self.project, ".handoff", ".state", "hook.log")))

    def test_foreign_handoff_directory_is_not_ahh_state(self):
        handoff = os.path.join(self.project, ".handoff")
        os.makedirs(os.path.join(handoff, "someone-elses-task"))
        _write(os.path.join(handoff, "someone-elses-task", "CURRENT.md"), "# not an AHH document\n")
        _write(os.path.join(handoff, "notes.txt"), "other tool\n")
        before = _snapshot(self.project)
        self.assertEqual(self.hook("SessionStart", {"session_id": "s-1", "cwd": self.project}), "")
        self.assertEqual(_snapshot(self.project), before)
        self.assertFalse(os.path.exists(os.path.join(handoff, ".state")))

    def test_ahh_config_marker_is_enough(self):
        self.init_project()
        self.assertEqual(self.hook("SessionStart", {"session_id": "s-1", "cwd": self.project}), "")

    def test_initialised_project_still_injects_the_resume_pointer(self):
        self.save_task()
        out = self.hook("SessionStart", {"session_id": "s-1", "cwd": self.project})
        self.assertIn(".handoff/task-global/CURRENT.md", out)
        self.assertIn("独立复核", out)

    def test_payload_cwd_wins_over_the_fallback_root(self):
        other = os.path.join(self.tmp, "other")
        os.makedirs(os.path.join(other, ".git"))
        self.save_task(other, task="task-other")
        self.save_task(self.project, task="task-main")
        out = self.hook("SessionStart", {"session_id": "s-1", "cwd": self.project}, root=other)
        self.assertIn("task-main", out)
        self.assertNotIn("task-other", out)

    def test_no_session_id_never_measures_another_session(self):
        self.save_task()
        write_rollout(os.path.join(self.codex_home, "sessions"), [usage_record(460000, 900)])
        # SessionStart is session-independent by design: it only points at the
        # newest handoff. Measurement is not, and without a session id it must not
        # fall back to some other session's rollout.
        self.assertIn("task-global", self.hook("SessionStart", {"cwd": self.project}))
        self.assertEqual(self.hook("UserPromptSubmit", {"cwd": self.project}), "")
        record = self.log_lines()[-1]
        self.assertEqual(record["event"], "UserPromptSubmit")
        self.assertIsNone(record["tokens"])
        self.assertEqual(record["source"], "UNKNOWN")

    def test_native_measurement_still_emits_one_reminder(self):
        self.save_task()
        _write(os.path.join(self.codex_home, "models_cache.json"),
               json.dumps({"models": [{"slug": "gpt-6.1-sol", "context_window": 500000}]}))
        write_rollout(os.path.join(self.codex_home, "sessions"), [usage_record(400000, 900)])
        first = self.hook("UserPromptSubmit", {"session_id": "s-1", "cwd": self.project})
        self.assertTrue(first.startswith("{"), first)
        self.assertIn("HANDOFF", json.loads(first)["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.hook("UserPromptSubmit", {"session_id": "s-1", "cwd": self.project}), "")
        record = self.log_lines()[-1]
        self.assertEqual(record["event"], "UserPromptSubmit")
        self.assertEqual(record["tokens"], 400900)
        self.assertEqual(record["source"], "native")


# -------------------------------------------------------------- deferral


class DeferralTests(Base):
    def test_installed_project_defers_the_global_hook(self):
        self.project_install()
        self.save_task()
        out = self.hook("SessionStart", {"session_id": "s-1", "cwd": self.project}, scope="user")
        self.assertEqual(out, "")
        last = self.log_lines()[-1]
        self.assertEqual(last["action"], "defer_project_hook")
        self.assertEqual(last["trust"], "unknown")

    def test_direct_entry_without_any_manifest_defers(self):
        # Codex-Lab shape: the POSIX command calls hook_entry.py directly and no
        # R5 manifest record exists. Registration must still be believed.
        entry = os.path.join(self.repo, "ahh", "hook_entry.py").replace("\\", "/")
        self.write_project_hooks({"hooks": {"SessionStart": [{"hooks": [{
            "type": "command", "command": 'python3 "%s" SessionStart' % entry, "timeout": 10,
        }]}]}})
        self.save_task()
        self.assertIsNone(install.manifest_record("codex", self.project, self.repo))
        self.assertEqual(self.hook("SessionStart", {"session_id": "s-1", "cwd": self.project}, scope="user"), "")
        self.assertEqual(self.log_lines()[-1]["action"], "defer_project_hook")

    def test_wrapper_entry_without_any_manifest_defers(self):
        paths = self.project_wiring_files()
        data = {"hooks": {}}
        for event in install.CODEX_EVENTS:
            data["hooks"][event] = [{"hooks": [install.hook_entry(self.project, event)]}]
        self.write_project_hooks(data)
        self.save_task()
        self.assertIsNone(install.manifest_record("codex", self.project, self.repo))
        self.assertTrue(os.path.isfile(paths["cmd"]))
        self.assertEqual(self.hook("SessionStart", {"session_id": "s-1", "cwd": self.project}, scope="user"), "")
        self.assertEqual(self.log_lines()[-1]["action"], "defer_project_hook")

    def test_a_broken_pointer_does_not_silence_the_global_hook(self):
        paths = self.project_wiring_files()
        _write(paths["home_txt"], os.path.join(self.tmp, "nowhere") + "\n")
        self.write_project_hooks({"hooks": {"SessionStart": [{"hooks": [install.hook_entry(self.project, "SessionStart")]}]}})
        self.save_task()
        self.assertEqual(install.project_hook_deferral(self.project, "SessionStart"), None)
        out = self.hook("SessionStart", {"session_id": "s-1", "cwd": self.project}, scope="user")
        self.assertIn(".handoff/task-global/CURRENT.md", out)

    def test_a_layer_without_an_ahh_entry_does_not_defer(self):
        self.write_project_hooks({"hooks": {"SessionStart": [{"hooks": [{
            "type": "command", "command": "echo unrelated", "timeout": 5,
        }]}]}})
        self.save_task()
        out = self.hook("SessionStart", {"session_id": "s-1", "cwd": self.project}, scope="user")
        self.assertIn(".handoff/task-global/CURRENT.md", out)

    def test_only_the_covered_event_defers(self):
        self.write_project_hooks({"hooks": {"SessionStart": [{"hooks": [{
            "type": "command",
            "command": 'python3 "%s" SessionStart' % os.path.join(self.repo, "ahh", "hook_entry.py").replace("\\", "/"),
            "timeout": 10,
        }]}]}})
        self.save_task()
        self.assertEqual(self.hook("SessionStart", {"session_id": "s-1", "cwd": self.project}, scope="user"), "")
        self.assertEqual(self.hook("UserPromptSubmit", {"session_id": "s-1", "cwd": self.project}, scope="user"), "")
        self.assertNotEqual(self.log_lines()[-1]["action"], "defer_project_hook")

    def test_parallel_layers_inject_exactly_once(self):
        self.project_install()
        self.save_task()
        global_out = self.hook("SessionStart", {"session_id": "s-1", "cwd": self.project}, scope="user")
        project_out = self.hook("SessionStart", {"session_id": "s-1", "cwd": self.project})
        self.assertEqual(global_out, "")
        self.assertIn(".handoff/task-global/CURRENT.md", project_out)
        self.assertEqual(global_out.count(".handoff/task-global"), 0)
        self.assertEqual(project_out.count(".handoff/task-global"), 1)

    def test_deferral_reads_every_event_not_one(self):
        self.project_install()
        self.save_task()
        for event in install.CODEX_EVENTS:
            self.assertIsNotNone(install.project_hook_deferral(self.project, event), event)
        self.assertIsNone(install.project_hook_deferral(self.project, "Notification"))


# ------------------------------------------------------ user-scope install


class UserScopeInstallTests(Base):
    def setUp(self):
        super().setUp()
        self.home = self.codex_home

    def install_cli(self, *extra) -> tuple:
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), mock.patch.dict(os.environ, {"CODEX_HOME": self.home}):
            code = cli.main(["install", "--host", "codex", "--scope", "user", "--codex-home", self.home,
                             "--ahh-home", self.repo, "--python", sys.executable] + list(extra))
        return code, out.getvalue() + err.getvalue()

    def uninstall_cli(self, *extra) -> tuple:
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), mock.patch.dict(os.environ, {"CODEX_HOME": self.home}):
            code = cli.main(["uninstall", "--host", "codex", "--scope", "user", "--codex-home", self.home,
                             "--ahh-home", self.repo] + list(extra))
        return code, out.getvalue() + err.getvalue()

    def paths(self) -> dict:
        return install.codex_user_paths(self.home)

    def test_plan_registers_five_events_in_the_named_home(self):
        plan = install.plan_codex_user_install(self.home, self.repo, sys.executable)
        self.assertEqual(plan["conflicts"], [])
        self.assertEqual(plan["scope"], "user")
        self.assertEqual(plan["target"], os.path.abspath(self.home))
        self.assertEqual([c["event"] for c in plan["changes"] if c["action"] == "add"], list(install.CODEX_EVENTS))
        for item in plan["writes"]:
            self.assertTrue(item["path"].lower().startswith(os.path.abspath(self.home).lower()), item["path"])
            self.assertNotEqual(os.path.basename(item["path"]).lower(), "config.toml")

    def test_apply_writes_only_five_files_and_no_toml(self):
        code, output = self.install_cli("--apply")
        self.assertEqual(code, 0, output)
        files = _snapshot(self.home)
        self.assertEqual(files, {"hooks.json", "ahh-hook.cmd", "ahh-hook.py", "ahh_home.txt", "python_exe.txt"})
        data = _json(self.paths()["hooks_json"])
        self.assertEqual(_count_ahh(data), len(install.CODEX_EVENTS))
        entry = data["hooks"]["SessionStart"][0]["hooks"][0]
        self.assertIn(os.path.abspath(self.home), entry["commandWindows"])
        self.assertIn("additionalContextLimit", entry)
        self.assertNotIn("additionalContextLimit", data["hooks"]["Stop"][0]["hooks"][0])

    def test_dry_run_writes_nothing(self):
        before = _snapshot(self.tmp)
        code, output = self.install_cli()
        self.assertEqual(code, 0, output)
        self.assertIn("dry run", output)
        self.assertEqual(_snapshot(self.tmp), before)

    def test_second_install_is_idempotent(self):
        self.install_cli("--apply")
        before = {name: _text(path) for name, path in (
            ("hooks", self.paths()["hooks_json"]), ("cmd", self.paths()["cmd"]),
            ("shim", self.paths()["shim"]), ("home", self.paths()["home_txt"]),
            ("python", self.paths()["python_txt"]))}
        code, output = self.install_cli("--apply")
        self.assertEqual(code, 0, output)
        self.assertIn("already installed", output)
        after = {name: _text(path) for name, path in (
            ("hooks", self.paths()["hooks_json"]), ("cmd", self.paths()["cmd"]),
            ("shim", self.paths()["shim"]), ("home", self.paths()["home_txt"]),
            ("python", self.paths()["python_txt"]))}
        self.assertEqual(before, after)
        self.assertEqual(install.plan_codex_user_install(self.home, self.repo, sys.executable)["writes"], [])

    def test_user_scope_requires_an_explicit_home(self):
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["install", "--host", "codex", "--scope", "user", "--ahh-home", self.repo])
        self.assertEqual(code, 3)
        self.assertIn("--codex-home", err.getvalue())

    def test_a_missing_home_is_refused_not_created(self):
        missing = os.path.join(self.tmp, "not-a-home")
        plan = install.plan_codex_user_install(missing, self.repo, sys.executable)
        self.assertTrue(any("does not exist" in item for item in plan["conflicts"]))
        with self.assertRaises(install.Refused):
            install.apply_plan(plan, repo=self.repo)
        self.assertFalse(os.path.exists(missing))

    def test_third_party_user_hooks_are_preserved_both_ways(self):
        _write(self.paths()["hooks_json"], json.dumps(FOREIGN_USER_HOOKS, ensure_ascii=False, indent=2) + "\n")
        self.install_cli("--apply")
        data = _json(self.paths()["hooks_json"])
        self.assertEqual(data["description"], "user hooks")
        self.assertIn("Notification", data["hooks"])
        self.assertEqual(len(data["hooks"]["SessionStart"]), 2)
        self.uninstall_cli("--apply")
        data = _json(self.paths()["hooks_json"])
        self.assertEqual(_count_ahh(data), 0)
        self.assertEqual(len(data["hooks"]["SessionStart"]), 1)
        self.assertIn("echo hello", json.dumps(data))
        self.assertIn("Notification", data["hooks"])

    def test_uninstall_removes_only_what_it_created(self):
        self.install_cli("--apply")
        self.uninstall_cli("--apply")
        # The deleted hooks file is backed up first, by design; nothing else may
        # survive uninstall.
        files = _snapshot(self.home)
        self.assertEqual({name for name in files if not name.startswith("hooks.json.bak-")}, set(), files)
        self.assertFalse(os.path.isfile(self.paths()["hooks_json"]))
        manifest, _error = install.load_manifest(self.repo)
        self.assertEqual(manifest["installations"], [])

    def test_rollback_restores_the_previous_configuration(self):
        foreign = json.dumps(FOREIGN_USER_HOOKS, ensure_ascii=False, indent=2) + "\n"
        _write(self.paths()["hooks_json"], foreign)
        real = install._atomic_write
        state = {"raised": False}

        def flaky(path, text):
            if path.endswith("ahh-hook.cmd") and not state["raised"]:
                state["raised"] = True
                raise OSError("injected write failure")
            return real(path, text)

        plan = install.plan_codex_user_install(self.home, self.repo, sys.executable)
        with mock.patch.object(install, "_atomic_write", side_effect=flaky):
            with self.assertRaises(OSError):
                install.apply_plan(plan, repo=self.repo)
        self.assertEqual(_text(self.paths()["hooks_json"]), foreign)
        for name in ("cmd", "shim", "home_txt", "python_txt"):
            self.assertFalse(os.path.isfile(self.paths()[name]), "partial file left behind: %s" % name)

    def test_paths_with_spaces_and_chinese_characters(self):
        home = os.path.join(self.tmp, "用户 配置 空间")
        os.makedirs(home)
        project = os.path.join(self.tmp, "项目 空格")
        os.makedirs(os.path.join(project, ".git"))
        plan = install.plan_codex_user_install(home, self.repo, sys.executable)
        install.apply_plan(plan, repo=self.repo)
        entry = _json(install.codex_user_paths(home)["hooks_json"])["hooks"]["SessionStart"][0]["hooks"][0]
        self.assertIn("用户 配置 空间", entry["commandWindows"])
        self.assertTrue(entry["commandWindows"].startswith("& '"))
        store = Store(project, _make_config())
        store.ensure_layout()
        store.publish(draft(task_id="task-cjk"))
        out = self.hook("SessionStart", {"session_id": "s-1", "cwd": project}, scope="user")
        self.assertIn(".handoff/task-cjk/CURRENT.md", out)

    def test_a_git_worktree_is_a_project_root(self):
        main = os.path.join(self.tmp, "main-checkout")
        os.makedirs(os.path.join(main, ".git", "worktrees", "wt"))
        worktree = os.path.join(self.tmp, "worktree dir")
        os.makedirs(worktree)
        _write(os.path.join(worktree, ".git"), "gitdir: ../main-checkout/.git/worktrees/wt\n")
        store = Store(worktree, _make_config())
        store.ensure_layout()
        store.publish(draft(task_id="task-wt"))
        nested = os.path.join(worktree, "pkg", "module")
        os.makedirs(nested)
        out = self.hook("SessionStart", {"session_id": "s-1", "cwd": nested}, scope="user")
        self.assertIn(".handoff/task-wt/CURRENT.md", out)


# ------------------------------------------------------------------ shims


class ShimTests(Base):
    def test_the_wrapper_declares_user_scope_and_checks_both_pointers(self):
        text = install.USER_HOOK_CMD
        self.assertIn('set "AHH_SCOPE=user"', text)
        self.assertIn("%~dp0ahh_home.txt", text)
        self.assertIn("ahh\\hook_entry.py", text)
        self.assertIn("exit /b 127", text)
        self.assertIn('os.environ["AHH_SCOPE"] = "user"', install.USER_HOOK_SHIM)

    def _run_wrapper(self, payload: dict) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["cmd", "/c", self.paths()["cmd"], "SessionStart"],
            input=json.dumps(payload), capture_output=True, text=True, timeout=20,
            env=dict(os.environ, CODEX_HOME=self.codex_home),
        )

    def paths(self) -> dict:
        return install.codex_user_paths(self.codex_home)

    def _install(self, home_text: str, python_text: str) -> None:
        install.apply_plan(install.plan_codex_user_install(self.codex_home, self.repo, python_text), repo=self.repo)
        _write(self.paths()["home_txt"], home_text)

    @unittest.skipUnless(WINDOWS, "cmd.exe only")
    def test_an_invalid_pointer_exits_127_with_no_output(self):
        self._install(os.path.join(self.tmp, "nowhere") + "\n", sys.executable)
        result = self._run_wrapper({"cwd": self.project})
        self.assertEqual(result.returncode, 127, result.stderr)
        self.assertEqual(result.stdout, "")

    @unittest.skipUnless(WINDOWS, "cmd.exe only")
    def test_a_missing_interpreter_exits_127(self):
        self._install(self.repo + "\n", os.path.join(self.tmp, "no-python.exe"))
        with mock.patch.dict(os.environ, {"PATH": ""}):
            result = self._run_wrapper({"cwd": self.project})
        self.assertEqual(result.returncode, 127, result.stderr)
        self.assertEqual(result.stdout, "")

    @unittest.skipUnless(WINDOWS, "cmd.exe only")
    def test_the_real_checkout_is_inert_in_a_project_without_ahh(self):
        install.apply_plan(install.plan_codex_user_install(
            self.codex_home, install.repo_root(), sys.executable), repo=self.repo)
        before = _snapshot(self.project)
        result = self._run_wrapper({"cwd": self.project})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(_snapshot(self.project), before)

