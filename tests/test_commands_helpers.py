"""Coverage tests for helper functions in src/apt_pac/commands.py (L143-1908)."""

import errno
import io
import os
import re
import subprocess
import types
from unittest.mock import MagicMock, patch

import pytest
from rich.console import Console

from apt_pac import commands, ui


def _con(width=100, is_tty=False):
    buf = io.StringIO()
    c = Console(
        file=buf,
        theme=ui.custom_theme,
        width=width,
        force_terminal=is_tty,
        no_color=True,
        color_system=None,
    )
    return c, buf


class TestSizeAndUrlHelpers:
    def test_parse_pacman_size_all_units(self):
        assert commands.parse_pacman_size("") == 0
        assert commands.parse_pacman_size("N/A") == 0
        assert commands.parse_pacman_size("123") == 0
        assert commands.parse_pacman_size("10 B") == 10
        assert commands.parse_pacman_size("2 KiB") == 2048
        assert commands.parse_pacman_size("1 MiB") == 1024 * 1024
        assert commands.parse_pacman_size("1 GiB") == 1024 ** 3
        assert commands.parse_pacman_size("1 TiB") == 1024 ** 4
        assert commands.parse_pacman_size("1 PiB") == 0
        assert commands.parse_pacman_size("bad MiB") == 0

    def test_fmt_adaptive_size(self):
        assert commands.fmt_adaptive_size(500) == "500 B"
        assert commands.fmt_adaptive_size(2_500_000) == "2.5 MB"
        assert commands.fmt_adaptive_size(12_000_000_000) == "12.0 GB"

    def test_get_editor_and_short_url(self):
        mock_cfg = MagicMock()
        mock_cfg.get.return_value = "micro"
        with patch.object(commands, "get_config", return_value=mock_cfg):
            assert commands.get_editor() == "micro"

        mock_cfg.get.return_value = ""
        with patch.object(commands, "get_config", return_value=mock_cfg), patch.dict(
            os.environ, {"EDITOR": "", "VISUAL": ""}, clear=False
        ), patch("shutil.which", side_effect=lambda c: "/usr/bin/vim" if c == "vim" else None):
            assert commands.get_editor() == "vim"

        with patch.object(commands, "get_config", return_value=mock_cfg), patch.dict(
            os.environ, {"EDITOR": "", "VISUAL": ""}, clear=False
        ), patch("shutil.which", return_value=None):
            assert commands.get_editor() == "vi"

        assert commands.get_short_url("https://mirror.example.org/arch/core/os/x86_64/a.tar.zst") == "https://mirror.example.org/"


