"""Coverage tests for transactions & dispatch in src/apt_pac/commands.py."""

import io
import os
import subprocess
import types
from unittest.mock import MagicMock, patch

import pytest
from rich.console import Console

from apt_pac import commands, ui


def _con(width=100):
    buf = io.StringIO()
    c = Console(
        file=buf,
        theme=ui.custom_theme,
        width=width,
        force_terminal=False,
        no_color=True,
    )
    return c, buf


def _cfg(**overrides):
    cfg = MagicMock()
    defaults = {
        "show_output": "apt-pac",
        "force_colors": False,
        "verbosity": 1,
        "show_pacman_command": False,
        "always_sync_files": True,
        "check_vcs_updates": True,
        "warn_partial_upgrades": False,
    }
    defaults.update(overrides)
    cfg.get.side_effect = lambda s, k, d=None: defaults.get(k, d)
    return cfg


class TestCmdInstallEdges:
    def test_cached_plus_official_and_aur_branches(self, tmp_path):
        con, _buf = _con()
        cached_file = tmp_path / "pkg1-1.0-1-x86_64.pkg.tar.zst"
        cached_file.write_bytes(b"pkg")

        with patch.object(commands, "console", con), patch.object(
            ui, "console", con
        ), patch.object(commands.aur, "is_valid_package", return_value=False), patch.object(
            commands.alpm_helper,
            "find_cached_package",
            return_value=("1.0-1", cached_file),
        ), patch.object(
            commands.alpm_helper, "get_local_package", side_effect=RuntimeError("no db")
        ), patch.object(
            commands.aur, "is_in_official_repos", side_effect=lambda n: n == "vim"
        ), patch.object(
            commands.aur, "get_aur_info", return_value=[]
        ), patch.object(
            commands, "get_config", return_value=_cfg()
        ):
            # Simulation mode with cached + official
            res = commands._cmd_install(
                "install", ["pkg1=1.0-1", "vim"], False, False, False, False, True
            )
            assert res == (["pacman", "-S", "vim"], False)

            # Real mode with cached + official + pacman show_output failing
            with patch.object(
                commands, "get_config", return_value=_cfg(show_output="pacman")
            ), patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(["pacman"], 1),
            ), pytest.raises(SystemExit):
                commands._cmd_install(
                    "install", ["pkg1=1.0-1", "vim"], True, False, True, False, False
                )

            # Real mode with cached + official + apt-pac output failing
            with patch.object(
                commands, "run_pacman_with_apt_output", return_value=False
            ), pytest.raises(SystemExit):
                commands._cmd_install(
                    "install", ["pkg1=1.0-1", "vim"], False, False, True, False, False
                )

            # Real mode cached + official OSError
            with patch.object(
                commands, "get_config", return_value=_cfg(show_output="pacman")
            ), patch("subprocess.run", side_effect=OSError("no pacman")), pytest.raises(
                SystemExit
            ):
                commands._cmd_install(
                    "install", ["pkg1=1.0-1", "vim"], False, False, True, False, False
                )

    def test_install_aur_simulation_and_failures(self):
        con, _buf = _con()
        with patch.object(commands, "console", con), patch.object(
            ui, "console", con
        ), patch.object(commands.aur, "is_valid_package", return_value=False), patch.object(
            commands.aur, "is_in_official_repos", side_effect=lambda n: n == "vim"
        ), patch.object(
            commands.aur, "get_aur_info", return_value=[{"Name": "yay"}]
        ):
            # Simulation with official + AUR
            with patch.object(commands, "show_summary") as sum_mock:
                assert (
                    commands._cmd_install(
                        "install", ["vim", "yay"], False, False, False, False, True
                    )
                    is None
                )
                sum_mock.assert_called_once()

            # Real install official fails (OSError)
            with patch("subprocess.run", side_effect=OSError("no pacman")), pytest.raises(
                SystemExit
            ):
                commands._cmd_install(
                    "install", ["vim", "yay"], True, True, True, False, False
                )

            # Real install official nonzero
            with patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(["pacman"], 2),
            ), pytest.raises(SystemExit) as exc:
                commands._cmd_install(
                    "install", ["vim", "yay"], False, False, False, False, False
                )
            assert exc.value.code == 2

            # Real AUR install KeyboardInterrupt and generic Exception
            fake_inst = MagicMock()
            fake_inst.install.side_effect = KeyboardInterrupt()
            with patch.object(commands.aur, "AurInstaller", return_value=fake_inst), pytest.raises(
                SystemExit
            ) as e_ki:
                commands._cmd_install("install", ["yay"], False, False, True, False, False)
            assert e_ki.value.code == 130

            fake_inst.install.side_effect = RuntimeError("build fail")
            with patch.object(commands.aur, "AurInstaller", return_value=fake_inst), pytest.raises(
                SystemExit
            ) as e_err:
                commands._cmd_install("install", ["yay"], False, False, True, False, False)
            assert e_err.value.code == 1

    def test_install_missing_version_with_many_cached_and_unable_to_locate(self):
        con, buf = _con()
        many = [(f"1.{i}-1", MagicMock()) for i in range(12)]
        with patch.object(commands, "console", con), patch.object(
            ui, "console", con
        ), patch.object(commands.aur, "is_valid_package", return_value=False), patch.object(
            commands.alpm_helper, "find_cached_package", return_value=None
        ), patch.object(
            commands.alpm_helper, "get_package", side_effect=RuntimeError("no db")
        ), patch.object(
            commands.alpm_helper, "list_cached_packages", return_value=many
        ), pytest.raises(SystemExit) as exc:
            commands._cmd_install("install", ["foo=9.9-1"], False, False, False, False, False)
        assert exc.value.code == 100
        assert "..." in buf.getvalue()

        with patch.object(commands, "console", con), patch.object(
            commands.aur, "is_valid_package", return_value=False
        ), patch.object(commands.aur, "is_in_official_repos", return_value=False), patch.object(
            commands.aur, "get_aur_info", return_value=[]
        ), patch.object(
            commands.alpm_helper, "find_official_replacement", return_value=None
        ), patch.object(
            commands.aur, "find_aur_providers", return_value=[]
        ), patch.object(
            commands.aur, "find_aur_replacements", return_value=[]
        ), pytest.raises(SystemExit) as exc2:
            commands._cmd_install("install", ["ghostpkg"], False, False, False, False, False)
        assert exc2.value.code == 100


