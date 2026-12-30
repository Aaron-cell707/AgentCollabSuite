"""R5 installer tests: merge, backup, rollback, conflicts, repair, DSH guards.

Every test runs in a throw-away directory; nothing touches the real repository
or a real host configuration.
"""

from __future__ import annotations

import inspect
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from ahh import install

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def _json(path: str):
    return json.loads(_text(path))


def _ahh_entries(data) -> int:
    total = 0
    for entries in (data.get("hooks") or {}).values():
        for wrapper in entries if isinstance(entries, list) else []:
            if install.wrapper_is_ahh(wrapper):
                total += 1
    return total


FOREIGN = {
    "description": "user hooks",
    "hooks": {
        "SessionStart": [{"hooks": [{"type": "command", "command": "echo hello", "timeout": 5}]}],
        "Notification": [{"hooks": [{"type": "command", "command": "echo notify", "timeout": 5}]}],
    },
}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ahh-r5-")
        self.repo = os.path.join(self.tmp, "ahh-root")
        os.makedirs(os.path.join(self.repo, "adapters", "dsh"))
        self.project = os.path.join(self.tmp, "project")
        os.makedirs(self.project)
        self.paths = install.codex_paths(self.project)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_hooks(self, data) -> None:
        os.makedirs(os.path.dirname(self.paths["hooks_json"]), exist_ok=True)
        with open(self.paths["hooks_json"], "w", encoding="utf-8", newline="\n") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)

    def install(self):
        plan = install.plan_codex_install(self.project, self.repo, "C:/python.exe")
        return install.apply_plan(plan, repo=self.repo)