class TestShowSummaryAndSafeguards:
    def test_show_summary_empty_and_pacman_error(self):
        con, buf = _con()
        with patch.object(commands, "console", con), patch.object(
            commands,
            "run_pacman",
            return_value=subprocess.CompletedProcess(["pacman"], 1, stdout=""),
        ):
            assert commands.show_summary("install", ["nope"]) is None

        with patch.object(commands, "console", con), patch.object(
            commands,
            "run_pacman",
            return_value=subprocess.CompletedProcess(["pacman"], 0, stdout=""),
        ):
            assert commands.show_summary("install", ["empty"]) is False
            assert "0 upgraded" in buf.getvalue()

    def test_show_summary_full_branches_and_disk_warning(self):
        con, buf = _con()
        urls = (
            "https://m.example/foo-2.0-1-x86_64.pkg.tar.zst\n"
            "https://m.example/bar-1.0-1-x86_64.pkg.tar.zst\n"
            "https://m.example/weirdname.pkg.tar.zst\n"
        )
        local_foo = types.SimpleNamespace(
            name="foo", version="1.0-1", isize=500_000, optdepends=["oldopt: x"]
        )
        remote_foo = types.SimpleNamespace(
            name="foo", download_size=2_000_000, isize=2_000_000, optdepends=["newopt: y", "oldopt: x"]
        )
        remote_bar = types.SimpleNamespace(
            name="bar", download_size=1_000_000, isize=1_000_000, optdepends=["plainopt"]
        )
        orphan = types.SimpleNamespace(name="orphan1")

        fake_disk = types.SimpleNamespace(total=100, used=90, free=10)
        with patch.object(commands, "console", con), patch.object(
            ui, "console", con
        ), patch.object(
            commands,
            "run_pacman",
            return_value=subprocess.CompletedProcess(["pacman"], 0, stdout=urls),
        ), patch.object(
            commands.alpm_helper,
            "get_local_package",
            side_effect=lambda n: local_foo if n == "foo" else None,
        ), patch.object(
            commands.alpm_helper,
            "get_package",
            side_effect=lambda n: {"foo": remote_foo, "bar": remote_bar}.get(n),
        ), patch.object(
            commands.alpm_helper,
            "is_package_installed",
            side_effect=lambda n: n == "newopt",
        ), patch.object(
            commands.alpm_helper, "get_orphan_packages", return_value=[orphan]
        ), patch.object(
            commands.alpm_helper, "get_cache_dirs", side_effect=RuntimeError("no cache")
        ), patch("shutil.disk_usage", return_value=fake_disk), patch.object(
            commands, "_confirm_yes", return_value=False
        ):
            with pytest.raises(SystemExit) as exc:
                commands.show_summary(
                    "install",
                    ["foo", "bar"],
                    auto_confirm=False,
                    aur_new=[("aurpkg", "1.0-1")],
                    aur_upgrades=[("aurupd", "2.0-1")],
                )
            assert exc.value.code == 0
        out = buf.getvalue()
        assert "Suggested packages" in out
        assert "orphan1" in out
        assert "More space needed" in out

    def test_get_protected_packages_and_check_safeguards(self):
        mock_cfg = MagicMock()
        mock_cfg.get.return_value = 2
        with patch.object(
            commands.alpm_helper, "get_pacman_conf", side_effect=RuntimeError("no conf")
        ), patch.object(
            commands.alpm_helper, "get_installed_packages", side_effect=RuntimeError("no db")
        ):
            prot = commands.get_protected_packages()
            assert "pacman" in prot

        con, _buf = _con()
        # Protected package with EOF -> exit 1
        with patch.object(commands, "console", con), patch.object(
            commands, "get_protected_packages", return_value={"linux"}
        ), patch.object(con, "input", side_effect=EOFError()):
            with pytest.raises(SystemExit) as exc:
                commands.check_safeguards("remove", ["linux"])
            assert exc.value.code == 1

        # Protected package with wrong phrase -> exit 1
        with patch.object(commands, "console", con), patch.object(
            commands, "get_protected_packages", return_value={"linux"}
        ), patch.object(con, "input", return_value="no"):
            with pytest.raises(SystemExit) as exc:
                commands.check_safeguards("remove", ["linux"])
            assert exc.value.code == 1

        # Autoremove with no orphans returns cleanly
        with patch.object(commands.alpm_helper, "get_orphan_packages", return_value=[]):
            commands.check_safeguards("autoremove", [])

        # Remove with no targets exits 1
        with pytest.raises(SystemExit) as exc:
            commands.check_safeguards("remove", ["-y"])
        assert exc.value.code == 1

        # Remove mass removal threshold + abort
        with patch.object(commands, "console", con), patch.object(
            ui, "console", con
        ), patch.object(
            commands, "get_protected_packages", return_value=set()
        ), patch.object(commands, "get_config", return_value=mock_cfg), patch(
            "subprocess.run",
            return_value=subprocess.CompletedProcess(
                ["pacman"], 0, stdout="pkg1 1.0-1\npkg2-2.0-1\nplain\n"
            ),
        ), patch.object(commands, "_confirm_yes", return_value=False):
            with pytest.raises(SystemExit) as exc:
                commands.check_safeguards("remove", ["pkg1"], auto_confirm=False)
            assert exc.value.code == 0

        # Remove subprocess error -> exit 1
        with patch.object(commands, "console", con), patch(
            "subprocess.run",
            side_effect=subprocess.CalledProcessError(1, "pacman", stderr="failed"),
        ):
            with pytest.raises(SystemExit) as exc:
                commands.check_safeguards("remove", ["pkg1"])
            assert exc.value.code == 1


