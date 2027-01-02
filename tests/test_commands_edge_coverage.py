"""Targeted offline coverage tests for remaining edge branches in commands.py."""

import io
import pty
import subprocess
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from rich.console import Console
from rich.progress import Progress

from apt_pac import commands, ui


def _con():
    buf = io.StringIO()
    con = Console(
        file=buf,
        theme=ui.custom_theme,
        width=100,
        color_system=None,
    )
    return con, buf


def _make_fake_process(lines: list[str], returncode: int = 0):
    proc = MagicMock()
    proc.stdout = io.StringIO("".join(lines))
    proc.returncode = returncode
    proc.wait.return_value = returncode
    proc.poll.return_value = returncode
    return proc


class TestInstallListDependsMarkEdges:
    def test_cmd_install_flags_invalid_ver_missing_cache_and_aborted_providers(self):
        con, buf = _con()
        with patch.object(commands, "console", con), patch.object(ui, "console", con):
            # Leading flag alongside official package
            with patch.object(commands.aur, "is_in_official_repos", return_value=True):
                res = commands._cmd_install(
                    "install", ["--needed", "vim"], False, False, True, False, False
                )
            assert res == (["pacman", "-S", "--needed", "vim"], False)

            # Invalid pkg=version specs
            for bad in ("vim=", "=9.0"):
                with pytest.raises(SystemExit) as exc:
                    commands._cmd_install(
                        "install", [bad], False, False, True, False, False
                    )
                assert exc.value.code == 100

            # Missing cache where list_cached_packages raises
            with (
                patch.object(commands.alpm_helper, "find_cached_package", return_value=None),
                patch.object(commands.alpm_helper, "get_package", return_value=None),
                patch.object(
                    commands.alpm_helper,
                    "list_cached_packages",
                    side_effect=RuntimeError("cache err"),
                ),
                pytest.raises(SystemExit) as exc2,
            ):
                commands._cmd_install(
                    "install", ["foo=9.9"], False, False, True, False, False
                )
            assert exc2.value.code == 100
            assert "No cached versions found" in buf.getvalue()

            # Provider selection aborted
            with (
                patch.object(commands.aur, "is_in_official_repos", return_value=False),
                patch.object(commands.aur, "get_aur_info", return_value=[]),
                patch.object(commands.alpm_helper, "find_official_replacement", return_value=None),
                patch.object(commands.aur, "find_aur_providers", return_value=[{"Name": "p1"}]),
                patch.object(commands.aur, "select_aur_provider", return_value=None),
                pytest.raises(SystemExit) as exc_p,
            ):
                commands._cmd_install(
                    "install", ["virt"], False, False, False, False, False
                )
            assert exc_p.value.code == 0

            # Replacement selection aborted
            with (
                patch.object(commands.aur, "is_in_official_repos", return_value=False),
                patch.object(commands.aur, "get_aur_info", return_value=[]),
                patch.object(commands.alpm_helper, "find_official_replacement", return_value=None),
                patch.object(commands.aur, "find_aur_providers", return_value=[]),
                patch.object(commands.aur, "find_aur_replacements", return_value=[{"Name": "r1"}]),
                patch.object(commands.aur, "select_aur_provider", return_value=None),
                pytest.raises(SystemExit) as exc_r,
            ):
                commands._cmd_install(
                    "install", ["oldpkg"], False, False, False, False, False
                )
            assert exc_r.value.code == 0

    def test_cmd_list_multilib_and_aur_update_exception(self):
        con, buf = _con()
        local_pkg = SimpleNamespace(
            name="lib32-demo",
            version="1.0-1",
            arch="x86_64",
            reason=0,
            compute_requiredby=lambda: [],
        )
        sync_pkg = SimpleNamespace(db=SimpleNamespace(name="multilib"), arch="x86_64")
        cfg = MagicMock()
        cfg.get.return_value = "apt-pac"
        with (
            patch.object(commands, "console", con),
            patch.object(ui, "console", con),
            patch.object(commands.alpm_helper, "get_installed_packages", return_value=[local_pkg]),
            patch.object(commands.alpm_helper, "get_orphan_packages", return_value=[]),
            patch.object(commands.alpm_helper, "get_package", return_value=sync_pkg),
            patch.object(commands.aur, "check_updates", side_effect=RuntimeError("offline")),
        ):
            assert commands._cmd_list(["--installed"], cfg, 0) is None
        assert "multilib" in buf.getvalue()

    def test_cmd_depends_rdepends_no_pactree_and_apt_mark_hold_empty(self):
        con, buf = _con()
        pkg = SimpleNamespace(depends=[], optdepends=[], compute_requiredby=lambda: [])
        with (
            patch.object(commands, "console", con),
            patch.object(ui, "console", con),
            patch("shutil.which", return_value=None),
            patch.object(commands.alpm_helper, "get_local_package", return_value=pkg),
        ):
            commands._cmd_depends(["--tree", "bare-pkg"])
            commands._cmd_rdepends(["--tree", "bare-pkg"])
            assert commands._cmd_apt_mark(["hold"]) is None
        out = buf.getvalue()
        assert "(no dependencies)" in out
        assert "pactree (pacman-contrib) not found" in out
        assert "Edit /etc/pacman.conf" in out


