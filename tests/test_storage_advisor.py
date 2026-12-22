import json
import os
import pathlib
import subprocess
import sys
import tempfile
import types
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
HOOKS_DIR = REPO_ROOT / "hooks" / "core"
sys.path.insert(0, str(HOOKS_DIR))

import storage_advisor as sa  # noqa: E402

WINDOWS = sys.platform == "win32"
GB = 1024**3


def usage(free_gb: float):
    return lambda _path: types.SimpleNamespace(free=int(free_gb * GB), total=500 * GB, used=0)


class AdvisorCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(self._tmp.name)
        self.home = self.tmp / "home"
        (self.home / ".agent-harness").mkdir(parents=True)
        self.cwd = self.tmp / "work"
        self.cwd.mkdir()
        self.bulk = self.tmp / "bulk"
        self.bulk.mkdir()
        self.write_config({"bulk_root": str(self.bulk)})  # a configured, connected machine; tests override as needed

    def write_config(self, cfg) -> None:
        text = cfg if isinstance(cfg, str) else json.dumps(cfg)
        (self.home / ".agent-harness" / "storage.json").write_text(text, encoding="utf-8")

    def advise(self, cmd: str, free_gb: float = 200, cwd=None) -> list[str]:
        return sa.advise(cmd, str(cwd or self.cwd), self.home, windows=WINDOWS, disk_usage=usage(free_gb))

    def joined(self, cmd: str, **kw) -> str:
        return "\n".join(self.advise(cmd, **kw))


class TestClassification(AdvisorCase):
    def test_non_target_commands_pass_silently_even_when_disk_is_full(self) -> None:
        for cmd in ("ls -la", "git status", "docker ps", "docker images", "docker compose logs", "ros2 topic list", "echo docker run", ""):
            self.assertEqual(self.advise(cmd, free_gb=1), [], cmd)

    def test_target_commands_are_recognised(self) -> None:
        for cmd in (
            "docker run --rm ubuntu", "docker container run ubuntu", "docker -H tcp://x run ubuntu",
            "docker build .", "docker buildx build .", "docker image build .", "docker compose up -d",
            "docker compose -f a.yml build", "docker-compose up", "sudo docker run ubuntu", "FOO=1 docker run ubuntu",
            "cd x && ros2 bag record -a", "wsl -d Ubuntu -- bash -lc \"docker run ubuntu\"", "C:\\tools\\docker.exe run ubuntu",
            "sudo -E docker run ubuntu", "sudo -u root -E docker build .", "sudo -- docker run ubuntu", "env -i FOO=1 docker run ubuntu",
            "docker buildx --builder mybuilder build --no-cache .", "docker buildx --builder=mine build .",
        ):
            self.assertTrue(self.advise(cmd, free_gb=1), cmd)  # low disk => at least the free-space warning

    def test_sudo_and_buildx_option_forms_reach_the_command_hints(self) -> None:
        (self.cwd / ".dockerignore").write_text("x\n", encoding="utf-8")
        self.assertIn("--rm", self.joined("sudo -E docker run ubuntu"))
        self.assertIn("--rm", self.joined("sudo -u root docker run ubuntu"))
        self.assertIn("--no-cache", self.joined("docker buildx --builder mybuilder build --no-cache ."))
        self.assertEqual(self.advise("sudo -E ls", free_gb=1), [])
        self.assertEqual(self.advise("sudo -u docker ls", free_gb=1), [])


class TestFreeSpace(AdvisorCase):
    def test_low_free_space_warns(self) -> None:
        out = self.joined("docker build .", free_gb=5)
        self.assertIn("여유 공간", out)
        self.assertIn("5.0GB", out)
        self.assertIn("20GB", out)

    def test_enough_free_space_has_no_space_warning(self) -> None:
        self.assertNotIn("여유 공간", self.joined("docker compose up", free_gb=100))

    def test_min_free_gb_is_configurable(self) -> None:
        self.write_config({"min_free_gb": 50})
        self.assertIn("50GB", self.joined("docker compose up", free_gb=30))
        self.write_config({"min_free_gb": 10})
        self.assertNotIn("여유 공간", self.joined("docker compose up", free_gb=30))

    def test_invalid_min_free_gb_falls_back_to_default(self) -> None:
        for bad in ("lots", -5, 0, True, None):
            self.write_config({"min_free_gb": bad})
            self.assertIn("20GB", self.joined("docker compose up", free_gb=1), repr(bad))

    def test_wsl_also_checks_the_windows_c_drive(self) -> None:
        free = {"/": 200, "/mnt/c": 1}
        usage_by_path = lambda p: types.SimpleNamespace(free=int(free.get(p, 500) * GB))  # noqa: E731
        out = sa.advise("docker compose up", str(self.cwd), self.home, windows=WINDOWS, anchors=["/", "/mnt/c"], disk_usage=usage_by_path)
        self.assertEqual(len(out), 1)
        self.assertIn("/mnt/c", out[0])
        self.assertIn("1.0GB", out[0])
        free["/mnt/c"] = 100
        self.assertEqual(sa.advise("docker compose up", str(self.cwd), self.home, windows=WINDOWS, anchors=["/", "/mnt/c"], disk_usage=usage_by_path), [])

    def test_each_low_anchor_is_reported_and_unreadable_anchor_is_skipped(self) -> None:
        def fake(path):
            if path == "/mnt/c":
                raise OSError("gone")
            return types.SimpleNamespace(free=GB if path in ("/", "/data") else 500 * GB)

        out = sa.advise("docker compose up", str(self.cwd), self.home, windows=WINDOWS, anchors=["/", "/mnt/c", "/data"], disk_usage=fake)
        self.assertEqual([("(/)" in n, "(/data)" in n) for n in out], [(True, False), (False, True)])

    def test_system_anchors_adds_mnt_c_only_when_present_outside_windows(self) -> None:
        from unittest import mock

        with mock.patch.object(sa, "is_dir", lambda p: p == "/mnt/c"):
            self.assertEqual(sa.system_anchors(False), ["/", "/mnt/c"])
        with mock.patch.object(sa, "is_dir", lambda p: False):
            self.assertEqual(sa.system_anchors(False), ["/"])
        self.assertEqual(len(sa.system_anchors(True)), 1)

    def test_disk_usage_error_is_ignored(self) -> None:
        def boom(_path):
            raise OSError("no such drive")

        self.assertEqual(sa.advise("docker compose up", str(self.cwd), self.home, windows=WINDOWS, disk_usage=boom), [])


class TestBulkRoot(AdvisorCase):
    def test_missing_bulk_root_warns_about_disconnected_drive(self) -> None:
        gone = self.tmp / "detached-drive" / "bulk"
        self.write_config({"bulk_root": str(gone)})
        out = self.joined("docker compose up")
        self.assertIn("bulk_root", out)
        self.assertIn("접근할 수 없습니다", out)
        self.assertIn(str(gone), out)
        self.assertFalse(gone.exists())  # the hook never creates the root

    def test_mounted_bulk_root_gives_no_warning(self) -> None:
        self.assertEqual(self.advise("docker compose up"), [])

    def test_no_config_gives_setup_notice_but_no_bulk_root_warning(self) -> None:
        (self.home / ".agent-harness" / "storage.json").unlink()
        out = self.joined("docker compose up")
        self.assertIn("storage.json`이 아직 설정되지 않았습니다", out)
        self.assertIn("임의로 선택하지 마세요", out)
        self.assertNotIn("접근할 수 없습니다", out)

    def test_bulk_root_object_picks_host_specific_entry(self) -> None:
        cfg = {"bulk_root": {"windows": "D:\\agent-bulk", "wsl": "/mnt/d/agent-bulk"}}
        self.assertEqual(sa.resolve_bulk_root(cfg, True), "D:\\agent-bulk")
        self.assertEqual(sa.resolve_bulk_root(cfg, False), "/mnt/d/agent-bulk")

    def test_path_translation_between_windows_and_wsl(self) -> None:
        self.assertEqual(sa.host_path("D:\\agent-bulk\\x", False), "/mnt/d/agent-bulk/x")
        self.assertEqual(sa.host_path("/mnt/d/agent-bulk/x", True), "D:\\agent-bulk\\x")
        self.assertEqual(sa.host_path("/mnt/d", True), "D:\\")
        self.assertEqual(sa.host_path("/data/bulk", False), "/data/bulk")
        self.assertEqual(sa.resolve_bulk_root({"bulk_root": "D:\\agent-bulk"}, False), "/mnt/d/agent-bulk")

    def test_unusable_bulk_root_values_are_ignored(self) -> None:
        for bad in (None, 5, "", "   ", [], {}):
            self.assertIsNone(sa.resolve_bulk_root({"bulk_root": bad}, WINDOWS), repr(bad))


