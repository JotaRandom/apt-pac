"""Coverage tests for core infrastructure: __init__, __main__, cli, logger, i18n, config."""

import builtins
import gettext
import importlib
import importlib.metadata
import os
import signal
import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import apt_pac
import apt_pac.__main__ as main_mod
from apt_pac import cli, config as cfg_mod, i18n, logger


# ---------------------------------------------------------------------------
# __init__.py
# ---------------------------------------------------------------------------
def test_init_version_fallback(monkeypatch):
    def raise_not_found(_name):
        raise importlib.metadata.PackageNotFoundError("apt-pac")

    monkeypatch.setattr(importlib.metadata, "version", raise_not_found)
    try:
        reloaded = importlib.reload(apt_pac)
        assert reloaded.__version__ == "2026.01.28"
    finally:
        monkeypatch.undo()
        importlib.reload(apt_pac)


# ---------------------------------------------------------------------------
# cli.py
# ---------------------------------------------------------------------------
class TestCli:
    def test_print_version_default(self, capsys, monkeypatch):
        proc = subprocess.CompletedProcess(
            ["pacman", "--version"],
            0,
            stdout=" .--.  Pacman v7.0.0 - libalpm v15.0.0\n",
        )
        monkeypatch.setattr(subprocess, "run", lambda *a, **kw: proc)
        with pytest.raises(SystemExit) as exc:
            cli._print_version("default")
        assert exc.value.code == 0
        out = capsys.readouterr().out
        assert f"apt-pac {apt_pac.__version__} (All)" in out

    def test_print_version_full_with_pacman_banner(self, capsys, monkeypatch):
        proc = subprocess.CompletedProcess(
            ["pacman", "--version"],
            0,
            stdout=" .--.  Pacman v7.0.0 - libalpm v15.0.0\n",
        )
        monkeypatch.setattr(subprocess, "run", lambda *a, **kw: proc)
        with pytest.raises(SystemExit) as exc:
            cli._print_version("full")
        assert exc.value.code == 0
        out = capsys.readouterr().out
        assert "Pacman v7.0.0\nlibalpm v15.0.0" in out

    def test_print_version_pacman_plain_line(self, capsys, monkeypatch):
        proc = subprocess.CompletedProcess(
            ["pacman", "--version"],
            0,
            stdout="pacman-custom 1.2\n",
        )
        monkeypatch.setattr(subprocess, "run", lambda *a, **kw: proc)
        with pytest.raises(SystemExit) as exc:
            cli._print_version("pacman")
        assert exc.value.code == 0
        assert "pacman-custom 1.2" in capsys.readouterr().out

    def test_print_version_pacman_exception_and_unknown_option(
        self, capsys, monkeypatch
    ):
        def boom(*_a, **_kw):
            raise FileNotFoundError("no pacman")

        monkeypatch.setattr(subprocess, "run", boom)
        with pytest.raises(SystemExit) as exc:
            cli._print_version("pacman")
        assert exc.value.code == 0
        assert "unknown" in capsys.readouterr().out

        with pytest.raises(SystemExit) as exc2:
            cli._print_version("bogus")
        assert exc2.value.code == 0
        captured = capsys.readouterr()
        assert f"apt-pac {apt_pac.__version__}" in captured.out
        assert "bogus" in captured.err

    def test_print_version_pacman_nonzero(self, capsys, monkeypatch):
        proc = subprocess.CompletedProcess(["pacman", "--version"], 1, stdout="")
        monkeypatch.setattr(subprocess, "run", lambda *a, **kw: proc)
        with pytest.raises(SystemExit):
            cli._print_version("pacman")
        assert "pacman: unknown" in capsys.readouterr().out

    def test_parse_args_help_and_empty(self, monkeypatch):
        help_calls = []
        monkeypatch.setattr("apt_pac.ui.show_help", lambda: help_calls.append(1))
        for argv in (["-h"], ["--help"], []):
            with pytest.raises(SystemExit) as exc:
                cli.parse_args(argv)
            assert exc.value.code == 0
        assert len(help_calls) == 3

    def test_parse_args_version_variants(self, monkeypatch):
        seen = []

        def fake_ver(opt):
            seen.append(opt)
            raise SystemExit(0)

        monkeypatch.setattr(cli, "_print_version", fake_ver)

        for argv in (
            ["-v"],
            ["--version"],
            ["-v", "full"],
            ["--version", "pacman"],
            ["--version=full"],
            ["-v", "badopt"],
            ["-v", "install"],
        ):
            with pytest.raises(SystemExit):
                cli.parse_args(argv)

        assert seen == ["default", "default", "full", "pacman", "full", "badopt", "default"]

    def test_parse_args_command_with_leading_flags(self):
        ns = cli.parse_args(["-y", "-s", "install", "vim"])
        assert ns.command == "install"
        assert ns.args == ["-y", "-s", "vim"]


