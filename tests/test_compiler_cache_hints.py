import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from apt_pac import aur
from apt_pac.config import Config


class TestCompilerCacheHints(unittest.TestCase):
    def test_detect_compiler_cache_needs(self):
        self.assertEqual(
            aur.detect_compiler_cache_needs(
                [
                    {"Name": "app-cpp", "MakeDepends": ["cmake>=3.20", "ninja"]},
                    {"Name": "tool-rs", "MakeDepends": ["cargo"]},
                    {"Name": "app-bin", "MakeDepends": ["gcc", "rust"]},
                    {"Name": "script-pkg", "MakeDepends": ["python-build"]},
                ]
            ),
            {"ccache", "sccache"},
        )
        self.assertEqual(
            aur.detect_compiler_cache_needs(
                [
                    {"Name": "app-bin", "MakeDepends": ["gcc", "cargo"]},
                    {"Name": "docs", "MakeDepends": ["python-sphinx"]},
                ]
            ),
            set(),
        )

    def test_is_ccache_enabled_in_makepkg(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sys_conf = root / "etc_makepkg.conf"
            user_conf = root / "user_makepkg.conf"

            sys_conf.write_text(
                "# BUILDENV=(ccache)\nBUILDENV=(!distcc color !ccache check !sign)\n",
                encoding="utf-8",
            )
            self.assertFalse(aur.is_ccache_enabled_in_makepkg([sys_conf]))

            user_conf.write_text(
                "BUILDENV=(!distcc color ccache check !sign)\n",
                encoding="utf-8",
            )
            self.assertTrue(aur.is_ccache_enabled_in_makepkg([sys_conf, user_conf]))

            user_conf.write_text("BUILDENV=(!ccache)\n", encoding="utf-8")
            self.assertFalse(aur.is_ccache_enabled_in_makepkg([sys_conf, user_conf]))

    def test_is_sccache_enabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mk_conf = root / "makepkg.conf"
            cargo_conf = root / "config.toml"
            mk_conf.write_text("# RUSTC_WRAPPER=sccache\n", encoding="utf-8")
            cargo_conf.write_text("[net]\ngit-fetch-with-cli = true\n", encoding="utf-8")

            with patch.dict(os.environ, {"RUSTC_WRAPPER": ""}, clear=False):
                self.assertFalse(aur.is_sccache_enabled([mk_conf], cargo_conf))

            with patch.dict(
                os.environ, {"RUSTC_WRAPPER": "/usr/bin/sccache"}, clear=False
            ):
                self.assertTrue(aur.is_sccache_enabled([mk_conf], cargo_conf))

            mk_conf.write_text('export RUSTC_WRAPPER="/usr/bin/sccache"\n', encoding="utf-8")
            with patch.dict(os.environ, {"RUSTC_WRAPPER": ""}, clear=False):
                self.assertTrue(aur.is_sccache_enabled([mk_conf], cargo_conf))

            mk_conf.write_text("", encoding="utf-8")
            cargo_conf.write_text(
                '[build]\nrustc-wrapper = "sccache"\n', encoding="utf-8"
            )
            with patch.dict(os.environ, {"RUSTC_WRAPPER": ""}, clear=False):
                self.assertTrue(aur.is_sccache_enabled([mk_conf], cargo_conf))

    def test_emit_compiler_cache_hints_all_states_and_config_toggle(self):
        queue = [
            {"Name": "cpp-git", "MakeDepends": ["gcc", "cmake"]},
            {"Name": "rust-git", "MakeDepends": ["cargo"]},
        ]
        mock_cfg_on = MagicMock()
        mock_cfg_on.get.return_value = True
        mock_cfg_off = MagicMock()
        mock_cfg_off.get.return_value = False

        # Disabled via config -> no hints
        with (
            patch("apt_pac.aur.get_config", return_value=mock_cfg_off),
            patch("apt_pac.aur.ui.console.print") as mock_print,
        ):
            self.assertEqual(aur.emit_compiler_cache_hints(queue), [])
            mock_print.assert_not_called()

        # Neither installed -> install_ccache + install_sccache
        with (
            patch("apt_pac.aur.get_config", return_value=mock_cfg_on),
            patch("apt_pac.aur.shutil.which", return_value=None),
            patch("apt_pac.aur.ui.console.print") as mock_print,
        ):
            emitted = aur.emit_compiler_cache_hints(queue)
        self.assertEqual(emitted, ["install_ccache", "install_sccache"])
        self.assertEqual(mock_print.call_count, 2)

        # Both installed but not enabled -> enable_ccache + enable_sccache
        with (
            patch("apt_pac.aur.get_config", return_value=mock_cfg_on),
            patch("apt_pac.aur.shutil.which", return_value="/usr/bin/tool"),
            patch("apt_pac.aur.is_ccache_enabled_in_makepkg", return_value=False),
            patch("apt_pac.aur.is_sccache_enabled", return_value=False),
            patch("apt_pac.aur.ui.console.print") as mock_print,
        ):
            emitted = aur.emit_compiler_cache_hints(queue)
        self.assertEqual(emitted, ["enable_ccache", "enable_sccache"])
        self.assertEqual(mock_print.call_count, 2)

        # Both installed and enabled -> silent
        with (
            patch("apt_pac.aur.get_config", return_value=mock_cfg_on),
            patch("apt_pac.aur.shutil.which", return_value="/usr/bin/tool"),
            patch("apt_pac.aur.is_ccache_enabled_in_makepkg", return_value=True),
            patch("apt_pac.aur.is_sccache_enabled", return_value=True),
            patch("apt_pac.aur.ui.console.print") as mock_print,
        ):
            self.assertEqual(aur.emit_compiler_cache_hints(queue), [])
            mock_print.assert_not_called()

    def test_installer_emits_hints_and_config_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mock_cfg = MagicMock()
            mock_cfg.cache_dir = root
            mock_cfg.get.return_value = "auto"

            with (
                patch("os.getuid", return_value=1000, create=True),
                patch("apt_pac.aur.get_config", return_value=mock_cfg),
            ):
                installer = aur.AurInstaller()

            queue = [{"Name": "demo-rs", "PackageBase": "demo-rs", "MakeDepends": ["cargo"]}]
            with (
                patch("os.getuid", return_value=1000, create=True),
                patch("apt_pac.aur.check_aur_conflicts", return_value=True),
                patch("apt_pac.aur.emit_compiler_cache_hints") as mock_hints,
                patch.object(
                    installer, "_build_pkg", return_value=[root / "demo-rs.pkg.tar.zst"]
                ),
                patch("apt_pac.commands.run_pacman_with_apt_output", return_value=True),
            ):
                installer.install(
                    ["demo-rs"],
                    build_queue=queue,
                    skip_summary=True,
                    auto_confirm=True,
                )
            mock_hints.assert_called_once_with(queue)

        cfg = Config.__new__(Config)
        sample = {"performance": {"compiler_cache_hints": "yes"}}
        self.assertTrue(cfg._validate_config(sample))
        self.assertIs(sample["performance"]["compiler_cache_hints"], True)


if __name__ == "__main__":
    unittest.main()