class TestDockerHints(AdvisorCase):
    def test_run_without_rm_hints_and_with_rm_does_not(self) -> None:
        self.assertIn("--rm", self.joined("docker run -it ubuntu bash"))
        self.assertEqual(self.advise("docker run --rm -it ubuntu bash"), [])

    def test_rm_and_restart_inside_the_container_command_do_not_count(self) -> None:
        for cmd in ("docker run ubuntu tool --rm", "docker run ubuntu tool --restart", "docker run ubuntu tool --restart=always",
                    "docker run -it ubuntu bash -c 'x' --rm", "docker compose run app tool --rm", "docker compose run app tool --restart",
                    "docker container run --name n ubuntu tool --rm"):
            self.assertIn("--rm", self.joined(cmd), cmd)

    def test_rm_and_restart_before_the_image_still_count(self) -> None:
        for cmd in ("docker run --rm ubuntu tool", "docker run -it --rm -v /a:/b ubuntu tool", "docker run -d --restart always nginx",
                    "docker run --restart=unless-stopped -d nginx", "docker compose run --rm app tool",
                    "docker compose run -e A=1 --rm app tool"):
            self.assertEqual(self.advise(cmd), [], cmd)

    def test_long_lived_service_with_restart_policy_is_not_nagged(self) -> None:
        self.assertEqual(self.advise("docker run -d --restart unless-stopped nginx"), [])

    def test_no_cache_hints_for_build_buildx_and_compose(self) -> None:
        (self.cwd / ".dockerignore").write_text("build/\n", encoding="utf-8")
        for cmd in ("docker build --no-cache .", "docker buildx build --no-cache -t a .", "docker compose build --no-cache"):
            self.assertIn("--no-cache", self.joined(cmd), cmd)
        self.assertNotIn("--no-cache", self.joined("docker build ."))

    def test_no_cache_filter_is_not_mistaken_for_no_cache(self) -> None:
        (self.cwd / ".dockerignore").write_text("x\n", encoding="utf-8")
        self.assertEqual(self.advise("docker buildx build --no-cache-filter stage1 ."), [])

    def test_missing_dockerignore_hints_and_present_does_not(self) -> None:
        self.assertIn(".dockerignore", self.joined("docker build -t a ."))
        (self.cwd / ".dockerignore").write_text("build/\n", encoding="utf-8")
        self.assertEqual(self.advise("docker build -t a ."), [])

    def test_dockerignore_is_looked_up_in_the_given_context_dir(self) -> None:
        ctx = self.cwd / "app"
        ctx.mkdir()
        self.assertIn(".dockerignore", self.joined("docker build -f app/Dockerfile app"))
        (ctx / ".dockerignore").write_text("x\n", encoding="utf-8")
        self.assertEqual(self.advise("docker build -f app/Dockerfile app"), [])

    def test_dockerfile_specific_ignore_file_counts(self) -> None:
        (self.cwd / "Dockerfile.dev.dockerignore").write_text("x\n", encoding="utf-8")
        self.assertEqual(self.advise("docker build -f Dockerfile.dev ."), [])

    def test_non_directory_or_url_context_is_skipped(self) -> None:
        self.assertEqual(self.advise("docker build https://example.com/repo.git"), [])
        self.assertEqual(self.advise("docker build -"), [])

    def test_hints_are_reported_once_for_chained_commands(self) -> None:
        notes = self.advise("docker run a && docker run b")
        self.assertEqual(sum("--rm" in n for n in notes), 1)


class TestRos2Bag(AdvisorCase):
    def test_record_outside_bulk_root_hints_and_inside_does_not(self) -> None:
        self.assertIn("sim_results", self.joined("ros2 bag record -a"))
        self.assertIn("sim_results", self.joined("ros2 bag record -a -o local_bag"))
        inside = self.bulk / "sim_results" / "run1"
        self.assertEqual(self.advise(f"ros2 bag record -a -o {inside}"), [])
        self.assertEqual(self.advise(f"ros2 bag record -a --output={inside}"), [])

    def test_record_without_config_gives_no_location_hint(self) -> None:
        (self.home / ".agent-harness" / "storage.json").unlink()
        out = self.joined("ros2 bag record -a")
        self.assertNotIn("밖입니다", out)  # no location hint without a resolvable sim_results path
        self.assertIn("아직 설정되지 않았습니다", out)

    def test_other_ros2_bag_subcommands_are_not_targets(self) -> None:
        self.assertEqual(self.advise("ros2 bag play x", free_gb=1), [])


class TestFailOpen(AdvisorCase):
    def test_missing_config_uses_defaults(self) -> None:
        self.assertIn("20GB", self.joined("docker compose up", free_gb=1))

    def test_corrupted_or_wrong_type_config_does_not_raise_and_keeps_defaults(self) -> None:
        for text in ("{not json", "[]", "42", '"str"', ""):
            self.write_config(text)
            out = self.joined("docker compose up", free_gb=1)
            self.assertIn("storage.json", out, text)
            self.assertIn("20GB", out, text)

    def test_wrong_typed_fields_do_not_raise(self) -> None:
        self.write_config({"bulk_root": 123, "min_free_gb": "x", "paths": "nope"})
        self.assertIn("20GB", self.joined("docker compose up", free_gb=1))


class TestNewLargeOutputCommands(AdvisorCase):
    def test_new_large_output_commands_are_detected(self) -> None:
        for cmd in (
            "docker pull ubuntu:22.04", "docker image pull ubuntu", "docker compose run app bash", "docker-compose run app",
            "colcon build --symlink-install", "colcon --log-base /tmp/l build", "ffmpeg -i in.mp4 out.mp4",
            "pip install numpy", "pip3 install -r requirements.txt", "python -m pip install torch", "python3 -m pip install x",
            "uv pip install torch", "conda install numpy", "mamba install -y cuda", "bash -lc \"pip install x\"", "sudo pip install x",
        ):
            self.assertTrue(self.advise(cmd, free_gb=1), cmd)

    def test_small_or_read_only_commands_are_not_flagged(self) -> None:
        for cmd in (
            "ls", "git status", "pip list", "pip --version", "pip freeze", "pip show numpy", "pip3 uninstall x", "uv pip list",
            "conda list", "conda activate base", "docker ps", "docker images", "docker image ls", "docker compose ps",
            "docker compose logs", "colcon test", "colcon list", "ffprobe a.mp4", "ffplay a.mp4", "python script.py",
            "python -m venv .venv", "python -m pytest", "echo pip install x", "cat requirements.txt | grep pip",
        ):
            self.assertEqual(self.advise(cmd, free_gb=1), [], cmd)

    def test_compose_run_without_rm_hints(self) -> None:
        self.assertIn("docker compose run", self.joined("docker compose run app bash"))
        self.assertEqual(self.advise("docker compose run --rm app bash"), [])
        self.assertEqual(self.advise("docker compose run -d --restart always app"), [])

    def test_new_commands_get_no_command_specific_hints_when_healthy(self) -> None:
        for cmd in ("docker pull ubuntu", "colcon build", "ffmpeg -i a b", "pip install x", "uv pip install x", "conda install x"):
            self.assertEqual(self.advise(cmd), [], cmd)