# ---------------------------------------------------------------------------
# __main__.py
# ---------------------------------------------------------------------------
class TestMain:
    def test_main_sigpipe_error_and_debug_mode(self, monkeypatch):
        monkeypatch.setenv("APT_PAC_DEBUG", "1")
        monkeypatch.setattr(
            signal, "signal", MagicMock(side_effect=OSError("unsupported"))
        )
        args = types.SimpleNamespace(command="update", args=[])
        exec_mock = MagicMock()
        monkeypatch.setattr("apt_pac.cli.parse_args", lambda: args)
        monkeypatch.setattr("apt_pac.commands.execute_command", exec_mock)

        main_mod.main()
        exec_mock.assert_called_once_with("update", [])

    def test_main_empty_command(self, capsys, monkeypatch):
        monkeypatch.delenv("APT_PAC_DEBUG", raising=False)
        args = types.SimpleNamespace(command="", args=[])
        monkeypatch.setattr("apt_pac.cli.parse_args", lambda: args)
        with pytest.raises(SystemExit) as exc:
            main_mod.main()
        assert exc.value.code == 0
        assert "Usage: apt <command>" in capsys.readouterr().out

    def test_main_import_error_pyalpm_and_debug(self, capsys, monkeypatch):
        real_import = builtins.__import__

        def fail_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name == "cli" and level == 1:
                err = ModuleNotFoundError("No module named 'pyalpm'")
                err.name = "pyalpm"
                raise err
            return real_import(name, globals, locals, fromlist, level)

        monkeypatch.setenv("APT_PAC_DEBUG", "1")
        monkeypatch.setattr(builtins, "__import__", fail_import)
        with pytest.raises(SystemExit) as exc:
            main_mod.main()
        assert exc.value.code == 1
        err_out = capsys.readouterr().err
        assert "python-pyalpm" in err_out
        assert "Traceback" in err_out

    def test_main_broken_pipe_with_real_stdout(self, monkeypatch):
        monkeypatch.setattr(
            "apt_pac.cli.parse_args", MagicMock(side_effect=BrokenPipeError())
        )
        fake_stdout = MagicMock()
        fake_stdout.fileno.return_value = 99
        monkeypatch.setattr(sys, "__stdout__", fake_stdout)
        monkeypatch.setattr(sys, "stdout", fake_stdout)
        with patch("apt_pac.cli.parse_args", side_effect=BrokenPipeError()), patch(
            "os.open", return_value=42
        ), patch("os.dup2") as dup2_mock, patch("os.close") as close_mock:
            with pytest.raises(SystemExit) as exc:
                main_mod.main()
            assert exc.value.code == 0
            dup2_mock.assert_called_once_with(42, 99)
            close_mock.assert_called_once_with(42)

        # Also test exception inside dup2 block
        with patch("apt_pac.cli.parse_args", side_effect=BrokenPipeError()), patch(
            "os.open", return_value=42
        ), patch("os.dup2", side_effect=OSError("bad fd")), patch("os.close"):
            with pytest.raises(SystemExit) as exc2:
                main_mod.main()
            assert exc2.value.code == 0

    def test_main_keyboard_interrupt_and_eof_with_broken_pipe(self, monkeypatch):
        monkeypatch.setattr(
            "apt_pac.cli.parse_args", MagicMock(side_effect=KeyboardInterrupt())
        )
        monkeypatch.setattr(builtins, "print", MagicMock(side_effect=BrokenPipeError()))
        with pytest.raises(SystemExit) as exc:
            main_mod.main()
        assert exc.value.code == 130

        monkeypatch.setattr("apt_pac.cli.parse_args", MagicMock(side_effect=EOFError()))
        with pytest.raises(SystemExit) as exc2:
            main_mod.main()
        assert exc2.value.code == 1

    def test_main_generic_exception_debug_and_non_debug(self, capsys, monkeypatch):
        monkeypatch.setattr(
            "apt_pac.cli.parse_args", MagicMock(side_effect=RuntimeError(""))
        )
        monkeypatch.delenv("APT_PAC_DEBUG", raising=False)
        errors = []
        monkeypatch.setattr("apt_pac.ui.print_error", lambda m: errors.append(m))
        with pytest.raises(SystemExit) as exc:
            main_mod.main()
        assert exc.value.code == 1
        assert any("RuntimeError" in e for e in errors)

        monkeypatch.setenv("APT_PAC_DEBUG", "1")
        with pytest.raises(SystemExit) as exc2:
            main_mod.main()
        assert exc2.value.code == 1
        assert "Traceback" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# logger.py
