"""Exercise the Copilot adapter and the shared core without real settings or pushes."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
from support import bash_exe  # noqa: E402


REPO = Path(__file__).resolve().parents[2]
HOOK = REPO / "copilot" / "hooks" / "notify.sh"
SEND = REPO / "lib" / "send.sh"
STAMP = 1797141708853


def row(kind, **data):
    return {"type": kind, "data": data, "id": "row", "timestamp": "2026-12-13T06:01:48.849Z",
            "parentId": None}


def user(text="do it"):
    return row("user.message", content=text)


def assistant(text, requests=()):
    return row("assistant.message", content=text, toolRequests=list(requests), phase="final_answer")


def stop_marker(stamp=STAMP):
    # Copilot records each hook invocation; input repeats the hook payload.
    return row("hook.start", hookInvocationId="h-1", hookType="agentStop",
               input={"sessionId": "s-1", "stopReason": "end_turn", "timestamp": stamp})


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
        self.session = self.root / "session-state" / "s-1"
        self.session.mkdir(parents=True)
        self.transcript = self.session / "events.jsonl"
        self.write_transcript(user(), assistant("完成测试"), stop_marker())
        self.env = {
            "HOME": str(self.home),
            "PATH": os.environ["PATH"],
            "CODING_AGENTS_ENV_DIR": str(config),
            "NOTIFY_DRY_RUN": "1",
            "NOTIFY_SKIP_WHEN_FOCUSED": "0",
            "NOTIFY_SHOW_HOST": "0",
        }

    def write_transcript(self, *rows, raw=None, append=False):
        lines = [json.dumps(item, ensure_ascii=False) for item in rows]
        if raw is not None:
            lines = raw
        with open(self.transcript, "a" if append else "w", encoding="utf-8", newline="\n") as handle:
            handle.write("\n".join(lines) + "\n")

    def stop_payload(self):
        # The agentStop payload as Copilot CLI 1.0.125 sends it. It does not name its event.
        return {
            "sessionId": "s-1",
            "timestamp": STAMP,
            "cwd": "/tmp/project with spaces",
            "transcriptPath": str(self.transcript),
            "stopReason": "end_turn",
            "stop_hook_active": False,
        }

    def notification_payload(self, kind="permission_prompt"):
        return {
            "sessionId": "s-1",
            "timestamp": STAMP,
            "cwd": "/tmp/project with spaces",
            "message": "Run command: date > probe.txt",
            "title": "Permission needed",
            "hook_event_name": "Notification",
            "notification_type": kind,
        }

    def run_hook(self, event="agentStop", *, payload=None, omit=(), env=None, raw=None, **overrides):
        if payload is None:
            payload = self.notification_payload() if event == "notification" else self.stop_payload()
        payload = {**payload, **overrides}
        for key in omit:
            payload.pop(key, None)
        command = [bash_exe(), str(HOOK)]
        if event:
            command.append(event)
        result = subprocess.run(
            command,
            input=json.dumps(payload) if raw is None else raw,
            text=True, encoding="utf-8", capture_output=True,
            env={**self.env, **(env or {})}, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        # Copilot reads stdout as the hook result. The adapter never answers.
        self.assertEqual(result.stdout, "")
        return result.stderr

    # ---- agentStop ----

    def test_stop_notifies_with_the_reply_and_leaves_stdout_empty(self):
        preview = self.run_hook()
        self.assertIn("agent=Copilot kind=stop ", preview)
        self.assertIn("[project with spaces] Copilot", preview)
        self.assertIn("完成测试", preview)
        self.assertFalse((self.home / ".claude").exists())

    def test_event_comes_from_the_argument_or_the_payload(self):
        # Installed hooks pass the event. A PascalCase hook names it in the payload
        # and uses snake_case fields.
        pascal = {
            "hook_event_name": "Stop", "session_id": "s-1", "timestamp": "2026-12-13T06:01:48.853Z",
            "cwd": "/tmp/project with spaces", "transcript_path": str(self.transcript),
            "stop_reason": "end_turn", "stop_hook_active": False,
        }
        self.write_transcript(user(), assistant("完成测试"), stop_marker("2026-12-13T06:01:48.853Z"))
        preview = self.run_hook(event=None, payload=pascal)
        self.assertIn("agent=Copilot kind=stop ", preview)
        self.assertIn("完成测试", preview)
        # Neither an argument nor a name: not an event this adapter knows.
        self.assertEqual(self.run_hook(event=None), "")
        self.assertEqual(self.run_hook(event="sessionEnd"), "")

    def test_only_a_finished_turn_is_notified(self):
        for reason in (None, "", "error", "max_turns", "user_exit"):
            with self.subTest(reason=reason):
                self.assertEqual(self.run_hook(stopReason=reason), "")
        self.assertEqual(self.run_hook(omit=("stopReason",)), "")

    def test_stop_inside_a_subagent_is_silent(self):
        for field in ("agentId", "agent_id"):
            with self.subTest(field=field):
                self.assertEqual(self.run_hook(**{field: "agent-7"}), "")
        self.assertEqual(self.run_hook(event="subagentStop", agentId="agent-7"), "")

    def test_a_forced_continuation_still_notifies_when_it_ends(self):
        self.assertIn("agent=Copilot kind=stop ", self.run_hook(stop_hook_active=True))

    # ---- summary ----

    def test_summary_is_the_last_reply_of_the_current_turn(self):
        self.write_transcript(
            user("first"), assistant("旧回复"), stop_marker(1),
            user("second"),
            assistant("我先看一下文件", requests=[{"name": "view"}]),
            row("tool.execution_complete", toolCallId="call-1"),
            assistant("", requests=[{"name": "bash"}]),
            assistant("最终回复"),
            row("assistant.turn_end", turnId="1"),
            stop_marker(),
        )
        preview = self.run_hook()
        self.assertIn("最终回复", preview)
        self.assertNotIn("旧回复", preview)
        self.assertNotIn("我先看一下文件", preview)

    def test_previous_turn_reply_is_not_reused(self):
        self.write_transcript(user("first"), assistant("旧回复"), stop_marker(1),
                              user("second"), stop_marker())
        preview = self.run_hook()
        self.assertIn("agent=Copilot kind=stop ", preview)
        self.assertNotIn("旧回复", preview)

    def test_reply_written_after_the_hook_started_is_waited_for(self):
        # Copilot flushes the final reply shortly after starting the hook.
        self.write_transcript(user("first"), assistant("旧回复"), stop_marker(1), user("second"))

        def flush():
            time.sleep(0.5)
            self.write_transcript(assistant("迟到的回复"), stop_marker(), append=True)

        writer = threading.Thread(target=flush)
        writer.start()
        try:
            preview = self.run_hook()
        finally:
            writer.join()
        self.assertIn("迟到的回复", preview)
        self.assertNotIn("旧回复", preview)

    def test_wait_gives_up_and_uses_what_is_there(self):
        # No record of this invocation ever appears (another timestamp only).
        self.write_transcript(user(), assistant("已有的回复"), stop_marker(STAMP + 1))
        started = time.monotonic()
        preview = self.run_hook()
        self.assertIn("已有的回复", preview)
        self.assertLess(time.monotonic() - started, 25)

    def test_payload_without_a_timestamp_does_not_wait(self):
        self.write_transcript(user(), assistant("已有的回复"))
        self.assertIn("已有的回复", self.run_hook(omit=("timestamp",)))

    def test_unusable_transcript_still_notifies_without_a_summary(self):
        missing = self.root / "missing.jsonl"
        for value in (str(missing), "", None, 7, ["x"]):
            with self.subTest(value=value):
                preview = self.run_hook(transcriptPath=value)
                self.assertIn("agent=Copilot kind=stop ", preview)
                self.assertNotIn("完成测试", preview)
        self.assertIn("agent=Copilot kind=stop ", self.run_hook(omit=("transcriptPath",)))

    def test_invalid_transcript_lines_are_skipped(self):
        self.write_transcript(raw=[
            '{"type":"user.message","data":{"content":"q"}',
            json.dumps(user()),
            "not json",
            '"text"',
            '{"type":"assistant.message"}',
            '{"type":"assistant.message","data":"text"}',
            '{"type":"assistant.message","data":{"content":["x"]}}',
            json.dumps(assistant("有效回复"), ensure_ascii=False),
            json.dumps(stop_marker()),
        ])
        self.assertIn("有效回复", self.run_hook())

    def test_session_directory_and_other_path_forms_are_read(self):
        # The status line payload calls the session directory transcript_path.
        self.assertIn("完成测试", self.run_hook(transcriptPath=str(self.session)))
        relative = self.home / "state" / "events.jsonl"
        relative.parent.mkdir()
        relative.write_text(self.transcript.read_text(encoding="utf-8"), encoding="utf-8")
        self.assertIn("完成测试", self.run_hook(transcriptPath="~/state/events.jsonl"))
        if os.name != "nt":
            return
        self.assertIn("完成测试", self.run_hook(transcriptPath=str(self.transcript).replace("/", "\\")))

    def test_windows_workspace_path_uses_project_name(self):
        preview = self.run_hook(cwd=r"C:\Users\Person\Project Folder")
        self.assertIn("[Project Folder] Copilot", preview)
        self.assertNotIn("Person", preview)
        self.assertIn("[unknown] Copilot", self.run_hook(omit=("cwd",)))

    # ---- notification ----

    def test_prompts_that_block_the_session_map_to_permission(self):
        for kind in ("permission_prompt", "elicitation_dialog"):
            with self.subTest(kind=kind):
                preview = self.run_hook("notification", notification_type=kind)
                self.assertIn("agent=Copilot kind=permission ", preview)
                self.assertIn("[project with spaces] Copilot", preview)
                # The command in the payload is not forwarded.
                self.assertNotIn("probe.txt", preview)

    def test_notification_type_is_also_read_in_camel_case(self):
        payload = self.notification_payload()
        payload["notificationType"] = payload.pop("notification_type")
        self.assertIn("agent=Copilot kind=permission ", self.run_hook("notification", payload=payload))
        # Named by the payload alone.
        self.assertIn("agent=Copilot kind=permission ",
                      self.run_hook(event=None, payload=self.notification_payload()))

    def test_a_subagent_prompt_is_still_notified(self):
        preview = self.run_hook("notification", agent_id="agent-7", agent_type="explore")
        self.assertIn("agent=Copilot kind=permission ", preview)

    def test_background_progress_notifications_are_silent(self):
        for kind in ("shell_completed", "shell_detached_completed", "agent_completed", "agent_idle",
                     "future_type", "", None):
            with self.subTest(kind=kind):
                self.assertEqual(self.run_hook("notification", notification_type=kind), "")
        self.assertEqual(self.run_hook("notification", omit=("notification_type",)), "")

    def test_a_notification_payload_is_not_a_stop(self):
        self.assertEqual(self.run_hook("agentStop", payload=self.notification_payload()), "")
        self.assertEqual(self.run_hook("notification", payload=self.stop_payload()), "")

    def test_invalid_input_is_silent(self):
        for raw in ("", "{", "[]", '"agentStop"', "null"):
            for event in ("agentStop", "notification"):
                with self.subTest(raw=raw, event=event):
                    self.assertEqual(self.run_hook(event, raw=raw), "")

    # ---- switches and logging ----

    def test_standard_switches_inherit_and_allow_copilot_overrides(self):
        for event, key, kind in (("agentStop", "NOTIFY_ON_STOP", "stop"),
                                 ("notification", "NOTIFY_ON_PERMISSION", "permission")):
            for generic, scoped, enabled in (("0", None, False), ("1", None, True),
                                             ("0", "1", True), ("1", "0", False)):
                with self.subTest(key=key, generic=generic, scoped=scoped):
                    settings = key + "=" + generic + "\n"
                    if scoped is not None:
                        settings += "COPILOT_" + key + "=" + scoped + "\n"
                    self.config.write_text(settings)
                    preview = self.run_hook(event)
                    if enabled:
                        self.assertIn("agent=Copilot kind=" + kind + " ", preview)
                    else:
                        self.assertEqual(preview, "")

    def test_question_dialogs_follow_the_permission_switch_not_idle(self):
        self.config.write_text("NOTIFY_ON_IDLE=0\n")
        preview = self.run_hook("notification", notification_type="elicitation_dialog")
        self.assertIn("agent=Copilot kind=permission ", preview)
        self.config.write_text("NOTIFY_ON_PERMISSION=0\n")
        self.assertEqual(self.run_hook("notification", notification_type="elicitation_dialog"), "")

    def test_other_agents_switches_do_not_apply(self):
        self.config.write_text("CLAUDE_NOTIFY_ON_STOP=0\nGROK_NOTIFY_ON_STOP=0\n"
                               "ANTIGRAVITY_NOTIFY_ON_STOP=0\n")
        self.assertIn("agent=Copilot kind=stop ", self.run_hook())

    def test_copilot_cli_environment_does_not_act_as_a_switch(self):
        # Copilot exports its own COPILOT_* variables to hooks.
        environment = {"COPILOT_HOME": str(self.root), "COPILOT_CLI": "1", "COPILOT_HOOK_DEPTH": "1",
                       "COPILOT_ALLOW_ALL": "true", "COPILOT_PROJECT_DIR": "/tmp/project"}
        self.assertIn("agent=Copilot kind=stop ", self.run_hook(env=environment))
        self.assertIn("agent=Copilot kind=permission ", self.run_hook("notification", env=environment))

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
        self.send_for_debug_log("Copilot")
        log = (self.config.parent / "notify-debug.log").read_text(encoding="utf-8")
        self.assertIn("agent=Copilot kind=stop", log)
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