class TestHelpAndWrappers(AdvisorCase):
    def test_help_and_version_calls_are_not_large_output_work(self) -> None:
        for cmd in (
            "ffmpeg -version", "ffmpeg -h", "ffmpeg -help", "docker build --help", "docker run --help", "docker pull --help",
            "docker compose up --help", "pip install --help", "pip install -h", "pip3 install --version", "colcon build --help",
            "ros2 bag record --help", "conda install --help", "uv pip install --help", "python -m pip install -h",
            "docker buildx build --help",
        ):
            self.assertEqual(self.advise(cmd, free_gb=1), [], cmd)
            (self.home / ".agent-harness" / "storage.json").unlink()
            self.assertEqual(self.advise(cmd, free_gb=1), [], cmd)
            self.write_config({"bulk_root": str(self.bulk)})

    def test_docker_run_dash_h_is_a_hostname_not_help(self) -> None:
        self.assertIn("--rm", self.joined("docker run -h myhost ubuntu"))

    def test_wsl_launcher_forms_find_the_real_command(self) -> None:
        for cmd in (
            "wsl -d Ubuntu docker run ubuntu", "wsl.exe -e docker run ubuntu", "wsl --distribution Ubuntu -u root -- docker run x",
            "wsl.exe -- bash -lc \"docker run ubuntu\"", "wsl -d Ubuntu -- bash -c 'sudo docker run x'",
            "bash -lc \"pip install x\"", "sh -c 'ffmpeg -i a b'", "cmd /c docker run x", "cmd.exe /C pip install x",
            "powershell -NoProfile -Command \"docker run x\"", "pwsh -c 'colcon build'", "wsl -- wsl -- docker run x",
        ):
            self.assertTrue(self.advise(cmd, free_gb=1), cmd)

    def test_commands_that_only_mention_docker_inside_a_launcher_are_not_flagged(self) -> None:
        for cmd in (
            "wsl.exe -- bash -lc \"echo docker run x\"", "wsl -d Ubuntu -- bash -lc 'echo pip install x'",
            "bash -c \"echo docker build .\"", "sh -c 'cat docker-compose.yml'", "cmd /c echo docker run x",
            "powershell -Command \"Write-Output 'docker run x'\"", "bash script.sh docker run", "bash -lc \"ls && echo docker run x\"",
            "wsl -d Ubuntu", "wsl --list --verbose", "wsl -- ls /mnt/c",
        ):
            self.assertEqual(self.advise(cmd, free_gb=1), [], cmd)

    def test_chained_command_inside_a_launcher_is_still_found(self) -> None:
        self.assertIn("--rm", self.joined("bash -lc \"cd app && docker run ubuntu\""))


class TestDriveRelativePaths(AdvisorCase):
    def test_only_drive_plus_separator_or_unc_is_absolute(self) -> None:
        for raw in ("D:\\bags", "D:/bags", "d:\\", "C:/", "\\\\server\\share\\x", "/mnt/d/bags", "/var/x", "~/bags"):
            self.assertTrue(sa.is_absolute_setting(raw), raw)
        for raw in ("D:bags", "C:reports", "d:x\\y", "bags", "sub/dir", "sim_results", "D:"):
            self.assertFalse(sa.is_absolute_setting(raw), raw)

    def test_drive_relative_entries_are_unresolved_and_never_escape_bulk_root(self) -> None:
        cfg = {"paths": {"reports": "C:reports", "sim_results": "D:bags", "cache": "D:", "docker_outputs": "x"}}
        for bulk, windows in (("D:/bulk", True), ("/bulk", False)):
            paths = sa.resolve_paths(cfg, bulk, windows)
            for purpose in ("reports", "sim_results", "cache"):
                self.assertIsNone(paths[purpose], f"{purpose} via {bulk}")
            self.assertTrue(paths["docker_outputs"].startswith(bulk), paths["docker_outputs"])  # valid relative entry still resolves
            self.assertTrue(all(v is None or v.startswith(bulk) for v in paths.values()), paths)
            self.assertFalse(any(v and v.startswith(("C:reports", "D:bags", "D:")) and not v.startswith(bulk) for v in paths.values()))

    def test_drive_relative_entry_is_never_translated_to_a_wsl_path(self) -> None:
        paths = sa.resolve_paths({"paths": {"sim_results": "D:bags", "reports": "C:reports"}}, "/bulk", False)
        self.assertEqual((paths["sim_results"], paths["reports"]), (None, None))
        self.assertEqual(sa.host_path("D:bags", False), "D:bags")
        self.assertEqual(sa.host_path("D:\\bags", False), "/mnt/d/bags")

    def test_drive_relative_bulk_root_is_unresolved(self) -> None:
        for raw in ("D:bulk", "C:", {"windows": "D:bulk", "wsl": "/mnt/d/bulk"}):
            self.assertIsNone(sa.resolve_bulk_root({"bulk_root": raw}, True), repr(raw))
        self.assertEqual(sa.resolve_bulk_root({"bulk_root": {"windows": "D:bulk", "wsl": "/mnt/d/bulk"}}, False), "/mnt/d/bulk")

    def test_drive_relative_setting_is_reported_as_a_config_error_for_the_commands_that_use_it(self) -> None:
        self.write_config({"bulk_root": str(self.bulk), "paths": {"cache": "D:bags", "reports": "C:reports"}})
        out = self.joined("pip install x")
        self.assertIn("paths.cache", out)
        self.assertIn("`D:bags`", out)
        self.assertIn("드라이브 상대 경로", out)
        self.assertNotIn("paths.reports", out)  # not used by pip
        self.assertIn("paths.reports", self.joined("ffmpeg -i a b"))

    def test_drive_relative_entry_never_creates_a_storage_location_or_location_warning(self) -> None:
        self.write_config({"bulk_root": str(self.bulk), "paths": {"cache": "D:bags"}})
        out = self.advise("pip install x")
        self.assertEqual(len(out), 2, out)  # config error + "setup" notice for the unresolved cache; nothing about drives
        self.assertFalse(any("접근할 수 없습니다" in n or "여유 공간" in n for n in out))

    def test_drive_relative_bulk_root_is_a_config_error_not_a_storage_location(self) -> None:
        self.write_config({"bulk_root": "D:bulk"})
        out = self.joined("docker pull u")
        self.assertIn("bulk_root", out)
        self.assertIn("드라이브 상대 경로", out)
        self.assertNotIn("접근할 수 없습니다", out)

    def test_drive_relative_entry_without_bulk_root_is_unresolved(self) -> None:
        self.assertIsNone(sa.resolve_paths({"paths": {"sim_results": "D:bags"}}, None, False)["sim_results"])

    def test_drive_relative_marker_is_precise(self) -> None:
        for raw in ("C:reports", "d:x\\y", "D:", "z:bags"):
            self.assertTrue(sa.is_drive_relative(raw), raw)
        for raw in ("C:\\x", "D:/x", "bags", "sub/dir", "/mnt/d", "\\\\srv\\share", "1:x", "ab:x"):
            self.assertFalse(sa.is_drive_relative(raw), raw)


class TestSkillMatchesHook(unittest.TestCase):
    def setUp(self) -> None:
        self.text = (REPO_ROOT / "skills" / "storage-policy" / "SKILL.md").read_text(encoding="utf-8")

    def test_skill_documents_purpose_path_precedence_and_final_path_checks(self) -> None:
        for needle in ("최종 저장 경로", "`paths.<용도>`에 절대 경로가 있으면 그 경로", "그 경로가 항상 `bulk_root` 하위 경로보다 우선합니다"):
            self.assertIn(needle, self.text)

    def test_skill_hook_description_lists_every_kind_mapping(self) -> None:
        for needle in ("`sim_results`", "`docker_outputs` 또는 `cache`", "`reports` 또는 `sim_results`", "해석되지 않으면"):
            self.assertIn(needle, self.text)

    def test_kind_purposes_match_the_documented_mapping(self) -> None:
        self.assertEqual(sa.KIND_PURPOSES["ros2_bag"], ("sim_results",))
        self.assertEqual(set(sa.KIND_PURPOSES["docker_run"]), {"docker_outputs", "cache"})
        self.assertEqual(sa.KIND_PURPOSES["pkg_install"], ("cache",))
        self.assertEqual(sa.KIND_PURPOSES["colcon_build"], ())
        self.assertEqual(set(sa.KIND_PURPOSES["ffmpeg"]), {"reports", "sim_results"})


