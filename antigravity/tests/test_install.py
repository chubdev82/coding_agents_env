"""Run installers against copied sources and temporary homes; never invoke an agent."""

import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
from support import (  # noqa: E402
    assert_unix_mode,
    bash_exe,
    force_linux_uname,
    link_tool,
    posix_path,
    set_unix_mode,
    write_executable,
)


REPO = Path(__file__).resolve().parents[2]
HOOK_NAME = "coding_agents_env"


class InstallTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.repo = self.root / "repository's path with spaces"
        shutil.copytree(REPO, self.repo, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        self.bin = self.root / "bin"
        self.bin.mkdir()
        # Keep real coding agents out of PATH, including during automatic detection.
        for name in ("bash", "jq", "curl", "chmod", "dirname", "basename", "printenv", "mkdir", "tr", "grep",
                     "sed", "tail", "head", "mktemp", "mv", "rm", "uname", "ln", "cat",
                     "cp", "cmp", "stat", "awk", "sort", "cut", "readlink", "realpath", "date",
                     "python3", "hostname", "ps"):
            link_tool(self.bin, name)
        force_linux_uname(self.bin)
        self.env = {"HOME": str(self.home), "PATH": str(self.bin), "NOTIFY_DRY_RUN": "1",
                    "TMPDIR": str(self.root)}
        self.gemini = self.home / ".gemini"
        self.hooks = self.gemini / "config" / "hooks.json"
        self.cli = self.gemini / "antigravity-cli"
        self.settings = self.cli / "settings.json"

    def run_install(self, *, root=False, detect=False, success=True, env=None):
        script = self.repo / ("install.sh" if root else "antigravity/install.sh")
        command = [bash_exe(), str(script)]
        if root and not detect:
            command.append("antigravity")
        result = subprocess.run(command, env={**self.env, **(env or {})}, text=True,
                                encoding="utf-8", capture_output=True, timeout=30)
        if success:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def with_cli(self, settings=None):
        self.cli.mkdir(parents=True, exist_ok=True)
        if settings is not None:
            self.settings.write_text(settings if isinstance(settings, str) else json.dumps(settings))

    def write_hooks(self, contents):
        self.hooks.parent.mkdir(parents=True, exist_ok=True)
        self.hooks.write_text(contents if isinstance(contents, str) else json.dumps(contents))

    def assert_our_hook(self):
        data = json.loads(self.hooks.read_text(encoding="utf-8"))
        ours = data[HOOK_NAME]
        self.assertEqual(sorted(key for key in ours if key != "enabled"), ["Stop"])
        self.assertEqual(len(ours["Stop"]), 1)
        handler = ours["Stop"][0]
        # Stop takes a flat handler list: no matcher group around it.
        self.assertEqual(sorted(handler), ["command", "timeout", "type"])
        self.assertEqual(handler["type"], "command")
        self.assertEqual(shlex.split(handler["command"]),
                         ["bash", posix_path(self.repo / "antigravity/hooks/notify.sh")])
        return data

    def assert_our_statusline(self):
        data = json.loads(self.settings.read_text(encoding="utf-8"))
        status = data["statusLine"]
        self.assertEqual(status["type"], "command")
        self.assertEqual(shlex.split(status["command"]),
                         ["bash", posix_path(self.repo / "antigravity/statusline/statusline.sh")])
        return data

    def leftovers(self):
        found = []
        for directory in (self.hooks.parent, self.cli):
            if directory.is_dir():
                found += [path.name for path in directory.iterdir()
                          if path.name not in ("hooks.json", "settings.json")]
        return found

    # ---- hooks.json ----

    def test_install_is_idempotent_and_needs_no_claude_directory(self):
        self.with_cli()
        self.run_install()
        first_hooks = self.hooks.read_bytes()
        first_settings = self.settings.read_bytes()
        self.assert_our_hook()
        self.assert_our_statusline()
        self.run_install()
        self.assertEqual(self.hooks.read_bytes(), first_hooks)
        self.assertEqual(self.settings.read_bytes(), first_settings)
        self.assertEqual(self.leftovers(), [])
        self.assertFalse((self.home / ".claude").exists())

    def test_other_named_hooks_are_kept(self):
        theirs = {
            "lint-checker": {"PostToolUse": [{"matcher": "run_command", "hooks": [
                {"type": "command", "command": "./scripts/lint.sh", "timeout": 10}]}]},
            "safety-gate": {"enabled": False, "PreToolUse": [{"matcher": "*", "hooks": [
                {"command": "bash '/elsewhere/antigravity/hooks/notify.sh'"}]}]},
            "reminder": {"Stop": [{"type": "command", "command": "./scripts/reminder.sh"}]},
        }
        self.write_hooks(theirs)
        self.run_install()
        data = self.assert_our_hook()
        for name, spec in theirs.items():
            self.assertEqual(data[name], spec)
        self.assertEqual(list(data), list(theirs) + [HOOK_NAME])

    def test_our_hook_is_replaced_and_its_enabled_flag_is_kept(self):
        self.write_hooks({HOOK_NAME: {
            "enabled": False,
            "Stop": [{"type": "command", "command": "bash '/old/place/antigravity/hooks/notify.sh'"},
                     {"type": "command", "command": "bash '/old/place/extra.sh'"}],
            "PreToolUse": [{"matcher": "*", "hooks": [{"command": "bash '/old/place/gate.sh'"}]}],
        }})
        self.run_install()
        data = self.assert_our_hook()
        self.assertIs(data[HOOK_NAME]["enabled"], False)
        self.write_hooks({HOOK_NAME: "not an object"})
        self.run_install()
        self.assertNotIn("enabled", self.assert_our_hook()[HOOK_NAME])

    def test_blank_hooks_file_is_treated_as_empty(self):
        for contents in ("", "\n", "  \n\t\n"):
            with self.subTest(contents=contents):
                self.write_hooks(contents)
                self.run_install()
                self.assertEqual(list(self.assert_our_hook()), [HOOK_NAME])

    def test_unusable_hooks_file_is_left_alone_and_nothing_else_changes(self):
        self.with_cli({"model": "Gemini"})
        before = self.settings.read_bytes()
        for contents in ("[]", "{", '{"a": 1} {"b": 2}', '"text"', "// comment\n{}"):
            with self.subTest(contents=contents):
                self.write_hooks(contents)
                result = self.run_install(success=False)
                self.assertIn("hooks.json", result.stderr)
                self.assertEqual(self.hooks.read_text(), contents)
                self.assertEqual(self.settings.read_bytes(), before)
                self.assertEqual(self.leftovers(), [])

    # ---- settings.json ----

    def test_statusline_is_skipped_without_the_cli(self):
        result = self.run_install()
        self.assert_our_hook()
        self.assertFalse(self.cli.exists())
        self.assertIn("未安装", result.stdout)

    def test_cli_on_path_is_enough_for_the_statusline(self):
        write_executable(self.bin / "agy", "#!/bin/sh\nexit 0\n")
        self.run_install()
        self.assertEqual(list(self.assert_our_statusline()), ["statusLine"])

    def test_other_settings_and_statusline_options_are_kept(self):
        self.with_cli({
            "model": "Gemini 4 Carbon (High)",
            "trustedWorkspaces": ["/home/user", "/home/user/src"],
            "statusLine": {"type": "command", "command": "bash '/old/antigravity/statusline/statusline.sh'",
                           "padding": 2, "stack_with_default": True, "enabled": True},
            "title": {"command": "~/title.sh"},
            "notifications": True,
        })
        result = self.run_install()
        data = self.assert_our_statusline()
        self.assertEqual(data["model"], "Gemini 4 Carbon (High)")
        self.assertEqual(data["trustedWorkspaces"], ["/home/user", "/home/user/src"])
        self.assertEqual(data["title"], {"command": "~/title.sh"})
        self.assertIs(data["notifications"], True)
        self.assertEqual(data["statusLine"]["padding"], 2)
        self.assertIs(data["statusLine"]["stack_with_default"], True)
        self.assertIs(data["statusLine"]["enabled"], True)
        self.assertEqual(list(data), ["model", "trustedWorkspaces", "statusLine", "title", "notifications"])
        # A command that was already ours is not reported as taken over.
        self.assertNotIn("接管", result.stderr)

    def test_taking_over_another_statusline_command_is_reported(self):
        self.with_cli({"statusLine": {"type": "command", "command": "~/.gemini/antigravity-cli/mine.sh"}})
        result = self.run_install()
        self.assert_our_statusline()
        self.assertIn("接管", result.stderr)
        self.assertIn("~/.gemini/antigravity-cli/mine.sh", result.stderr)

    def test_disabled_statusline_stays_disabled_with_a_warning(self):
        for status in ({"enabled": False, "command": "~/mine.sh"}, False):
            with self.subTest(status=status):
                self.with_cli({"statusLine": status})
                result = self.run_install()
                data = self.assert_our_statusline()
                self.assertIs(data["statusLine"]["enabled"], False)
                self.assertIn("enabled", result.stdout)
        self.with_cli({"statusLine": True})
        result = self.run_install()
        self.assertNotIn("enabled", self.assert_our_statusline()["statusLine"])
        self.assertNotIn("⚠️", result.stdout)

    def test_blank_settings_file_is_treated_as_empty(self):
        self.with_cli("")
        self.run_install()
        self.assertEqual(list(self.assert_our_statusline()), ["statusLine"])

    def test_unusable_settings_file_is_left_alone_and_hooks_are_not_written(self):
        for contents in ("[]", "{", "// comment\n{}"):
            with self.subTest(contents=contents):
                self.with_cli(contents)
                result = self.run_install(success=False)
                self.assertIn("settings.json", result.stderr)
                self.assertEqual(self.settings.read_text(), contents)
                self.assertFalse(self.hooks.exists())
                self.assertEqual(self.leftovers(), [])

    def test_existing_file_modes_are_kept(self):
        self.with_cli({"model": "Gemini"})
        self.write_hooks({"reminder": {"Stop": []}})
        set_unix_mode(self.settings, 0o600)
        set_unix_mode(self.hooks, 0o640)
        self.run_install()
        self.assert_our_hook()
        self.assert_our_statusline()
        assert_unix_mode(self, self.settings, 0o600)
        assert_unix_mode(self, self.hooks, 0o640)

    @unittest.skipIf(os.name == "nt", "symlinks need a Unix file system here")
    def test_symlinked_files_are_written_through_the_link(self):
        dotfiles = self.root / "dotfiles"
        dotfiles.mkdir()
        (dotfiles / "hooks.json").write_text('{"reminder": {"Stop": []}}\n')
        (dotfiles / "settings.json").write_text('{"model": "Gemini"}\n')
        self.hooks.parent.mkdir(parents=True)
        self.cli.mkdir(parents=True)
        self.hooks.symlink_to(dotfiles / "hooks.json")
        self.settings.symlink_to(dotfiles / "settings.json")
        self.run_install()
        self.assertTrue(self.hooks.is_symlink())
        self.assertTrue(self.settings.is_symlink())
        self.assertIn(HOOK_NAME, json.loads((dotfiles / "hooks.json").read_text()))
        self.assertIn("statusLine", json.loads((dotfiles / "settings.json").read_text()))

    # ---- the installed commands ----

    def test_installed_hook_command_runs_from_path_with_spaces_and_apostrophe(self):
        self.run_install()
        command = self.assert_our_hook()[HOOK_NAME]["Stop"][0]["command"]
        result = subprocess.run(
            [bash_exe(), "-c", command],
            input=json.dumps({"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL",
                              "cwd": "/tmp/project"}),
            text=True, encoding="utf-8", capture_output=True, timeout=20,
            env={**self.env, "NOTIFY_SKIP_WHEN_FOCUSED": "0", "NOTIFY_SHOW_HOST": "0"},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "{}\n")
        self.assertIn("agent=Antigravity kind=stop ", result.stderr)

    def test_installed_statusline_command_runs_from_path_with_spaces_and_apostrophe(self):
        self.with_cli()
        self.run_install()
        command = self.assert_our_statusline()["statusLine"]["command"]
        result = subprocess.run(
            [bash_exe(), "-c", command],
            input=json.dumps({"model": {"display_name": "Gemini 4"}}),
            text=True, encoding="utf-8", capture_output=True, timeout=20, env=self.env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Gemini 4", result.stdout)

    # ---- root installer ----

    def test_root_installer_installs_antigravity_by_name(self):
        self.with_cli()
        result = self.run_install(root=True)
        self.assert_our_hook()
        self.assert_our_statusline()
        self.assertIn("antigravity", result.stdout)
        self.assertTrue((self.home / ".config/coding_agents_env/notify.env").is_file())

    def test_root_installer_detects_each_antigravity_data_directory(self):
        for directory in ("antigravity-cli", "antigravity", "antigravity-ide"):
            with self.subTest(directory=directory):
                shutil.rmtree(self.gemini, ignore_errors=True)
                (self.gemini / directory).mkdir(parents=True)
                result = self.run_install(root=True, detect=True)
                self.assertIn("✅ Antigravity", result.stdout)
                self.assert_our_hook()

    def test_root_installer_detects_the_cli_on_path(self):
        write_executable(self.bin / "agy", "#!/bin/sh\nexit 0\n")
        result = self.run_install(root=True, detect=True)
        self.assertIn("✅ Antigravity", result.stdout)
        self.assert_our_hook()
        self.assert_our_statusline()

    def test_gemini_cli_directory_alone_is_not_antigravity(self):
        (self.gemini / "config").mkdir(parents=True)
        (self.gemini / "settings.json").write_text("{}\n")
        result = self.run_install(root=True, detect=True, success=False)
        self.assertNotIn("Antigravity", result.stdout)
        self.assertFalse(self.hooks.exists())

    def test_detection_does_not_change_which_other_agents_are_installed(self):
        (self.home / ".claude").mkdir()
        result = self.run_install(root=True, detect=True)
        self.assertIn("✅ Claude Code", result.stdout)
        self.assertNotIn("Antigravity", result.stdout)
        self.assertFalse(self.gemini.exists())
        self.with_cli()
        result = self.run_install(root=True, detect=True)
        self.assertIn("✅ Claude Code", result.stdout)
        self.assertIn("✅ Antigravity", result.stdout)
        claude = json.loads((self.home / ".claude/settings.json").read_text())
        self.assertIn("/claude/statusline/statusline.sh", claude["statusLine"]["command"])

    # ---- Windows ----

    def test_windows_is_skipped_without_touching_anything(self):
        write_executable(self.bin / "uname", "#!/bin/sh\nprintf '%s\\n' MINGW64_NT\n")
        self.with_cli({"model": "Gemini"})
        before = self.settings.read_bytes()
        result = self.run_install()
        self.assertIn("Windows", result.stdout)
        self.assertFalse(self.hooks.exists())
        self.assertEqual(self.settings.read_bytes(), before)
        self.assertEqual(self.leftovers(), [])


if __name__ == "__main__":
    unittest.main()