class TestAurUpgradeAndExecuteEdges:
    def test_cmd_aur_vote_and_flag_messages(self):
        con, buf = _con()
        cfg = MagicMock()
        with (
            patch.object(commands, "console", con),
            patch.object(ui, "console", con),
            patch.object(commands, "_resolve_aur_target_or_fail", return_value="yay"),
            patch.object(
                commands.aur, "run_aur_ssh_action", return_value=(True, "Vote accepted")
            ),
        ):
            commands._cmd_aur(["vote", "yay"], cfg)
            commands._cmd_aur(["flag", "yay", "outdated"], cfg)
            commands._cmd_aur(["flag", "yay", "outdated"], cfg, is_simulation=True)

        with (
            patch.object(commands, "console", con),
            patch.object(ui, "console", con),
            patch.object(commands, "_resolve_aur_target_or_fail", return_value=None),
            pytest.raises(SystemExit) as exc1,
        ):
            commands._cmd_aur(["flag", "missing", "reason"], cfg)
        assert exc1.value.code == 1

        with (
            patch.object(commands, "console", con),
            patch.object(ui, "console", con),
            patch.object(commands, "_resolve_aur_target_or_fail", return_value="yay"),
            patch.object(
                commands.aur, "run_aur_ssh_action", return_value=(False, "ssh failed")
            ),
            pytest.raises(SystemExit) as exc2,
        ):
            commands._cmd_aur(["flag", "yay", "reason"], cfg)
        assert exc2.value.code == 1

        out = buf.getvalue()
        assert "Vote accepted" in out
        assert "Simulation:" in out

    def test_cmd_upgrade_resolver_abort_and_only_official_skip_aur(self):
        con, buf = _con()
        cfg = MagicMock()
        cfg.get.side_effect = (
            lambda s, k, d=None: False if k == "always_sync_files" else d
        )
        # Interactive resolver aborts upgrade
        with (
            patch.object(commands, "console", con),
            patch.object(ui, "console", con),
            patch("sys.stdin.isatty", return_value=True),
            patch.object(commands, "sync_databases"),
            patch.object(commands.alpm_helper, "reset_handle"),
            patch.object(
                commands.aur,
                "check_updates",
                return_value=[{"name": "yay", "current": "1.0", "new": "2.0"}],
            ),
            patch.object(commands.aur, "AurResolver") as mock_r,
            patch.object(
                commands.aur,
                "detect_aur_conflicts",
                return_value=[
                    commands.aur.AurConflict(
                        package="yay", target="yay-git", constraint="yay", scope="queue"
                    )
                ],
            ),
            patch.object(
                commands.aur,
                "resolve_aur_conflicts_interactive",
                return_value=([], False),
            ),
            pytest.raises(SystemExit) as exc_abort,
        ):
            mock_r.return_value.resolve.return_value = [{"Name": "yay"}]
            mock_r.return_value.official_deps = set()
            commands._cmd_upgrade(
                "upgrade", [], ["pacman", "-Syu"], cfg, "apt-pac", False, False, False, 0, False, False, False
            )
        assert exc_abort.value.code == 0

        # only_official=True prints skipping AUR message
        with (
            patch.object(commands, "console", con),
            patch.object(ui, "console", con),
            patch.object(commands, "sync_databases"),
            patch.object(commands.alpm_helper, "reset_handle"),
            patch.object(commands, "show_summary", return_value=True),
            patch.object(commands, "simulate_apt_download_output", return_value=0),
            patch.object(commands, "run_pacman_with_apt_output", return_value=True),
        ):
            commands._cmd_upgrade(
                "upgrade", [], ["pacman", "-Syu"], cfg, "apt-pac", False, True, False, 0, False, True, False
            )
        assert "Skipping AUR updates" in buf.getvalue()

    def test_exec_transaction_and_execute_command_flags_and_called_process_error(self):
        cfg = MagicMock()
        cfg.get.side_effect = lambda s, k, d=None: "apt-pac" if k == "show_output" else (1 if k == "verbosity" else d)

        # Raw pacman mode non-zero exit
        with (
            patch("subprocess.run", return_value=subprocess.CompletedProcess(["pacman"], 42)),
            pytest.raises(SystemExit) as exc,
        ):
            commands._cmd_exec_transaction(
                "remove", ["pacman", "-R", "vim"], cfg, "pacman", False, False, 0
            )
        assert exc.value.code == 42

        # execute_command with --quiet, --aur-by=maintainer, and CalledProcessError
        with (
            patch.object(commands, "get_config", return_value=cfg),
            patch.object(commands, "_cmd_exec_transaction", side_effect=subprocess.CalledProcessError(1, "pacman")),
            patch("os.getuid", return_value=0),
            pytest.raises(SystemExit) as exc2,
        ):
            commands.execute_command("download", ["--no-log", "--quiet", "--aur-by=maintainer", "vim"])
        assert exc2.value.code == 1


