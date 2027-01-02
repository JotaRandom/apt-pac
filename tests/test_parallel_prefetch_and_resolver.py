"""Tests for parallel AUR source prefetching and interactive conflict resolution."""

import io
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from rich.console import Console

from apt_pac import aur, commands, ui


def _con():
    buf = io.StringIO()
    con = Console(
        file=buf,
        theme=ui.custom_theme,
        width=100,
        force_terminal=False,
        no_color=True,
        color_system=None,
    )
    return con, buf


def _make_installer(tmp_path):
    mock_cfg = MagicMock()
    mock_cfg.cache_dir = tmp_path
    mock_cfg.get.return_value = "auto"
    with patch("os.getuid", return_value=1000), patch.object(
        aur, "get_config", return_value=mock_cfg
    ):
        return aur.AurInstaller()


class TestParallelPrefetch:
    def test_prefetch_sources_single_and_split_dedup(self, tmp_path):
        installer = _make_installer(tmp_path)
        con, buf = _con()

        # Single PackageBase skips thread pool prefetch
        with patch.object(ui, "console", con), patch.object(
            installer, "_download_source_silent"
        ) as mock_dl:
            assert installer._prefetch_sources([{"Name": "a", "PackageBase": "a"}]) == set()
            assert (
                installer._prefetch_sources(
                    [
                        {"Name": "a-1", "PackageBase": "a"},
                        {"Name": "a-2", "PackageBase": "a"},
                    ]
                )
                == set()
            )
            mock_dl.assert_not_called()

        # Multiple distinct PackageBases download concurrently & split pkgs deduplicate
        active = 0
        max_active = 0
        lock = threading.Lock()
        seen_bases = []

        def fake_dl(base, target_dir, verbose):
            nonlocal active, max_active
            with lock:
                seen_bases.append(base)
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.05)
            with lock:
                active -= 1
            return True

        queue = [
            {"Name": "pkg-a", "PackageBase": "base-a"},
            {"Name": "pkg-a-sub", "PackageBase": "base-a"},
            {"Name": "pkg-b", "PackageBase": "base-b"},
            {"Name": "pkg-c", "PackageBase": "base-c"},
        ]
        with patch.object(ui, "console", con), patch.object(
            installer, "_download_source_silent", side_effect=fake_dl
        ):
            prefetched = installer._prefetch_sources(queue)

        assert prefetched == {"base-a", "base-b", "base-c"}
        assert sorted(seen_bases) == ["base-a", "base-b", "base-c"]
        assert max_active >= 2
        out = buf.getvalue()
        assert "Get:1" in out and "Get:2" in out and "Get:3" in out

    def test_prefetch_sources_failure_exits_and_build_pkg_skips_prefetched(self, tmp_path):
        installer = _make_installer(tmp_path)
        con, _buf = _con()
        queue = [
            {"Name": "a", "PackageBase": "a"},
            {"Name": "b", "PackageBase": "b"},
        ]
        with (
            patch.object(ui, "console", con),
            patch.object(
                installer,
                "_download_source_silent",
                side_effect=[True, RuntimeError("git boom")],
            ),
            patch.object(aur, "print_error") as err_mock,
            pytest.raises(SystemExit) as exc,
        ):
            installer._prefetch_sources(queue)
        assert exc.value.code == 1
        err_mock.assert_called_once()

        # When base is already in _prefetched_bases, _build_pkg skips download and discards base
        installer._prefetched_bases = {"a"}
        pkg_dir = installer.build_dir / "a"
        pkg_dir.mkdir(parents=True)
        built = pkg_dir / "a-1.0-1-x86_64.pkg.tar.zst"
        built.write_bytes(b"pkg")
        with (
            patch.object(ui, "console", con),
            patch.object(installer, "_download_source_silent") as mock_dl,
            patch("apt_pac.pkgbuild_review.review_pkgbuild", return_value=True),
            patch("os.getuid", return_value=1000),
            patch("subprocess.run"),
            patch.object(installer, "_collect_built_packages", return_value=[built]),
        ):
            assert installer._build_pkg({"Name": "a", "PackageBase": "a"}, False, True) == [built]
            mock_dl.assert_not_called()
            assert "a" not in installer._prefetched_bases


