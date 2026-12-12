"""Exercise send.sh's macOS focus check against stub tools. No GUI is queried."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import bash_exe, write_executable  # noqa: E402


REPO = Path(__file__).resolve().parents[1]
SEND = REPO / "lib" / "send.sh"
FRONT_PID = "4242"
LIVE_ANCESTOR = "777"


@unittest.skipIf(os.name == "nt", "the stubbed branch is the macOS one; Git Bash takes its own")
class FocusTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        home = self.root / "home"
        home.mkdir()
        config = self.root / "config"
        config.mkdir()
        (config / "notify.env").write_text("NOTIFY_DEBUG=0\n")
        stubs = self.root / "bin"
        stubs.mkdir()
        write_executable(stubs / "uname", "#!/bin/sh\nprintf '%s\\n' Darwin\n")
        # Unlocked screen, no idle time.
        write_executable(stubs / "ioreg", "#!/bin/sh\nprintf '%s\\n' '    \"HIDIdleTime\" = 0'\n")
        write_executable(stubs / "lsappinfo", "\n".join([
            "#!/bin/sh",
            'case "$1" in',
            "  front) printf '%s\\n' 'ASN:0x0-0x1:' ;;",
            "  info)",
            '    case "$3" in',
            "      pid) printf '%s\\n' '\"pid\"=" + FRONT_PID + "' ;;",
            "      *) printf '%s\\n' '\"LSDisplayName\"=\"Terminal\"' ;;",
            "    esac ;;",
            "esac",
            "",
        ]))
        # Only LIVE_ANCESTOR leads to the front app. Every other process,
        # including send.sh itself, is an orphan whose parent is pid 1.
        write_executable(stubs / "ps", "\n".join([
            "#!/bin/sh",
            'pid=""',
            'for arg in "$@"; do pid=$arg; done',
            'case "$pid" in',
            "  " + LIVE_ANCESTOR + ") printf '%s\\n' ' " + FRONT_PID + "' ;;",
            "  *) printf '%s\\n' '    1' ;;",
            "esac",
            "",
        ]))
        self.env = {
            "HOME": str(home),
            "PATH": str(stubs) + os.pathsep + os.environ["PATH"],
            "CODING_AGENTS_ENV_DIR": str(config),
            "NOTIFY_DRY_RUN": "1",
            "NOTIFY_SHOW_HOST": "0",
        }

    def focused(self, agent="Antigravity", **env):
        result = subprocess.run(
            [bash_exe(), str(SEND), "permission", "project", agent],
            input="", text=True, encoding="utf-8", capture_output=True,
            env={**self.env, **env}, timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertIn("agent=" + agent + " kind=permission ", result.stdout)
        if " focused=yes " in result.stdout:
            return True
        self.assertIn(" focused=no ", result.stdout)
        return False

    def test_walk_starts_at_this_process_by_default(self):
        # The existing behaviour for every agent: no variable, own chain.
        for agent in ("Claude", "Codex", "OpenCode", "Grok", "Antigravity"):
            with self.subTest(agent=agent):
                self.assertFalse(self.focused(agent))

    def test_named_live_ancestor_reaches_the_front_app(self):
        self.assertTrue(self.focused(NOTIFY_FOCUS_PID=LIVE_ANCESTOR))
        self.assertTrue(self.focused(NOTIFY_FOCUS_PID=FRONT_PID))

    def test_unusable_values_keep_the_default_walk(self):
        for value in ("", "abc", "77x", "-777", " 777", "1", "0", "999"):
            with self.subTest(value=value):
                self.assertFalse(self.focused(NOTIFY_FOCUS_PID=value))

    def test_focus_switch_still_wins(self):
        self.assertFalse(self.focused(NOTIFY_FOCUS_PID=LIVE_ANCESTOR, NOTIFY_SKIP_WHEN_FOCUSED="0"))


if __name__ == "__main__":
    unittest.main()