# ---------------------------------------------------------------------------
class TestLogger:
    def test_setup_logger_system_paths(self, monkeypatch):
        monkeypatch.setattr(os, "getuid", lambda: 0)
        orig_exists = Path.exists

        def fake_exists(self):
            if str(self) in ("/var/log", "/var/log/apt-pac", "/var/log/apt-pac/history.log", "/var/log/apt-pac.log"):
                return True
            return orig_exists(self)

        monkeypatch.setattr(Path, "exists", fake_exists)
        monkeypatch.setattr(Path, "mkdir", lambda *a, **kw: None)
        assert logger.setup_logger() == Path("/var/log/apt-pac/history.log")

        # Root falling through preferred dir mkdir failure to legacy /var/log/apt-pac.log
        def fail_preferred_mkdir(self, *a, **kw):
            if str(self) == "/var/log/apt-pac":
                raise OSError("no subdir")

        monkeypatch.setattr(Path, "mkdir", fail_preferred_mkdir)
        assert logger.setup_logger() == Path("/var/log/apt-pac.log")
        monkeypatch.setattr(Path, "mkdir", lambda *a, **kw: None)

        # Non-root with writable /var/log/apt-pac/history.log
        monkeypatch.setattr(os, "getuid", lambda: 1000)
        monkeypatch.setattr(os, "access", lambda p, mode: str(p) == "/var/log/apt-pac/history.log")
        assert logger.setup_logger() == Path("/var/log/apt-pac/history.log")

        # Non-root with writable /var/log/apt-pac dir
        def exists_preferred_dir(self):
            if str(self) in ("/var/log", "/var/log/apt-pac"):
                return True
            if str(self) == "/var/log/apt-pac/history.log":
                return False
            return orig_exists(self)

        monkeypatch.setattr(Path, "exists", exists_preferred_dir)
        monkeypatch.setattr(os, "access", lambda p, mode: str(p) == "/var/log/apt-pac")
        assert logger.setup_logger() == Path("/var/log/apt-pac/history.log")

        # Non-root with writable legacy existing file
        monkeypatch.setattr(Path, "exists", fake_exists)
        monkeypatch.setattr(os, "access", lambda p, mode: str(p) == "/var/log/apt-pac.log")
        assert logger.setup_logger() == Path("/var/log/apt-pac.log")

        # Non-root with writable parent dir and non-existing legacy file
        def exists_only_dir(self):
            if str(self) == "/var/log":
                return True
            if str(self) in ("/var/log/apt-pac", "/var/log/apt-pac/history.log", "/var/log/apt-pac.log"):
                return False
            return orig_exists(self)

        monkeypatch.setattr(Path, "exists", exists_only_dir)
        monkeypatch.setattr(os, "access", lambda p, mode: str(p) == "/var/log")
        assert logger.setup_logger() == Path("/var/log/apt-pac.log")

        # Exception during system path check falls through to user state
        def boom_exists(self):
            if str(self).startswith("/var/log") or str(self).startswith("/run/log"):
                raise PermissionError("nope")
            return orig_exists(self)

        monkeypatch.setattr(Path, "exists", boom_exists)
        monkeypatch.delenv("XDG_STATE_HOME", raising=False)
        res = logger.setup_logger()
        assert res is not None and str(res).endswith(".local/state/apt-pac/history.log")

    def test_setup_logger_xdg_and_mkdir_failure(self, tmp_path, monkeypatch):
        monkeypatch.setattr(os, "getuid", lambda: 1000)
        monkeypatch.setattr(os, "access", lambda *a: False)
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
        res = logger.setup_logger()
        assert res == tmp_path / "state" / "apt-pac" / "history.log"

        monkeypatch.setattr(Path, "mkdir", MagicMock(side_effect=OSError("ro fs")))
        assert logger.setup_logger() is None

    def test_log_action_branches(self, tmp_path, monkeypatch):
        # None log path returns cleanly
        monkeypatch.setattr(logger, "setup_logger", lambda config=None: None)
        logger.log_action("update", [])

        log_file = tmp_path / "history.log"
        monkeypatch.setattr(logger, "setup_logger", lambda config=None: log_file)
        monkeypatch.setenv("SUDO_USER", "alice")
        monkeypatch.setattr("getpass.getuser", lambda: "root")
        logger.log_action("install", ["vim"])
        content = log_file.read_text(encoding="utf-8")
        assert "alice(as root)" in content
        assert "apt-pac install vim" in content

        # Same user / no sudo
        monkeypatch.delenv("SUDO_USER", raising=False)
        monkeypatch.delenv("DOAS_USER", raising=False)
        monkeypatch.setattr("getpass.getuser", lambda: "alice")
        logger.log_action("update", [])
        assert "[alice] apt-pac update" in log_file.read_text(encoding="utf-8")

        # Write error silently ignored
        monkeypatch.setattr(builtins, "open", MagicMock(side_effect=OSError("disk full")))
        logger.log_action("upgrade", [])

    def test_read_command_history_skips_unreadable_file(self, tmp_path, monkeypatch):
        log_file = tmp_path / "history.log"
        log_file.write_text("line 1\n", encoding="utf-8")
        with (
            patch.object(logger, "_candidate_log_paths", return_value=[log_file]),
            patch.object(builtins, "open", side_effect=OSError("permission denied")),
        ):
            assert logger.read_command_history() == (None, [])