class TestSyncDatabases:
    def test_sync_databases_all_line_types_and_tty_clearing(self):
        con, buf = _con(is_tty=True)
        lines = [
            "\n",
            ":: Synchronizing package databases...\n",
            "error: failed to synchronize all databases\n",
            "warning: database file for 'extra' does not exist\n",
            ":: core is up to date\n",
            ":: core is up to date\n",
            "downloading localrepo.db...\n",
            "downloading mysterious...\n",
            "extra 100.0 KiB 100% \n",
            "some informational line\n",
            "",
        ]
        mock_proc = MagicMock()
        mock_proc.stdout.readline.side_effect = lines
        mock_proc.returncode = 0

        def fake_conf(cmd, capture_output=True, text=True):
            if "-l" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="core\nlocalrepo\n")
            if "core" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="Server = https://m.example/core/\n")
            return subprocess.CompletedProcess(cmd, 0, stdout="Server = file:///local/repo/\n")

        with patch.object(commands, "console", con), patch(
            "subprocess.run", side_effect=fake_conf
        ), patch("subprocess.Popen", return_value=mock_proc), patch.object(
            commands.alpm_helper, "reset_handle"
        ) as reset_mock:
            commands.sync_databases(quiet=0, include_aur=True)
            reset_mock.assert_called_once()

        out = re.sub(r"\x1b\[[0-9;]*m", "", buf.getvalue())
        assert "E:" in out and "W:" in out
        assert "Hit:1" in out and "AUR" in out

    def test_sync_databases_errors(self):
        con, _buf = _con(is_tty=False)
        mock_proc = MagicMock()
        mock_proc.stdout.readline.side_effect = [""]
        mock_proc.returncode = 1
        with patch.object(commands, "console", con), patch(
            "subprocess.run", side_effect=OSError("no pacman-conf")
        ), patch("subprocess.Popen", return_value=mock_proc):
            with pytest.raises(SystemExit) as exc:
                commands.sync_databases()
            assert exc.value.code == 1

        with patch.object(commands, "console", con), patch(
            "subprocess.run", side_effect=OSError("no pacman-conf")
        ), patch("subprocess.Popen", side_effect=subprocess.CalledProcessError(1, "pacman")):
            with pytest.raises(SystemExit) as exc:
                commands.sync_databases()
            assert exc.value.code == 1