class CodexInstallTests(Base):
    def test_fresh_install_creates_five_events_and_files(self):
        self.install()
        data = _json(self.paths["hooks_json"])
        self.assertEqual(_ahh_entries(data), len(install.CODEX_EVENTS))
        for name in ("cmd", "shim", "home_txt", "python_txt"):
            self.assertTrue(os.path.isfile(self.paths[name]), name)
        self.assertEqual(_text(self.paths["home_txt"]).strip(), self.repo)
        manifest, _error = install.load_manifest(self.repo)
        self.assertEqual(len(manifest["installations"]), 1)
        self.assertIn(".codex\\hooks.json", manifest["installations"][0]["files"])

    def test_second_install_is_idempotent(self):
        self.install()
        before = {name: (os.path.getmtime(self.paths[name]), _text(self.paths[name]))
                  for name in ("hooks_json", "home_txt", "python_txt", "cmd", "shim")}
        plan = install.plan_codex_install(self.project, self.repo, "C:/python.exe")
        self.assertEqual(plan["writes"], [])
        result = install.apply_plan(plan, repo=self.repo)
        self.assertTrue(result["unchanged"])
        after = {name: (os.path.getmtime(self.paths[name]), _text(self.paths[name]))
                 for name in ("hooks_json", "home_txt", "python_txt", "cmd", "shim")}
        self.assertEqual(before, after)

    def test_foreign_hooks_are_preserved_in_both_directions(self):
        self.write_hooks(FOREIGN)
        self.install()
        data = _json(self.paths["hooks_json"])
        self.assertIn("Notification", data["hooks"])
        self.assertEqual(len(data["hooks"]["SessionStart"]), 2)
        self.assertEqual(data["description"], "user hooks")
        plan = install.plan_codex_uninstall(self.project, self.repo)
        install.apply_plan(plan, repo=self.repo)
        data = _json(self.paths["hooks_json"])
        self.assertEqual(_ahh_entries(data), 0)
        self.assertEqual(len(data["hooks"]["SessionStart"]), 1)
        self.assertIn("echo hello", json.dumps(data))
        self.assertIn("Notification", data["hooks"])

    def test_invalid_json_is_refused_and_left_untouched(self):
        os.makedirs(os.path.dirname(self.paths["hooks_json"]), exist_ok=True)
        with open(self.paths["hooks_json"], "w", encoding="utf-8") as handle:
            handle.write('{"hooks": {"Stop": [ }')
        before = _text(self.paths["hooks_json"])
        plan = install.plan_codex_install(self.project, self.repo, "C:/python.exe")
        self.assertTrue(plan["conflicts"])
        with self.assertRaises(install.Refused):
            install.apply_plan(plan, repo=self.repo)
        self.assertEqual(_text(self.paths["hooks_json"]), before)
        self.assertFalse(os.path.isfile(self.paths["home_txt"]))

    def test_conflicting_ahh_entry_is_refused(self):
        data = {"hooks": {"SessionStart": [{"hooks": [{
            "type": "command",
            "command": "python3 \"X/ahh-hook.py\" SessionStart",
            "timeout": 30,
        }]}]}}
        self.write_hooks(data)
        plan = install.plan_codex_install(self.project, self.repo, "C:/python.exe")
        self.assertTrue(any("different content" in item for item in plan["conflicts"]))
        with self.assertRaises(install.Refused):
            install.apply_plan(plan, repo=self.repo)
        self.assertEqual(_json(self.paths["hooks_json"])["hooks"]["SessionStart"][0]["hooks"][0]["timeout"], 30)

    def test_uninstall_deletes_config_it_created(self):
        self.install()
        plan = install.plan_codex_uninstall(self.project, self.repo)
        install.apply_plan(plan, repo=self.repo)
        self.assertFalse(os.path.isfile(self.paths["hooks_json"]))
        for name in ("cmd", "shim", "home_txt", "python_txt"):
            self.assertFalse(os.path.isfile(self.paths[name]), name)
        manifest, _error = install.load_manifest(self.repo)
        self.assertEqual(manifest["installations"], [])

    def test_uninstall_is_idempotent(self):
        self.install()
        install.apply_plan(install.plan_codex_uninstall(self.project, self.repo), repo=self.repo)
        plan = install.plan_codex_uninstall(self.project, self.repo)
        self.assertEqual(plan["writes"], [])
        self.assertEqual(plan["deletes"], [])
        install.apply_plan(plan, repo=self.repo)

    def test_install_rolls_back_on_write_failure(self):
        self.write_hooks(FOREIGN)
        before = _text(self.paths["hooks_json"])
        real = install._atomic_write
        state = {"raised": False}

        def flaky(path, text):
            if path.endswith("ahh-hook.cmd") and not state["raised"]:
                state["raised"] = True
                raise OSError("injected write failure")
            return real(path, text)

        plan = install.plan_codex_install(self.project, self.repo, "C:/python.exe")
        with mock.patch.object(install, "_atomic_write", side_effect=flaky):
            with self.assertRaises(OSError):
                install.apply_plan(plan, repo=self.repo)
        self.assertEqual(_text(self.paths["hooks_json"]), before)
        for name in ("cmd", "shim", "home_txt", "python_txt"):
            self.assertFalse(os.path.isfile(self.paths[name]), "partial file left behind: %s" % name)

    def test_writes_stay_inside_the_project_and_the_ahh_root(self):
        def snapshot(base):
            found = set()
            for dirpath, _dirs, files in os.walk(base):
                for name in files:
                    found.add(os.path.relpath(os.path.join(dirpath, name), base))
            return found

        before = snapshot(self.tmp)
        self.install()
        after = snapshot(self.tmp)
        added = {path for path in after - before if not path.startswith("ahh-root\\.ahh")}
        self.assertTrue(all(path.startswith("project\\.codex") for path in added), added)

    def test_manifest_mismatch_is_visible_to_doctor(self):
        self.install()
        with open(self.paths["home_txt"], "w", encoding="utf-8") as handle:
            handle.write("E:/somewhere/else\n")
        report = install.doctor_report(self.project, self.repo)
        names = {check["name"]: check for check in report["checks"]}
        self.assertEqual(names["ahh_root_pointer"]["status"], "fail")
        self.assertEqual(names["install_manifest"]["status"], "warn")
        self.assertFalse(report["ok"])

    def test_stale_python_path_is_reported(self):
        self.install()
        with open(self.paths["python_txt"], "w", encoding="utf-8") as handle:
            handle.write("C:/no/such/python.exe\n")
        report = install.doctor_report(self.project, self.repo)
        names = {check["name"]: check for check in report["checks"]}
        self.assertEqual(names["python_pointer"]["status"], "fail")

    def test_user_edit_after_install_survives_uninstall(self):
        self.write_hooks(FOREIGN)
        self.install()
        data = _json(self.paths["hooks_json"])
        data["hooks"]["SessionStart"][0]["hooks"][0]["timeout"] = 99
        data["hooks"]["SessionStart"][0]["hooks"][0]["command"] = "echo edited-by-user"
        self.write_hooks(data)
        install.apply_plan(install.plan_codex_uninstall(self.project, self.repo), repo=self.repo)
        data = _json(self.paths["hooks_json"])
        entry = data["hooks"]["SessionStart"][0]["hooks"][0]
        self.assertEqual(entry["timeout"], 99)
        self.assertEqual(entry["command"], "echo edited-by-user")
        self.assertEqual(_ahh_entries(data), 0)

    def test_path_with_spaces_and_chinese_characters(self):
        odd = os.path.join(self.tmp, "项目 空格 test")
        os.makedirs(odd)
        plan = install.plan_codex_install(odd, self.repo, "C:/python.exe")
        install.apply_plan(plan, repo=self.repo)
        data = _json(install.codex_paths(odd)["hooks_json"])
        entry = data["hooks"]["UserPromptSubmit"][0]["hooks"][0]
        self.assertIn("项目 空格 test", entry["commandWindows"])
        self.assertTrue(entry["commandWindows"].startswith("& '"))
        report = install.doctor_report(odd, self.repo)
        names = {check["name"]: check for check in report["checks"]}
        self.assertEqual(names["codex_registered"]["status"], "ok")
        self.assertEqual(names["codex_command_windows"]["status"], "ok")


