import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from rich.console import Console

from apt_pac import alpm_helper, commands


def _con():
    buf = io.StringIO()
    con = Console(
        file=buf,
        width=110,
        force_terminal=False,
        no_color=True,
        color_system=None,
        highlight=False,
    )
    return buf, con


class TestDowngrade(unittest.TestCase):
    def setUp(self):
        self.mock_cfg = MagicMock()
        self.mock_cfg.get.side_effect = (
            lambda s, k, d=None: "apt-pac"
            if k == "show_output"
            else (1 if k == "verbosity" else d)
        )

    def test_parse_list_and_find_cached_packages(self):
        self.assertEqual(
            alpm_helper.parse_pkg_filename("foo-bar-1:2.0-1-x86_64.pkg.tar.zst"),
            ("foo-bar", "1:2.0-1", "x86_64"),
        )
        self.assertIsNone(alpm_helper.parse_pkg_filename("foo-1.0-1-x86_64.pkg.tar.zst.sig"))
        self.assertIsNone(alpm_helper.parse_pkg_filename("not-a-pkg.txt"))

        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            for fname in (
                "foo-1.0-1-x86_64.pkg.tar.zst",
                "foo-1.0-2-x86_64.pkg.tar.zst",
                "foo-1:2.0-1-x86_64.pkg.tar.zst",
                "foo-1.0-1-x86_64.pkg.tar.zst.sig",
                "bar-3.0-1-any.pkg.tar.xz",
            ):
                (cache / fname).write_bytes(b"pkg")

            listed = alpm_helper.list_cached_packages("foo", cache_dirs=[cache])
            self.assertEqual([v for v, _p in listed], ["1:2.0-1", "1.0-2", "1.0-1"])

            # Exact version match
            hit_exact = alpm_helper.find_cached_package("foo", "1.0-1", cache_dirs=[cache])
            self.assertIsNotNone(hit_exact)
            assert hit_exact is not None
            self.assertEqual(hit_exact[0], "1.0-1")

            # pkgver-only picks highest pkgrel
            hit_pkgver = alpm_helper.find_cached_package("foo", "1.0", cache_dirs=[cache])
            self.assertIsNotNone(hit_pkgver)
            assert hit_pkgver is not None
            self.assertEqual(hit_pkgver[0], "1.0-2")

            # Epoch version
            hit_epoch = alpm_helper.find_cached_package("foo", "1:2.0-1", cache_dirs=[cache])
            self.assertIsNotNone(hit_epoch)

            # Missing version
            self.assertIsNone(alpm_helper.find_cached_package("foo", "9.9-1", cache_dirs=[cache]))
            self.assertIsNone(alpm_helper.find_cached_package("baz", "1.0-1", cache_dirs=[cache]))

    def test_install_pkg_version_simulate_downgrade_warning_and_real_exec(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "foo-1.0-1-x86_64.pkg.tar.zst"
            cache_path.write_bytes(b"pkg")

            # Simulation shows downgrade warning and resolved pacman -U path
            buf, con = _con()
            with (
                patch("apt_pac.commands.get_config", return_value=self.mock_cfg),
                patch("apt_pac.commands.console", con),
                patch("apt_pac.ui.console", con),
                patch("os.getuid", return_value=1000, create=True),
                patch(
                    "apt_pac.commands.alpm_helper.find_cached_package",
                    return_value=("1.0-1", cache_path),
                ),
                patch(
                    "apt_pac.commands.alpm_helper.get_local_package",
                    return_value=SimpleNamespace(name="foo", version="2.0-1"),
                ),
            ):
                commands.execute_command("install", ["-s", "foo=1.0-1"])
            out = buf.getvalue()
            self.assertIn("Downgrading foo (2.0-1 -> 1.0-1)", out)
            self.assertIn("IgnorePkg", out)
            self.assertIn(f"pacman -U {cache_path}", out)

            # Real execution calls run_pacman_with_apt_output with pacman -U <path>
            with (
                patch("apt_pac.commands.get_config", return_value=self.mock_cfg),
                patch("apt_pac.commands.console", _con()[1]),
                patch("os.getuid", return_value=0, create=True),
                patch("apt_pac.commands.alpm_helper.get_available_updates", return_value=[]),
                patch(
                    "apt_pac.commands.alpm_helper.find_cached_package",
                    return_value=("1.0-1", cache_path),
                ),
                patch("apt_pac.commands.alpm_helper.get_local_package", return_value=None),
                patch(
                    "apt_pac.commands.run_pacman_with_apt_output", return_value=True
                ) as mock_run_apt,
            ):
                commands.execute_command("install", ["foo=1.0-1"])
            mock_run_apt.assert_called_once()
            self.assertEqual(mock_run_apt.call_args.args[0], ["pacman", "-U", str(cache_path)])

    def test_install_pkg_version_current_repo_fallback_and_missing_cache(self):
        # Not in cache, but matches current sync repo version
        buf_repo, con_repo = _con()
        with (
            patch("apt_pac.commands.get_config", return_value=self.mock_cfg),
            patch("apt_pac.commands.console", con_repo),
            patch("os.getuid", return_value=1000, create=True),
            patch("apt_pac.commands.alpm_helper.find_cached_package", return_value=None),
            patch(
                "apt_pac.commands.alpm_helper.get_package",
                return_value=SimpleNamespace(name="foo", version="2.0-1"),
            ),
            patch("apt_pac.commands.show_summary") as mock_sum,
        ):
            commands.execute_command("install", ["-s", "foo=2.0-1"])
        self.assertIn("current repository version", buf_repo.getvalue())
        self.assertEqual(mock_sum.call_args.args[1], ["foo"])

        # Missing from cache and not current repo version -> exit 100 + lists cached versions
        buf_miss, con_miss = _con()
        with (
            patch("apt_pac.commands.get_config", return_value=self.mock_cfg),
            patch("apt_pac.commands.console", con_miss),
            patch("os.getuid", return_value=1000, create=True),
            patch("apt_pac.commands.alpm_helper.find_cached_package", return_value=None),
            patch(
                "apt_pac.commands.alpm_helper.get_package",
                return_value=SimpleNamespace(name="foo", version="2.0-1"),
            ),
            patch(
                "apt_pac.commands.alpm_helper.list_cached_packages",
                return_value=[
                    ("1.5-1", Path("/var/cache/pacman/pkg/foo-1.5-1-x86_64.pkg.tar.zst")),
                    ("1.0-1", Path("/var/cache/pacman/pkg/foo-1.0-1-x86_64.pkg.tar.zst")),
                ],
            ),
        ):
            with self.assertRaises(SystemExit) as cm:
                commands.execute_command("install", ["-s", "foo=0.5-1"])
        self.assertEqual(cm.exception.code, 100)
        out_miss = buf_miss.getvalue()
        self.assertIn("rolling release", out_miss)
        self.assertIn("1.5-1, 1.0-1", out_miss)

    def test_install_mixed_cached_and_official_simulation(self):
        cache_path = Path("/var/cache/pacman/pkg/foo-1.0-1-x86_64.pkg.tar.zst")
        buf, con = _con()
        with (
            patch("apt_pac.commands.get_config", return_value=self.mock_cfg),
            patch("apt_pac.commands.console", con),
            patch("apt_pac.ui.console", con),
            patch("os.getuid", return_value=1000, create=True),
            patch(
                "apt_pac.commands.alpm_helper.find_cached_package",
                return_value=("1.0-1", cache_path),
            ),
            patch("apt_pac.commands.alpm_helper.get_local_package", return_value=None),
            patch("apt_pac.commands.aur.is_in_official_repos", return_value=True),
            patch("apt_pac.commands.show_summary") as mock_sum,
        ):
            commands.execute_command("install", ["-s", "foo=1.0-1", "bar"])
        self.assertIn(f"pacman -U {cache_path}", buf.getvalue())
        self.assertEqual(mock_sum.call_args.args[1], ["bar"])


if __name__ == "__main__":
    unittest.main()