class TestParsingRegressions(AdvisorCase):
    def test_ffmpeg_listing_flags_are_not_large_output_work(self) -> None:
        for flag in ("-formats", "-muxers", "-demuxers", "-codecs", "-decoders", "-encoders", "-bsfs", "-protocols", "-filters",
                     "-pix_fmts", "-sample_fmts", "-layouts", "-colors", "-devices", "-sources", "-sinks", "-hwaccels",
                     "-buildconf", "-license", "-L"):
            self.assertEqual(self.advise(f"ffmpeg {flag}", free_gb=1), [], flag)
            self.assertEqual(self.advise(f"ffmpeg -hide_banner {flag}", free_gb=1), [], flag)

    def test_ffmpeg_with_an_input_is_still_work(self) -> None:
        for cmd in ("ffmpeg -i in.mp4 out.mp4", "ffmpeg -hide_banner -i in.mp4 -filter:v scale=1280:-1 out.mp4", "ffmpeg -i in.mp4 -codecs copy x"):
            self.assertTrue(self.advise(cmd, free_gb=1), cmd)

    def test_positional_argument_ends_shell_option_parsing(self) -> None:
        for cmd in ("bash script.sh -c \"docker run ubuntu\"", "sh run.sh -c 'pip install x'", "zsh ./go -lc \"docker pull u\""):
            self.assertEqual(self.advise(cmd, free_gb=1), [], cmd)

    def test_shell_options_before_c_still_reach_the_payload(self) -> None:
        for cmd in ("bash -c \"docker run ubuntu\"", "bash -x -lc \"docker run ubuntu\"", "bash --rcfile rc -c \"docker run ubuntu\"",
                    "sh -ec 'pip install x'", "bash -o pipefail -c \"docker pull u\""):
            self.assertTrue(self.advise(cmd, free_gb=1), cmd)

    def test_separators_inside_quotes_do_not_split_commands(self) -> None:
        for cmd in ("echo \"a && docker run ubuntu\"", "echo 'a; docker run ubuntu'", "echo \"x | docker run u\"",
                    "echo \"a || pip install x\"", "git commit -m \"fix & docker pull\"", "echo 'a\ndocker run u'"):
            self.assertEqual(self.advise(cmd, free_gb=1), [], cmd)

    def test_real_separators_still_split(self) -> None:
        for cmd in ("echo hi && docker run ubuntu", "echo \"q\" && docker run ubuntu", "ls; pip install x", "ls | docker run u",
                    "echo 'a;b' ; docker pull u", "echo hi\ndocker run ubuntu", "ls & docker run u", "false || docker run u"):
            self.assertTrue(self.advise(cmd, free_gb=1), cmd)

    def test_unbalanced_quote_falls_back_to_plain_splitting(self) -> None:
        self.assertTrue(self.advise("echo don't && docker run ubuntu", free_gb=1))

    def test_split_segments_unit(self) -> None:
        self.assertEqual([x.strip() for x in sa.split_segments('echo "a && b" && ls | wc')], ['echo "a && b"', "ls", "wc"])
        self.assertEqual([x.strip() for x in sa.split_segments("a || b && c ; d")], ["a", "b", "c", "d"])
        self.assertEqual([x.strip() for x in sa.split_segments("")], [""])

    def test_help_after_the_image_belongs_to_the_container(self) -> None:
        for cmd in ("docker run ubuntu tool --help", "docker run -v /a:/b ubuntu --help", "docker run --rm ubuntu bash -c 'x --help'",
                    "docker container run --name n ubuntu tool --help", "docker compose run app tool --help",
                    "docker compose run -e A=1 app --help", "docker compose run --rm app bash --help"):
            self.assertTrue(self.advise(cmd, free_gb=1), cmd)
        self.assertIn("--rm", self.joined("docker run ubuntu tool --help"))
        self.assertIn("docker compose run", self.joined("docker compose run app tool --help"))

    def test_help_before_the_image_is_still_help(self) -> None:
        for cmd in ("docker run --help", "docker run --rm --help", "docker run -e A=1 --help ubuntu", "docker run --name n --help",
                    "docker container run --help", "docker compose run --help", "docker compose run --rm --help",
                    "docker build . --help", "docker pull --help"):
            self.assertEqual(self.advise(cmd, free_gb=1), [], cmd)

    def test_docker_run_hostname_option_is_not_help(self) -> None:
        self.assertIn("--rm", self.joined("docker run -h myhost ubuntu"))


class TestOnlyTheNeededPathsAreChecked(AdvisorCase):
    def usage_by_root(self, table):
        def fn(path):
            for prefix, gb in table.items():
                if os.path.normcase(os.path.abspath(path)).startswith(os.path.normcase(os.path.abspath(prefix))):
                    return types.SimpleNamespace(free=int(gb * GB))
            return types.SimpleNamespace(free=500 * GB)

        return fn

    def advise_with(self, cmd, usage=None):
        return sa.advise(cmd, str(self.cwd), self.home, windows=WINDOWS, anchors=[], disk_usage=usage or (lambda p: types.SimpleNamespace(free=500 * GB)))

    def test_unreachable_bulk_root_is_ignored_by_commands_that_only_use_absolute_paths(self) -> None:
        bags, cache = self.tmp / "bags", self.tmp / "cache"
        bags.mkdir()
        cache.mkdir()
        gone = self.tmp / "detached" / "bulk"
        self.write_config({"bulk_root": str(gone), "paths": {"sim_results": str(bags), "cache": str(cache)}})
        self.assertEqual(self.advise_with(f"ros2 bag record -a -o {bags / 'r1'}"), [])
        self.assertEqual(self.advise_with("pip install x"), [])
        self.assertEqual(self.advise_with("uv pip install x"), [])
        out = "\n".join(self.advise_with("docker run --rm x"))  # docker_outputs is relative: it does need bulk_root
        self.assertIn("접근할 수 없습니다", out)
        self.assertIn(str(gone), out)

    def test_unreachable_bulk_root_still_warns_for_relative_purposes(self) -> None:
        gone = self.tmp / "detached" / "bulk"
        self.write_config({"bulk_root": str(gone)})
        for cmd in ("pip install x", "docker pull u", "ros2 bag record -a", "ffmpeg -i a b"):
            self.assertIn("접근할 수 없습니다", "\n".join(self.advise_with(cmd)), cmd)

    def test_unused_reports_path_is_not_checked_by_other_commands(self) -> None:
        from unittest import mock

        reports = self.tmp / "gone-drive" / "reports"
        self.write_config({"bulk_root": str(self.bulk), "paths": {"reports": str(reports)}})
        orig = sa.existing_ancestor
        with mock.patch.object(sa, "existing_ancestor", lambda path: None if "gone-drive" in path else orig(path)):
            for cmd in ("pip install x", "docker run --rm x", "docker pull u", f"ros2 bag record -a -o {self.bulk / 'sim_results' / 'r'}"):
                self.assertEqual(self.advise_with(cmd), [], cmd)
            out = "\n".join(self.advise_with("ffmpeg -i a b"))
        self.assertIn("paths.reports", out)
        self.assertIn("접근할 수 없습니다", out)

    def test_low_space_on_an_unused_purpose_device_is_not_reported(self) -> None:
        reports = self.tmp / "reports-drive"
        reports.mkdir()
        self.write_config({"bulk_root": str(self.bulk), "paths": {"reports": str(reports)}})
        usage = self.usage_by_root({str(reports): 1})
        self.assertEqual(self.advise_with("docker pull u", usage), [])
        self.assertEqual(self.advise_with("pip install x", usage), [])
        out = "\n".join(self.advise_with("ffmpeg -i a b", usage))
        self.assertIn("paths.reports", out)
        self.assertIn("1.0GB", out)

    def test_ffmpeg_checks_every_resolved_purpose_it_may_write_to(self) -> None:
        bags = self.tmp / "bags"
        bags.mkdir()
        self.write_config({"bulk_root": str(self.bulk), "paths": {"sim_results": str(bags)}})
        out = "\n".join(self.advise_with("ffmpeg -i a b", self.usage_by_root({str(bags): 1})))
        self.assertIn("paths.sim_results", out)

    def test_drive_relative_bulk_root_is_only_reported_when_a_used_purpose_needs_it(self) -> None:
        cache = self.tmp / "cache"
        cache.mkdir()
        self.write_config({"bulk_root": "D:bulk", "paths": {"cache": str(cache)}})
        self.assertEqual(self.advise_with("pip install x"), [])
        self.assertIn("bulk_root", "\n".join(self.advise_with("docker pull u")))

    def test_drive_relative_unused_purpose_is_not_reported(self) -> None:
        self.write_config({"bulk_root": str(self.bulk), "paths": {"reports": "C:reports"}})
        self.assertEqual(self.advise_with("pip install x"), [])
        self.assertIn("paths.reports", "\n".join(self.advise_with("ffmpeg -i a b")))