class RepairTests(Base):
    def test_repair_only_touches_pointer_files(self):
        self.install()
        hooks_before = _text(self.paths["hooks_json"])
        moved = os.path.join(self.tmp, "ahh-moved")
        os.makedirs(os.path.join(moved, "adapters", "dsh"))
        plan = install.plan_repair(self.project, moved, "C:/python.exe")
        self.assertFalse(plan["trust_affected"])
        self.assertEqual([item["path"] for item in plan["writes"]], [self.paths["home_txt"]])
        install.apply_plan(plan, repo=moved)
        self.assertEqual(_text(self.paths["home_txt"]).strip(), moved)
        self.assertEqual(_text(self.paths["hooks_json"]), hooks_before)

    def test_repair_is_a_noop_when_everything_matches(self):
        self.install()
        plan = install.plan_repair(self.project, self.repo, "C:/python.exe")
        self.assertEqual(plan["writes"], [])
        self.assertEqual(plan["changes"], [])

    def test_project_move_is_reported_as_a_trust_change(self):
        self.install()
        moved_project = os.path.join(self.tmp, "project-moved")
        os.rename(self.project, moved_project)
        plan = install.plan_repair(moved_project, self.repo, "C:/python.exe")
        self.assertTrue(plan["trust_affected"])
        self.assertTrue(any(item["path"].endswith("hooks.json") for item in plan["writes"]))
        install.apply_plan(plan, repo=self.repo)
        data = _json(install.codex_paths(moved_project)["hooks_json"])
        entry = data["hooks"]["SessionStart"][0]["hooks"][0]
        self.assertIn("project-moved", entry["commandWindows"])
        self.assertTrue(os.path.isfile(install.codex_paths(moved_project)["cmd"]))

    def test_repair_on_an_uninstalled_project_says_so(self):
        plan = install.plan_repair(self.project, self.repo, "C:/python.exe")
        self.assertFalse(plan["installed"])
        self.assertIn("nothing to repair", " ".join(plan["notes"]))