class TestProgressAndProcessEvents:
    def test_candy_bar_measure_and_console(self):
        bar = commands.CandyBar(50, 100, 1.0)
        con, _buf = _con()
        opts = MagicMock()
        opts.max_width = 20
        m = bar.__rich_measure__(con, opts)
        assert m.maximum == 20

        opts_tiny = MagicMock()
        opts_tiny.max_width = 2
        assert list(bar.__rich_console__(con, opts_tiny))

        bar0 = commands.CandyBar(0, 100, 0.0)
        assert "[" in list(bar0.__rich_console__(con, opts))[0].plain
        bar1 = commands.CandyBar(100, 100, 0.0)
        assert "C" in list(bar1.__rich_console__(con, opts))[0].plain

    def test_iter_process_events_pipe_and_fallbacks(self):
        # Non-fd stdout fallback
        proc = MagicMock()
        proc.stdout.fileno.side_effect = io.UnsupportedOperation("no fd")
        proc.stdout.readline.side_effect = ["hello\n", ""]
        assert list(commands._iter_process_events(proc)) == [("line", "hello\n")]

        # Real pipe with \r\n, \r, and trailing partial line
        r_fd, w_fd = os.pipe()
        os.write(w_fd, b"line1\r\nstep1\rstep2\npartial")
        os.close(w_fd)
        proc2 = MagicMock()
        proc2.poll.return_value = 0
        try:
            events = list(commands._iter_process_events(proc2, stream_fd=r_fd))
        finally:
            os.close(r_fd)
        assert ("line", "line1\n") in events
        assert ("line", "step1\n") in events
        assert ("line", "step2\n") in events
        assert ("line", "partial") in events

        # select raising OSError breaks cleanly
        proc3 = MagicMock()
        with patch("select.select", side_effect=OSError("bad fd")):
            assert list(commands._iter_process_events(proc3, stream_fd=99)) == []

        # EIO ends stream cleanly; EAGAIN retries
        eagain = OSError(errno.EAGAIN, "again")
        eio = OSError(errno.EIO, "io")
        with patch("select.select", return_value=([99], [], [])), patch(
            "os.read", side_effect=[eagain, b"ok\n", eio]
        ):
            assert list(commands._iter_process_events(proc3, stream_fd=99)) == [("line", "ok\n")]

        # Idle timeout prompt emission
        proc4 = MagicMock()
        proc4.poll.return_value = None
        with patch("select.select", side_effect=[([99], [], []), ([], [], []), ([99], [], [])]), patch(
            "os.read", side_effect=[b"Proceed? [Y/n] ", b""]
        ):
            events4 = list(commands._iter_process_events(proc4, stream_fd=99))
            assert any(k == "prompt" for k, _ in events4)

        # Non-EIO/non-EAGAIN OSError breaks cleanly; idle timeout flushes trailing \r
        with patch("select.select", return_value=([99], [], [])), patch(
            "os.read", side_effect=OSError(errno.EBADF, "bad")
        ):
            assert list(commands._iter_process_events(proc3, stream_fd=99)) == []

        with patch("select.select", side_effect=[([99], [], []), ([], [], []), ([99], [], [])]), patch(
            "os.read", side_effect=[b"progress 50%\r", b""]
        ):
            events5 = list(commands._iter_process_events(proc4, stream_fd=99))
            assert ("line", "progress 50%\n") in events5