class TestColconBuild(AdvisorCase):
    def test_colcon_build_has_no_external_purpose(self) -> None:
        self.assertEqual(sa.KIND_PURPOSES["colcon_build"], ())

    def test_colcon_build_is_silent_without_external_storage_or_with_a_detached_one(self) -> None:
        (self.home / ".agent-harness" / "storage.json").unlink()
        self.assertEqual(self.advise("colcon build --symlink-install"), [])  # no setup notice
        self.write_config({"bulk_root": str(self.tmp / "detached" / "bulk")})
        self.assertEqual(self.advise("colcon build"), [])  # no detached-drive warning
        self.write_config("{broken")
        self.assertEqual(self.advise("colcon build"), [])  # nor a storage.json complaint
        self.write_config({"bulk_root": "D:bulk", "paths": {"cache": "C:cache"}})
        self.assertEqual(self.advise("colcon build"), [])

    def test_colcon_build_still_checks_system_drive_free_space(self) -> None:
        out = self.advise("colcon build", free_gb=3)
        self.assertEqual(len(out), 1)
        self.assertIn("시스템 드라이브", out[0])
        self.assertIn("3.0GB", out[0])
        self.assertIn("build/install/log", out[0])
        self.assertNotIn("bulk_root", out[0])

    def test_colcon_build_does_not_check_external_free_space(self) -> None:
        out = sa.advise("colcon build", str(self.cwd), self.home, windows=WINDOWS, anchors=[],
                        disk_usage=lambda p: types.SimpleNamespace(free=GB))
        self.assertEqual(out, [])

    def test_chained_colcon_and_docker_still_checks_the_docker_part(self) -> None:
        self.write_config({"bulk_root": str(self.tmp / "detached" / "bulk")})
        out = self.joined("colcon build && docker run --rm x")
        self.assertIn("접근할 수 없습니다", out)
        self.assertEqual(self.advise("colcon build && ls"), [])

    def test_colcon_help_and_other_verbs_stay_ignored(self) -> None:
        for cmd in ("colcon test", "colcon list", "colcon build --help"):
            self.assertEqual(self.advise(cmd, free_gb=1), [], cmd)


class TestDockerOwnFlagParsing(AdvisorCase):
    def test_rm_with_explicit_true_value_counts(self) -> None:
        for cmd in ("docker run --rm=true ubuntu", "docker run --rm=TRUE ubuntu", "docker run --rm=1 ubuntu", "docker run --rm=t ubuntu",
                    "docker compose run --rm=true app"):
            self.assertEqual(self.advise(cmd), [], cmd)

    def test_rm_false_or_garbage_does_not_count(self) -> None:
        for cmd in ("docker run --rm=false ubuntu", "docker run --rm=0 ubuntu", "docker run --rm= ubuntu", "docker run --rmx ubuntu"):
            self.assertIn("--rm", self.joined(cmd), cmd)

    def test_value_options_before_rm_do_not_hide_it(self) -> None:
        for cmd in (
            "docker run --memory-swap 2g --rm ubuntu", "docker run --memory 1g --memory-swap 2g --rm ubuntu",
            "docker run --cpus 2 --rm ubuntu", "docker run --shm-size 1g --rm img", "docker run --ulimit nofile=1024:2048 --rm img",
            "docker run --oom-score-adj 5 --rm img", "docker run --userns host --rm img", "docker run --pids-limit 100 --rm img",
            "docker run --health-cmd \"curl -f http://x\" --health-interval 5s --rm img", "docker run --cpu-shares 512 --rm img",
            "docker run --device-read-bps /dev/sda:1mb --rm img", "docker run --blkio-weight 300 --rm img", "docker run --isolation hyperv --rm img",
            "docker run --network-alias a --net-alias b --rm img", "docker run --memory-reservation 1g --rm img",
            "docker run --memory-swap=2g --rm ubuntu", "docker run -m 1g --rm ubuntu", "docker run -c 512 --rm ubuntu",
        ):
            self.assertEqual(self.advise(cmd), [], cmd)

    def test_clustered_short_flags_with_a_value(self) -> None:
        for cmd in ("docker run -itv /a:/b --rm ubuntu", "docker run -dp 80:80 --rm nginx", "docker run -itw /w --rm ubuntu", "docker run -it --rm ubuntu"):
            self.assertEqual(self.advise(cmd), [], cmd)

    def test_attached_short_option_value_does_not_swallow_the_image(self) -> None:
        # `-uapp` is `-u app`: the letters after the first value option are its value, not more flags (p is not -p)
        for cmd in ("docker run -uapp --rm ubuntu", "docker run -u app --rm ubuntu", "docker run -itv /a:/b --rm ubuntu",
                    "docker run -itv/a:/b --rm ubuntu", "docker run -uapp:1000 --rm ubuntu", "docker run -p80:80 --rm nginx",
                    "docker run -itu app --rm ubuntu", "docker run -itwork --rm ubuntu"):
            self.assertEqual(self.advise(cmd), [], cmd)

    def test_options_after_an_attached_value_image_belong_to_the_container(self) -> None:
        self.assertIn("--rm", self.joined("docker run -uapp ubuntu --rm"))
        self.assertIn("--rm", self.joined("docker run -u app ubuntu --rm"))
        self.assertIn("--rm", self.joined("docker run -itv /a:/b ubuntu --rm"))
        self.assertTrue(self.advise("docker run -uapp ubuntu --help", free_gb=1))
        self.assertTrue(self.advise("docker run -u app ubuntu --help", free_gb=1))
        self.assertTrue(self.advise("docker run -itv /a:/b ubuntu --help", free_gb=1))

    def test_help_before_the_image_with_attached_or_separate_values(self) -> None:
        for cmd in ("docker run -uapp --help", "docker run -u app --help ubuntu", "docker run -itv /a:/b --help"):
            self.assertEqual(self.advise(cmd, free_gb=1), [], cmd)

    def test_short_cluster_helper(self) -> None:
        values = {"u", "v", "p", "w"}
        for arg in ("-u", "-v", "-itv", "-dp", "-itu"):
            self.assertTrue(sa.short_cluster_wants_next(arg, values), arg)
        for arg in ("-uapp", "-p80:80", "-itv/a:/b", "-it", "-d", "--user", "--rm", "-", "-1", "-i1v"):
            self.assertFalse(sa.short_cluster_wants_next(arg, values), arg)
        self.assertEqual(sa.pre_command_args(["-uapp", "ubuntu", "--rm"], sa.RUN_VALUE_OPTS), ["-uapp"])
        self.assertEqual(sa.pre_command_args(["-u", "app", "ubuntu", "--rm"], sa.RUN_VALUE_OPTS), ["-u", "app"])
        self.assertEqual(sa.pre_command_args(["-itv", "/a:/b", "ubuntu"], sa.RUN_VALUE_OPTS), ["-itv", "/a:/b"])

    def test_rm_after_the_image_still_does_not_count(self) -> None:
        for cmd in ("docker run --memory-swap 2g ubuntu tool --rm", "docker run --memory-swap 2g ubuntu", "docker run --rm=false --memory-swap 2g ubuntu tool --rm=true"):
            self.assertIn("--rm", self.joined(cmd), cmd)

    def test_help_detection_uses_the_same_option_scan(self) -> None:
        self.assertEqual(self.advise("docker run --memory-swap 2g --help", free_gb=1), [])
        self.assertTrue(self.advise("docker run --memory-swap 2g ubuntu tool --help", free_gb=1))

    def test_compose_run_value_options(self) -> None:
        self.assertEqual(self.advise("docker compose run --env-from-file f.env -e A=1 --rm app"), [])
        self.assertIn("--rm", self.joined("docker compose run --env-from-file f.env app tool --rm"))

    def test_helpers(self) -> None:
        self.assertTrue(sa.is_true_flag("--rm", "--rm"))
        self.assertTrue(sa.is_true_flag("--rm=True", "--rm"))
        self.assertFalse(sa.is_true_flag("--rm=false", "--rm"))
        self.assertFalse(sa.is_true_flag("--rmx", "--rm"))
        self.assertEqual(sa.pre_command_args(["--memory-swap", "2g", "--rm", "img", "x"], sa.RUN_VALUE_OPTS), ["--memory-swap", "2g", "--rm"])
        self.assertEqual(sa.pre_command_args(["-itv", "/a:/b", "img"], sa.RUN_VALUE_OPTS), ["-itv", "/a:/b"])