class TestCmdUpdateAndUpgrade:
    def test_cmd_update_pacman_and_apt_modes(self):
        con, _buf = _con()
        # pacman mode success + -Fy OSError
        with patch.object(commands, "console", con), patch(
            "subprocess.run",
            side_effect=[subprocess.CompletedProcess(["pacman"], 0), OSError("no fy")],
        ), patch.object(commands.alpm_helper, "reset_handle"):
            commands._cmd_update(
                ["pacman", "-Sy"],
                ["pacman", "-Sy"],
                _cfg(show_output="pacman"),
                "pacman",
                True,
                1,
                False,
                False,
            )

        # pacman mode OSError on main command
        with patch.object(commands, "console", con), patch(
            "subprocess.run", side_effect=OSError("no pacman")
        ), pytest.raises(SystemExit):
            commands._cmd_update(
                ["pacman", "-Sy"],
                ["pacman", "-Sy"],
                _cfg(show_output="pacman"),
                "pacman",
                False,
                0,
                False,
                False,
            )

        # pacman mode nonzero
        with patch.object(commands, "console", con), patch(
            "subprocess.run", return_value=subprocess.CompletedProcess(["pacman"], 1)
        ), pytest.raises(SystemExit):
            commands._cmd_update(
                ["pacman", "-Sy"],
                ["pacman", "-Sy"],
                _cfg(show_output="pacman"),
                "pacman",
                False,
                0,
                False,
                False,
            )

        # apt-pac mode with only_aur note and -Fy
        with patch.object(commands, "console", con), patch.object(
            commands, "sync_databases"
        ), patch.object(commands.alpm_helper, "reset_handle"), patch.object(
            commands, "run_pacman_with_apt_output"
        ) as run_mock:
            commands._cmd_update(
                ["pacman", "-Sy"],
                ["pacman", "-Sy"],
                _cfg(),
                "apt-pac",
                True,
                1,
                True,
                False,
            )
            run_mock.assert_called_once()

    def test_cmd_upgrade_pacman_mode_and_selective_flags(self):
        con, _buf = _con()
        # dist-upgrade ignores --aur
        with patch.object(commands, "console", con), patch.object(
            commands, "sync_databases"
        ), patch.object(commands.alpm_helper, "reset_handle"), patch.object(
            commands.alpm_helper, "get_available_updates", return_value=[]
        ), patch.object(commands.aur, "check_updates", return_value=[]), patch.object(
            commands, "show_summary", return_value=False
        ):
            commands._cmd_upgrade(
                "dist-upgrade",
                [],
                ["pacman", "-Syu"],
                _cfg(),
                "apt-pac",
                False,
                True,
                False,
                0,
                False,
                False,
                True,
            )

        # pacman mode official + AUR failure
        with patch.object(commands, "console", con), patch(
            "subprocess.run",
            side_effect=[subprocess.CompletedProcess(["pacman"], 0), OSError("no fy")],
        ), patch.object(commands.alpm_helper, "reset_handle"), patch.object(
            commands.aur, "check_updates", side_effect=RuntimeError("aur boom")
        ), pytest.raises(SystemExit):
            commands._cmd_upgrade(
                "upgrade",
                [],
                ["pacman", "-Syu"],
                _cfg(show_output="pacman"),
                "pacman",
                False,
                True,
                False,
                1,
                True,
                False,
                False,
            )

        # pacman mode official OSError
        with patch.object(commands, "console", con), patch(
            "subprocess.run", side_effect=OSError("no pacman")
        ), pytest.raises(SystemExit):
            commands._cmd_upgrade(
                "upgrade",
                [],
                ["pacman", "-Syu"],
                _cfg(show_output="pacman"),
                "pacman",
                False,
                True,
                False,
                0,
                False,
                False,
                False,
            )

        # pacman mode official nonzero
        with patch.object(commands, "console", con), patch(
            "subprocess.run", return_value=subprocess.CompletedProcess(["pacman"], 1)
        ), pytest.raises(SystemExit):
            commands._cmd_upgrade(
                "upgrade",
                [],
                ["pacman", "-Syu"],
                _cfg(show_output="pacman"),
                "pacman",
                False,
                True,
                False,
                0,
                False,
                False,
                False,
            )