# ---------------------------------------------------------------------------
# i18n.py
# ---------------------------------------------------------------------------
class TestI18n:
    def test_preferred_languages_branches(self, monkeypatch):
        for var in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
            monkeypatch.delenv(var, raising=False)
        assert i18n._preferred_languages() == []

        monkeypatch.setenv("LANGUAGE", "C:POSIX")
        monkeypatch.setenv("LANG", "es_CL.UTF-8")
        assert i18n._preferred_languages() == ["es_CL", "es"]

        monkeypatch.setenv("LANGUAGE", ":pt_BR.UTF-8@latin:fr")
        assert i18n._preferred_languages() == ["pt_BR", "pt", "fr"]

    def test_read_custom_locale_dir(self, tmp_path, monkeypatch):
        cfg_dir = tmp_path / "apt-pac"
        cfg_dir.mkdir(parents=True)
        locale_dir = tmp_path / "my_locales"
        locale_dir.mkdir()
        cfg_file = cfg_dir / "config.toml"
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

        cfg_file.write_text(
            f'[directories]\nlocale_dir = "{locale_dir}"\n', encoding="utf-8"
        )
        assert i18n._read_custom_locale_dir() == locale_dir

        cfg_file.write_text("not valid toml {{{", encoding="utf-8")
        assert i18n._read_custom_locale_dir() is None

        cfg_file.unlink()
        assert i18n._read_custom_locale_dir() is None

        # _get_locale_dir skips non-existent candidates and _load_translation returns None when no match
        monkeypatch.setenv("LANGUAGE", "C:POSIX")
        monkeypatch.setenv("LC_ALL", "C")
        monkeypatch.setenv("LC_MESSAGES", "C")
        monkeypatch.setenv("LANG", "C")
        with patch.object(
            i18n, "_read_custom_locale_dir", return_value=tmp_path / "does_not_exist"
        ):
            assert i18n._get_locale_dir() is None
        with patch.object(i18n, "_get_locale_dir", return_value=str(tmp_path)):
            assert i18n._load_translation() is None

    def test_flat_mo_discovery_and_reload_fallback(self, tmp_path, monkeypatch):
        cfg_dir = tmp_path / "cfg" / "apt-pac"
        cfg_dir.mkdir(parents=True)
        flat_dir = tmp_path / "flat_locales"
        flat_dir.mkdir()
        (flat_dir / "zz.mo").write_bytes(b"fake")
        (cfg_dir / "config.toml").write_text(
            f'[directories]\nlocale_dir = "{flat_dir}"\n', encoding="utf-8"
        )
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
        monkeypatch.setenv("LANGUAGE", "zz")
        monkeypatch.setenv("LC_ALL", "zz")
        monkeypatch.setenv("LC_MESSAGES", "zz")
        monkeypatch.setenv("LANG", "zz")

        try:
            assert i18n._get_locale_dir() == str(flat_dir)
            # Corrupt .mo causes GNUTranslations to raise -> reload falls back to identity
            fn = i18n.reload_translations()
            assert fn("hello") == "hello"

            # Valid GNUTranslations branch for flat layout
            dummy_tr = MagicMock()
            dummy_tr.gettext.return_value = "hola"
            monkeypatch.setattr(gettext, "GNUTranslations", lambda _fp: dummy_tr)
            loaded = i18n._load_translation()
            assert loaded is dummy_tr
        finally:
            monkeypatch.undo()
            i18n.reload_translations()