class TestSkillColconAndCaches(unittest.TestCase):
    def test_skill_documents_workspace_build_dirs_stay_and_only_movable_caches_move(self) -> None:
        text = (REPO_ROOT / "skills" / "storage-policy" / "SKILL.md").read_text(encoding="utf-8")
        for needle in ("`colcon build`", "`build/`, `install/`, `log/`", "`target/`", "이동할 수 있는 캐시"):
            self.assertIn(needle, text)


class TestUnconfigured(AdvisorCase):
    def test_missing_config_shows_short_setup_notice_for_large_commands_only(self) -> None:
        (self.home / ".agent-harness" / "storage.json").unlink()
        for cmd in ("docker pull ubuntu", "pip install numpy", "ros2 bag record -a", "docker run --rm ubuntu"):
            out = self.advise(cmd)
            self.assertEqual(len(out), 1, cmd)
            self.assertIn("storage.json`이 아직 설정되지 않았습니다", out[0])
        self.assertEqual(self.advise("ls -la", free_gb=1), [])
        self.assertEqual(self.advise("pip list", free_gb=1), [])

    def test_notice_never_picks_a_drive_or_creates_files(self) -> None:
        cfg = self.home / ".agent-harness" / "storage.json"
        cfg.unlink()
        before = sorted(p.name for p in self.home.rglob("*"))
        out = self.joined("docker pull ubuntu")
        self.assertNotRegex(out, r"[A-Za-z]:\\|/mnt/[a-z]")
        self.assertEqual(sorted(p.name for p in self.home.rglob("*")), before)

    def test_config_without_bulk_root_or_absolute_paths_is_unconfigured(self) -> None:
        self.write_config({"min_free_gb": 10})
        self.assertIn("아직 설정되지 않았습니다", self.joined("docker pull ubuntu"))

    def test_configured_machine_gets_no_notice(self) -> None:
        self.assertEqual(self.advise("docker pull ubuntu"), [])

    def test_broken_config_reports_corruption_instead_of_unconfigured(self) -> None:
        self.write_config("{oops")
        out = self.joined("docker pull ubuntu")
        self.assertIn("읽을 수 없어", out)
        self.assertNotIn("아직 설정되지 않았습니다", out)

    def test_absolute_purpose_path_alone_configures_only_the_commands_that_use_it(self) -> None:
        bags = self.tmp / "bags"
        bags.mkdir()
        self.write_config({"paths": {"sim_results": str(bags)}})
        self.assertEqual(self.advise(f"ros2 bag record -a -o {bags / 'r1'}"), [])
        self.assertEqual(self.advise("ffmpeg -i a.mp4 b.mp4"), [])  # ffmpeg may use sim_results
        for cmd in ("docker pull ubuntu", "docker run --rm x", "pip install x"):
            self.assertIn("아직 설정되지 않았습니다", self.joined(cmd), cmd)

    def test_only_reports_configured_still_notices_for_ros2_docker_and_pip(self) -> None:
        reports = self.tmp / "reports"
        reports.mkdir()
        self.write_config({"paths": {"reports": str(reports)}})
        for cmd in ("ros2 bag record -a", "docker run --rm x", "pip install x", "uv pip install x", "conda install x"):
            out = self.joined(cmd)
            self.assertIn("아직 설정되지 않았습니다", out, cmd)
        self.assertEqual(self.advise("ffmpeg -i a.mp4 b.mp4"), [])

    def test_notice_names_the_settings_the_command_needs(self) -> None:
        self.write_config({"paths": {"reports": str(self.tmp)}})
        self.assertIn("paths.sim_results", self.joined("ros2 bag record -a"))
        self.assertIn("paths.cache", self.joined("pip install x"))
        out = self.joined("docker run --rm x")
        self.assertIn("paths.docker_outputs", out)
        self.assertIn("paths.cache", out)
        self.assertIn("bulk_root", out)

    def test_docker_commands_are_satisfied_by_either_docker_outputs_or_cache(self) -> None:
        for purpose in ("docker_outputs", "cache"):
            self.write_config({"paths": {purpose: str(self.tmp)}})
            self.assertEqual(self.advise("docker run --rm x"), [], purpose)
        for purpose in ("cache",):
            self.write_config({"paths": {purpose: str(self.tmp)}})
            self.assertEqual(self.advise("pip install x"), [], purpose)

    def test_bulk_root_satisfies_every_command_kind(self) -> None:
        for cmd in ("ros2 bag record -a", "docker pull u", "pip install x", "colcon build", "ffmpeg -i a b", "conda install x"):
            self.assertNotIn("아직 설정되지 않았습니다", self.joined(cmd), cmd)