class TestCommandsHelpersFinalLines:
    def test_show_summary_skip_official_freed_and_disk_errors(self):
        con, buf = _con()
        # skip_official=True with no AUR returns False
        with patch.object(commands, "console", con):
            assert commands.show_summary("install", [], skip_official=True) is False

        # Freed space + old optdep without ':' + disk_usage OSError + valid cache_dirs
        urls = "https://m.example/foo-1.0-1-x86_64.pkg.tar.zst\n"
        local_foo = types.SimpleNamespace(
            name="foo", version="0.9-1", isize=5_000_000, optdepends=["oldplain"]
        )
        remote_foo = types.SimpleNamespace(
            name="foo", download_size=1_000_000, isize=1_000_000, optdepends=[]
        )
        with patch.object(commands, "console", con), patch.object(
            ui, "console", con
        ), patch.object(
            commands,
            "run_pacman",
            return_value=subprocess.CompletedProcess(["pacman"], 0, stdout=urls),
        ), patch.object(
            commands.alpm_helper, "get_local_package", return_value=local_foo
        ), patch.object(
            commands.alpm_helper, "get_package", return_value=remote_foo
        ), patch.object(
            commands.alpm_helper, "get_orphan_packages", return_value=[]
        ), patch.object(
            commands.alpm_helper, "get_cache_dirs", return_value=["/var/cache/pacman/pkg"]
        ), patch("shutil.disk_usage", side_effect=OSError("no stat")):
            assert commands.show_summary("install", ["foo"], auto_confirm=True) is True
        assert "Freed Space" in buf.getvalue()

        # Positive inst size with disk_usage OSError hits L500-501
        local_small = types.SimpleNamespace(
            name="foo", version="0.9-1", isize=100, optdepends=[]
        )
        with patch.object(commands, "console", con), patch.object(
            ui, "console", con
        ), patch.object(
            commands,
            "run_pacman",
            return_value=subprocess.CompletedProcess(["pacman"], 0, stdout=urls),
        ), patch.object(
            commands.alpm_helper, "get_local_package", return_value=local_small
        ), patch.object(
            commands.alpm_helper, "get_package", return_value=remote_foo
        ), patch.object(
            commands.alpm_helper, "get_orphan_packages", return_value=[]
        ), patch("shutil.disk_usage", side_effect=OSError("no stat")):
            assert commands.show_summary("install", ["foo"], auto_confirm=True) is True

    def test_check_safeguards_autoremove_and_standard_abort(self):
        con, _buf = _con()
        orphan = types.SimpleNamespace(name="orphan1")
        mock_cfg = MagicMock()
        mock_cfg.get.return_value = 20
        with patch.object(commands, "console", con), patch.object(
            ui, "console", con
        ), patch.object(commands, "get_config", return_value=mock_cfg), patch.object(
            commands.alpm_helper, "get_orphan_packages", return_value=[orphan]
        ), patch(
            "subprocess.run",
            return_value=subprocess.CompletedProcess(["pacman"], 0, stdout="orphan1 1.0-1\n"),
        ), patch.object(commands, "_confirm_yes", return_value=False):
            with pytest.raises(SystemExit) as exc:
                commands.check_safeguards("autoremove", [], auto_confirm=False)
            assert exc.value.code == 0

    def test_candy_bar_ascii_fallback_and_simulate_download_edges(self):
        bar = commands.CandyBar(50, 100, 1.0)
        fake_con = MagicMock()
        fake_con.encoding = "ascii"
        opts = MagicMock()
        opts.max_width = 20
        with patch.object(ui, "is_linux_console", return_value=False):
            rendered = list(bar.__rich_console__(fake_con, opts))[0].plain
            assert "." in rendered

        # simulate_apt_download_output: pkg.size fallback and unknown size
        con, _buf = _con()
        pkg_sz = types.SimpleNamespace(
            name="foo", version="1.0-1", download_size=0, size=2048, db=types.SimpleNamespace(name="core")
        )
        with patch.object(commands, "console", con), patch(
            "subprocess.run",
            return_value=subprocess.CompletedProcess(
                ["pacman"],
                0,
                stdout=(
                    "https://m.example/foo-1.0-1-x86_64.pkg.tar.zst\n"
                    "https://m.example/weird.pkg.tar.zst\n"
                ),
            ),
        ), patch.object(
            commands.alpm_helper,
            "get_package",
            side_effect=lambda n: pkg_sz if n == "foo" else None,
        ):
            total = commands.simulate_apt_download_output(["pacman", "-S", "foo", "bar"], MagicMock())
            assert total == 2

        with patch("subprocess.run", side_effect=RuntimeError("boom")):
            assert commands.simulate_apt_download_output(["pacman", "-S", "foo"], MagicMock()) == 0

    def test_run_pacman_pty_fallback_and_download_parsing(self):
        con, _buf = _con(is_tty=True)
        lines = [
            "foo-1.0-1-x86_64 100.0 KiB 100%\n",
            "downloading bar-1.0-1-x86_64.pkg.tar.zst...\n",
            "",
        ]
        mock_proc = MagicMock()
        mock_proc.stdout.fileno.side_effect = io.UnsupportedOperation("no fd")
        mock_proc.stdout.readline.side_effect = lines
        mock_proc.returncode = 0
        mock_proc.poll.return_value = 0

        mock_prog = MagicMock()
        mock_prog.__enter__.return_value = mock_prog
        mock_prog.__exit__.return_value = False
        mock_prog.add_task.return_value = 1

        with patch.object(commands, "console", con), patch.object(
            commands, "Progress", return_value=mock_prog
        ), patch("subprocess.Popen", return_value=mock_proc), patch(
            "subprocess.run", side_effect=FileNotFoundError("no sync")
        ), patch("sys.stdin.isatty", return_value=False):
            assert commands.run_pacman_with_apt_output(["pacman", "-Sy"]) is True