class DshTests(Base):
    def setUp(self):
        super().setUp()
        self._saved_lab = os.environ.get(install.LAB_ROOT_ENV)
        os.environ[install.LAB_ROOT_ENV] = self.tmp

        def restore():
            if self._saved_lab is None:
                os.environ.pop(install.LAB_ROOT_ENV, None)
            else:
                os.environ[install.LAB_ROOT_ENV] = self._saved_lab
        self.addCleanup(restore)

    def test_production_home_is_refused(self):
        plan = install.plan_dsh_install(install.production_dsh_home(), "ahh-lab", self.repo)
        self.assertTrue(plan["conflicts"])
        self.assertTrue(any("DSH home" in item for item in plan["conflicts"]))

    def test_no_lab_root_refuses_before_any_write(self):
        os.environ.pop(install.LAB_ROOT_ENV, None)
        home = os.path.join(self.tmp, "dsh-home")
        plan = install.plan_dsh_install(home, "lab", self.repo)
        self.assertTrue(any("no authorized lab root" in item for item in plan["conflicts"]))
        self.assertEqual(plan["writes"], [])
        self.assertFalse(os.path.isdir(install.dsh_paths(home, "lab")["dir"]))

    def test_home_outside_lab_is_refused(self):
        lab = os.path.join(self.tmp, "lab")
        outside = os.path.join(self.tmp, "outside-home")
        os.makedirs(lab)
        plan = install.plan_dsh_install(outside, "lab", self.repo, lab=lab)
        self.assertTrue(any("outside the authorized lab root" in item for item in plan["conflicts"]))
        self.assertFalse(os.path.isdir(install.dsh_paths(outside, "lab")["dir"]))

    def test_dotdot_alias_is_refused(self):
        lab = os.path.join(self.tmp, "lab")
        os.makedirs(lab)
        alias = os.path.join(lab, "..", "escaped-home")
        plan = install.plan_dsh_install(alias, "lab", self.repo, lab=lab)
        self.assertTrue(any("outside the authorized lab root" in item for item in plan["conflicts"]))

    @unittest.skipUnless(shutil.which("node"), "node is needed to build the junction alias")
    def test_junction_alias_escaping_the_lab_is_refused(self):
        lab = os.path.join(self.tmp, "lab")
        outside = os.path.join(self.tmp, "outside-home")
        os.makedirs(lab)
        os.makedirs(outside)
        alias = os.path.join(lab, "alias-home")
        install.dsh_make_link(outside, alias)
        plan = install.plan_dsh_install(alias, "lab", self.repo, lab=lab)
        self.assertTrue(any("outside the authorized lab root" in item for item in plan["conflicts"]),
                        plan["conflicts"])
        self.assertEqual(plan["writes"], [])

    def test_uninstall_obeys_the_same_boundary(self):
        os.environ.pop(install.LAB_ROOT_ENV, None)
        home = os.path.join(self.tmp, "dsh-home")
        plan = install.plan_dsh_uninstall(home, "lab", self.repo)
        self.assertTrue(any("no authorized lab root" in item for item in plan["conflicts"]))
        self.assertEqual(plan["writes"], [])
        self.assertEqual(plan["deletes"], [])

    def test_profile_names_cannot_escape_or_look_like_flags(self):
        for name in ("..", ".", "a/b", "a\\b", "--force", "bad name", ""):
            plan = install.plan_dsh_install(os.path.join(self.tmp, "home"), name, self.repo)
            self.assertTrue(plan["conflicts"], "profile %r was accepted" % name)

    def test_junction_child_process_failure_leaves_nothing(self):
        home = os.path.join(self.tmp, "home")
        plan = install.plan_dsh_install(home, "lab", self.repo)
        self.assertEqual(plan["conflicts"], [])
        real = install._run

        def failing(argv, env_extra=None):
            return 1, "simulated node failure"
        install._run = failing
        try:
            with self.assertRaises(OSError):
                install.apply_with_link(plan, os.path.join(self.repo, "adapters", "dsh"), repo=self.repo)
        finally:
            install._run = real
        self.assertFalse(os.path.exists(plan["link"]))
        self.assertFalse(os.path.exists(install.dsh_paths(home, "lab")["package_json"]))

    def test_link_is_undone_when_the_apply_fails(self):
        home = os.path.join(self.tmp, "home")
        plan = install.plan_dsh_install(home, "lab", self.repo)
        self.assertEqual(plan["conflicts"], [])
        link = plan["link"]
        real_make, real_apply = install.dsh_make_link, install.apply_plan

        def fake_make(adapter, destination, node="node"):
            os.makedirs(destination)

        def failing(*args, **kwargs):
            raise OSError("simulated write failure")
        install.dsh_make_link = fake_make
        install.apply_plan = failing
        try:
            with self.assertRaises(OSError):
                install.apply_with_link(plan, os.path.join(self.repo, "adapters", "dsh"), repo=self.repo)
        finally:
            install.dsh_make_link, install.apply_plan = real_make, real_apply
        self.assertFalse(os.path.exists(link))

    def test_child_processes_are_fixed_and_never_shell(self):
        source = inspect.getsource(install)
        self.assertEqual(source.count("subprocess.run("), 1)
        self.assertNotIn("shell=True", source)
        self.assertNotIn("os.system", source)
        self.assertNotIn("os.popen", source)
        self.assertNotIn("os.startfile", source)
        self.assertIn("def _exe(", source)
        with self.assertRaises(OSError):
            install._exe("no-such-binary-anywhere", "node")

    def test_writes_outside_target_are_rejected_before_apply(self):
        home = os.path.join(self.tmp, "home")
        plan = install.plan_dsh_install(home, "lab", self.repo)
        self.assertEqual(plan["conflicts"], [])
        plan["writes"].append({"path": os.path.join(self.tmp, "planted.txt"), "text": "x", "kind": "planted"})
        self.assertTrue(install.validate_plan_paths(plan))
        with self.assertRaises(install.Refused):
            install.apply_plan(plan, repo=self.repo)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "planted.txt")))

    def test_home_with_desktop_profile_is_refused_even_without_env(self):
        fake = os.path.join(self.tmp, "user-home")
        os.makedirs(os.path.join(fake, "profiles", "desktop"))
        plan = install.plan_dsh_install(fake, "ahh-lab", self.repo)
        self.assertTrue(plan["conflicts"])
        self.assertTrue(any("desktop" in item for item in plan["conflicts"]))

    def test_desktop_profile_is_refused(self):
        plan = install.plan_dsh_install(os.path.join(self.tmp, "home"), "desktop", self.repo)
        self.assertTrue(any("production profile" in item for item in plan["conflicts"]))

    def test_missing_home_is_refused(self):
        plan = install.plan_dsh_install("", "ahh-lab", self.repo)
        self.assertTrue(any("DSH_HOME is required" in item for item in plan["conflicts"]))

    def test_install_plan_registers_bundle_and_uninstall_removes_it(self):
        home = os.path.join(self.tmp, "dsh-home")
        plan = install.plan_dsh_install(home, "lab", self.repo)
        self.assertEqual(plan["conflicts"], [])
        install.apply_plan(plan, repo=self.repo)
        profile_json = install.dsh_paths(home, "lab")["package_json"]
        data = _json(profile_json)
        self.assertIn(install.DSH_BUNDLE, data["dsh"]["profile"]["bundles"])
        self.assertTrue(plan["link"])
        status = install.dsh_status(home, "lab")
        self.assertTrue(status["registered"])
        plan = install.plan_dsh_uninstall(home, "lab", self.repo)
        install.apply_plan(plan, repo=self.repo)
        data = _json(profile_json)
        self.assertNotIn(install.DSH_BUNDLE, data["dsh"]["profile"]["bundles"])

    def test_foreign_plugin_source_is_refused(self):
        home = os.path.join(self.tmp, "dsh-home")
        prof = install.dsh_paths(home, "lab")
        os.makedirs(prof["dir"])
        with open(prof["package_json"], "w", encoding="utf-8", newline="\n") as handle:
            json.dump({"name": "p", "private": True,
                       "dependencies": {install.DSH_BUNDLE: "file:E:/other/place"},
                       "dsh": {"profile": {"bundles": ["@deepseek-ai/dsh-base"]}}}, handle, indent=2)
        plan = install.plan_dsh_install(home, "lab", self.repo)
        self.assertTrue(any("different source" in item for item in plan["conflicts"]))


