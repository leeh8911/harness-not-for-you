import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def bump_patch(v: str) -> str:
    major, minor, patch = (int(x) for x in v.strip().split("."))
    return f"{major}.{minor}.{patch + 1}"


def git(cwd: pathlib.Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=False)


class TestLifecycle(unittest.TestCase):
    def _setup_remote_and_clone(self, root: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
        bare = root / "remote.git"
        work = root / "local-clone"
        git(root, "init", "--bare", "-b", "main", str(bare))

        # Copy current repo (without .git) into work, init & push to bare remote
        shutil.copytree(REPO_ROOT, work, ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache"))
        git(work, "init", "-b", "main")
        git(work, "config", "user.name", "tester")
        git(work, "config", "user.email", "tester@example.com")
        git(work, "remote", "add", "origin", str(bare))
        git(work, "add", "-A")
        self.assertEqual(git(work, "commit", "-m", "initial").returncode, 0)
        self.assertEqual(git(work, "push", "-u", "origin", "main").returncode, 0)
        return bare, work

    def test_bootstrap_missing_path_and_corrupt_state(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            state = home / ".agent-harness" / "state.json"
            state.parent.mkdir()
            remote, _ = self._setup_remote_and_clone(home)
            cmd = [sys.executable, "-B", str(REPO_ROOT / "scripts/bootstrap.py"),
                   "--home", td, "--repo-url", str(remote), "--local-only"]
            state.write_text("{", encoding="utf-8")
            result = subprocess.run(cmd, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Restore a valid JSON object", result.stderr)
            self.assertEqual(state.read_text(encoding="utf-8"), "{")
            self.assertFalse((home / ".harness-not-for-you").exists())
            state.write_text("{}", encoding="utf-8")
            result = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((home / ".harness-not-for-you" / ".git").is_dir())

    def test_auto_sync_pulls_and_resyncs_on_version_bump(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            bare, local_clone = self._setup_remote_and_clone(root)
            home = root / "home"
            home.mkdir()

            # Initial install from local_clone
            res = subprocess.run(
                [sys.executable, "-B", str(local_clone / "scripts" / "sync.py"), "--apply", "--backup", "--home", str(home)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)

            base_ver = (local_clone / "VERSION").read_text(encoding="utf-8").strip()
            v1 = bump_patch(base_ver)
            v2 = bump_patch(v1)

            state_path = home / ".agent-harness" / "state.json"
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["synced_version"], base_ver)

            # Another machine clones bare, updates base.md + bumps VERSION to v1, pushes to origin/main
            peer = root / "peer"
            self.assertEqual(git(root, "clone", str(bare), str(peer)).returncode, 0)
            git(peer, "config", "user.name", "peer")
            git(peer, "config", "user.email", "peer@example.com")
            (peer / "VERSION").write_text(f"{v1}\n", encoding="utf-8")
            base_md = peer / "instructions" / "base.md"
            base_md.write_text(base_md.read_text(encoding="utf-8") + f"\n- Sync marker v{v1}.\n", encoding="utf-8")
            git(peer, "add", "-A")
            self.assertEqual(git(peer, "commit", "-m", f"bump to {v1}").returncode, 0)
            self.assertEqual(git(peer, "push", "origin", "main").returncode, 0)

            # 1) Within TTL without --force -> fast no-op
            fast = subprocess.run(
                [sys.executable, "-B", str(home / ".agent-harness" / "hooks" / "auto_sync.py"), "--agent", "claude", "--home", str(home)],
                input="{}",
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(fast.returncode, 0)
            self.assertEqual(fast.stdout.strip(), "{}")

            # 2) With --force -> detects v1 > base_ver, pulls & re-syncs automatically
            synced = subprocess.run(
                [sys.executable, "-B", str(home / ".agent-harness" / "hooks" / "auto_sync.py"), "--agent", "antigravity", "--force", "--home", str(home)],
                input="{}",
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(synced.returncode, 0, synced.stderr)
            out_json = json.loads(synced.stdout.strip())
            self.assertIn(v1, out_json["injectSteps"][0]["systemMessage"]["systemMessage"])

            updated_state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(updated_state["synced_version"], v1)
            self.assertIn(f"Sync marker v{v1}", (home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8"))

            # 3) Dirty local repo -> skips auto-pull safely without clobbering edits
            (peer / "VERSION").write_text(f"{v2}\n", encoding="utf-8")
            git(peer, "add", "VERSION")
            git(peer, "commit", "-m", f"bump to {v2}")
            git(peer, "push", "origin", "main")

            (local_clone / "README.md").write_text("local dirty edit\n", encoding="utf-8")
            skipped = subprocess.run(
                [sys.executable, "-B", str(home / ".agent-harness" / "hooks" / "auto_sync.py"), "--agent", "cli", "--force", "--home", str(home)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(skipped.returncode, 0)
            self.assertIn("skipped auto-pull", skipped.stderr)
            notice = subprocess.run(
                [sys.executable, "-B", str(home / ".agent-harness/hooks/auto_sync.py"),
                 "--agent", "codex", "--force", "--home", str(home)],
                input="{}", capture_output=True, text=True, check=True,
            )
            self.assertIn("skipped auto-pull", json.loads(notice.stdout)["additionalContext"])
            self.assertEqual((local_clone / "README.md").read_text(encoding="utf-8"), "local dirty edit\n")

    @unittest.skipIf(os.environ.get("HARNESS_PROPOSE_RUNNING") == "1", "Avoid recursive propose test inside propose.py")
    def test_propose_creates_branch_bumps_version_and_pushes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            bare, local_clone = self._setup_remote_and_clone(root)
            expected_ver = bump_patch((local_clone / "VERSION").read_text(encoding="utf-8").strip())

            # Edit an instruction overlay inside local_clone
            ov = local_clone / "instructions" / "overlays" / "codex.md"
            ov.write_text(ov.read_text(encoding="utf-8") + "- Test rule.\n", encoding="utf-8")

            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(local_clone / "scripts" / "propose.py"),
                    "--topic",
                    "codex-rule",
                    "--title",
                    "Add codex test rule",
                    "--bump",
                    "patch",
                ],
                cwd=str(local_clone),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn(f"VERSION={expected_ver}", proc.stdout)

            branch = git(local_clone, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
            self.assertTrue(branch.startswith("harness/codex-rule-"))
            self.assertEqual((local_clone / "VERSION").read_text(encoding="utf-8").strip(), expected_ver)

            # Confirm branch was pushed to bare remote
            refs = git(bare, "branch").stdout
            self.assertIn(branch, refs)


if __name__ == "__main__":
    unittest.main()
