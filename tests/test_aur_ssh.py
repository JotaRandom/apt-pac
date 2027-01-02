"""Tests for `apt-pac aur` SSH actions, AUR-only mirrors, and [aur] config."""

import io
import subprocess
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from rich.console import Console

from apt_pac import aur, commands, config as cfg_mod, ui


def _con(width=100):
    buf = io.StringIO()
    con = Console(
        file=buf,
        theme=ui.custom_theme,
        width=width,
        force_terminal=False,
        no_color=True,
        color_system=None,
    )
    return con, buf


def _make_cfg(ssh_key="", ssh_host="aur.archlinux.org", ssh_user="aur"):
    cfg = MagicMock()
    values = {
        "show_output": "apt-pac",
        "force_colors": False,
        "verbosity": 1,
        "show_pacman_command": False,
        "warn_partial_upgrades": False,
        "always_sync_files": True,
        "check_vcs_updates": True,
        "build_user": "auto",
        "privilege_tool": "auto",
        "ssh_key": ssh_key,
        "ssh_host": ssh_host,
        "ssh_user": ssh_user,
    }
    cfg.get.side_effect = lambda s, k, d=None: values.get(k, d)
    return cfg


class TestAurConfigValidation:
    def test_validate_aur_section_defaults(self, tmp_path, monkeypatch):
        monkeypatch.setattr(cfg_mod, "_get_config_dir", lambda: tmp_path / "cfg")
        monkeypatch.setattr(cfg_mod, "_get_cache_dir", lambda _c=None: tmp_path / "cache")
        c = cfg_mod.Config()
        bad = {"aur": {"ssh_key": 123, "ssh_host": "   ", "ssh_user": None}}
        assert c._validate_config(bad) is True
        assert bad["aur"] == {
            "ssh_key": "",
            "ssh_host": "aur.archlinux.org",
            "ssh_user": "aur",
        }


class TestAurSshHelpers:
    def test_resolve_aur_pkgbase(self):
        assert aur.resolve_aur_pkgbase("   ") is None
        with patch.object(aur, "get_aur_info", return_value=[]):
            assert aur.resolve_aur_pkgbase("missing") is None
        with patch.object(
            aur,
            "get_aur_info",
            return_value=[{"Name": "yay-bin", "PackageBase": "yay-bin-base"}],
        ):
            assert aur.resolve_aur_pkgbase("yay-bin") == "yay-bin-base"

    def test_build_aur_ssh_command_and_key_expansion(self, tmp_path):
        cmd_default = aur.build_aur_ssh_command("vote", "yay", config=_make_cfg())
        assert cmd_default == ["ssh", "aur@aur.archlinux.org", "vote", "yay"]

        cmd_flag = aur.build_aur_ssh_command(
            "flag", "my-pkg", comment="upstream 2.0 out", config=_make_cfg()
        )
        assert cmd_flag == [
            "ssh",
            "aur@aur.archlinux.org",
            "flag",
            "my-pkg",
            "'upstream 2.0 out'",
        ]

        key_path = tmp_path / ".ssh" / "aur"
        fake_home = tmp_path
        with (
            patch("os.getuid", return_value=0),
            patch.object(aur, "_resolve_build_user_home", return_value=fake_home),
        ):
            cmd_root = aur.build_aur_ssh_command(
                "unvote", "yay", config=_make_cfg(ssh_key="~/.ssh/aur")
            )
        assert cmd_root == [
            "ssh",
            "-i",
            str(key_path),
            "-o",
            "IdentitiesOnly=yes",
            "aur@aur.archlinux.org",
            "unvote",
            "yay",
        ]

    def test_run_aur_ssh_action_all_outcomes(self, tmp_path):
        assert aur.run_aur_ssh_action("bad", "yay")[0] is False
        assert aur.run_aur_ssh_action("flag", "yay", comment="   ") == (
            False,
            "empty_comment",
        )

        ok_sim, sim_cmd = aur.run_aur_ssh_action(
            "vote", "yay", config=_make_cfg(), simulate=True
        )
        assert ok_sim is True and "aur@aur.archlinux.org vote yay" in sim_cmd

        with patch("shutil.which", return_value=None):
            assert aur.run_aur_ssh_action("vote", "yay", config=_make_cfg()) == (
                False,
                "ssh_missing",
            )

        missing_key = tmp_path / "missing_key"
        with patch("shutil.which", return_value="/usr/bin/ssh"):
            ok_k, msg_k = aur.run_aur_ssh_action(
                "vote", "yay", config=_make_cfg(ssh_key=str(missing_key))
            )
            assert not ok_k and msg_k == f"key_missing:{missing_key}"

        key_file = tmp_path / "aur_key"
        key_file.write_text("KEY", encoding="utf-8")
        with (
            patch("shutil.which", return_value="/usr/bin/ssh"),
            patch("os.getuid", return_value=0),
            patch.object(aur, "_get_real_build_user", return_value="alice"),
            patch.object(
                aur,
                "get_privilege_command",
                side_effect=lambda u, c: ["sudo", "-u", u, *c],
            ),
            patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(["ssh"], 0, stdout="Voted!\n", stderr=""),
            ) as mock_run,
        ):
            ok, out = aur.run_aur_ssh_action(
                "vote", "yay", config=_make_cfg(ssh_key=str(key_file))
            )
            assert ok is True and out == "Voted!"
            assert mock_run.call_args.args[0][:3] == ["sudo", "-u", "alice"]

        with (
            patch("shutil.which", return_value="/usr/bin/ssh"),
            patch("os.getuid", return_value=1000),
            patch("subprocess.run", side_effect=OSError("network down")),
        ):
            ok, msg = aur.run_aur_ssh_action("vote", "yay", config=_make_cfg())
            assert not ok and "network down" in msg

        with (
            patch("shutil.which", return_value="/usr/bin/ssh"),
            patch("os.getuid", return_value=1000),
            patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(
                    ["ssh"], 255, stdout="", stderr="Permission denied (publickey)."
                ),
            ),
        ):
            ok, msg = aur.run_aur_ssh_action("vote", "yay", config=_make_cfg())
            assert not ok and "Permission denied" in msg


