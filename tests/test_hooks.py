import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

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
            {"toolCall": {"name": "run_command", "args": {"CommandLine": "rm -rf /"}}},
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


class TestRiskyOpsDeleteDenylist(unittest.TestCase):
    # Recursive-force deletes run unprompted unless a target (or sudo) is on the denylist.

    def verdict(self, command: str, tool: str = "Bash") -> str:
        payload = {"tool_name": tool, "tool_input": {"command": command}}
        rc, out, err = run_hook("risky_ops_guard.py", "claude", "PreToolUse", payload)
        self.assertEqual(rc, 0, err)
        return "ask" if '"ask"' in out else "allow"

    def check(self, expected: str, commands, **kwargs) -> None:
        for command in commands:
            with self.subTest(command=command, **kwargs):
                self.assertEqual(self.verdict(command, **kwargs), expected)

    def test_ordinary_deletes_are_allowed(self) -> None:
        self.check("allow", [
            "rm -rf .work",
            "rm -rf build install log",
            "rm -rf $R/p[0-9ab] $R/tmp*",
            "rm -rf /tmp/foo",
            "rm -rf /var/tmp/x/sub",
            "rm -rf /home/clabil/workspace/proj/.work",
            "rm -rf build # comment",
            "rm -rf $W/.work/review $W/build",
            "rm -rf ../outside",
            "cd .. && rm -rf build",
            "rm -rf /c/Users/someone/proj/build 2>/dev/null || true",
            r"rm -rf %TEMP%\foo",
            "bash -lc 'rm -rf build install log'",
        ])
        self.check("allow", [
            r'Remove-Item -Recurse -Force "$W\.work\tmp*"',
            r"Remove-Item -Recurse -Force $env:TEMP\foo",
            r"Remove-Item -Force -Recurse .\build,log -ErrorAction SilentlyContinue",
        ], tool="PowerShell")

    def test_text_and_non_recursive_force_are_not_deletes(self) -> None:
        self.check("allow", [
            "rm -r /etc", "rm -f /etc/x", "echo rm -rf /", "python3 -c \"print('rm -rf is dangerous')\"",
            'git commit -m "rm -rf / is only text"', "git rm -r --cached .", "rg 'rm -rf /' docs",
        ])

    def test_privilege_escalation_asks(self) -> None:
        self.check("ask", [
            "sudo rm -rf build", "sudo -u root rm -rf build", "cd src && sudo rm -rf build",
            "sudo bash -c 'rm -rf build'", "env sudo rm -rf build",
        ])

    def test_root_home_system_and_temp_roots_ask(self) -> None:
        self.check("ask", [
            "rm -rf /", "rm -rf /*", "rm -rf ~", "rm -rf ~/*", "rm -rf ~someone", "rm -rf $HOME",
            'rm -rf "${HOME}/"', "rm -rf $HOME/*", "rm -rf /etc", "rm -rf /etc/nginx", "rm -rf /usr/local/x",
            "rm -rf /var/log", "rm -rf /opt/x", "rm -rf /home", "rm -rf /home/clabil", "rm -rf /home/clabil/*",
            "rm -rf /Users/someone", "rm -rf /tmp", "rm -rf /tmp/*", "rm -rf /var/tmp", "rm -rf /tmp/../etc",
            "rm -rf build /etc", "rm --recursive --force /", "rm -v -rf -- /usr", "rm -rf /{etc,usr}", r"rm -rf \/etc",
            "rm -rf %USERPROFILE%", r"rm -rf C:\Users\leeh8", "rm -rf /c/Users/leeh8", "rm -rf /mnt/c/Windows",
            "rm -rf %TEMP%", r"rm -rf %TMP%\*", "rm -rf %SystemRoot%", "rm -rf %WINDIR%", "rm -rf %ProgramFiles%",
        ])
        self.check("ask", [
            rf"Remove-Item -Recurse -Force {target}"
            for target in (
                "C:\\", "C:/", r"C:\*", "D:\\ -ErrorAction SilentlyContinue", '"C:\\"', r"C:\Windows\Logs",
                r'"C:\Program Files (x86)\x"', r"C:\ProgramData\x", r"C:\Users", r"C:\Users\someone\*",
                "$env:USERPROFILE", "$env:TEMP", r"$env:TMP\*", r"build <# a # b #> C:/", "build,\n..",
            )
        ], tool="PowerShell")

    def test_provider_drives_ask(self) -> None:
        self.check("ask", [
            rf"Remove-Item -Recurse -Force {target}"
            for target in (
                r"HKCU:\Software\Example", "HKLM:\\", r"Registry::HKEY_CURRENT_USER\x", r"Env:\PATH",
                r"Cert:\CurrentUser", r"Alias:\x", r"Variable:\x", r"Function:\x",
            )
        ], tool="PowerShell")

    def test_whole_directory_and_bare_wildcard_wipes_ask(self) -> None:
        self.check("ask", [
            "rm -rf .", "rm -rf ./", "rm -rf ./*", "rm -rf ..", "rm -rf ../", "rm -rf ../*", "rm -rf build/..",
            "rm -rf *", "rm -rf .*", "rm -rf **", "rm -rf $R/*", "rm -rf foo/*", "rm -rf foo/.*", "rm -rf foo/**",
        ])

    def test_git_directory_asks(self) -> None:
        self.check("ask", [
            "rm -rf .git", "rm -rf ./.git", "rm -rf $W/.git", "rm -rf repo/.git/objects", "rm -rf src/.GIT",
            "rm -rf .git.", "rm -rf GIT~1", r"rm -rf \.git",
        ])

    def test_bare_variables_ask(self) -> None:
        self.check("ask", [
            "rm -rf $VAR", 'rm -rf "$VAR"', "rm -rf ${DIR}", 'rm -rf "${DIR}"/', "rm -rf $VAR*", "rm -rf $(pwd)",
            "rm -rf `pwd`", "rm -rf %FOO%",
        ])
        self.check("ask", ["Remove-Item -Recurse -Force $env:FOO"], tool="PowerShell")

    def test_nested_and_compound_commands_are_read(self) -> None:
        self.check("ask", [
            "bash -lc 'rm -rf /'", 'ssh host "cd x && rm -rf /"', "ssh host rm -rf /", 'eval "rm -rf /"',
            "if x; then rm -rf /; fi", "(cd / && rm -rf /etc)", 'echo "$(rm -rf /)"', 'bash <<< "rm -rf /"',
            "rm -rf build && rm -rf /", "rm -rf build \\\n/etc", "find . | xargs echo; rm -rf ..",
        ])

    def test_inert_heredoc_and_multiline_text_is_allowed(self) -> None:
        self.check("allow", [
            "cat << 'EOF' > notes.md\nrm -rf /\nEOF",
            "cat <<-EOF\n\trm -rf /\n\tEOF",
            "cat <<EOF\n# don't run\nrm -rf ..\nEOF\necho ok",
            "git commit -m \"$(cat <<'EOF'\nfix: don't prompt\n\nrm -rf / is only text\nEOF\n)\"",
            "git commit -m 'first\nrm -rf /\nlast'",
            'echo "usage:\nrm -rf /"',
            "msg='example\nrm -rf /\nend'",
        ])
        self.check("allow", ["git commit -m @'\ndon't\nrm -rf C:/\n'@", "$doc = @\"\nrm -rf /\n\"@"], tool="PowerShell")

    def test_executed_text_around_heredocs_asks(self) -> None:
        self.check("ask", [
            "cat << 'EOF'\ntext\nEOF\nrm -rf /",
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
            "python3 <<'PY'\nimport os\nos.system('''\nrm -rf /\n''')\nPY",
            'ssh host "\nrm -rf /\n"',
            "cat <<'EOF' >job.sh\nrm -rf /etc\nEOF\nbash job.sh",
            "cat > job.sh <<'EOF'\nrm -rf /etc\nEOF\n",
            "echo '\nrm -rf /etc\n' > job.sh; bash job.sh",
        ])
        self.check("ask", [
            "$x = @'\nrm -rf /\n'@\niex $x",
            "@'\nRemove-Item -Recurse -Force C:/\n'@ | Set-Content job.ps1\n.\\job.ps1",
            "Invoke-Command -ComputerName h -ScriptBlock {\nRemove-Item -Recurse -Force C:/\n}",
        ], tool="PowerShell")

    def test_non_delete_rules_still_read_heredocs_and_literals(self) -> None:
        self.check("ask", [
            "psql <<'EOF'\nDROP TABLE users;\nEOF",
            "python3 <<'PY'\ncur.execute('''\nDROP TABLE users\n''')\nPY",
            "rm -rf build && git push --force",
            "rm -rf build; git reset --hard",
            "rm -rf build\ngit clean -fd",
            "rm -rf build && sudo systemctl restart x",
        ])

    def test_powershell_colon_and_grouped_path_arguments_ask(self) -> None:
        self.check("ask", [
            rf"Remove-Item -Recurse -Force {target}"
            for target in (
                r"-Path:C:\Windows", r'-LiteralPath:"C:\Windows"', "-Path:C:\\ -ErrorAction SilentlyContinue",
                "($env:USERPROFILE)", '@(".git")', r"@('build','C:\Windows')", r"-Path @('build', 'C:\Windows')",
                "-Path:@('.git')", "@(\n'build',\n'.git'\n)", "(Join-Path $root build)", "([IO.Path]::GetTempPath())",
            )
        ] + [r"Remove-Item -Recurse:$true -Force:$true -Path:C:\Windows"], tool="PowerShell")
        self.check("allow", [
            r"Remove-Item -Recurse:$true -Force:$true -Path:.\build",
            r"Remove-Item -Recurse -Force @('build', 'my-dir')",
        ], tool="PowerShell")

    def test_leading_redirections_ask(self) -> None:
        self.check("ask", [
            f"{prefix} rm -rf /etc"
            for prefix in (">out", ">> out", "2>&1", "< in", "&>log", ">|out", ">out sudo")
        ])
        self.check("allow", [">out rm -rf build"])

    def test_unquoted_expansions_in_heredocs_ask(self) -> None:
        self.check("ask", [
            "cat <<EOF\n$(rm -rf /etc)\nEOF",
            "cat <<-EOF > notes.md\n\ttext `rm -rf /etc`\n\tEOF",
        ])
        self.check("ask", ['$x = @"\n$(Remove-Item -Recurse -Force C:/)\n"@'], tool="PowerShell")
        self.check("allow", [
            "cat <<'EOF'\n$(rm -rf /etc)\nEOF",
            'cat <<"EOF"\n`rm -rf /etc`\nEOF',
            "cat <<\\EOF\n$(rm -rf /etc)\nEOF",
            "cat <<EOF\n\\$(rm -rf /etc)\nEOF",
        ])

    def test_double_colon_is_a_provider_only_as_a_prefix(self) -> None:
        self.check("allow", ["rm -rf ./build/cache::v1", "rm -rf build/a::b"])
        self.check("ask", [
            rf"Remove-Item -Recurse -Force {target}"
            for target in ("FileSystem::C:/x", r"Microsoft.PowerShell.Core\FileSystem::C:\x")
        ], tool="PowerShell")

    def test_attached_option_values_and_flag_clusters(self) -> None:
        self.check("ask", [
            "Remove-Item -Recurse -Force -ErrorAction:Stop .git",
            r"Remove-Item -Recurse -Force -Exclude:x C:\Windows",
        ], tool="PowerShell")
        self.check("ask", [f"rm {flags} .git" for flags in ("-rfx", "-vrf", "-frx", "-Rxf", "-rx -fx")])
        self.check("allow", ["rm -rfx build", "rm -rx .git"])
        self.check("allow", ["rm -Force -ErrorAction:Stop .git", "rm -Force -Filter x .git"], tool="PowerShell")

    def test_ctx_runners_are_covered(self) -> None:
        for command, expected in (("rm -rf build", "allow"), ("rm -rf ..", "ask")):
            for tool, args in (("execute", {"language": "shell", "code": command}), ("batch", {"commands": [command]})):
                payload = {"tool_name": f"mcp__context-mode__ctx_{tool}", "tool_input": args}
                _, out, _ = run_hook("risky_ops_guard.py", "claude", "PreToolUse", payload)
                self.assertEqual("ask" if '"ask"' in out else "allow", expected, (tool, command))


if __name__ == "__main__":
    unittest.main()
