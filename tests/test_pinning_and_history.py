"""Tests for APT pinning compatibility flags (-t/--target-release), logging controls, and history/log."""

import io
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

from rich.console import Console

from apt_pac import cli, commands, logger, ui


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


def _make_cfg(enabled=True, log_file="", pacman_log="/var/log/pacman.log"):
    cfg = MagicMock()
    defaults = {
        "show_output": "apt-pac",
        "force_colors": False,
        "verbosity": 1,
        "show_pacman_command": False,
        "warn_partial_upgrades": False,
        "always_sync_files": True,
        "check_vcs_updates": True,
        "enabled": enabled,
        "log_file": log_file,
        "pacman_log": pacman_log,
    }
    cfg.get.side_effect = lambda s, k, d=None: defaults.get(k, d)
    return cfg


SAMPLE_PACMAN_LOG = (
    "[2026-12-01T10:00:00+0000] [PACMAN] Running 'pacman -S vim'\n"
    "[2026-12-01T10:00:05+0000] [ALPM] transaction started\n"
    "[2026-12-01T10:00:06+0000] [ALPM] installed vim (9.1.0-1)\n"
    "[2026-12-02T12:30:10+0000] [ALPM] upgraded vim (9.1.0-1 -> 9.1.1-1)\n"
    "[2026-12-02T12:30:11+0000] [ALPM] downgraded curl (8.10-1 -> 8.9-1)\n"
    "[2026-12-03T09:15:00+0000] [ALPM] reinstalled vim (9.1.1-1)\n"
    "[2026-12-04T18:45:00+0000] [ALPM] removed nano (8.0-1)\n"
    "non-matching noise line\n"
)


class TestPackagePinning:
    def test_cli_parse_args_keeps_leading_t_with_release(self):
        ns = cli.parse_args(["-t", "testing", "install", "vim"])
        assert ns.command == "install"
        assert ns.args == ["-t", "testing", "vim"]

    def test_pinning_flags_print_note_and_strip_before_install(self):
        for args, expected_example in (
            (["-s", "-t", "testing", "vim"], "testing/<pkg>"),
            (["-s", "--target-release=core-testing", "vim"], "core-testing/<pkg>"),
            (["-s", "--default-release", "extra", "vim"], "extra/<pkg>"),
            (["-s", "-t=", "vim"], "extra/<pkg>"),
            (["-s", "-t"], "extra/<pkg>"),
        ):
            con, buf = _con()
            with (
                patch.object(commands, "console", con),
                patch.object(ui, "console", con),
                patch.object(commands, "get_config", return_value=_make_cfg()),
                patch("apt_pac.logger.log_action"),
                patch.object(
                    commands, "_cmd_install", return_value=(["pacman", "-S", "vim"], False)
                ) as mock_install,
                patch.object(commands, "show_summary"),
            ):
                commands.execute_command("install", args)

            out = buf.getvalue()
            assert "APT-style pinning" in out
            assert "[repo]" in out
            assert "/etc/pacman.conf" in out
            assert expected_example in out
            passed_args = mock_install.call_args.args[1]
            assert "-t" not in passed_args
            assert "--target-release" not in passed_args
            assert "--default-release" not in passed_args

    def test_pinning_note_suppressed_in_quiet_qq_mode(self):
        con, buf = _con()
        with (
            patch.object(commands, "console", con),
            patch.object(ui, "console", con),
            patch.object(commands, "get_config", return_value=_make_cfg()),
            patch("apt_pac.logger.log_action"),
            patch.object(
                commands, "_cmd_install", return_value=(["pacman", "-S", "vim"], False)
            ),
            patch.object(commands, "show_summary"),
        ):
            commands.execute_command("install", ["-qq", "-s", "-t", "testing", "vim"])
        assert "APT-style pinning" not in buf.getvalue()


class TestLoggingConfigAndNoLog:
    def test_no_log_flag_skips_log_action(self):
        con, _buf = _con()
        with (
            patch.object(commands, "console", con),
            patch.object(ui, "console", con),
            patch.object(commands, "get_config", return_value=_make_cfg()),
            patch("apt_pac.logger.log_action") as mock_log,
            patch.object(commands, "_cmd_stats"),
        ):
            commands.execute_command("stats", ["--no-log"])
        mock_log.assert_not_called()

    def test_setup_logger_disabled_and_custom_path(self, tmp_path):
        disabled_cfg = _make_cfg(enabled=False, log_file=str(tmp_path / "never.log"))
        assert logger.setup_logger(config=disabled_cfg) is None
        logger.log_action("update", [], config=disabled_cfg)
        assert not (tmp_path / "never.log").exists()

        custom_path = tmp_path / "logs" / "custom.log"
        custom_cfg = _make_cfg(enabled=True, log_file=str(custom_path))
        assert logger.setup_logger(config=custom_cfg) == custom_path
        logger.log_action("install", ["vim"], config=custom_cfg)
        assert custom_path.is_file()
        assert "apt-pac install vim" in custom_path.read_text(encoding="utf-8")

        # Unwritable custom path returns None cleanly
        with patch.object(Path, "mkdir", side_effect=OSError("ro")):
            assert logger.setup_logger(config=custom_cfg) is None


