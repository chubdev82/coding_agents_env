"""Run the Copilot installer against copied sources and temporary homes; never invoke an agent."""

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
EVENTS = ("agentStop", "notification")
MARK = "/copilot/hooks/notify.sh"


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
                     "python3", "hostname", "ps", "sleep"):
            link_tool(self.bin, name)
        force_linux_uname(self.bin)
        self.env = {"HOME": str(self.home), "PATH": str(self.bin), "NOTIFY_DRY_RUN": "1"}
        self.copilot = self.home / ".copilot"
        self.hooks = self.copilot / "hooks" / "coding_agents_env.json"
        self.settings = self.copilot / "settings.json"

    def run_install(self, *, root=False, detect=False, success=True, env=None):
        script = self.repo / ("install.sh" if root else "copilot/install.sh")
        command = [bash_exe(), str(script)]
        if root and not detect:
            command.append("copilot")
        result = subprocess.run(command, env={**self.env, **(env or {})}, text=True,
                                encoding="utf-8", capture_output=True, timeout=30)
        if success:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def write_hooks(self, contents, path=None):
        path = path or self.hooks
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents if isinstance(contents, str) else json.dumps(contents))

    def ours(self, data, event):
        return [handler for handler in data["hooks"][event] if MARK in json.dumps(handler)]

    def assert_our_hooks(self, path=None):
        data = json.loads((path or self.hooks).read_text(encoding="utf-8"))
        self.assertEqual(data["version"], 1)
        for event in EVENTS:
            found = self.ours(data, event)
            self.assertEqual(len(found), 1, (event, data))
            handler = found[0]
            # The adapter picks notification types; no matcher is installed.
            self.assertEqual(sorted(handler), ["bash", "timeoutSec", "type"])
            self.assertEqual(handler["type"], "command")
            self.assertEqual(handler["timeoutSec"], 30)
            self.assertEqual(shlex.split(handler["bash"]),
                             ["bash", posix_path(self.repo / "copilot/hooks/notify.sh"), event])
        return data

    def leftovers(self):
        if not self.hooks.parent.is_dir():
            return []
        return [path.name for path in self.hooks.parent.iterdir() if path != self.hooks]

    # ---- the hook file ----

    def test_install_is_idempotent_and_needs_no_claude_directory(self):
        result = self.run_install()
        self.assertIn("✅ Copilot", result.stdout)
        first = self.hooks.read_bytes()
        self.assertEqual(sorted(self.assert_our_hooks()["hooks"]), sorted(EVENTS))
        self.run_install()
        self.assertEqual(self.hooks.read_bytes(), first)
        self.assertEqual(self.leftovers(), [])
        self.assertFalse((self.home / ".claude").exists())
        # Only the hook file is written.
        self.assertEqual(sorted(path.name for path in self.copilot.iterdir()), ["hooks"])

    def test_custom_copilot_home_is_respected(self):
        custom = self.root / "custom copilot home"
        self.run_install(env={"COPILOT_HOME": str(custom)})
        self.assert_our_hooks(custom / "hooks" / "coding_agents_env.json")
        self.assertFalse(self.copilot.exists())

    def test_other_hook_files_and_copilot_files_are_untouched(self):
        other = self.copilot / "hooks" / "team.json"
        self.write_hooks({"version": 1, "hooks": {"agentStop": [{"type": "command", "bash": "./team.sh"}]}},
                         path=other)
        self.settings.write_text('{"hooks": {"agentStop": []}, "beep": true}\n')
        config = self.copilot / "config.json"
        config.write_text("// managed\n{}\n")
        before = {path: path.read_bytes() for path in (other, self.settings, config)}
        self.run_install()
        self.assert_our_hooks()
        for path, contents in before.items():
            self.assertEqual(path.read_bytes(), contents, path)

    def test_foreign_entries_in_our_file_are_kept(self):
        mine = {"type": "command", "bash": "./mine.sh", "matcher": "permission_prompt"}
        self.write_hooks({
            "version": 1,
            "note": "kept",
            "hooks": {
                "preToolUse": [{"type": "command", "bash": "./check.sh", "matcher": "bash"}],
                "agentStop": [{"type": "command", "exec": "/usr/local/bin/done"}],
                "notification": [mine],
            },
        })
        self.run_install()
        data = self.assert_our_hooks()
        self.assertEqual(data["note"], "kept")
        self.assertEqual(data["hooks"]["preToolUse"], [{"type": "command", "bash": "./check.sh", "matcher": "bash"}])
        self.assertEqual(data["hooks"]["agentStop"][0], {"type": "command", "exec": "/usr/local/bin/done"})
        self.assertEqual(data["hooks"]["notification"][0], mine)

    def test_our_earlier_entries_are_replaced_in_every_form(self):
        old = "/old/checkout" + MARK
        self.write_hooks({
            "version": 1,
            "hooks": {
                "agentStop": [
                    {"type": "command", "bash": "bash '" + old + "' agentStop", "timeoutSec": 5},
                    {"type": "command", "command": "bash " + old + " agentStop"},
                    {"type": "command", "exec": "C:/Git/bin/bash.exe", "args": ["C:" + old, "agentStop"]},
                ],
                "notification": [
                    {"type": "command", "powershell": "& bash '" + old + "' notification"},
                    {"type": "command", "bash": "./keep.sh"},
                ],
            },
        })
        self.run_install()
        data = self.assert_our_hooks()
        self.assertEqual(len(data["hooks"]["agentStop"]), 1)
        self.assertEqual(data["hooks"]["notification"][0], {"type": "command", "bash": "./keep.sh"})
        self.assertNotIn("/old/checkout", json.dumps(data))

    def test_existing_version_is_kept(self):
        self.write_hooks({"version": 2, "hooks": {}})
        self.run_install()
        self.assertEqual(json.loads(self.hooks.read_text())["version"], 2)

    def test_blank_hook_file_is_treated_as_empty(self):
        self.write_hooks(" \n\n")
        self.run_install()
        self.assert_our_hooks()

    def test_unusable_hook_file_is_left_alone(self):
        for contents in ("{", "[]", '"text"', "{} {}", '{"hooks": []}', '{"hooks": {"agentStop": {}}}',
                         '{"hooks": {"notification": "x"}}'):
            with self.subTest(contents=contents):
                self.write_hooks(contents)
                result = self.run_install(success=False)
                self.assertIn("未改动", result.stderr)
                self.assertEqual(self.hooks.read_text(), contents)
                self.assertEqual(self.leftovers(), [])

    def test_existing_file_mode_is_kept(self):
        self.write_hooks({"version": 1, "hooks": {}})
        set_unix_mode(self.hooks, 0o640)
        self.run_install()
        self.assert_our_hooks()
        assert_unix_mode(self, self.hooks, 0o640)

    @unittest.skipIf(os.name == "nt", "symlinks need a Unix file system here")
    def test_symlinked_hook_file_is_written_through_the_link(self):
        dotfiles = self.root / "dotfiles"
        dotfiles.mkdir()
        (dotfiles / "copilot-hooks.json").write_text('{"version": 1, "hooks": {}}\n')
        self.hooks.parent.mkdir(parents=True)
        self.hooks.symlink_to(dotfiles / "copilot-hooks.json")
        self.run_install()
        self.assertTrue(self.hooks.is_symlink())
        self.assert_our_hooks(dotfiles / "copilot-hooks.json")

    def test_disabled_hooks_are_reported_and_settings_are_not_changed(self):
        self.copilot.mkdir()
        self.settings.write_text('{"disableAllHooks": true}\n')
        result = self.run_install()
        self.assertIn("disableAllHooks", result.stdout)
        self.assertEqual(self.settings.read_text(), '{"disableAllHooks": true}\n')
        self.assert_our_hooks()
        for contents in ('{"disableAllHooks": false}\n', "{}\n", "// comment\n{ not json\n"):
            with self.subTest(contents=contents):
                self.settings.write_text(contents)
                result = self.run_install()
                self.assertNotIn("disableAllHooks", result.stdout)
                self.assertEqual(self.settings.read_text(), contents)

    # ---- the installed commands ----

    def run_installed(self, event, payload):
        command = self.ours(self.assert_our_hooks(), event)[0]["bash"]
        result = subprocess.run(
            [bash_exe(), "-c", command], input=json.dumps(payload),
            text=True, encoding="utf-8", capture_output=True, timeout=20,
            env={**self.env, "NOTIFY_SKIP_WHEN_FOCUSED": "0", "NOTIFY_SHOW_HOST": "0"},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        return result.stderr

    def test_installed_commands_run_from_path_with_spaces_and_apostrophe(self):
        self.run_install()
        # The payloads do not name the event; the installed argument does.
        preview = self.run_installed("agentStop", {"cwd": "/tmp/project", "stopReason": "end_turn"})
        self.assertIn("agent=Copilot kind=stop ", preview)
        preview = self.run_installed("notification", {"cwd": "/tmp/project",
                                                      "notification_type": "permission_prompt"})
        self.assertIn("agent=Copilot kind=permission ", preview)

    # ---- root installer ----

    def test_root_installer_installs_copilot_by_name(self):
        result = self.run_install(root=True)
        self.assert_our_hooks()
        self.assertIn("copilot", result.stdout)
        self.assertTrue((self.home / ".config/coding_agents_env/notify.env").is_file())

    def test_root_installer_detects_the_copilot_home(self):
        self.copilot.mkdir()
        result = self.run_install(root=True, detect=True)
        self.assertIn("✅ Copilot", result.stdout)
        self.assert_our_hooks()

    def test_root_installer_detects_a_custom_copilot_home(self):
        custom = self.root / "custom copilot home"
        custom.mkdir()
        result = self.run_install(root=True, detect=True, env={"COPILOT_HOME": str(custom)})
        self.assertIn("✅ Copilot", result.stdout)
        self.assert_our_hooks(custom / "hooks" / "coding_agents_env.json")
        self.assertFalse(self.copilot.exists())

    def test_a_copilot_command_on_path_alone_is_not_detected(self):
        # AWS Copilot CLI installs a command with the same name.
        write_executable(self.bin / "copilot", "#!/bin/sh\nexit 0\n")
        result = self.run_install(root=True, detect=True, success=False)
        self.assertNotIn("✅ Copilot", result.stdout)
        self.assertFalse(self.copilot.exists())

    def test_detection_does_not_change_which_other_agents_are_installed(self):
        (self.home / ".claude").mkdir()
        result = self.run_install(root=True, detect=True)
        self.assertIn("✅ Claude Code", result.stdout)
        self.assertNotIn("Copilot", result.stdout)
        self.assertFalse(self.copilot.exists())
        self.copilot.mkdir()
        result = self.run_install(root=True, detect=True)
        self.assertIn("✅ Claude Code", result.stdout)
        self.assertIn("✅ Copilot", result.stdout)
        claude = json.loads((self.home / ".claude/settings.json").read_text())
        self.assertIn("/claude/statusline/statusline.sh", claude["statusLine"]["command"])
        self.assertNotIn("copilot", json.dumps(claude))

    # ---- Windows ----

    def use_windows_stubs(self, bash_path="C:/Program Files/Git/bin/bash.exe"):
        # Simulate Windows path generation only; nothing here starts Copilot.
        write_executable(self.bin / "uname", "#!/bin/sh\nprintf '%s\\n' MINGW64_NT\n")
        write_executable(self.bin / "cygpath", "\n".join([
            "#!/bin/sh",
            "path=",
            "for arg in \"$@\"; do",
            "  case \"$arg\" in",
            "    -w|-m|-u) ;;",
            "    *) path=$arg ;;",
            "  esac",
            "done",
            "case \"$path\" in",
            "  *notify.sh)",
            "    printf '%s\\n' \"C:/Users/O'Brien/my project/copilot/hooks/notify.sh\" ;;",
            "  *)",
            "    printf '%s\\n' '" + bash_path + "' ;;",
            "esac",
            "",
        ]))

    def test_windows_hooks_start_git_bash_directly(self):
        self.use_windows_stubs()
        self.run_install()
        data = json.loads(self.hooks.read_text(encoding="utf-8"))
        for event in EVENTS:
            found = self.ours(data, event)
            self.assertEqual(len(found), 1, (event, data))
            # exec + args: no shell parses the paths, so the space and the
            # apostrophe need no quoting. PATH bash is never used.
            self.assertEqual(found[0], {
                "type": "command",
                "exec": "C:/Program Files/Git/bin/bash.exe",
                "args": ["C:/Users/O'Brien/my project/copilot/hooks/notify.sh", event],
                "timeoutSec": 30,
            })
        first = self.hooks.read_bytes()
        self.run_install()
        self.assertEqual(self.hooks.read_bytes(), first)

    def test_windows_install_replaces_an_entry_written_on_unix_and_back(self):
        self.run_install()
        self.assert_our_hooks()
        self.use_windows_stubs()
        self.run_install()
        data = json.loads(self.hooks.read_text(encoding="utf-8"))
        for event in EVENTS:
            self.assertEqual(len(data["hooks"][event]), 1)
            self.assertIn("exec", data["hooks"][event][0])

    def test_windows_without_git_bash_fails_and_writes_nothing(self):
        # Every bash the search finds is the WSL launcher.
        self.use_windows_stubs(bash_path="C:\\Windows\\System32\\bash.exe")
        result = self.run_install(success=False)
        self.assertIn("Git Bash", result.stderr)
        self.assertFalse(self.hooks.exists())


if __name__ == "__main__":
    unittest.main()