class TestExecuteCommandDispatch:
    def test_execute_command_easter_eggs_and_flags(self):
        con, buf = _con()
        with patch.object(commands, "console", con), patch.object(
            ui, "console", con
        ), patch.object(commands, "get_config", return_value=_cfg()), patch(
            "apt_pac.logger.log_action"
        ):
            commands.execute_command("moo", [])
            assert "mooed today" in buf.getvalue()

            with patch.object(ui, "is_linux_console", return_value=True):
                commands.execute_command("pacman", [])
            with patch.object(ui, "is_linux_console", return_value=False):
                commands.execute_command("pacman", [])
            assert "Waka waka" in buf.getvalue()

            # --fix-broken as non-root and root
            with patch("subprocess.run"), patch("os.getuid", return_value=1000):
                commands.execute_command("install", ["--fix-broken"])
            with patch("subprocess.run"), patch("os.getuid", return_value=0):
                commands.execute_command("install", ["-f"])

            # --only-upgrade skipping non-installed -> nothing to do
            with patch.object(commands.alpm_helper, "get_local_package", return_value=None):
                commands.execute_command("install", ["--only-upgrade", "ghost"])

            # --no-install-recommends + simulate
            with patch.object(
                commands, "_cmd_install", return_value=(["pacman", "-S", "vim"], False)
            ), patch.object(commands, "show_summary"):
                commands.execute_command("install", ["--no-install-recommends", "-s", "vim"])

            # Non-root update & install permission errors
            with patch("os.getuid", return_value=1000), pytest.raises(SystemExit) as e1:
                commands.execute_command("update", [])
            assert e1.value.code == 100
            with patch("os.getuid", return_value=1000), patch.object(
                commands, "check_safeguards"
            ), pytest.raises(SystemExit) as e2:
                commands.execute_command("remove", ["vim"])
            assert e2.value.code == 100

    def test_execute_command_subcommand_routes(self):
        con, _buf = _con()
        with patch.object(commands, "console", con), patch.object(
            ui, "console", con
        ), patch.object(commands, "get_config", return_value=_cfg()), patch(
            "apt_pac.logger.log_action"
        ), patch("os.getuid", return_value=0):
            for cmd_name, target in (
                ("depends", "_cmd_depends"),
                ("rdepends", "_cmd_rdepends"),
                ("clean", "_cmd_clean"),
                ("autoclean", "_cmd_autoclean"),
                ("policy", "_cmd_policy"),
                ("check", "_cmd_check"),
                ("pkgnames", "_cmd_pkgnames"),
                ("stats", "_cmd_stats"),
                ("news", "_cmd_news"),
                ("source", "_cmd_source"),
                ("build-dep", "_cmd_build_dep"),
                ("add-repository", "_cmd_add_repository"),
                ("madison", "_cmd_madison"),
                ("config", "_cmd_config"),
                ("config-diff", "_cmd_config_diff"),
                ("apt-key", "_cmd_apt_key"),
                ("showsrc", "_cmd_showsrc"),
                ("help", "_cmd_help"),
                ("edit-sources", "_cmd_edit_sources"),
                ("search", "_cmd_search_show"),
            ):
                with patch.object(commands, target) as mock_fn:
                    commands.execute_command(cmd_name, ["arg"])
                    mock_fn.assert_called_once()

            # scripts & dotty branches
            with patch("shutil.which", return_value="/usr/bin/pacscripts"):
                commands.execute_command("scripts", ["-s", "vim"])
            with patch("shutil.which", return_value=None):
                commands.execute_command("scripts", ["-s", "vim"])
            with patch("shutil.which", return_value=None), pytest.raises(SystemExit):
                commands.execute_command("dotty", ["vim"])
            with patch("shutil.which", return_value="/usr/bin/pactree"):
                commands.execute_command("dotty", ["-s", "vim"])

            # autoremove with no orphans
            with patch.object(commands.alpm_helper, "get_orphan_packages", return_value=[]):
                commands.execute_command("autoremove", ["-s"])

            # update simulation
            commands.execute_command("update", ["-s"])

            # show_output=pacman exec transaction error
            with patch.object(
                commands, "get_config", return_value=_cfg(show_output="pacman")
            ), patch("subprocess.run", side_effect=OSError("no pacman")), pytest.raises(
                SystemExit
            ):
                commands.execute_command("reinstall", ["vim"])

    def test_upgrade_and_execute_command_final_lines(self):
        con, _buf = _con()
        with patch.object(commands, "console", con), patch.object(
            ui, "console", con
        ), patch("apt_pac.logger.log_action"), patch("os.getuid", return_value=0):
            # Unknown command with close match and without
            with pytest.raises(SystemExit):
                commands.execute_command("instal", [])
            with pytest.raises(SystemExit):
                commands.execute_command("zzzzzzunknown", [])

            # Flags: --verbose, --download-only, --aur-only, --by=name, verbosity=0
            with patch.object(commands, "get_config", return_value=_cfg(verbosity=0)), patch.object(
                commands, "_cmd_search_show"
            ) as s_mock:
                commands.execute_command(
                    "search", ["--verbose", "--download-only", "--aur-only", "--by=name", "vim"]
                )
                s_mock.assert_called_once()

            # --only-upgrade with an installed package
            with patch.object(commands, "get_config", return_value=_cfg()), patch.object(
                commands.alpm_helper, "get_local_package", return_value=MagicMock()
            ), patch.object(
                commands, "_cmd_install", return_value=(["pacman", "-S", "vim"], False)
            ), patch.object(commands, "show_summary"):
                commands.execute_command("install", ["--only-upgrade", "-s", "vim"])

            # autoremove with orphans in simulation mode
            with patch.object(commands, "get_config", return_value=_cfg()), patch.object(
                commands.alpm_helper, "get_orphan_packages", return_value=[types.SimpleNamespace(name="orp")]
            ), patch.object(commands, "check_safeguards") as cg_mock:
                commands.execute_command("autoremove", ["-s"])
                cg_mock.assert_called_once()

            # local install with -y and run_pacman_with_apt_output returning False
            with patch.object(commands, "get_config", return_value=_cfg()), patch.object(
                commands, "_cmd_install", return_value=(["pacman", "-U", "a.pkg.tar.zst"], True)
            ), patch.object(
                commands, "run_pacman_with_apt_output", return_value=False
            ), pytest.raises(SystemExit):
                commands.execute_command("install", ["-y", "a.pkg.tar.zst"])

            # --download-only appends -w to install
            with patch.object(commands, "get_config", return_value=_cfg()), patch.object(
                commands, "_cmd_install", return_value=(["pacman", "-S", "vim"], False)
            ), patch.object(
                commands, "show_summary", return_value=True
            ), patch.object(
                commands, "run_pacman_with_apt_output", return_value=True
            ) as run_mock:
                commands.execute_command("install", ["--download-only", "-y", "vim"])
                assert "-w" in run_mock.call_args.args[0]

            # _cmd_upgrade only_official
            with patch.object(commands, "sync_databases"), patch.object(
                commands.alpm_helper, "reset_handle"
            ), patch.object(
                commands.alpm_helper, "get_available_updates", return_value=[]
            ), patch.object(commands, "show_summary", return_value=False):
                commands._cmd_upgrade(
                    "upgrade", [], ["pacman", "-Syu"], _cfg(), "apt-pac", False, True, False, 0, False, True, False
                )

            # _cmd_upgrade pacman mode installs AUR updates
            fake_inst = MagicMock()
            with patch("subprocess.run", return_value=subprocess.CompletedProcess(["pacman"], 0)), patch.object(
                commands.alpm_helper, "reset_handle"
            ), patch.object(
                commands.aur, "check_updates", return_value=[{"name": "yay", "current": "1", "new": "2"}]
            ), patch.object(commands.aur, "AurInstaller", return_value=fake_inst):
                commands._cmd_upgrade(
                    "upgrade",
                    [],
                    ["pacman", "-Syu"],
                    _cfg(show_output="pacman", always_sync_files=False),
                    "pacman",
                    False,
                    True,
                    False,
                    0,
                    False,
                    False,
                    False,
                )
            fake_inst.install.assert_called_once()

            # _cmd_upgrade apt-pac mode: resolver error, upgrade failure, AUR error
            with patch.object(commands, "sync_databases"), patch.object(
                commands.alpm_helper, "reset_handle"
            ), patch.object(
                commands.alpm_helper, "get_available_updates", return_value=[("vim", "1", "2")]
            ), patch.object(
                commands.aur, "check_updates", return_value=[{"name": "yay", "current": "1", "new": "2"}]
            ), patch.object(
                commands.aur.AurResolver, "resolve", side_effect=RuntimeError("res fail")
            ), patch.object(commands, "show_summary", return_value=True), patch.object(
                commands, "run_pacman_with_apt_output", return_value=False
            ), pytest.raises(SystemExit):
                commands._cmd_upgrade(
                    "upgrade",
                    ["extra"],
                    ["pacman", "-Syu"],
                    _cfg(),
                    "apt-pac",
                    False,
                    True,
                    True,
                    1,
                    False,
                    False,
                    False,
                )

            # _cmd_upgrade apt-pac mode: official succeeds, AUR installer raises
            fake_res = MagicMock()
            fake_res.resolve.return_value = [{"Name": "yay"}, {"Name": "dep-aur", "Version": "1.0"}]
            fake_res.official_deps = set()
            fake_inst2 = MagicMock()
            fake_inst2.install.side_effect = RuntimeError("aur fail")
            with patch.object(commands, "sync_databases"), patch.object(
                commands.alpm_helper, "reset_handle"
            ), patch.object(
                commands.alpm_helper, "get_available_updates", return_value=[]
            ), patch.object(
                commands.aur, "check_updates", return_value=[{"name": "yay", "current": "1", "new": "2"}]
            ), patch.object(
                commands.aur, "AurResolver", return_value=fake_res
            ), patch.object(
                commands.aur, "AurInstaller", return_value=fake_inst2
            ), patch.object(commands, "show_summary", return_value=True), patch.object(
                commands, "run_pacman_with_apt_output", return_value=True
            ), patch.object(commands, "print_error") as err_mock:
                commands._cmd_upgrade(
                    "upgrade",
                    [],
                    ["pacman", "-Syu"],
                    _cfg(),
                    "apt-pac",
                    False,
                    True,
                    False,
                    1,
                    False,
                    False,
                    False,
                )
            assert any("aur fail" in str(c) for c in err_mock.call_args_list)
