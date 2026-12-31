import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
HOOKS_DIR = REPO_ROOT / "hooks" / "core"


def run_hook(script: str, agent: str, event: str, payload: dict) -> tuple[int, str, str]:
    proc = subprocess.run(
        [sys.executable, "-B", str(HOOKS_DIR / script), "--agent", agent, "--event", event],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


class TestHooks(unittest.TestCase):
    def test_secret_guard_blocks_claude_and_antigravity(self) -> None:
        secret_sample = "glpat-" + "AbCdEf1234567890XYZ"
        rc, out, _ = run_hook(
            "secret_guard.py",
            "claude",
            "PreToolUse",
            {"tool_name": "Write", "tool_input": {"content": f"token={secret_sample}"}},
        )
        self.assertEqual(rc, 2)
        self.assertIn("secret-guard", out)

        rc_ag, out_ag, _ = run_hook(
            "secret_guard.py",
            "antigravity",
            "PreToolUse",
            {"toolCall": {"name": "write_file", "args": {"Content": f"token={secret_sample}"}}},
        )
        self.assertEqual(rc_ag, 0)
        self.assertEqual(json.loads(out_ag)["decision"], "deny")

    def test_secret_guard_allows_env_placeholder_and_reads(self) -> None:
        rc, _, _ = run_hook(
            "secret_guard.py",
            "claude",
            "PreToolUse",
            {"tool_name": "Write", "tool_input": {"content": "password = ${DEPLOY_PASSWORD}"}},
        )
        self.assertEqual(rc, 0)

        rc_read, _, _ = run_hook(
            "secret_guard.py",
            "antigravity",
            "PreToolUse",
            {"toolCall": {"name": "read_file", "args": {"Path": "/tmp/foo"}}},
        )
        self.assertEqual(rc_read, 0)

    def test_risky_ops_guard_blocks_network_and_rm_rf_but_allows_tests(self) -> None:
        rc, out, _ = run_hook(
            "risky_ops_guard.py",
            "codex",
            "PreToolUse",
            {"tool_name": "exec", "tool_input": {"command": "nmcli con up direct-wifi"}},
        )
        self.assertEqual(rc, 2)
        self.assertIn("Network interface/route mutation", out)

        rc_ag, out_ag, _ = run_hook(
            "risky_ops_guard.py",
            "antigravity",
            "PreToolUse",
            {"toolCall": {"name": "run_command", "args": {"CommandLine": "rm -rf build install log"}}},
        )
        self.assertEqual(rc_ag, 0)
        self.assertEqual(json.loads(out_ag)["decision"], "ask")

        rc_ok, _, _ = run_hook(
            "risky_ops_guard.py",
            "codex",
            "PreToolUse",
            {"tool_name": "exec", "tool_input": {"command": "pytest tests/ -q"}},
        )
        self.assertEqual(rc_ok, 0)

    def test_constraint_diff_gate_detects_new_clamp_and_respects_loop_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            subprocess.run(["git", "init"], cwd=td, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=td, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=td, check=True)
            src = pathlib.Path(td) / "controller.cpp"
            src.write_text("double v = x;\n", encoding="utf-8")
            subprocess.run(["git", "add", "controller.cpp"], cwd=td, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=td, check=True, capture_output=True)

            # Introduce an unverified clamp in working tree diff
            src.write_text("double v = std::clamp(x, 0.0, 0.5);\n", encoding="utf-8")

            rc, out, _ = run_hook("constraint_diff_gate.py", "claude", "Stop", {"cwd": td})
            self.assertEqual(rc, 2)
            self.assertIn("constraint-diff-gate", out)

            # Loop guard prevents infinite Stop loop
            rc_loop, _, _ = run_hook(
                "constraint_diff_gate.py",
                "claude",
                "Stop",
                {"cwd": td, "stop_hook_active": True},
            )
            self.assertEqual(rc_loop, 0)

            rc_ag, out_ag, _ = run_hook(
                "constraint_diff_gate.py",
                "antigravity",
                "Stop",
                {"cwd": td, "continuationActive": False},
            )
            self.assertEqual(rc_ag, 0)
            self.assertEqual(json.loads(out_ag)["decision"], "continue")


class TestRiskyOpsDeleteExemption(unittest.TestCase):
    # Recursive deletes run unprompted only when every target is provably inside the repository or a temp child.

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        base = pathlib.Path(cls._tmp.name)
        cls.repo = base / "repo"
        (cls.repo / "src" / "deep").mkdir(parents=True)
        subprocess.run(["git", "init"], cwd=cls.repo, check=True, capture_output=True)
        cls.plain = base / "plain"
        cls.plain.mkdir()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def verdict(self, command: str, cwd: object = "repo", tool: str = "Bash", **extra) -> str:
        payload = {"tool_name": tool, "tool_input": {"command": command, **extra}}
        if cwd is not None:
            payload["cwd"] = str(self.repo if cwd == "repo" else cwd)
        rc, out, err = run_hook("risky_ops_guard.py", "claude", "PreToolUse", payload)
        self.assertEqual(rc, 0, err)
        return "ask" if '"ask"' in out else "allow"

    def check(self, expected: str, commands, **kwargs) -> None:
        for command in commands:
            with self.subTest(command=command, **kwargs):
                self.assertEqual(self.verdict(command, **kwargs), expected)

    def test_workspace_subpaths_are_allowed(self) -> None:
        self.check("allow", [
            "rm -rf .work",
            "rm -rf build install log",
            "rm -rf src/deep/cache ./dist/ 'my dir' 2>/dev/null || true",
            "rm -r build",
            "rm -v -rf -- node_modules",
            "rm -rf build && echo done",
            "cd src && rm -rf build",
            f"rm -rf {(self.repo / 'build').as_posix()}",
            "git status\nrm --recursive --force ./tmp_dir",
        ])
        self.check("allow", [
            r"Remove-Item -Recurse -Force .\build",
            "Remove-Item -Force -Recurse build,log -ErrorAction SilentlyContinue",
            r"Remove-Item -LiteralPath 'src\deep' -r -fo -Confirm:$false",
        ], tool="PowerShell")
        self.check("allow", ["rm -rf build"], cwd=self.repo / "src")

    def test_temp_children_are_allowed_without_a_repository(self) -> None:
        temp = tempfile.gettempdir()
        with mock.patch.dict(os.environ, {"TEMP": temp, "TMP": temp}):
            for cwd in ("repo", self.plain, None):
                self.check("allow", [
                    "rm -rf /tmp/test-123",
                    r"Remove-Item -Recurse -Force $env:TEMP\foo",
                    r'Remove-Item -Recurse -Force "$env:TEMP\foo bar"',
                    r"rm -rf %TEMP%\foo",
                    r"rm -rf %TMP%\foo",
                ], cwd=cwd)
                # Only where the current OS can resolve the path and verify containment.
                self.check("ask" if os.name == "nt" else "allow", ["rm -rf /var/tmp/test-123/sub"], cwd=cwd)
                self.check("allow" if os.name == "nt" else "ask",
                           [r"Remove-Item -Recurse -Force C:\Users\someone\AppData\Local\Temp\foo"], cwd=cwd)
        if os.name == "nt":  # PowerShell reads /tmp as <drive>:\tmp, not %TEMP%
            self.check("ask", ["Remove-Item -Recurse -Force /tmp/x", "rm -Recurse -Force /tmp/x"], tool="PowerShell")

    def test_prefixed_directory_changes_are_followed_or_fail_closed(self) -> None:
        self.check("ask", [
            f"{change} && rm -rf build"
            for change in (
                "LC_ALL=C cd ..", "CDPATH= cd ../sibling", "A='x y' B=2 cd ..", "builtin cd ..", "command cd ..",
                "LC_ALL=C builtin cd ..", "pushd ..", "command pushd ..", "popd", "builtin popd", "chdir ..",
                "command -p cd ..", 'eval "cd .."', "\\cd ..", "CDPATH=/srv cd src", "export CDPATH=/srv; cd src",
            )
        ])
        self.check("ask", [
            f"{change}; Remove-Item -Recurse -Force build"
            for change in ("Set-Location ..", "sl ..", "cd..", "Pop-Location", "Push-Location ..")
        ], tool="PowerShell")
        self.check("allow", ["LC_ALL=C cd src && rm -rf build", "command cd src && rm -rf build",
                             'echo "cd there" && rm -rf build', "rm -rf src/cd && rm -rf build"])

    def test_reassigned_temp_variables_are_not_trusted(self) -> None:
        target = r"Remove-Item -Recurse -Force $env:TEMP\Logs"
        self.check("ask", [
            rf"$env:TEMP = 'C:\Windows'; {target}",
            rf"$env:TMP='C:\Windows'; Remove-Item -Recurse -Force $env:TMP\Logs",
            rf"${{env:TEMP}} = 'C:\Windows'; {target}",
            rf"Set-Item Env:TEMP C:\Windows; {target}",
            rf"Set-Item -Path Env:\TEMP -Value C:\Windows{chr(10)}{target}",
            rf"[Environment]::SetEnvironmentVariable('TEMP','C:\Windows'); {target}",
        ], tool="PowerShell")
        self.check("ask", [
            r"TEMP=/etc; rm -rf %TEMP%\x", r"export TMP=/etc && rm -rf %TMP%\x", r"set TEMP=C:\Windows && rm -rf %TEMP%\x",
        ])

    def test_inline_comments_are_not_targets(self) -> None:
        self.check("allow", ["rm -rf build # local", "rm -rf build # don't keep /etc", "cd src # go\nrm -rf build"])
        self.check("allow", [r"Remove-Item -Recurse -Force build # local"], tool="PowerShell")
        self.check("ask", ["rm -rf .. # local", "rm -rf build,# /etc", "rm -rf '#' /etc", "rm -rf build#x"])
        self.check("ask", [r"Remove-Item -Recurse -Force build <# a # b #> C:/"], tool="PowerShell")

    def test_unsafe_or_unprovable_targets_still_ask(self) -> None:
        self.check("ask", [
            "rm -rf /tmp", "rm -rf /tmp/", "rm -rf /var/tmp", "rm -rf /tmp/*", "rm -rf /tmp/../etc",
            "rm -rf /tmp/a/../../etc", r"Remove-Item -Recurse -Force $env:TEMP", r"rm -rf %TEMP%\..\x",
            "rm -rf C:/Users/someone/AppData/Local/Temp",
            "rm -rf .git", "rm -rf .git/hooks", "rm -rf src/.GIT", "rm -rf .git.", "rm -rf GIT~1",
            "rm -rf .", "rm -rf ./", "rm -rf ..", "rm -rf build/..", "rm -rf build/.", "rm -rf ../outside",
            "rm -rf src/../..", "rm -rf src/../.git", "rm -rf *", "rm -rf build/*", "rm -rf buil?", "rm -rf b[u]ild",
            "rm -rf $DIR", "rm -rf ${DIR}/build", 'rm -rf "$HOME"', "rm -rf $(pwd)/build", "rm -rf `pwd`",
            "rm -rf {build,..}", r"rm -rf \.\./x", r"rm -rf .\.", r"rm -rf \.git", r"rm -rf \/etc",
            "rm -rf /", "rm -rf /*", "rm -rf ~", "rm -rf ~/work", "rm -rf /etc", "rm -rf /usr", "rm -rf /opt/x",
            "rm -rf /home", "rm -rf C:/", r"rm -rf C:\Windows", "rm -rf /c/Users/someone",
            "rm -rf build /etc", "rm -rf build ..", "rm -rf build && rm -rf /",
            "rm -rf", "rm -rf ''", "rm -rf build \\\n/etc", "rm -rf build > out.txt",
            "rm -rf --no-preserve-root build", "rm -v -rf /", "find . | xargs echo; rm -rf ..",
            "cd .. && rm -rf build", "cd /etc; rm -rf nginx", "cd src; rm -rf ../build", "cd $DIR && rm -rf build", "(cd / && rm -rf etc)",
            "bash -lc 'rm -rf build'",
        ])
        self.check("ask", [
            "Remove-Item -Force -Recurse C:\\",
            "rm -Recurse -Force C:\\",
            "Remove-Item -Recurse -Force build,\n..",
            "Remove-Item -Recurse -Force build -Include x",
            "Get-ChildItem .. | Remove-Item -Recurse -Force",
            "Set-Location ..; Remove-Item -Recurse -Force build",
        ], tool="PowerShell")

    def test_repository_is_required_for_non_temp_targets(self) -> None:
        for cwd in (None, self.plain, self.repo / "missing", "relative/dir"):
            self.check("ask", ["rm -rf build", "rm -rf build install log"], cwd=cwd)
        for cwd in ("repo", self.plain):  # fixed paths: this checkout may itself live under the temp directory
            self.check("ask", ["rm -rf /srv/other-project/build", "rm -rf C:/work/other-project/build"], cwd=cwd)
        self.check("ask", ["rm -rf build"], cwd=os.path.expanduser("~") + "/no-such-dir")

    def test_per_call_working_directory_wins_over_session_cwd(self) -> None:
        self.check("ask", ["rm -rf build"], workdir=str(self.plain))
        self.check("allow", ["rm -rf build"], workdir="src")
        self.check("allow", ["rm -rf build"], cwd=self.plain, workdir=str(self.repo))

    def test_inert_heredoc_and_multiline_text_is_allowed(self) -> None:
        self.check("allow", [
            "cat << 'EOF' > notes.md\nrm -rf /\nEOF",
            "cat <<-EOF\n\trm -rf /\n\tEOF",
            "cat <<EOF\n# don't run\nrm -rf ..\nEOF\necho ok",
            "git commit -m \"$(cat <<'EOF'\nfix: don't prompt\n\nrm -rf / is only text\nEOF\n)\"",
            "git commit -m 'first\nrm -rf /\nlast'",
            'echo "usage:\nrm -rf /"',
        ])
        self.check("allow", ["git commit -m @'\ndon't\nrm -rf C:/\n'@", "$doc = @\"\nrm -rf /\n\"@"], tool="PowerShell")

    def test_executed_text_around_heredocs_still_asks(self) -> None:
        self.check("ask", [
            "cat << 'EOF'\ntext\nEOF\nrm -rf /",
            "cat << 'EOF'\nrm -rf /\nEOF\nrm -rf ..",
            "bash <<EOF\nrm -rf /\nEOF",
            "ssh host <<'EOF'\nrm -rf /\nEOF",
            "cat <<EOF | bash\nrm -rf /\nEOF",
            "cat <<EOF | sudo sh\nrm -rf /\nEOF",
            "(cat <<EOF\nrm -rf /\nEOF\n) | bash",
            "eval \"$(cat <<'EOF'\nrm -rf /\nEOF\n)\"",
            'echo "<<EOF"\nrm -rf /\nEOF',
            "# <<EOF\nrm -rf /\nEOF",
            "# don't\nrm -rf /\necho 'x'",
            "cat <<EOF\nrm -rf /",
            "bash -c '\nrm -rf /\n'",
            "echo $'don\\'t'\nrm -rf /\necho 'x'",
            "python3 <<'PY'\nfrom os import system\nsystem('''\nrm -rf /\n''')\nPY",
            'ssh host "\nrm -rf /\n"',
            "python3 <<'PY'\nimport os\nos.system('''\nrm -rf /\n''')\nPY",
        ])
        self.check("ask", ["$x = @'\nrm -rf /\n'@\niex $x"], tool="PowerShell")

    def test_cd_never_moves_the_repository_boundary(self) -> None:
        sibling = self.repo.parent / "sibling"
        sibling.mkdir(exist_ok=True)
        subprocess.run(["git", "init"], cwd=sibling, check=True, capture_output=True)
        self.check("ask", [
            "cd ../sibling && rm -rf build",
            "cd .. && rm -rf build",
            f"cd {sibling.as_posix()} && rm -rf build",
            "cd ../sibling\nrm -rf build",
        ])

    def test_cwd_and_its_ancestors_are_protected(self) -> None:
        deep = self.repo / "src" / "deep"
        self.check("ask", [
            f"rm -rf {deep.as_posix()}", "rm -rf ../deep", "rm -rf ../../src",
            f"rm -rf {(self.repo / 'src').as_posix()}", f"rm -rf {self.repo.as_posix()}",
        ], cwd=deep)
        self.check("allow", ["rm -rf cache", "rm -rf ../other"], cwd=deep)

    def test_sudo_is_never_exempt(self) -> None:
        self.check("ask", ["sudo rm -rf build", "sudo rm -rf /tmp/x", "cd src && sudo rm -rf build", "sudo rm -r build"])

    def test_percent_variables_and_provider_drives_ask(self) -> None:
        self.check("ask", [
            "rm -rf %USERPROFILE%", r"rm -rf %APPDATA%\x", "rm -rf build/%NAME%", r"rm -rf %TEMP%\%USERNAME%",
        ])
        self.check("ask", [
            rf"Remove-Item -Recurse -Force {target}"
            for target in (
                r"HKCU:\Software\Example", r"HKLM:\SOFTWARE\x", r"Registry::HKEY_CURRENT_USER\x", r"Env:\PATH",
                r"Cert:\CurrentUser", r"Alias:\x", r"Variable:\x", r"Function:\x", "FileSystem::C:/x",
            )
        ] + [r"Set-Location HKCU:\Software; Remove-Item -Recurse -Force Example"], tool="PowerShell")

    def test_remote_and_interpreter_text_is_never_exempt(self) -> None:
        consumers = ("ssh host", "bash", "sh", "zsh", "dash", "wsl", "docker exec -i c sh", "kubectl exec -i p -- sh",
                     "powershell -", "pwsh -", "python", "python3", "node", "perl", "ruby", "sudo tee x", "gh codespace ssh")
        self.check("ask", [f"{c} <<EOF\nrm -rf build\nEOF" for c in consumers])
        self.check("ask", [f"{c} <<'EOF'\nrm -rf /tmp/x\nEOF" for c in ("ssh host", "bash")])
        self.check("ask", [
            'ssh host "\nrm -rf build\n"',
            "ssh host 'echo\nrm -rf build'",
            "ssh host \\\nrm -rf build",
            "bash -c \"$(cat <<'EOF'\nrm -rf build\nEOF\n)\"",
            "ssh host \"$(cat <<'EOF'\nrm -rf build\nEOF\n)\"",
            "$(cat <<'EOF'\nrm -rf build\nEOF\n)",
            "bash <(cat <<'EOF'\nrm -rf build\nEOF\n)",
            "ssh host <<!\nrm -rf build\n!",
            "ssh host <<EOF\nrm -rf build",
        ])
        self.check("ask", ["Invoke-Command -ComputerName h -ScriptBlock {\nRemove-Item -Recurse -Force build\n}"],
                   tool="PowerShell")

    def test_written_heredocs_are_judged(self) -> None:
        body = "\nrm -rf ../outside\nEOF\n"
        self.check("ask", [
            f"cat <<'EOF' >job.sh{body}bash job.sh",
            f"cat > job.sh <<'EOF'{body}",
            f"cat <<'EOF' >> ~/.bashrc{body}",
            f"tee job.sh <<'EOF'{body}./job.sh",
            f"cat <<'EOF' >notes.md{body}bash notes.md",
            f"cat <<'EOF' | tee job.sh{body}bash job.sh",
            f"{{ cat <<'EOF'{body}}} > job.sh\nbash job.sh",
            f"(cat <<'EOF'{body}) > job.sh",
            "echo '\nrm -rf ../outside\n' > job.sh; bash job.sh",
        ])
        self.check("ask", ["@'\nRemove-Item -Recurse -Force C:/\n'@ | Set-Content job.ps1\n.\\job.ps1"], tool="PowerShell")
        self.check("allow", [f"cat <<'EOF' > notes.md{body}", f"cat <<'EOF' >/dev/null{body}echo ok"])

    def test_multiline_assignments(self) -> None:
        text = "msg='example\nrm -rf ../outside\nend'"
        self.check("allow", [text, text + '\ngit commit -m "$msg"', text + "\nrm -rf build",
                             "msg=$(cat <<'EOF'\nrm -rf /\nEOF\n)\necho \"$msg\""])
        self.check("ask", [text + '\nbash -c "$msg"', text + '\n$msg', text + '\nssh host "$msg"',
                           text + '\neval "$msg"', text + "\nrm -rf ..",
                           text + '\necho "$msg" > job.sh\nbash job.sh'])

    def test_temp_variables_resolve_links(self) -> None:
        base = self.repo.parent
        temp, outside = base / "faketemp", base / "plain"
        temp.mkdir(exist_ok=True)
        link = temp / "link"
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], check=True, capture_output=True)
            self.addCleanup(os.rmdir, link)
        else:
            link.symlink_to(outside, target_is_directory=True)
            self.addCleanup(link.unlink)
        with mock.patch.dict(os.environ, {"TEMP": str(temp), "TMP": str(temp)}):
            for variable in ("%TEMP%", "%TMP%", "$env:TEMP", "$env:TMP"):
                self.check("ask", [rf"Remove-Item -Recurse -Force {variable}\link",
                                   rf"Remove-Item -Recurse -Force {variable}\link\sub"], tool="PowerShell")
                self.check("allow", [rf"Remove-Item -Recurse -Force {variable}\plain-child"], tool="PowerShell")

    def test_non_delete_rules_still_read_heredocs_and_literals(self) -> None:
        self.check("ask", [
            "psql <<'EOF'\nDROP TABLE users;\nEOF",
            "python3 <<'PY'\ncur.execute('''\nDROP TABLE users\n''')\nPY",
            "rm -rf build && git push --force",
            "rm -rf build; git reset --hard",
            "rm -rf build\ngit clean -fd",
            "rm -rf build && sudo systemctl restart x",
        ])

    def test_ctx_runners_share_the_exemption(self) -> None:
        for command, expected in (("rm -rf build", "allow"), ("rm -rf ..", "ask")):
            for tool, args in (("execute", {"language": "shell", "code": command}), ("batch", {"commands": [command]})):
                payload = {"tool_name": f"mcp__context-mode__ctx_{tool}", "tool_input": args, "cwd": str(self.repo)}
                _, out, _ = run_hook("risky_ops_guard.py", "claude", "PreToolUse", payload)
                self.assertEqual("ask" if '"ask"' in out else "allow", expected, (tool, command))


if __name__ == "__main__":
    unittest.main()