class TestPacmanLogAndHistoryCommand:
    def test_parse_pacman_log_and_errors(self, tmp_path):
        assert logger.parse_pacman_log(tmp_path / "missing.log") == []

        log_file = tmp_path / "pacman.log"
        log_file.write_text(SAMPLE_PACMAN_LOG, encoding="utf-8")
        events = logger.parse_pacman_log(log_file)
        assert len(events) == 5
        assert events[0] == logger.PacmanLogEvent(
            timestamp="2026-12-01 10:00:06",
            action="installed",
            package="vim",
            version="9.1.0-1",
        )
        assert events[1].action == "upgraded"
        assert events[2].action == "downgraded"
        assert events[3].action == "reinstalled"
        assert events[4].action == "removed"

        # Non-ISO timestamp stays intact
        assert logger._normalize_alpm_timestamp("custom-ts") == "custom-ts"

        # OSError while reading returns []
        with patch("builtins.open", side_effect=OSError("denied")):
            assert logger.parse_pacman_log(log_file) == []

    def test_read_command_history_existing_and_missing(self, tmp_path):
        custom = tmp_path / "history.log"
        custom.write_text("2026-12-01 [alice] apt-pac update\n\n2026-12-02 [alice] apt-pac install vim\n", encoding="utf-8")
        cfg = _make_cfg(log_file=str(custom))
        path, lines = logger.read_command_history(config=cfg)
        assert path == custom
        assert len(lines) == 2

        missing_cfg = _make_cfg(log_file=str(tmp_path / "nope.log"))
        with (
            patch.object(Path, "is_file", return_value=False),
            patch.dict(os.environ, {"XDG_STATE_HOME": str(tmp_path / "state")}, clear=False),
        ):
            assert logger.read_command_history(config=missing_cfg) == (None, [])

    def test_cmd_history_help_table_stats_commands_and_empty(self, tmp_path):
        log_file = tmp_path / "pacman.log"
        log_file.write_text(SAMPLE_PACMAN_LOG, encoding="utf-8")
        cmd_log = tmp_path / "history.log"
        cmd_log.write_text(
            "2026-12-01 10:00:00 [alice] apt-pac update \n"
            "2026-12-02 10:00:00 [alice] apt-pac install vim\n",
            encoding="utf-8",
        )
        cfg = _make_cfg(log_file=str(cmd_log), pacman_log=str(log_file))

        # Quick help (non-root allowed)
        con_h, buf_h = _con()
        with (
            patch.object(commands, "console", con_h),
            patch.object(ui, "console", con_h),
            patch.object(commands, "get_config", return_value=cfg),
            patch("apt_pac.logger.log_action"),
        ):
            commands.execute_command("history", ["--help"])
        out_h = buf_h.getvalue()
        assert "Usage:" in out_h
        assert "--stats" in out_h and "--commands" in out_h

        # Default table with limit and glob filter
        con_t, buf_t = _con()
        with (
            patch.object(commands, "console", con_t),
            patch.object(ui, "console", con_t),
            patch.object(commands, "get_config", return_value=cfg),
            patch("apt_pac.logger.log_action"),
        ):
            commands.execute_command("log", ["-n", "2", "vim*"])
        out_t = buf_t.getvalue()
        assert "vim" in out_t
        assert "nano" not in out_t
        assert "upgraded" in out_t and "reinstalled" in out_t

        # Invalid limit fallback
        con_lim, buf_lim = _con()
        with (
            patch.object(commands, "console", con_lim),
            patch.object(ui, "console", con_lim),
        ):
            commands._cmd_history(["--limit=abc"], cfg)
            commands._cmd_history(["-n", "xyz"], cfg)
        assert "nano" in buf_lim.getvalue()

        # Analytics (--stats)
        con_s, buf_s = _con()
        with (
            patch.object(commands, "console", con_s),
            patch.object(ui, "console", con_s),
        ):
            commands._cmd_history(["--stats"], cfg)
        out_s = buf_s.getvalue()
        assert "Change Analytics:" in out_s
        assert "Most changed packages:" in out_s
        assert "vim" in out_s
        assert "Recent active dates:" in out_s

        # Command history (--commands) with disabled notice and pattern filter
        disabled_cfg = _make_cfg(enabled=False, log_file=str(cmd_log), pacman_log=str(log_file))
        con_c, buf_c = _con()
        with (
            patch.object(commands, "console", con_c),
            patch.object(ui, "console", con_c),
        ):
            commands._cmd_history(["--commands", "vim"], disabled_cfg)
        out_c = buf_c.getvalue()
        assert "disabled" in out_c
        assert "apt-pac install vim" in out_c
        assert "apt-pac update" not in out_c

        # Empty/missing pacman.log and command history
        empty_cfg = _make_cfg(log_file=str(tmp_path / "none.log"), pacman_log=str(tmp_path / "none-p.log"))
        con_e, buf_e = _con()
        with (
            patch.object(commands, "console", con_e),
            patch.object(ui, "console", con_e),
            patch.object(logger, "read_command_history", return_value=(None, [])),
        ):
            commands._cmd_history([], empty_cfg)
            commands._cmd_history(["--commands"], empty_cfg)
        out_e = buf_e.getvalue()
        assert "No package history found." in out_e
        assert "No command history entries found." in out_e
