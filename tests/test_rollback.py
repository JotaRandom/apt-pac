"""Offline unit tests for src/apt_pac/rollback.py and `apt-pac rollback`."""

import subprocess
from unittest.mock import MagicMock, patch

import pytest
from rich.console import Console

from apt_pac import commands, config as cfg_mod, rollback, ui


def _con():
    return Console(theme=ui.custom_theme, width=100, color_system=None)


def _fake_cfg(snapshot_tool="auto", privilege_tool="auto"):
    cfg = MagicMock()

    def _get(section, key, default=None):
        if section == "safeguards" and key == "snapshot_tool":
            return snapshot_tool
        if section == "tools" and key == "privilege_tool":
            return privilege_tool
        return default

    cfg.get.side_effect = _get
    return cfg


class TestConfigSnapshotToolValidation:
    def test_invalid_snapshot_tool_falls_back_to_auto(self):
        c = cfg_mod.Config()
        data = {"safeguards": {"snapshot_tool": "bogus"}}
        assert c._validate_config(data) is True
        assert data["safeguards"]["snapshot_tool"] == "auto"

        data_ok = {"safeguards": {"snapshot_tool": "timeshift"}}
        assert c._validate_config(data_ok) is True
        assert data_ok["safeguards"]["snapshot_tool"] == "timeshift"


class TestRollbackHelpers:
    def test_detect_snapshot_tool(self):
        assert rollback.detect_snapshot_tool(_fake_cfg("none")) is None

        with patch("shutil.which", side_effect=lambda t: f"/usr/bin/{t}" if t == "timeshift" else None):
            assert rollback.detect_snapshot_tool(_fake_cfg("auto")) == "timeshift"
            assert rollback.detect_snapshot_tool(_fake_cfg("timeshift")) == "timeshift"
            assert rollback.detect_snapshot_tool(_fake_cfg("snapper")) is None

        with patch("shutil.which", return_value=None):
            assert rollback.detect_snapshot_tool(_fake_cfg("auto")) is None

    def test_maybe_elevate(self):
        with patch("os.getuid", return_value=0):
            assert rollback._maybe_elevate(["snapper", "list"], _fake_cfg()) == ["snapper", "list"]

        with patch("os.getuid", return_value=1000), patch(
            "shutil.which", side_effect=lambda t: f"/usr/bin/{t}" if t == "doas" else None
        ):
            assert rollback._maybe_elevate(["snapper", "list"], _fake_cfg()) == ["doas", "snapper", "list"]
            assert rollback._maybe_elevate(["snapper", "list"], _fake_cfg(privilege_tool="doas")) == [
                "doas",
                "snapper",
                "list",
            ]
            assert rollback._maybe_elevate(["snapper", "list"], _fake_cfg(privilege_tool="sudo")) == [
                "snapper",
                "list",
            ]

        with patch("os.getuid", return_value=1000), patch("shutil.which", return_value=None):
            assert rollback._maybe_elevate(["snapper", "list"], _fake_cfg()) == ["snapper", "list"]

    def test_list_create_restore_operations(self):
        with patch("os.getuid", return_value=0):
            ok, msg = rollback.list_snapshots("snapper", simulate=True)
            assert ok and msg == "snapper list"
            ok, msg = rollback.list_snapshots("timeshift", simulate=True)
            assert ok and msg == "timeshift --list"
            assert not rollback.list_snapshots("btrfs")[0]

            ok, msg = rollback.create_snapshot("snapper", "pre upgrade", simulate=True)
            assert ok and msg == "snapper create --description pre upgrade"
            ok, msg = rollback.create_snapshot("timeshift", "", simulate=True)
            assert ok and "apt-pac manual snapshot" in msg
            assert not rollback.create_snapshot("btrfs")[0]

            ok, msg = rollback.restore_snapshot("snapper", "42", simulate=True)
            assert ok and msg == "snapper rollback 42"
            ok, msg = rollback.restore_snapshot("timeshift", "2027-01-01_12-00-00", simulate=True)
            assert ok and msg == "timeshift --restore --snapshot 2027-01-01_12-00-00"
            assert not rollback.restore_snapshot("snapper", "   ")[0]
            assert not rollback.restore_snapshot("btrfs", "1")[0]

            with patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(["snapper"], 0, "ok out", ""),
            ):
                ok, out = rollback.list_snapshots("snapper")
                assert ok and out == "ok out"

            with patch("subprocess.run", side_effect=OSError("missing")):
                ok, out = rollback.list_snapshots("snapper")
                assert not ok and "missing" in out