# ---------------------------------------------------------------------------
# config.py
# ---------------------------------------------------------------------------
class TestConfig:
    def test_get_config_dir_fallbacks(self, tmp_path, monkeypatch):
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
        monkeypatch.setenv("HOME", str(tmp_path))

        # ~/.config/apt-pac succeeds
        assert cfg_mod._get_config_dir() == tmp_path / ".config" / "apt-pac"

        # ~/.config fails, ~/.apt-pac succeeds
        monkeypatch.setattr(
            cfg_mod,
            "_try_create_dir",
            lambda p: str(p).endswith("/.apt-pac"),
        )
        assert cfg_mod._get_config_dir() == tmp_path / ".apt-pac"

        # Everything fails -> /etc/apt-pac
        monkeypatch.setattr(cfg_mod, "_try_create_dir", lambda _p: False)
        assert cfg_mod._get_config_dir() == Path("/etc/apt-pac")

    def test_get_cache_dir_fallbacks(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
        monkeypatch.setattr(os, "getuid", lambda: 1234)

        custom = tmp_path / "custom"
        assert cfg_mod._get_cache_dir(str(custom)) == custom

        monkeypatch.setattr(
            cfg_mod, "_try_create_dir", lambda p: str(p).endswith("/.cache/apt-pac")
        )
        assert cfg_mod._get_cache_dir() == tmp_path / ".cache" / "apt-pac"

        monkeypatch.setattr(
            cfg_mod, "_try_create_dir", lambda p: str(p).endswith("/run/apt-pac")
        )
        assert cfg_mod._get_cache_dir() == tmp_path / "run" / "apt-pac"

        monkeypatch.setattr(
            cfg_mod, "_try_create_dir", lambda p: str(p) == "/run/user/1234/apt-pac"
        )
        assert cfg_mod._get_cache_dir() == Path("/run/user/1234/apt-pac")

        monkeypatch.setattr(
            cfg_mod, "_try_create_dir", lambda p: str(p) == "/tmp/apt-pac-cache"
        )
        assert cfg_mod._get_cache_dir() == Path("/tmp/apt-pac-cache")

        monkeypatch.setattr(cfg_mod, "_try_create_dir", lambda _p: False)
        assert cfg_mod._get_cache_dir() is None

    def test_config_readonly_and_ensure_user_config(self, tmp_path, capsys, monkeypatch):
        monkeypatch.setattr(cfg_mod, "_get_config_dir", lambda: Path("/etc/apt-pac"))
        monkeypatch.setattr(cfg_mod, "_get_cache_dir", lambda _c=None: None)
        c = cfg_mod.Config()
        assert c.user_config_path is None
        assert c.get_cache_dir() is None
        assert "read-only" in capsys.readouterr().err

        # _ensure_user_config copies global, falls back to defaults, handles OSError
        c.user_config_path = None
        c._ensure_user_config()
        global_cfg = tmp_path / "global.toml"
        global_cfg.write_text("[ui]\nverbosity = 2\n", encoding="utf-8")
        user_cfg = tmp_path / "user.toml"
        c.global_config_path = global_cfg
        c.user_config_path = user_cfg
        c._ensure_user_config()
        assert user_cfg.read_text(encoding="utf-8") == "[ui]\nverbosity = 2\n"

        # Copy fails -> writes defaults
        user_cfg.unlink()
        monkeypatch.setattr("shutil.copy2", MagicMock(side_effect=OSError("no copy")))
        c._ensure_user_config()
        assert "[safeguards]" in user_cfg.read_text(encoding="utf-8")

        # Write fails -> ignored cleanly
        user_cfg.unlink()
        monkeypatch.setattr(builtins, "open", MagicMock(side_effect=OSError("ro")))
        c._ensure_user_config()
        assert not user_cfg.exists()

    def test_try_load_config_and_validate_config(self, tmp_path, monkeypatch):
        monkeypatch.setattr(cfg_mod, "_get_config_dir", lambda: tmp_path / "cfg")
        monkeypatch.setattr(cfg_mod, "_get_cache_dir", lambda _c=None: tmp_path / "cache")
        c = cfg_mod.Config()

        bad_toml = tmp_path / "bad.toml"
        bad_toml.write_text("invalid = [toml", encoding="utf-8")
        assert c._try_load_config(bad_toml) is False

        monkeypatch.setattr(c, "_validate_config", lambda _d: False)
        good_toml = tmp_path / "good.toml"
        good_toml.write_text("[ui]\nverbosity = 2\n", encoding="utf-8")
        assert c._try_load_config(good_toml) is False
        monkeypatch.undo()

        assert c._validate_config("not a dict") is False

        invalid = {
            "ui": {
                "show_output": "invalid",
                "verbosity": True,
                "force_colors": "yes",
                "show_pacman_command": 1,
            },
            "tools": {"privilege_tool": "magic"},
            "safeguards": {
                "review_pkgbuild": "weird",
                "mass_removal_threshold": "ten",
                "warn_partial_upgrades": "true",
            },
            "defaults": {
                "always_sync_files": "no",
                "check_vcs_updates": 0,
            },
            "performance": {
                "rpc_cache_ttl": False,
                "compiler_cache_hints": "yes",
            },
            "logging": {
                "enabled": "yes",
                "log_file": 123,
                "pacman_log": [],
            },
        }
        assert c._validate_config(invalid) is True
        assert invalid["ui"]["show_output"] == "apt-pac"
        assert invalid["ui"]["verbosity"] == 1
        assert invalid["ui"]["force_colors"] is False
        assert invalid["ui"]["show_pacman_command"] is False
        assert invalid["tools"]["privilege_tool"] == "auto"
        assert invalid["safeguards"]["review_pkgbuild"] == "ask"
        assert invalid["safeguards"]["mass_removal_threshold"] == 20
        assert invalid["safeguards"]["warn_partial_upgrades"] is True
        assert invalid["defaults"]["always_sync_files"] is True
        assert invalid["defaults"]["check_vcs_updates"] is True
        assert invalid["performance"]["rpc_cache_ttl"] == 30
        assert invalid["performance"]["compiler_cache_hints"] is True
        assert invalid["logging"]["enabled"] is True
        assert invalid["logging"]["log_file"] == ""
        assert invalid["logging"]["pacman_log"] == "/var/log/pacman.log"

        # _try_create_dir OSError branch
        monkeypatch.setattr(Path, "mkdir", MagicMock(side_effect=OSError("denied")))
        assert cfg_mod._try_create_dir(tmp_path / "nope") is False
