"""Exercise the shell session against a local Git remote; never call Alpaca."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/paper_session.sh"


class SessionPersistenceTests(unittest.TestCase):
    def test_rejected_push_blocks_entries_but_keeps_monitoring(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            remote, repo, fake = root / "remote.git", root / "work", root / "bin"
            def call(*args, cwd=root):
                subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True)
            call("git", "init", "--bare", str(remote))
            call("git", "init", "-b", "main", str(repo))
            call("git", "config", "user.name", "Test", cwd=repo)
            call("git", "config", "user.email", "test@example.invalid", cwd=repo)
            call("git", "remote", "add", "origin", str(remote), cwd=repo)
            state = repo / "data/logs/broker/alpaca_open_position_state.json"
            state.parent.mkdir(parents=True)
            state.write_text('{"status":"open"}')
            (repo / "alpaca_paper_strategy_entry_job.py").write_text(
                "from pathlib import Path\nPath('entry-called').touch()\n")
            (repo / "alpaca_paper_position_monitor.py").write_text(
                "from pathlib import Path\nPath('monitor-called').touch()\n"
                "Path('data/logs/broker/alpaca_open_position_state.json').write_text('{\"status\":\"open\",\"monitor_ran\":true}')\n")
            call("git", "add", ".", cwd=repo)
            call("git", "commit", "-m", "initial", cwd=repo)
            call("git", "push", "-u", "origin", "main", cwd=repo)
            # Local commit pending; server refuses publication.
            state.write_text('{"status":"open","pending":true}')
            call("git", "add", str(state), cwd=repo)
            call("git", "commit", "-m", "pending", cwd=repo)
            hook = remote / "hooks/pre-receive"
            hook.write_text("#!/bin/sh\nexit 1\n")
            hook.chmod(0o755)
            fake.mkdir()
            sleeper = fake / "sleep"
            sleeper.write_text("#!/bin/sh\nexit 0\n")
            sleeper.chmod(0o755)
            env = dict(os.environ, PATH=str(fake) + os.pathsep + os.environ["PATH"],
                       CONFIRM_ENTRY_INPUT="", CONFIRM_EXIT_INPUT="", SESSION_MODE_INPUT="false",
                       RECOVERY_MODE_INPUT="false", ALLOW_OUTSIDE_ENTRY_WINDOW_INPUT="true")
            result = subprocess.run(["bash", str(SCRIPT)], cwd=repo, env=env,
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertFalse((repo / "entry-called").exists())
            self.assertTrue((repo / "monitor-called").exists())
            self.assertIn("monitor_ran", state.read_text())
            self.assertIn("local state retained", result.stdout)

if __name__ == "__main__":
    unittest.main()