class StatusTests(Base):
    def test_doctor_and_status_do_not_create_anything(self):
        before = sorted(os.listdir(self.project))
        install.doctor_report(self.project, self.repo)
        install.status_report(self.project, self.repo)
        after = sorted(os.listdir(self.project))
        self.assertEqual(before, after)
        self.assertFalse(os.path.isdir(os.path.join(self.project, ".handoff")))

    def test_capabilities_keep_unverified_items_visible(self):
        report = install.status_report(self.project, self.repo)
        statuses = {item["status"] for item in report["capabilities"]}
        self.assertIn("UNVERIFIED", statuses)
        self.assertIn("UNSUPPORTED", statuses)
        self.assertEqual(report["codex"]["trust"], "UNKNOWN")

    def test_doctor_says_unknown_for_trust_not_pass(self):
        self.install()
        report = install.doctor_report(self.project, self.repo)
        names = {check["name"]: check for check in report["checks"]}
        self.assertEqual(names["codex_trust"]["status"], "unknown")
        self.assertNotIn("pass", {check["status"] for check in report["checks"]})


class ConcurrencyTests(Base):
    def test_two_processes_install_the_same_project(self):
        env = dict(os.environ, PYTHONPATH=REPO_ROOT)
        command = [sys.executable, "-m", "ahh", "--root", self.project, "install",
                   "--host", "codex", "--apply", "--ahh-home", self.repo, "--python", "C:/python.exe"]
        procs = [subprocess.Popen(command, cwd=REPO_ROOT, env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                 for _ in range(2)]
        results = [proc.communicate(timeout=120) + (proc.returncode,) for proc in procs]
        self.assertEqual([item[2] for item in results], [0, 0], results)
        data = _json(self.paths["hooks_json"])
        self.assertEqual(_ahh_entries(data), len(install.CODEX_EVENTS))
        self.assertEqual(len(data["hooks"]), len(install.CODEX_EVENTS))
        manifest, _error = install.load_manifest(self.repo)
        self.assertEqual(len(manifest["installations"]), 1)


if __name__ == "__main__":
    unittest.main()