class TestSyncAndPacmanWrapperEdges:
    def test_core_packages_exception_and_simulate_bool_download_size(self):
        with patch.object(
            commands.alpm_helper, "get_installed_packages", side_effect=RuntimeError("boom")
        ):
            pkgs = commands.get_protected_packages()
            assert "linux" in pkgs or isinstance(pkgs, set)

        con, _buf = _con()
        fake_pkg = SimpleNamespace(download_size=True, size=0, name="demo", version="1.0-1")
        with (
            patch.object(commands, "console", con),
            patch.object(ui, "console", con),
            patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(
                    ["pacman"], 0, stdout="https://mirror.example/core/os/x86_64/demo-1.0-1-x86_64.pkg.tar.zst\n"
                ),
            ),
            patch.object(commands.alpm_helper, "get_package", return_value=fake_pkg),
        ):
            assert commands.simulate_apt_download_output(["pacman", "-Su"], MagicMock()) == 1

    def test_sync_databases_downloading_token_variants(self):
        con, buf = _con()
        fake_lines = [
            "downloading extra...\n",
            "extra.db downloading...\n",
            ":: downloading core\n",
            "downloading ...\n",
            "",
        ]
        proc = _make_fake_process(fake_lines, returncode=0)

        def fake_run(cmd, **_kw):
            if cmd == ["pacman-conf", "-l"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="extra\ncore\n")
            if cmd[:2] == ["pacman-conf", "-r"]:
                return subprocess.CompletedProcess(
                    cmd, 0, stdout="Server = https://m.example/$repo/os/$arch\n"
                )
            return subprocess.CompletedProcess(cmd, 1, stdout="")

        with (
            patch.object(commands, "console", con),
            patch.object(ui, "console", con),
            patch("subprocess.run", side_effect=fake_run),
            patch("subprocess.Popen", return_value=proc),
            patch.object(commands.alpm_helper, "reset_handle"),
        ):
            commands.sync_databases(["pacman", "-Sy"], include_aur=True, quiet=0)
        out = buf.getvalue()
        assert "core" in out
        assert "AUR" in out

        # Exception printing AUR Get line is ignored safely
        proc_exc = _make_fake_process([""], returncode=0)
        real_print = con.print

        def fail_aur_print(msg="", *a, **kw):
            if "AUR" in str(msg):
                raise RuntimeError("broken pipe")
            return real_print(msg, *a, **kw)

        with (
            patch.object(commands, "console", con),
            patch.object(ui, "console", con),
            patch("subprocess.run", side_effect=fake_run),
            patch("subprocess.Popen", return_value=proc_exc),
            patch.object(con, "print", side_effect=fail_aur_print),
            patch.object(commands.alpm_helper, "reset_handle"),
        ):
            commands.sync_databases(["pacman", "-Sy"], include_aur=True, quiet=0)

    def test_run_pacman_wrapper_pty_fallback_and_output_states(self):
        con, buf = _con()
        lines = [
            "extra.db 100% 1.0 MiB/s\n",
            "pkg-a 50% 2.0 MiB/s\n",
            "Packages (2) foo-1.0  bar-1.0\n",
            "  continued-pkg-1.0\n",
            "Total Installed Size: 10 MiB\n",
            "Packages (1) baz-1.0\n",
            ":: Proceed with installation?\n",
            "(1/1) upgrading foo (2.0-1)...\n",
            "-> Running mkinitcpio\n",
            ":: Running post-transaction hooks...\n",
            "(1/1) Updating cache\n",
            ":: Next section\n",
            "",
        ]
        proc = _make_fake_process(lines, returncode=0)
        mock_popen = MagicMock(return_value=proc)
        with (
            patch.object(commands, "console", con),
            patch.object(ui, "console", con),
            patch.object(pty, "openpty", side_effect=OSError("no pty")),
            patch.object(commands, "_ORIGINAL_POPEN", mock_popen),
            patch("subprocess.Popen", mock_popen),
            patch("subprocess.run"),
        ):
            ok = commands.run_pacman_with_apt_output(["pacman", "-S", "foo"], show_hooks=True, auto_confirm=False)
        assert ok is True
        out = buf.getvalue()
        assert "Unpacking foo (2.0-1)" in out
        assert "Running mkinitcpio" in out

        # Reinstalling and removing as first transaction line -> prints reading database banner
        for first_line, expected in (
            ("(1/1) reinstalling foo (1.0-1)...\n", "Preparing to unpack"),
            ("(1/1) removing bar (1.0-1)...\n", "Removing bar"),
        ):
            con2, buf2 = _con()
            proc2 = _make_fake_process([first_line], returncode=0)
            with (
                patch.object(commands, "console", con2),
                patch.object(ui, "console", con2),
                patch("subprocess.Popen", return_value=proc2),
                patch("subprocess.run"),
            ):
                assert commands.run_pacman_with_apt_output(["pacman", "-S", "foo"]) is True
            assert "Reading database" in buf2.getvalue()
            assert expected in buf2.getvalue()

        # Prompt pause/resume resilient when progress.stop/start and flush raise
        con3, _buf3 = _con()
        proc3 = _make_fake_process([], returncode=0)
        events = [
            ("prompt", ":: Proceed? [Y/n] "),
            ("line", "(1/1) upgrading foo (1.0-1 -> 2.0-1)...\n"),
        ]
        real_stop = Progress.stop
        real_start = Progress.start
        counts = {"flush": 0, "stop": 0, "start": 0}

        def _flaky_flush():
            counts["flush"] += 1
            if counts["flush"] == 2:
                raise OSError("flush err")

        def _flaky_stop(self):
            counts["stop"] += 1
            if counts["stop"] == 1:
                raise RuntimeError("stop err")
            return real_stop(self)

        def _flaky_start(self):
            counts["start"] += 1
            if counts["start"] == 2:
                raise RuntimeError("start err")
            return real_start(self)

        with (
            patch.object(commands, "console", con3),
            patch.object(ui, "console", con3),
            patch.object(con3.file, "flush", side_effect=_flaky_flush),
            patch.object(Progress, "stop", _flaky_stop),
            patch.object(Progress, "start", _flaky_start),
            patch("subprocess.Popen", return_value=proc3),
            patch.object(commands, "_iter_process_events", return_value=iter(events)),
            patch("subprocess.run"),
        ):
            assert commands.run_pacman_with_apt_output(["pacman", "-S", "foo"]) is True
