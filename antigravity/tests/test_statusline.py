"""Render the Antigravity status line from mock stdin. No Antigravity process and no network."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
from support import bash_exe  # noqa: E402


REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "antigravity" / "statusline" / "statusline.sh"
ANSI = re.compile(r"\x1b\[[0-9;]*m")


class StatuslineTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.tmp = self.root / "tmp"
        self.tmp.mkdir()
        config = self.root / "config"
        config.mkdir()
        self.log = config / "notify-debug.log"
        # The approval watch starts the real adapter. No channel is configured
        # and every delivery route is off, so it can only write the debug log.
        self.env = {
            "HOME": str(self.home),
            "PATH": os.environ["PATH"],
            "TMPDIR": str(self.tmp),
            "CODING_AGENTS_ENV_DIR": str(config),
            "NOTIFY_DRY_RUN": "0",
            "NOTIFY_DEBUG": "1",
            "NOTIFY_SKIP_WHEN_FOCUSED": "0",
            "NOTIFY_SHOW_HOST": "0",
            "DESKTOP_NOTIFY": "0",
            "TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": "", "DISCORD_WEBHOOK_URL": "",
            "ANTIGRAVITY_TELEGRAM_BOT_TOKEN": "", "ANTIGRAVITY_TELEGRAM_CHAT_ID": "",
            "ANTIGRAVITY_DISCORD_WEBHOOK_URL": "", "ANTIGRAVITY_DESKTOP_NOTIFY": "0",
        }

    def render(self, payload, *, raw="{}", env=None):
        if payload is not None:
            raw = json.dumps(payload)
        result = subprocess.run(
            [bash_exe(), str(SCRIPT)],
            input=raw, text=True, encoding="utf-8", capture_output=True,
            env={**self.env, **(env or {})}, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        return result.stdout

    def visible(self, output):
        return ANSI.sub("", output).splitlines()

    def repo(self, name="project", head="ref: refs/heads/main\n"):
        directory = self.root / name
        (directory / ".git").mkdir(parents=True)
        (directory / ".git" / "HEAD").write_text(head)
        return directory

    # ---- rendering ----

    def test_full_row_uses_payload_fields(self):
        directory = self.repo("coding_agents_env")
        output = self.render({
            "cwd": "/ignored/when/workspace/is/present",
            "model": {"id": "gemini-4", "display_name": "Gemini 4 Carbon (High)", "effort": "high"},
            "workspace": {"current_dir": str(directory), "project_dir": str(directory)},
            "context_window": {"used_percentage": 42.9, "context_window_size": 1048576},
            "quota": {
                "3p-5h": {"remaining_fraction": 1},
                "3p-weekly": {"remaining_fraction": 1},
                "gemini-5h": {"remaining_fraction": 0.9378, "reset_in_seconds": 100},
                "gemini-weekly": {"remaining_fraction": 0.56, "reset_time": "2026-07-06T07:50:32Z"},
            },
            "agent_state": "idle",
            "vcs": {"type": "git"},
            "email": "developer@example.com",
            "plan_tier": "Pro",
            "cost": {"total_usd": 0.42},
        })
        self.assertEqual(self.visible(output), [
            "Gemini 4 Carbon (High) | coding_agents_env | git:main",
            "ctx " + ("█" * 4) + ("░" * 6) + " 42% | session:6% | weekly:44%",
        ])
        self.assertIn("\x1b[2m", output)
        self.assertIn("\x1b[0;32m", output)
        self.assertNotIn("developer@example.com", output)

    def test_effort_is_added_only_when_the_label_lacks_it(self):
        self.assertEqual(
            self.visible(self.render({"model": {"display_name": "Claude Opus 5", "effort": "high"}})),
            ["Claude Opus 5 (effort:high)"],
        )
        self.assertEqual(
            self.visible(self.render({"model": {"display_name": "Gemini 4 (HIGH)", "effort": "high"}})),
            ["Gemini 4 (HIGH)"],
        )
        self.assertEqual(
            self.visible(self.render({"model": {"display_name": "Gemini 4 Flash"}})),
            ["Gemini 4 Flash"],
        )

    def test_model_id_is_used_when_there_is_no_display_name(self):
        self.assertEqual(self.visible(self.render({"model": {"id": "gemini-next"}})), ["gemini-next"])
        self.assertEqual(self.render({"model": None}), "")

    def test_quota_shows_the_family_of_the_active_model(self):
        quota = {
            "3p-5h": {"remaining_fraction": 0.75},
            "3p-weekly": {"remaining_fraction": 0.5},
            "gemini-5h": {"remaining_fraction": 0.9},
            "gemini-weekly": {"remaining_fraction": 0.2},
        }
        gemini = self.render({"model": {"display_name": "Gemini 4 Argon"}, "quota": quota})
        self.assertEqual(self.visible(gemini)[1], "session:10% | weekly:80%")
        other = self.render({"model": {"display_name": "Claude Opus 5"}, "quota": quota})
        self.assertEqual(self.visible(other)[1], "session:25% | weekly:50%")
        # No model yet: the Gemini buckets.
        self.assertEqual(self.visible(self.render({"quota": quota})), ["session:10% | weekly:80%"])

    def test_quota_falls_back_to_every_bucket_with_its_full_name(self):
        output = self.render({
            "model": {"display_name": "Claude Opus 5"},
            "quota": {"gemini-weekly": {"remaining_fraction": 0.9378}, "credits": {"remaining_fraction": 0.5}},
        })
        self.assertEqual(self.visible(output)[1], "credits:50% | gemini-weekly:6%")

    def test_hour_window_is_named_session(self):
        output = self.render({
            "model": {"display_name": "Claude Opus 5"},
            "quota": {
                "gemini-5h": {"remaining_fraction": 0.9},
                "gemini-12h": {"remaining_fraction": 0.8},
                "5h": {"remaining_fraction": 0.7},
                "gemini-5hours": {"remaining_fraction": 0.6},
                "batch": {"remaining_fraction": 0.5},
            },
        })
        self.assertEqual(
            self.visible(output)[1],
            "session:30% | batch:50% | gemini-session:20% | gemini-session:10% | gemini-5hours:40%",
        )

    def test_unusable_quota_buckets_are_skipped(self):
        output = self.render({"quota": {
            "gemini-5h": {"remaining_fraction": 0.5, "disabled": True},
            "gemini-daily": {"remaining_amount": 12},
            "gemini-hourly": "soon",
            "gemini-monthly": {"remaining_fraction": "0.5"},
            "gemini-over": {"remaining_fraction": 1.5},
            "gemini-under": {"remaining_fraction": -0.5},
            "gemini-weekly": {"remaining_fraction": 0.43999, "disabled": False},
        }})
        self.assertEqual(self.visible(output), ["over:0% | under:100% | weekly:56%"])
        for quota in (None, [], "text", {}):
            with self.subTest(quota=quota):
                self.assertEqual(self.render({"quota": quota}), "")

    def test_zero_percent_is_shown_and_missing_percent_is_not(self):
        zero = self.render({"context_window": {"used_percentage": 0}})
        self.assertEqual(self.visible(zero), ["ctx " + ("░" * 10) + " 0%"])
        self.assertIn("\x1b[0;32m", zero)
        for context in ({}, None, {"used_percentage": None}, {"used_percentage": "12"}):
            with self.subTest(context=context):
                self.assertEqual(self.render({"context_window": context}), "")
        self.assertEqual(self.render({}), "")

    def test_context_color_and_bar_follow_usage(self):
        yellow = self.render({"context_window": {"used_percentage": 60}})
        self.assertIn("\x1b[0;33m", yellow)
        self.assertEqual(self.visible(yellow), ["ctx " + ("█" * 6) + ("░" * 4) + " 60%"])
        red = self.render({"context_window": {"used_percentage": 80.5}})
        self.assertIn("\x1b[0;31m", red)
        full = self.render({"context_window": {"used_percentage": 250}})
        self.assertEqual(self.visible(full), ["ctx " + ("█" * 10) + " 250%"])

    def test_invalid_json_prints_nothing(self):
        for raw in ("{", "", "[]", "null", '"text"'):
            with self.subTest(raw=raw):
                self.assertEqual(self.render(None, raw=raw), "")

    def test_cwd_is_used_without_a_workspace_and_windows_paths_keep_the_basename(self):
        self.assertEqual(self.visible(self.render({"cwd": "/tmp/from-cwd", "vcs": {"type": "hg"}})),
                         ["from-cwd"])
        output = self.render({"workspace": {"current_dir": "C:\\Users\\Person\\Project Folder"},
                              "vcs": {"type": "hg"}})
        self.assertEqual(self.visible(output), ["Project Folder"])

    # ---- branch from .git/HEAD ----

    def test_branch_is_found_from_a_subdirectory(self):
        directory = self.repo(head="ref: refs/heads/feature/login\n")
        nested = directory / "src" / "deep"
        nested.mkdir(parents=True)
        output = self.render({"workspace": {"current_dir": str(nested)}, "vcs": {"type": "git"}})
        self.assertEqual(self.visible(output), ["deep | git:feature/login"])

    def test_branch_is_read_when_the_payload_names_no_vcs(self):
        directory = self.repo()
        self.assertEqual(self.visible(self.render({"cwd": str(directory)})), ["project | git:main"])

    def test_other_vcs_types_do_not_read_git(self):
        directory = self.repo()
        for kind in ("jj", "hg"):
            with self.subTest(kind=kind):
                output = self.render({"cwd": str(directory), "vcs": {"type": kind}})
                self.assertEqual(self.visible(output), ["project"])

    def test_detached_head_shows_a_short_commit_and_crlf_is_trimmed(self):
        directory = self.repo(head="0123456789abcdef0123456789abcdef01234567\n")
        self.assertEqual(self.visible(self.render({"cwd": str(directory)})), ["project | git:0123456"])
        crlf = self.repo("crlf", head="ref: refs/heads/main\r\n")
        self.assertEqual(self.visible(self.render({"cwd": str(crlf)})), ["crlf | git:main"])

    def test_linked_worktree_shows_branch_and_worktree_name(self):
        main = self.repo("main-repo")
        gitdir = main / ".git" / "worktrees" / "linked"
        gitdir.mkdir(parents=True)
        (gitdir / "HEAD").write_text("ref: refs/heads/topic\n")
        worktree = self.root / "elsewhere"
        worktree.mkdir()
        (worktree / ".git").write_text("gitdir: " + gitdir.as_posix() + "\n")
        self.assertEqual(self.visible(self.render({"cwd": str(worktree)})),
                         ["elsewhere | git:topic@linked"])

    def test_relative_gitdir_file_is_resolved_and_a_submodule_has_no_worktree_name(self):
        parent = self.repo("parent")
        module = parent / ".git" / "modules" / "lib"
        module.mkdir(parents=True)
        (module / "HEAD").write_text("ref: refs/heads/stable\n")
        submodule = parent / "lib"
        submodule.mkdir()
        (submodule / ".git").write_text("gitdir: ../.git/modules/lib\n")
        self.assertEqual(self.visible(self.render({"cwd": str(submodule)})), ["lib | git:stable"])

    def test_missing_or_unreadable_git_metadata_shows_no_branch(self):
        plain = self.root / "plain"
        plain.mkdir()
        self.assertEqual(self.visible(self.render({"cwd": str(plain), "vcs": {"type": "git"}})), ["plain"])
        broken = self.root / "broken"
        broken.mkdir()
        (broken / ".git").write_text("not a gitdir pointer\n")
        self.assertEqual(self.visible(self.render({"cwd": str(broken)})), ["broken"])
        headless = self.root / "headless"
        (headless / ".git").mkdir(parents=True)
        self.assertEqual(self.visible(self.render({"cwd": str(headless)})), ["headless"])

    # ---- approval watch ----

    def pending_payload(self, conversation="conv-1", pending=True, directory="/tmp/watched project"):
        payload = {
            "conversation_id": conversation,
            "session_id": conversation,
            "workspace": {"current_dir": directory},
            "vcs": {"type": "hg"},
            "agent_state": "tool_use" if pending else "working",
        }
        if pending:
            payload["tool_confirmation_pending"] = True
        return payload

    def markers(self):
        return sorted(path.name for path in self.tmp.glob("coding_agents_env-antigravity-*/*.pending"))

    def permission_lines(self):
        if not self.log.exists():
            return []
        return [line for line in self.log.read_text(encoding="utf-8").splitlines()
                if "agent=Antigravity kind=permission" in line]

    def wait_for_permissions(self, count):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if len(self.permission_lines()) >= count:
                break
            time.sleep(0.1)
        # Give a wrong extra sender time to show up before counting.
        time.sleep(0.5)
        lines = self.permission_lines()
        self.assertEqual(len(lines), count, lines)
        return lines

    def test_dialog_sends_one_permission_event_while_it_stays_open(self):
        for _ in range(4):
            output = self.render(self.pending_payload())
            self.assertEqual(self.visible(output), ["watched project"])
        lines = self.wait_for_permissions(1)
        self.assertIn("tag=watched project ", lines[0])
        self.assertEqual(self.markers(), ["conv-1.pending"])
        self.assertFalse((self.home / ".claude").exists())

    def test_each_new_dialog_sends_again_after_the_previous_one_closed(self):
        self.render(self.pending_payload())
        self.wait_for_permissions(1)
        self.render(self.pending_payload(pending=False))
        self.assertEqual(self.markers(), [])
        self.render(self.pending_payload(pending=False))
        self.render(self.pending_payload())
        self.render(self.pending_payload())
        self.wait_for_permissions(2)

    def test_conversations_are_tracked_separately(self):
        self.render(self.pending_payload("conv-1"))
        self.render(self.pending_payload("conv-2"))
        self.wait_for_permissions(2)
        self.assertEqual(self.markers(), ["conv-1.pending", "conv-2.pending"])
        self.render(self.pending_payload("conv-1", pending=False))
        self.assertEqual(self.markers(), ["conv-2.pending"])

    def test_no_dialog_starts_nothing_and_leaves_no_files(self):
        for payload in ({"tool_confirmation_pending": False}, {"tool_confirmation_pending": "true"},
                        {"tool_confirmation_pending": 1}, self.pending_payload(pending=False), {}):
            self.render(payload)
        self.render(None, raw="{")
        time.sleep(0.5)
        self.assertEqual(self.permission_lines(), [])
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_conversation_id_cannot_escape_the_marker_directory(self):
        self.render(self.pending_payload("../../escape/me"))
        self.wait_for_permissions(1)
        self.assertEqual(self.markers(), ["escapeme.pending"])
        self.assertFalse((self.root / "escape").exists())

    def test_missing_conversation_id_uses_the_session_id_then_a_fixed_name(self):
        payload = self.pending_payload()
        del payload["conversation_id"]
        payload["session_id"] = "session-9"
        self.render(payload)
        del payload["session_id"]
        self.render(payload)
        self.wait_for_permissions(2)
        self.assertEqual(self.markers(), ["none.pending", "session-9.pending"])

    def test_permission_switch_is_read_by_the_shared_core(self):
        self.render(self.pending_payload(), env={"ANTIGRAVITY_NOTIFY_ON_PERMISSION": "0"})
        # The marker shows the event was raised; the core then drops it.
        self.assertEqual(self.markers(), ["conv-1.pending"])
        time.sleep(1.5)
        self.assertEqual(self.permission_lines(), [])


if __name__ == "__main__":
    unittest.main()
