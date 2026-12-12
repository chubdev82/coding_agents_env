"""Exercise the Antigravity adapter and the shared core without real settings or pushes."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
from support import bash_exe  # noqa: E402


REPO = Path(__file__).resolve().parents[2]
HOOK = REPO / "antigravity" / "hooks" / "notify.sh"
SEND = REPO / "lib" / "send.sh"


def row(kind, content="", **extra):
    return {"step_index": 0, "source": "MODEL", "type": kind, "status": "DONE",
            "content": content, **extra}


class NotifyTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / "home"
        self.home.mkdir()
        config = self.root / "config"
        config.mkdir()
        self.config = config / "notify.env"
        self.config.write_text("NOTIFY_DEBUG=0\n")
        self.transcript = self.root / "transcript_full.jsonl"
        self.write_transcript(
            row("USER_INPUT", "do it", source="USER_EXPLICIT"),
            row("PLANNER_RESPONSE", "完成测试"),
        )
        self.env = {
            "HOME": str(self.home),
            "PATH": os.environ["PATH"],
            "CODING_AGENTS_ENV_DIR": str(config),
            "NOTIFY_DRY_RUN": "1",
            "NOTIFY_SKIP_WHEN_FOCUSED": "0",
            "NOTIFY_SHOW_HOST": "0",
        }

    def write_transcript(self, *rows, raw=None):
        lines = [json.dumps(item, ensure_ascii=False) for item in rows]
        if raw is not None:
            lines = raw
        self.transcript.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def run_hook(self, *, omit=(), env=None, raw=None, **overrides):
        payload = {
            "hookEventName": "Stop",
            "terminationReason": "NO_TOOL_CALL",
            "cwd": "/tmp/project with spaces",
            "workspacePaths": ["/tmp/project with spaces"],
            "conversationId": "c-1",
            "rootConversationId": "c-1",
            "transcriptPath": str(self.transcript),
            "fullyIdle": True,
            "continuationActive": False,
            "executionNum": 0,
            "error": "",
        }
        payload.update(overrides)
        for key in omit:
            payload.pop(key, None)
        result = subprocess.run(
            [bash_exe(), str(HOOK)],
            input=json.dumps(payload) if raw is None else raw,
            text=True, encoding="utf-8", capture_output=True,
            env={**self.env, **(env or {})}, timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout, result.stderr

    def assert_silent_stop(self, **kwargs):
        stdout, stderr = self.run_hook(**kwargs)
        self.assertEqual(stdout, "{}\n")
        self.assertEqual(stderr, "")

    def test_stop_notifies_and_answers_the_hook_with_an_empty_object(self):
        stdout, stderr = self.run_hook()
        # Antigravity parses stdout as the hook result. Nothing else may be there.
        self.assertEqual(stdout, "{}\n")
        self.assertIn("agent=Antigravity kind=stop ", stderr)
        self.assertIn("[project with spaces] Antigravity", stderr)
        self.assertIn("完成测试", stderr)
        self.assertFalse((self.home / ".claude").exists())

    def test_only_a_finished_turn_is_notified(self):
        for reason in (None, "", "ERROR", "USER_CANCELED", "MAX_INVOCATIONS",
                       "MAX_TOKEN_BUDGET_EXCEEDED", "TERMINAL_STEP_TYPE", "TERMINAL_CUSTOM_HOOK"):
            with self.subTest(reason=reason):
                self.assert_silent_stop(terminationReason=reason)
        self.assert_silent_stop(omit=("terminationReason",))

    def test_subagent_stop_is_silent(self):
        self.assert_silent_stop(conversationId="child", rootConversationId="parent")

    def test_missing_root_conversation_is_treated_as_the_main_conversation(self):
        for omit in (("rootConversationId",), ("conversationId",),
                     ("conversationId", "rootConversationId")):
            with self.subTest(omit=omit):
                _, stderr = self.run_hook(omit=omit)
                self.assertIn("agent=Antigravity kind=stop ", stderr)

    def test_background_tasks_and_continuations_still_notify(self):
        _, stderr = self.run_hook(fullyIdle=False, continuationActive=True, executionNum=1)
        self.assertIn("agent=Antigravity kind=stop ", stderr)

    def test_summary_is_the_last_reply_of_the_current_turn(self):
        self.write_transcript(
            row("USER_INPUT", "first", source="USER_EXPLICIT"),
            row("PLANNER_RESPONSE", "old reply"),
            row("USER_INPUT", "second", source="USER_EXPLICIT"),
            row("PLANNER_RESPONSE", "", tool_calls=[{"name": "run_command"}]),
            row("GENERIC", "Created At: now"),
            row("PLANNER_RESPONSE", "interim reply"),
            row("PLANNER_RESPONSE", "final reply"),
            row("SYSTEM_MESSAGE", "system text", source="SYSTEM"),
        )
        _, stderr = self.run_hook()
        self.assertIn("final reply", stderr)
        for stale in ("old reply", "interim reply", "system text", "Created At"):
            self.assertNotIn(stale, stderr)

    def test_previous_turn_reply_is_not_reused(self):
        self.write_transcript(
            row("USER_INPUT", "first", source="USER_EXPLICIT"),
            row("PLANNER_RESPONSE", "old reply"),
            row("USER_INPUT", "second", source="USER_EXPLICIT"),
            row("PLANNER_RESPONSE", "", tool_calls=[{"name": "run_command"}]),
        )
        _, stderr = self.run_hook()
        self.assertIn("agent=Antigravity kind=stop ", stderr)
        self.assertNotIn("old reply", stderr)

    def test_unusable_transcript_still_notifies_without_a_summary(self):
        cases = {
            "missing": str(self.root / "absent.jsonl"),
            "directory": str(self.root),
            "empty": "",
            "null": None,
            "number": 7,
        }
        for name, path in cases.items():
            with self.subTest(name=name):
                stdout, stderr = self.run_hook(transcriptPath=path)
                self.assertEqual(stdout, "{}\n")
                self.assertIn("agent=Antigravity kind=stop ", stderr)
                self.assertNotIn("完成测试", stderr)
        stdout, stderr = self.run_hook(omit=("transcriptPath",))
        self.assertIn("agent=Antigravity kind=stop ", stderr)

    def test_invalid_transcript_lines_are_skipped(self):
        self.write_transcript(raw=[
            '{"type":"PLANNER_RESPONSE","content":"cut first li',
            "not json",
            "[1, 2]",
            json.dumps(row("PLANNER_RESPONSE", "good reply")),
            json.dumps(row("PLANNER_RESPONSE", 42)),
            '{"type":"PLANNER_RESPONSE","content":"unfinished',
        ])
        _, stderr = self.run_hook()
        self.assertIn("good reply", stderr)
        self.assertNotIn("unfinished", stderr)

    def test_home_relative_and_backslash_transcript_paths_are_read(self):
        (self.home / "logs").mkdir()
        (self.home / "logs" / "t.jsonl").write_text(
            json.dumps(row("PLANNER_RESPONSE", "from home")) + "\n")
        _, stderr = self.run_hook(transcriptPath="~/logs/t.jsonl")
        self.assertIn("from home", stderr)
        _, stderr = self.run_hook(transcriptPath=str(self.transcript).replace("/", "\\"))
        self.assertIn("完成测试", stderr)

    def test_project_falls_back_to_the_first_workspace_then_unknown(self):
        _, stderr = self.run_hook(cwd="", workspacePaths=["/srv/from-workspace", "/srv/other"])
        self.assertIn("[from-workspace] Antigravity", stderr)
        _, stderr = self.run_hook(omit=("cwd",), workspacePaths=["/srv/from-workspace"])
        self.assertIn("[from-workspace] Antigravity", stderr)
        for workspaces in ([], None, "not-a-list"):
            with self.subTest(workspaces=workspaces):
                _, stderr = self.run_hook(cwd="", workspacePaths=workspaces)
                self.assertIn("[unknown] Antigravity", stderr)

    def test_windows_workspace_path_uses_project_name(self):
        _, stderr = self.run_hook(cwd=r"C:\Users\Person\Project Folder")
        self.assertIn("[Project Folder] Antigravity", stderr)
        self.assertNotIn("Person", stderr)

    def test_permission_pending_from_the_status_line_maps_to_permission(self):
        stdout, stderr = self.run_hook(hookEventName="PermissionPending",
                                       omit=("terminationReason", "transcriptPath"))
        # Not a hook: nothing reads this stdout, and no hook result is printed.
        self.assertEqual(stdout, "")
        self.assertIn("agent=Antigravity kind=permission ", stderr)
        self.assertIn("[project with spaces] Antigravity", stderr)

    def test_other_events_get_a_json_result_and_no_notification(self):
        for event in ("SessionStart", "PreInvocation", "PostInvocation", "PostToolUse", "", None):
            with self.subTest(event=event):
                self.assert_silent_stop(hookEventName=event)
        self.assert_silent_stop(omit=("hookEventName",))

    def test_snake_case_event_name_is_not_an_antigravity_stop(self):
        self.assert_silent_stop(omit=("hookEventName",), hook_event_name="Stop")

    def test_invalid_input_still_answers_the_hook(self):
        for raw in ("", "{", "[]", '"Stop"', "null"):
            with self.subTest(raw=raw):
                self.assert_silent_stop(raw=raw)

    def test_standard_switches_inherit_and_allow_antigravity_overrides(self):
        for event, key, kind in (("Stop", "NOTIFY_ON_STOP", "stop"),
                                 ("PermissionPending", "NOTIFY_ON_PERMISSION", "permission")):
            for generic, scoped, enabled in (("0", None, False), ("1", None, True),
                                             ("0", "1", True), ("1", "0", False)):
                with self.subTest(key=key, generic=generic, scoped=scoped):
                    settings = key + "=" + generic + "\n"
                    if scoped is not None:
                        settings += "ANTIGRAVITY_" + key + "=" + scoped + "\n"
                    self.config.write_text(settings)
                    _, stderr = self.run_hook(hookEventName=event)
                    if enabled:
                        self.assertIn("agent=Antigravity kind=" + kind + " ", stderr)
                    else:
                        self.assertEqual(stderr, "")

    def test_other_agents_switches_do_not_apply(self):
        self.config.write_text("CLAUDE_NOTIFY_ON_STOP=0\nGROK_NOTIFY_ON_STOP=0\nCODEX_NOTIFY_ON_STOP=0\n")
        _, stderr = self.run_hook()
        self.assertIn("agent=Antigravity kind=stop ", stderr)

    def send_for_debug_log(self, agent):
        # No channels are configured, and all delivery routes are explicitly off.
        # Disable dry-run only to reach logging; this cannot send a notification.
        prefix = agent.upper() + "_"
        environment = {
            **self.env, "NOTIFY_DRY_RUN": "0", "NOTIFY_DEBUG": "1", "DESKTOP_NOTIFY": "0",
            "TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": "", "DISCORD_WEBHOOK_URL": "",
            prefix + "TELEGRAM_BOT_TOKEN": "", prefix + "TELEGRAM_CHAT_ID": "",
            prefix + "DISCORD_WEBHOOK_URL": "", prefix + "DESKTOP_NOTIFY": "0",
        }
        result = subprocess.run(
            [bash_exe(), str(SEND), "stop", "test-project", agent],
            input="debug-test", text=True, capture_output=True, env=environment, timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")

    def test_debug_log_uses_shared_config_directory_without_claude(self):
        self.send_for_debug_log("Antigravity")
        log = (self.config.parent / "notify-debug.log").read_text(encoding="utf-8")
        self.assertIn("agent=Antigravity kind=stop", log)
        self.assertFalse((self.home / ".claude").exists())

    def test_debug_log_location_of_other_agents_is_unchanged(self):
        (self.home / ".claude").mkdir()
        for agent in ("Claude", "Codex", "OpenCode"):
            self.send_for_debug_log(agent)
        log = (self.home / ".claude" / "notify-debug.log").read_text(encoding="utf-8")
        for agent in ("Claude", "Codex", "OpenCode"):
            self.assertIn("agent=" + agent + " kind=stop", log)
        self.assertFalse((self.config.parent / "notify-debug.log").exists())


if __name__ == "__main__":
    unittest.main()