class TestPaths(AdvisorCase):
    def test_defaults_are_purpose_names_under_bulk_root(self) -> None:
        paths = sa.resolve_paths({}, "/bulk", False)
        self.assertEqual(set(paths), {"sim_results", "cache", "reports", "docker_outputs"})
        self.assertEqual(paths["cache"], os.path.join("/bulk", "cache"))

    def test_relative_overrides_stay_under_bulk_root_and_absolute_ones_do_not(self) -> None:
        cfg = {"paths": {"sim_results": "E:\\bags", "reports": "out/reports", "cache": "/var/cache/x", "docker_outputs": "  "}}
        paths = sa.resolve_paths(cfg, "/bulk", False)
        self.assertEqual(paths["sim_results"], "/mnt/e/bags")
        self.assertEqual(paths["reports"], os.path.join("/bulk", "out/reports"))
        self.assertEqual(paths["cache"], "/var/cache/x")
        self.assertEqual(paths["docker_outputs"], os.path.join("/bulk", "docker_outputs"))
        self.assertEqual(sa.resolve_paths(cfg, "D:\\bulk", True)["sim_results"], "E:\\bags")
        self.assertEqual(sa.resolve_paths({"paths": {"sim_results": "/mnt/e/bags"}}, "D:\\bulk", True)["sim_results"], "E:\\bags")

    def test_without_bulk_root_only_absolute_entries_resolve(self) -> None:
        paths = sa.resolve_paths({"paths": {"sim_results": "/data/bags"}}, None, False)
        self.assertEqual(paths["sim_results"], "/data/bags")
        self.assertIsNone(paths["cache"])

    def test_wrong_typed_paths_fall_back_to_defaults(self) -> None:
        for bad in ("nope", 5, [], None, {"sim_results": 7}):
            self.assertEqual(sa.resolve_paths({"paths": bad}, "/b", False)["sim_results"], os.path.join("/b", "sim_results"), repr(bad))

    def test_ros2_bag_follows_a_separate_absolute_sim_results_path(self) -> None:
        bags = self.tmp / "bags"
        bags.mkdir()
        self.write_config({"bulk_root": str(self.bulk), "paths": {"sim_results": str(bags)}})
        self.assertEqual(self.advise(f"ros2 bag record -a -o {bags / 'run1'}"), [])
        self.assertEqual(self.advise(f"ros2 bag record -a --output={bags / 'run1'}"), [])
        out = self.joined(f"ros2 bag record -a -o {self.bulk / 'run1'}")  # inside bulk_root but outside sim_results
        self.assertIn("sim_results", out)
        self.assertIn(str(bags), out)

    def test_ros2_bag_with_default_relative_sim_results(self) -> None:
        self.write_config({"bulk_root": str(self.bulk), "paths": {"sim_results": "mcap"}})
        self.assertEqual(self.advise(f"ros2 bag record -a -o {self.bulk / 'mcap' / 'r1'}"), [])
        self.assertIn("sim_results", self.joined(f"ros2 bag record -a -o {self.bulk / 'sim_results' / 'r1'}"))

    def test_unreachable_absolute_sim_results_warns_and_gives_no_location_hint(self) -> None:
        gone = self.tmp / "no-such-drive" / "bags"
        self.write_config({"bulk_root": str(self.bulk), "paths": {"sim_results": str(gone)}})
        from unittest import mock

        with mock.patch.object(sa, "existing_ancestor", lambda path: None):  # not even the drive root exists
            out = self.joined("ros2 bag record -a")
        self.assertIn("paths.sim_results", out)
        self.assertIn("접근할 수 없습니다", out)
        self.assertNotIn("밖입니다", out)

    def test_absolute_path_may_be_created_later_when_its_parent_exists(self) -> None:
        self.write_config({"bulk_root": str(self.bulk), "paths": {"cache": str(self.tmp / "later" / "cache")}})
        (self.tmp / "later").mkdir()
        self.assertEqual(self.advise("pip install x"), [])

    def test_relative_purpose_dirs_under_bulk_root_need_not_exist(self) -> None:
        self.assertFalse((self.bulk / "sim_results").exists())
        self.assertEqual(self.advise("docker pull ubuntu"), [])


class TestExternalFreeSpace(AdvisorCase):
    def usage_by_root(self, table):
        def fn(path):
            for prefix, gb in table.items():
                if os.path.normcase(os.path.abspath(path)).startswith(os.path.normcase(os.path.abspath(prefix))):
                    return types.SimpleNamespace(free=int(gb * GB))
            return types.SimpleNamespace(free=500 * GB)

        return fn

    def test_low_free_space_on_bulk_root_device_warns(self) -> None:
        out = sa.advise("docker pull ubuntu", str(self.cwd), self.home, windows=WINDOWS, anchors=[],
                        disk_usage=self.usage_by_root({str(self.bulk): 3}))
        self.assertEqual(len(out), 1)
        self.assertIn("bulk_root", out[0])
        self.assertIn("3.0GB", out[0])
        self.assertIn("20GB", out[0])

    def test_enough_space_on_bulk_root_is_silent_even_if_system_drive_is_low(self) -> None:
        out = sa.advise("docker pull ubuntu", str(self.cwd), self.home, windows=WINDOWS, anchors=["SYS"],
                        disk_usage=lambda p: types.SimpleNamespace(free=(1 if p == "SYS" else 500) * GB))
        self.assertEqual(len(out), 1)
        self.assertIn("시스템 드라이브", out[0])

    def test_min_free_gb_applies_to_the_external_device_too(self) -> None:
        self.write_config({"bulk_root": str(self.bulk), "min_free_gb": 5})
        usage = self.usage_by_root({str(self.bulk): 8})
        self.assertEqual(sa.advise("docker pull u", str(self.cwd), self.home, windows=WINDOWS, anchors=[], disk_usage=usage), [])
        self.write_config({"bulk_root": str(self.bulk), "min_free_gb": 10})
        self.assertEqual(len(sa.advise("docker pull u", str(self.cwd), self.home, windows=WINDOWS, anchors=[], disk_usage=usage)), 1)

    def test_separate_absolute_location_is_measured_on_its_own_device(self) -> None:
        bags = self.tmp / "bags"
        bags.mkdir()
        self.write_config({"bulk_root": str(self.bulk), "paths": {"sim_results": str(bags)}})
        out = sa.advise(f"ros2 bag record -a -o {bags / 'r1'}", str(self.cwd), self.home, windows=WINDOWS, anchors=[],
                        disk_usage=self.usage_by_root({str(bags): 2, str(self.bulk): 400}))
        self.assertEqual(len(out), 1)
        self.assertIn("paths.sim_results", out[0])
        self.assertIn("2.0GB", out[0])

    def test_each_distinct_probe_directory_is_measured_once(self) -> None:
        self.write_config({"bulk_root": str(self.bulk), "paths": {"cache": str(self.bulk.parent / "other")}})
        # `other` does not exist; its nearest existing parent is tmp, a different directory than bulk, so two probes
        out = sa.advise("docker pull u", str(self.cwd), self.home, windows=WINDOWS, anchors=[], disk_usage=lambda p: types.SimpleNamespace(free=GB))
        self.assertEqual(len(out), 2)

    def test_unreadable_disk_usage_on_external_location_is_ignored(self) -> None:
        def boom(_p):
            raise OSError("io")

        self.assertEqual(sa.advise("docker pull u", str(self.cwd), self.home, windows=WINDOWS, anchors=[], disk_usage=boom), [])