class TestCmdAurAndMirrors:
    def test_aur_quick_help(self):
        for args in ([], ["-h"], ["--help"]):
            con, buf = _con()
            with (
                patch.object(commands, "console", con),
                patch.object(ui, "console", con),
                patch.object(commands, "get_config", return_value=_make_cfg()),
                patch("apt_pac.logger.log_action"),
            ):
                commands.execute_command("aur", args)
            out = buf.getvalue()
            assert "Usage:" in out
            assert "[args...]" in out
            for sub in ("vote", "unvote", "flag", "unflag", "search", "show", "update", "upgrade"):
                assert sub in out

    def test_aur_vote_unvote_unflag_and_errors(self):
        con, buf = _con()
        with (
            patch.object(commands, "console", con),
            patch.object(ui, "console", con),
            patch.object(commands, "get_config", return_value=_make_cfg()),
            patch("apt_pac.logger.log_action"),
        ):
            # Missing target
            with pytest.raises(SystemExit):
                commands.execute_command("aur", ["vote"])

            # Unknown subcommand
            with pytest.raises(SystemExit):
                commands.execute_command("aur", ["bogus"])

            # Official repo package error
            with (
                patch.object(aur, "resolve_aur_pkgbase", return_value=None),
                patch.object(aur, "is_in_official_repos", return_value=True),
                pytest.raises(SystemExit),
            ):
                commands.execute_command("aur", ["vote", "vim"])

            # Not found in AUR error
            with (
                patch.object(aur, "resolve_aur_pkgbase", return_value=None),
                patch.object(aur, "is_in_official_repos", return_value=False),
                pytest.raises(SystemExit),
            ):
                commands.execute_command("aur", ["vote", "ghostpkg"])

            # Simulation success
            with (
                patch.object(aur, "resolve_aur_pkgbase", return_value="yay"),
                patch.object(
                    aur,
                    "run_aur_ssh_action",
                    return_value=(True, "ssh aur@aur.archlinux.org vote yay"),
                ),
            ):
                commands.execute_command("aur", ["vote", "-s", "yay"])

            # Empty stdout success prints friendly fallback
            with (
                patch.object(aur, "resolve_aur_pkgbase", return_value="yay"),
                patch.object(aur, "run_aur_ssh_action", return_value=(True, "")),
            ):
                commands.execute_command("aur", ["unvote", "yay"])
                commands.execute_command("aur", ["unflag", "yay"])

            # Failure hints: ssh_missing, key_missing, Permission denied
            for err_detail in (
                "ssh_missing",
                "key_missing:/home/u/.ssh/aur",
                "Permission denied (publickey).",
            ):
                with (
                    patch.object(aur, "resolve_aur_pkgbase", return_value="yay"),
                    patch.object(aur, "run_aur_ssh_action", return_value=(False, err_detail)),
                    pytest.raises(SystemExit),
                ):
                    commands.execute_command("aur", ["vote", "yay"])

        out = buf.getvalue()
        assert "official repositories" in out
        assert "Simulation:" in out
        assert "Removed vote from 'yay'." in out
        assert "Unflagged 'yay'." in out
        assert "sudo pacman -S openssh" in out
        assert "My Account -> SSH Public Keys" in out

    def test_aur_flag_comment_modes(self):
        con, buf = _con()
        with (
            patch.object(commands, "console", con),
            patch.object(ui, "console", con),
            patch.object(commands, "get_config", return_value=_make_cfg()),
            patch("apt_pac.logger.log_action"),
        ):
            with pytest.raises(SystemExit):
                commands.execute_command("aur", ["flag"])
            with pytest.raises(SystemExit):
                commands.execute_command("aur", ["flag", "yay"])

            with (
                patch.object(aur, "resolve_aur_pkgbase", return_value="yay"),
                patch.object(aur, "run_aur_ssh_action", return_value=(True, "")) as mock_ssh,
            ):
                commands.execute_command("aur", ["flag", "yay", "new", "release", "2.0"])
                assert mock_ssh.call_args.kwargs["comment"] == "new release 2.0"
                commands.execute_command("aur", ["flag", "-m", "v3 released", "yay"])
                assert mock_ssh.call_args.kwargs["comment"] == "v3 released"
                commands.execute_command("aur", ["flag", "--comment=v4 out", "yay"])
                assert mock_ssh.call_args.kwargs["comment"] == "v4 out"
        assert "Flagged 'yay' out-of-date." in buf.getvalue()

    def test_aur_mirror_aliases_and_show_scopes(self):
        con, buf = _con()
        with (
            patch.object(commands, "console", con),
            patch.object(ui, "console", con),
            patch.object(commands, "get_config", return_value=_make_cfg()),
            patch("apt_pac.logger.log_action"),
        ):
            # aur search mirrors search --aur
            with patch.object(commands, "_cmd_search_show") as mock_ss:
                commands.execute_command("aur", ["search", "yay"])
                mock_ss.assert_called_once_with("search", ["yay"], False, True, None)

            # aur show skips official DB lookup completely
            with (
                patch.object(
                    commands.alpm_helper, "get_package_info_formatted"
                ) as mock_off,
                patch.object(aur, "get_aur_info", return_value=[]),
            ):
                commands.execute_command("aur", ["show", "yay-missing"])
                mock_off.assert_not_called()

            # show --official skips AUR fallback
            with (
                patch.object(
                    commands.alpm_helper, "get_package_info_formatted", return_value=(None, None)
                ),
                patch.object(aur, "get_aur_info") as mock_aur_info,
            ):
                commands.execute_command("show", ["--official", "off-missing"])
                mock_aur_info.assert_not_called()

            # aur update / aur upgrade mirror --aur
            commands.execute_command("aur", ["update", "-s"])
            with patch.object(commands, "_cmd_upgrade") as mock_upg:
                commands.execute_command("aur", ["upgrade", "-s"])
                assert mock_upg.call_args.args[11] is True  # only_aur

        out = buf.getvalue()
        assert "not found in AUR." in out
        assert "not found in official repositories." in out