class TestCmdRollback:
    def test_rollback_help_renders_brackets(self):
        con = _con()
        with patch.object(commands, "console", con), patch.object(ui, "console", con):
            with con.capture() as cap:
                commands._cmd_rollback(["--help"], _fake_cfg())
        out = cap.get()
        assert "[args...]" in out
        assert "create [description]" in out
        assert "restore <id>" in out

    def test_rollback_status_and_missing_tool(self):
        con = _con()
        with patch.object(commands, "console", con), patch.object(ui, "console", con):
            with patch.object(rollback, "detect_snapshot_tool", return_value="snapper"):
                with con.capture() as cap:
                    commands._cmd_rollback(["status"], _fake_cfg())
                assert "snapper" in cap.get()

            with patch.object(rollback, "detect_snapshot_tool", return_value=None):
                with con.capture() as cap:
                    commands._cmd_rollback(["status"], _fake_cfg())
                assert "No snapshot tool detected" in cap.get()
                with pytest.raises(SystemExit):
                    commands._cmd_rollback(["list"], _fake_cfg())

            with pytest.raises(SystemExit):
                commands._cmd_rollback(["bogus"], _fake_cfg())

    def test_rollback_list_create_restore_flows(self):
        con = _con()
        cfg = _fake_cfg("snapper")
        with patch.object(commands, "console", con), patch.object(ui, "console", con), patch.object(
            rollback, "detect_snapshot_tool", return_value="snapper"
        ):
            with patch.object(rollback, "list_snapshots", return_value=(True, "1 | pre")):
                with con.capture() as cap:
                    commands._cmd_rollback(["list"], cfg)
                assert "1 | pre" in cap.get()
                commands._cmd_rollback(["list"], cfg, is_simulation=True)

            with patch.object(rollback, "list_snapshots", return_value=(False, "boom")):
                with pytest.raises(SystemExit):
                    commands._cmd_rollback(["list"], cfg)

            with patch.object(rollback, "create_snapshot", return_value=(True, "snap #2")):
                with con.capture() as cap:
                    commands._cmd_rollback(["create", "before", "upgrade"], cfg)
                assert "snap #2" in cap.get()
                commands._cmd_rollback(["create"], cfg, is_simulation=True)

            with patch.object(rollback, "create_snapshot", return_value=(False, "boom")):
                with pytest.raises(SystemExit):
                    commands._cmd_rollback(["create"], cfg)

            with pytest.raises(SystemExit):
                commands._cmd_rollback(["restore"], cfg)

            # Abort on user prompt
            with patch.object(commands, "_confirm_yes", return_value=False), patch.object(
                rollback, "restore_snapshot"
            ) as rest_mock:
                commands._cmd_rollback(["restore", "42"], cfg)
                rest_mock.assert_not_called()

            # Confirm and remind reboot
            with patch.object(rollback, "restore_snapshot", return_value=(True, "done")):
                with con.capture() as cap:
                    commands._cmd_rollback(["restore", "42"], cfg, auto_confirm=True)
                out = cap.get()
                assert "Restored snapshot '42'" in out
                assert "Reboot" in out
                commands._cmd_rollback(["restore", "42"], cfg, is_simulation=True)

            with patch.object(rollback, "restore_snapshot", return_value=(False, "boom")):
                with pytest.raises(SystemExit):
                    commands._cmd_rollback(["restore", "42"], cfg, auto_confirm=True)

    def test_execute_command_dispatches_rollback(self):
        with patch.object(commands, "_cmd_rollback") as rb_mock:
            commands.execute_command("rollback", ["--no-log", "status"])
            rb_mock.assert_called_once()