class TestWslDetachedDrive(AdvisorCase):
    """`windows=False` with posix-looking paths; filesystem probes are faked so the tests also run on Windows."""

    def run_advise(self, *, wsl: bool, dirs: set, devs: dict, cmd="docker pull ubuntu", cfg=None):
        from unittest import mock

        self.write_config(cfg or {"bulk_root": "/mnt/e/bulk"})
        norm_dirs = lambda p: p.replace("\\", "/") in dirs  # noqa: E731
        stat_fn = lambda p: types.SimpleNamespace(st_dev=devs[p])  # noqa: E731
        with mock.patch.object(sa, "is_dir", norm_dirs):
            return sa.advise(cmd, str(self.cwd), self.home, windows=False, wsl=wsl, anchors=[], stat_fn=stat_fn,
                             disk_usage=lambda p: types.SimpleNamespace(free=500 * GB))

    def test_empty_leftover_mount_directory_is_reported_as_detached(self) -> None:
        out = self.run_advise(wsl=True, dirs={"/mnt", "/mnt/e", "/mnt/e/bulk"}, devs={"/mnt": 7, "/mnt/e": 7})
        self.assertEqual(len(out), 1)
        self.assertIn("마운트되지 않은 빈 디렉터리", out[0])
        self.assertIn("/mnt/e", out[0])

    def test_really_mounted_drive_is_fine(self) -> None:
        self.assertEqual(self.run_advise(wsl=True, dirs={"/mnt", "/mnt/e", "/mnt/e/bulk"}, devs={"/mnt": 7, "/mnt/e": 9}), [])

    def test_missing_mount_directory_is_unreachable(self) -> None:
        out = self.run_advise(wsl=True, dirs={"/mnt", "/mnt/e/bulk"}, devs={"/mnt": 7})
        self.assertEqual(len(out), 1)
        self.assertIn("접근할 수 없습니다", out[0])

    def test_check_is_skipped_outside_wsl(self) -> None:
        self.assertEqual(self.run_advise(wsl=False, dirs={"/mnt/e/bulk"}, devs={"/mnt": 7, "/mnt/e": 7}), [])

    def test_non_drive_paths_are_never_flagged(self) -> None:
        out = self.run_advise(wsl=True, dirs={"/data/bulk"}, devs={"/mnt": 7, "/mnt/e": 7}, cfg={"bulk_root": "/data/bulk"})
        self.assertEqual(out, [])

    def test_absolute_purpose_path_on_a_detached_drive_is_flagged_and_gives_no_hint(self) -> None:
        out = self.run_advise(
            wsl=True, dirs={"/mnt", "/mnt/e", "/mnt/e/bulk", "/mnt/f"}, devs={"/mnt": 7, "/mnt/e": 9, "/mnt/f": 7},
            cfg={"bulk_root": "/mnt/e/bulk", "paths": {"sim_results": "/mnt/f/bags"}}, cmd="ros2 bag record -a",
        )
        self.assertEqual(len(out), 1)
        self.assertIn("paths.sim_results", out[0])
        self.assertIn("마운트되지 않은", out[0])

    def test_helpers(self) -> None:
        self.assertEqual(sa.wsl_mount_of("/mnt/d/x/y"), "/mnt/d")
        self.assertIsNone(sa.wsl_mount_of("/mnt/wsl/x"))
        self.assertIsNone(sa.wsl_mount_of("/data"))
        self.assertTrue(sa.is_leftover_mountpoint("/mnt/e", lambda p: types.SimpleNamespace(st_dev=1)))
        self.assertFalse(sa.is_leftover_mountpoint("/mnt/e", lambda p: types.SimpleNamespace(st_dev=1 if p == "/mnt" else 2)))

        def broken(_p):
            raise OSError("gone")

        self.assertFalse(sa.is_leftover_mountpoint("/mnt/e", broken))

    def test_detect_wsl_is_false_on_windows_and_follows_env_elsewhere(self) -> None:
        from unittest import mock

        with mock.patch.object(sa.sys, "platform", "win32"):
            self.assertFalse(sa.detect_wsl())
        with mock.patch.object(sa.sys, "platform", "linux"), mock.patch.dict(os.environ, {"WSL_DISTRO_NAME": "Ubuntu"}):
            self.assertTrue(sa.detect_wsl())


class TestHookAdapter(unittest.TestCase):
    def run_hook(self, agent: str, payload, *, home: str, raw: str | None = None, event: str = "PreToolUse", argv=None):
        env = {**os.environ, "HOME": home, "USERPROFILE": home}
        cmd = [sys.executable, "-B", str(HOOKS_DIR / "storage_advisor.py")]
        cmd += argv if argv is not None else ["--agent", agent, "--event", event]
        proc = subprocess.run(cmd, input=raw if raw is not None else json.dumps(payload), capture_output=True, text=True, check=False, env=env)
        return proc.returncode, proc.stdout.strip()

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        home = pathlib.Path(self._tmp.name)
        (home / ".agent-harness").mkdir()
        (home / ".agent-harness" / "storage.json").write_text(json.dumps({"bulk_root": str(home / "missing-drive")}), encoding="utf-8")
        self.home = str(home)

    def payload(self, cmd: str, tool: str = "Bash") -> dict:
        return {"session_id": "s1", "cwd": self.home, "tool_name": tool, "tool_input": {"command": cmd}}

    def agent_calls(self, cmd: str) -> dict:
        """(event, payload) in each agent's real PreToolUse shape."""
        return {
            "claude": ("PreToolUse", self.payload(cmd, "Bash")),
            "claude-powershell": ("PreToolUse", self.payload(cmd, "PowerShell")),
            "codex": ("PreToolUse", self.payload(cmd, "exec_command")),
            "gemini": ("BeforeTool", self.payload(cmd, "run_shell_command")),
            "antigravity": ("PreToolUse", {"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}}),
        }

    def test_warning_contract_per_agent_never_blocks(self) -> None:
        for name, (event, payload) in self.agent_calls("docker run ubuntu").items():
            agent = name.split("-")[0]
            rc, out = self.run_hook(agent, payload, home=self.home, event=event)
            self.assertEqual(rc, 0, name)
            data = json.loads(out)
            self.assertNotIn(data.get("decision"), ("block", "deny", "ask"), name)
            if agent == "claude":
                self.assertEqual(data["hookSpecificOutput"]["hookEventName"], "PreToolUse", name)
                self.assertIn("--rm", data["hookSpecificOutput"]["additionalContext"], name)
                self.assertIn("storage-advisor", data["systemMessage"], name)
            elif agent == "codex":
                self.assertEqual(set(data), {"systemMessage"}, name)
                self.assertIn("--rm", data["systemMessage"], name)
            elif agent == "gemini":
                self.assertEqual(set(data), {"decision", "systemMessage"}, name)
                self.assertEqual(data["decision"], "allow", name)
                self.assertIn("--rm", data["systemMessage"], name)
            else:
                self.assertEqual(set(data), {"decision", "reason"}, name)
                self.assertEqual(data["decision"], "allow", name)
                self.assertIn("--rm", data["reason"], name)

    def test_non_target_command_emits_each_agents_plain_allow(self) -> None:
        expected = {"claude": {}, "claude-powershell": {}, "codex": {}, "gemini": {"decision": "allow"}, "antigravity": {"decision": "allow"}}
        for name, (event, payload) in self.agent_calls("ls -la").items():
            rc, out = self.run_hook(name.split("-")[0], payload, home=self.home, event=event)
            self.assertEqual((rc, json.loads(out)), (0, expected[name]), name)

    def test_registry_matchers_cover_each_agents_shell_tool(self) -> None:
        import re

        registry = json.loads((REPO_ROOT / "hooks" / "manifests" / "hooks.registry.json").read_text(encoding="utf-8"))
        matchers = next(h for h in registry["hooks"] if h["script"] == "storage_advisor.py")["matchers"]
        tools = {"claude": ["Bash", "PowerShell"], "codex": ["Bash", "exec_command"], "gemini": ["run_shell_command"], "antigravity": ["run_command"]}
        for agent, names in tools.items():
            for tool in names:
                self.assertIsNotNone(re.fullmatch(matchers[agent], tool), f"{agent}:{tool}")

    def test_malformed_or_empty_payload_fails_open(self) -> None:
        for raw in ("not json", "", "[]", "null"):
            rc, out = self.run_hook("claude", None, home=self.home, raw=raw)
            self.assertEqual((rc, out), (0, "{}"), repr(raw))

    def test_bad_command_line_arguments_still_exit_zero(self) -> None:
        for argv in (["--agent"], ["--event"], ["--agent", "claude", "--event"], ["--bogus", "x"], ["--agent", "claude", "--bogus", "x"]):
            rc, out = self.run_hook("claude", self.payload("docker run ubuntu"), home=self.home, argv=argv)
            self.assertEqual(rc, 0, argv)
            self.assertNotIn("block", out, argv)


class TestRegistry(unittest.TestCase):
    def test_registered_as_fail_open_pre_tool_hook_for_every_agent(self) -> None:
        registry = json.loads((REPO_ROOT / "hooks" / "manifests" / "hooks.registry.json").read_text(encoding="utf-8"))
        hook = next(h for h in registry["hooks"] if h["script"] == "storage_advisor.py")
        self.assertEqual(hook["phase"], "pre_tool")
        self.assertFalse(hook["fail_closed"])
        self.assertTrue({"claude", "codex", "gemini", "antigravity"} <= set(hook["matchers"]))


if __name__ == "__main__":
    unittest.main()
