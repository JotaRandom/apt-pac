import io
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from rich.console import Console

from apt_pac import aur, commands


def _con():
    buf = io.StringIO()
    con = Console(
        file=buf,
        width=100,
        force_terminal=False,
        no_color=True,
        color_system=None,
        highlight=False,
    )
    return buf, con


class TestAptMark(unittest.TestCase):
    def setUp(self):
        self.mock_cfg = MagicMock()
        self.mock_cfg.get.side_effect = (
            lambda s, k, d=None: "apt-pac"
            if k == "show_output"
            else (1 if k == "verbosity" else d)
        )

    def test_showhold_lists_ignorepkg_filters_and_explains(self):
        buf, con = _con()
        with (
            patch("apt_pac.commands.get_config", return_value=self.mock_cfg),
            patch("apt_pac.commands.console", con),
            patch("os.getuid", return_value=1000, create=True),
            patch(
                "apt_pac.commands.alpm_helper.get_pacman_conf",
                return_value=["linux linux-headers", "linux nvidia"],
            ),
        ):
            commands.execute_command("apt-mark", ["showhold"])
        out = buf.getvalue()
        self.assertEqual(out.splitlines()[:3], ["linux", "linux-headers", "nvidia"])
        self.assertIn("IgnorePkg", out)

        # Glob pattern filter
        buf_f, con_f = _con()
        with (
            patch("apt_pac.commands.get_config", return_value=self.mock_cfg),
            patch("apt_pac.commands.console", con_f),
            patch("os.getuid", return_value=1000, create=True),
            patch(
                "apt_pac.commands.alpm_helper.get_pacman_conf",
                return_value=["linux linux-headers nvidia"],
            ),
        ):
            commands.execute_command("apt-mark", ["showhold", "linux*"])
        out_f = buf_f.getvalue()
        self.assertIn("linux-headers", out_f)
        self.assertNotIn("nvidia", out_f)

        # Empty IgnorePkg
        buf_e, con_e = _con()
        with (
            patch("apt_pac.commands.get_config", return_value=self.mock_cfg),
            patch("apt_pac.commands.console", con_e),
            patch("os.getuid", return_value=1000, create=True),
            patch("apt_pac.commands.alpm_helper.get_pacman_conf", return_value=[]),
        ):
            commands.execute_command("apt-mark", ["showhold"])
        out_e = buf_e.getvalue()
        self.assertIn("No packages currently listed in IgnorePkg.", out_e)
        self.assertIn("IgnorePkg", out_e)

        # Quiet mode suppresses notes
        buf_q, con_q = _con()
        with (
            patch("apt_pac.commands.get_config", return_value=self.mock_cfg),
            patch("apt_pac.commands.console", con_q),
            patch("os.getuid", return_value=1000, create=True),
            patch(
                "apt_pac.commands.alpm_helper.get_pacman_conf",
                return_value=["linux nvidia"],
            ),
        ):
            commands.execute_command("apt-mark", ["-q", "showhold"])
        self.assertEqual(buf_q.getvalue().splitlines(), ["linux", "nvidia"])

    def test_hold_and_unhold_non_root_explain_ignorepkg(self):
        buf_h, con_h = _con()
        with (
            patch("apt_pac.commands.get_config", return_value=self.mock_cfg),
            patch("apt_pac.commands.console", con_h),
            patch("os.getuid", return_value=1000, create=True),
        ):
            commands.execute_command("apt-mark", ["hold", "linux"])
        out_h = buf_h.getvalue()
        self.assertIn("IgnorePkg = linux", out_h)
        self.assertIn("[options]", out_h)
        self.assertIn("Partial upgrades", out_h)

        buf_u, con_u = _con()
        with (
            patch("apt_pac.commands.get_config", return_value=self.mock_cfg),
            patch("apt_pac.commands.console", con_u),
            patch("os.getuid", return_value=1000, create=True),
        ):
            commands.execute_command("apt-mark", ["unhold", "linux"])
        out_u = buf_u.getvalue()
        self.assertIn("IgnorePkg", out_u)
        self.assertIn("[options]", out_u)
        self.assertIn("showhold", out_u)

    def test_auto_and_manual_require_root_and_build_pacman_d_cmd(self):
        with (
            patch("apt_pac.commands.get_config", return_value=self.mock_cfg),
            patch("apt_pac.commands.console"),
            patch("os.getuid", return_value=1000, create=True),
        ):
            with self.assertRaises(SystemExit) as cm:
                commands.execute_command("apt-mark", ["auto", "foo"])
            self.assertEqual(cm.exception.code, 100)

        self.assertEqual(
            commands._cmd_apt_mark(["auto", "foo"]), ["pacman", "-D", "--asdeps", "foo"]
        )
        self.assertEqual(
            commands._cmd_apt_mark(["manual", "foo"]),
            ["pacman", "-D", "--asexplicit", "foo"],
        )

    def test_aur_check_updates_respects_ignorepkg(self):
        with (
            patch(
                "apt_pac.aur.get_installed_aur_packages",
                return_value=["ignored-pkg", "normal-pkg"],
            ),
            patch(
                "apt_pac.aur.get_installed_packages",
                return_value={"ignored-pkg": "1.0-1", "normal-pkg": "1.0-1"},
            ),
            patch(
                "apt_pac.alpm_helper.get_pacman_conf",
                return_value=["ignored-*"],
            ),
            patch(
                "apt_pac.aur.get_aur_info",
                return_value=[{"Name": "normal-pkg", "Version": "2.0-1"}],
            ) as mock_info,
            patch("apt_pac.aur.version_compare", return_value=-1),
        ):
            updates = aur.check_updates(verbose=False, check_vcs=False)

        mock_info.assert_called_once_with(["normal-pkg"])
        self.assertEqual(
            updates, [{"name": "normal-pkg", "current": "1.0-1", "new": "2.0-1"}]
        )

    def test_mark_alias_and_quick_help_non_root(self):
        for cmd, args in (
            ("mark", []),
            ("mark", ["--help"]),
            ("apt-mark", ["-h"]),
        ):
            buf, con = _con()
            with (
                patch("apt_pac.commands.get_config", return_value=self.mock_cfg),
                patch("apt_pac.commands.console", con),
                patch("os.getuid", return_value=1000, create=True),
            ):
                commands.execute_command(cmd, args)
            out = buf.getvalue()
            self.assertIn("Usage:", out)
            self.assertIn("Subcommands:", out)
            for sub in ("auto", "manual", "showhold", "hold", "unhold", "IgnorePkg"):
                self.assertIn(sub, out)

        buf_sh, con_sh = _con()
        with (
            patch("apt_pac.commands.get_config", return_value=self.mock_cfg),
            patch("apt_pac.commands.console", con_sh),
            patch("os.getuid", return_value=1000, create=True),
            patch(
                "apt_pac.commands.alpm_helper.get_pacman_conf",
                return_value=["linux"],
            ),
        ):
            commands.execute_command("mark", ["showhold"])
        self.assertIn("linux", buf_sh.getvalue())

        with (
            patch("apt_pac.commands.get_config", return_value=self.mock_cfg),
            patch("apt_pac.commands.console"),
            patch("os.getuid", return_value=1000, create=True),
        ):
            with self.assertRaises(SystemExit) as cm:
                commands.execute_command("mark", ["auto", "foo"])
            self.assertEqual(cm.exception.code, 100)


if __name__ == "__main__":
    unittest.main()