class TestInteractiveConflictResolver:
    def test_drop_from_queue_transitive(self):
        queue = [
            {"Name": "base", "Depends": []},
            {"Name": "mid", "Depends": ["base>=1.0"]},
            {"Name": "top", "MakeDepends": ["mid"]},
            {"Name": "other", "Depends": []},
        ]
        rem, dropped = aur._drop_from_queue(queue, {"base"})
        assert [p["Name"] for p in rem] == ["other"]
        assert dropped == ["base", "mid", "top"]

    def test_interactive_queue_conflict_choices(self):
        queue = [
            {"Name": "yay", "Version": "12.4-1", "Conflicts": ["yay-git"]},
            {"Name": "yay-git", "Version": "12.4.r1-1", "Conflicts": ["yay"]},
        ]
        con, buf = _con()
        with patch.object(ui, "console", con):
            # Invalid input then choose 1 (remove yay)
            with patch.object(con, "input", side_effect=["x", "1"]):
                rem, ok = aur.resolve_aur_conflicts_interactive(
                    queue, installed_packages=[], interactive=True
                )
            assert ok is True
            assert [p["Name"] for p in rem] == ["yay-git"]

            # Choose 2 (remove yay-git)
            with patch.object(con, "input", return_value="2"):
                rem2, ok2 = aur.resolve_aur_conflicts_interactive(
                    queue, installed_packages=[], interactive=True
                )
            assert ok2 is True
            assert [p["Name"] for p in rem2] == ["yay"]

            # Choose 0 or EOF aborts
            with patch.object(con, "input", return_value="0"):
                assert aur.resolve_aur_conflicts_interactive(
                    queue, installed_packages=[], interactive=True
                ) == ([], False)
            with patch.object(con, "input", side_effect=EOFError()):
                assert aur.resolve_aur_conflicts_interactive(
                    queue, installed_packages=[], interactive=True
                ) == ([], False)

        assert "Please enter a valid option." in buf.getvalue()

    def test_interactive_official_installed_and_noninteractive(self):
        off_pkg = SimpleNamespace(name="official-tool", version="1.0-1", provides=[], conflicts=[])
        q_off = [{"Name": "aur-tool", "Version": "1.0-1", "Conflicts": ["official-tool"]}]
        con, _buf = _con()
        with (
            patch.object(ui, "console", con),
            patch("apt_pac.alpm_helper.get_package", return_value=off_pkg),
        ):
            # Non-interactive raises PackageConflictError
            with pytest.raises(aur.PackageConflictError):
                aur.resolve_aur_conflicts_interactive(
                    q_off, official_deps={"official-tool"}, installed_packages=[], interactive=False
                )
            # Interactive skip removes aur-tool -> empty queue
            with patch.object(con, "input", return_value="1"):
                rem, ok = aur.resolve_aur_conflicts_interactive(
                    q_off, official_deps={"official-tool"}, installed_packages=[], interactive=True
                )
            assert ok is True and rem == []

        # Installed conflict: y, s (skip), n, auto_confirm
        loc_pkg = SimpleNamespace(name="yay", version="12.0-1", provides=[], conflicts=[])
        q_inst = [{"Name": "yay-git", "Version": "12.1-1", "Conflicts": ["yay"]}]
        with patch.object(ui, "console", con):
            with patch.object(con, "input", return_value="y"):
                assert aur.resolve_aur_conflicts_interactive(
                    q_inst, installed_packages=[loc_pkg], interactive=True
                )[1] is True
            with patch.object(con, "input", return_value="s"):
                rem_s, ok_s = aur.resolve_aur_conflicts_interactive(
                    q_inst, installed_packages=[loc_pkg], interactive=True
                )
                assert ok_s is True and rem_s == []
            with patch.object(con, "input", return_value="n"):
                assert aur.resolve_aur_conflicts_interactive(
                    q_inst, installed_packages=[loc_pkg], interactive=True
                ) == ([], False)
            assert aur.resolve_aur_conflicts_interactive(
                q_inst, installed_packages=[loc_pkg], auto_confirm=True
            )[1] is True

    def test_installer_and_upgrade_interactive_conflict_wiring(self, tmp_path):
        installer = _make_installer(tmp_path)
        con, _buf = _con()
        q = [
            {"Name": "yay", "Version": "12.4-1", "Conflicts": ["yay-git"]},
            {"Name": "yay-git", "Version": "12.4.r1-1", "Conflicts": ["yay"]},
        ]
        # Installer resolves interactively, skips yay, builds yay-git
        with (
            patch.object(ui, "console", con),
            patch("sys.stdin.isatty", return_value=True),
            patch.object(
                aur,
                "resolve_aur_conflicts_interactive",
                return_value=([q[1]], True),
            ) as mock_res,
            patch.object(
                installer, "_build_pkg", return_value=[tmp_path / "yay-git.pkg.tar.zst"]
            ) as mock_build,
            patch("apt_pac.commands.run_pacman_with_apt_output", return_value=True),
            patch("apt_pac.aur.vcs.record_installed_vcs"),
        ):
            installer.install(["yay", "yay-git"], build_queue=q, skip_summary=True)
            mock_res.assert_called_once()
            assert mock_build.call_args.args[0]["Name"] == "yay-git"

        # Installer exits cleanly when interactive resolver aborts
        with (
            patch.object(ui, "console", con),
            patch("sys.stdin.isatty", return_value=True),
            patch.object(aur, "resolve_aur_conflicts_interactive", return_value=([], False)),
            pytest.raises(SystemExit) as exc_abort,
        ):
            installer.install(["yay", "yay-git"], build_queue=q, skip_summary=True)
        assert exc_abort.value.code == 0

        # _cmd_upgrade resolves interactively and keeps only surviving AUR candidate
        mock_cfg = MagicMock()
        mock_cfg.get.side_effect = (
            lambda s, k, d=None: "apt-pac"
            if k == "show_output"
            else (1 if k == "verbosity" else d)
        )
        with (
            patch.object(commands, "console", con),
            patch.object(ui, "console", con),
            patch.object(commands, "get_config", return_value=mock_cfg),
            patch("os.getuid", return_value=0),
            patch("sys.stdin.isatty", return_value=True),
            patch.object(commands, "sync_databases"),
            patch.object(commands.alpm_helper, "reset_handle"),
            patch.object(commands.alpm_helper, "get_available_updates", return_value=[]),
            patch.object(commands.alpm_helper, "get_installed_packages", return_value=[]),
            patch.object(
                commands.aur,
                "check_updates",
                return_value=[
                    {"name": "yay", "current": "12.3-1", "new": "12.4-1"},
                    {"name": "yay-git", "current": "12.3.r1-1", "new": "12.4.r1-1"},
                ],
            ),
            patch.object(commands.aur, "AurResolver") as mock_r,
            patch.object(
                commands.aur,
                "resolve_aur_conflicts_interactive",
                return_value=([q[1]], True),
            ),
            patch.object(
                commands.aur,
                "get_resolved_package_info",
                return_value=[("yay-git", "12.4.r1-1")],
            ),
            patch.object(commands, "show_summary", return_value=False) as mock_sum,
        ):
            mock_r.return_value.resolve.return_value = q
            mock_r.return_value.official_deps = set()
            commands.execute_command("upgrade", [])
            assert mock_sum.call_args.kwargs["aur_upgrades"] == [
                ("yay-git", "12.3.r1-1", "12.4.r1-1")
            ]

    def test_aur_remaining_edge_cases(self, tmp_path):
        con, _buf = _con()
        # Non-interactive fatal conflict delegates to check_aur_conflicts (returns tuple when not raised)
        q_fatal = [{"Name": "pkg-a", "Version": "1.0", "Conflicts": ["pkg-b"]}]
        conflict_rev = aur.AurConflict(
            package="pkg-b",
            target="pkg-a",
            constraint="pkg-b",
            scope="queue",
            reverse=True,
        )
        with (
            patch.object(ui, "console", con),
            patch.object(aur, "detect_aur_conflicts", return_value=[conflict_rev]),
            patch.object(aur, "check_aur_conflicts", return_value=False),
        ):
            assert aur.resolve_aur_conflicts_interactive(
                q_fatal, interactive=False
            ) == (q_fatal, False)

        # Interactive fatal reverse conflict prints reverse wording and aborts on '0'
        with (
            patch.object(ui, "console", con),
            patch.object(aur, "detect_aur_conflicts", return_value=[conflict_rev]),
            patch.object(con, "input", return_value="0"),
        ):
            assert aur.resolve_aur_conflicts_interactive(
                q_fatal, interactive=True
            ) == ([], False)

        # Interactive installed reverse conflict + EOF returns ([], False)
        inst_rev = aur.AurConflict(
            package="pkg-a",
            target="installed-b",
            constraint="pkg-a",
            scope="installed",
            reverse=True,
        )
        with (
            patch.object(ui, "console", con),
            patch.object(aur, "detect_aur_conflicts", return_value=[inst_rev]),
            patch.object(con, "input", side_effect=EOFError()),
        ):
            assert aur.resolve_aur_conflicts_interactive(
                q_fatal, interactive=True
            ) == ([], False)

        # find_aur_providers / find_aur_replacements return [] when matches lack Name
        with patch.object(aur, "search_aur", return_value=[{"Name": ""}]):
            assert aur.find_aur_providers("virt") == []
            assert aur.find_aur_replacements("old") == []

        # Installer returns cleanly with "Nothing to do." when resolver empties queue
        installer = _make_installer(tmp_path)
        with (
            patch.object(ui, "console", con),
            patch("sys.stdin.isatty", return_value=True),
            patch.object(
                aur, "resolve_aur_conflicts_interactive", return_value=([], True)
            ),
        ):
            installer.install(["yay"], build_queue=q_fatal, skip_summary=True)

        # _expand_aur_ssh_key edge cases ("~" as root and non-root "~other/key")
        with (
            patch("os.getuid", return_value=0),
            patch.object(aur, "_resolve_build_user_home", return_value=Path("/home/builder")),
        ):
            assert aur._expand_aur_ssh_key("~") == "/home/builder"
        with (
            patch("os.getuid", return_value=1000),
            patch("os.path.expanduser", return_value="/home/other/id_ed25519"),
        ):
            assert aur._expand_aur_ssh_key("~other/id_ed25519") == "/home/other/id_ed25519"
