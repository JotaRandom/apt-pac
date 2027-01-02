import io
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from rich.console import Console

from apt_pac import alpm_helper, aur, commands


def _con(is_terminal=False):
    buf = io.StringIO()
    con = Console(
        file=buf,
        width=90,
        force_terminal=is_terminal,
        no_color=True,
        color_system=None,
        highlight=False,
    )
    return buf, con


class TestProvidesReplaces(unittest.TestCase):
    def test_find_official_replacement(self):
        pkg_a = SimpleNamespace(name="new-pkg", replaces=["old-pkg>=1.0", "legacy"])
        db = SimpleNamespace(name="extra", pkgcache=[pkg_a])
        handle = SimpleNamespace(get_syncdbs=lambda: [db])
        with patch("apt_pac.alpm_helper.get_handle", return_value=handle):
            self.assertIs(alpm_helper.find_official_replacement("old-pkg"), pkg_a)
            self.assertIs(alpm_helper.find_official_replacement("legacy"), pkg_a)
            self.assertIsNone(alpm_helper.find_official_replacement("missing"))
            self.assertIsNone(alpm_helper.find_official_replacement(""))

    def test_find_aur_providers_and_replacements_ranking_and_filtering(self):
        # Short query (<2 chars) skipped without RPC request
        with patch("apt_pac.aur.search_aur") as mock_search:
            self.assertEqual(aur.find_aur_providers("a"), [])
            self.assertEqual(aur.find_aur_replacements("x"), [])
            mock_search.assert_not_called()

        search_results = [
            {"Name": "foo-ood", "NumVotes": 500, "Popularity": 10.0, "OutOfDate": 1700000000},
            {"Name": "foo-low", "NumVotes": 5, "Popularity": 0.5, "OutOfDate": None},
            {"Name": "foo-good", "NumVotes": 50, "Popularity": 2.0, "OutOfDate": None},
            {"Name": "foo-badver", "NumVotes": 99, "Popularity": 5.0, "OutOfDate": None},
        ]
        info_results = [
            {"Name": "foo-ood", "Version": "1.0-1", "Provides": ["libfoo=2.0"], "OutOfDate": 1700000000, "NumVotes": 500},
            {"Name": "foo-low", "Version": "1.0-1", "Provides": ["libfoo=2.0"], "OutOfDate": None, "NumVotes": 5},
            {"Name": "foo-good", "Version": "2.1-1", "Provides": ["libfoo=2.1"], "OutOfDate": None, "NumVotes": 50},
            {"Name": "foo-badver", "Version": "1.0-1", "Provides": ["libfoo=1.0"], "OutOfDate": None, "NumVotes": 99},
        ]
        with (
            patch("apt_pac.aur.search_aur", return_value=search_results) as mock_search,
            patch("apt_pac.aur.get_aur_info", return_value=info_results) as mock_info,
        ):
            providers = aur.find_aur_providers("libfoo>=2.0")
        mock_search.assert_called_once_with("libfoo", by="provides")
        mock_info.assert_called_once()
        # foo-badver filtered out; foo-good ranked first, foo-low second, foo-ood last
        self.assertEqual([p["Name"] for p in providers], ["foo-good", "foo-low", "foo-ood"])

        rep_search = [
            {"Name": "new-app", "NumVotes": 10, "Popularity": 1.0, "OutOfDate": None},
            {"Name": "unrelated", "NumVotes": 50, "Popularity": 5.0, "OutOfDate": None},
        ]
        rep_info = [
            {"Name": "new-app", "Version": "2.0-1", "Replaces": ["old-app"], "NumVotes": 10},
            {"Name": "unrelated", "Version": "1.0-1", "Replaces": ["other-app"], "NumVotes": 50},
        ]
        with (
            patch("apt_pac.aur.search_aur", return_value=rep_search) as mock_search,
            patch("apt_pac.aur.get_aur_info", return_value=rep_info),
        ):
            reps = aur.find_aur_replacements("old-app")
        mock_search.assert_called_once_with("old-app", by="replaces")
        self.assertEqual([r["Name"] for r in reps], ["new-app"])

    def test_select_aur_provider_single_non_tty_and_interactive(self):
        c1 = {"Name": "prov-a", "Version": "1.0-1", "NumVotes": 20}
        c2 = {"Name": "prov-b", "Version": "2.0-1", "NumVotes": 10, "OutOfDate": 1700000000}

        # Single candidate
        buf, con = _con(is_terminal=False)
        with patch("apt_pac.aur.ui.console", con):
            self.assertEqual(aur.select_aur_provider("virt", [c1]), c1)
        self.assertIn("prov-a", buf.getvalue())

        # Multiple candidates non-interactive picks top-ranked
        buf_auto, con_auto = _con(is_terminal=True)
        with (
            patch("apt_pac.aur.ui.console", con_auto),
            patch("sys.stdin.isatty", return_value=True),
        ):
            self.assertEqual(
                aur.select_aur_provider("virt", [c1, c2], auto_confirm=True), c1
            )
        self.assertIn("prov-a", buf_auto.getvalue())

        # Interactive TTY: invalid input then '2' selects prov-b
        buf_tty, con_tty = _con(is_terminal=True)
        with (
            patch("apt_pac.aur.ui.console", con_tty),
            patch("sys.stdin.isatty", return_value=True),
            patch.object(con_tty, "input", side_effect=["abc", "9", "2"]),
        ):
            chosen = aur.select_aur_provider("virt", [c1, c2], kind="provides")
        self.assertEqual(chosen, c2)
        self.assertIn("Out of Date", buf_tty.getvalue())
        self.assertIn("valid number", buf_tty.getvalue())

        # Interactive TTY: empty Enter picks default (1)
        _buf_def, con_def = _con(is_terminal=True)
        with (
            patch("apt_pac.aur.ui.console", con_def),
            patch("sys.stdin.isatty", return_value=True),
            patch.object(con_def, "input", return_value=""),
        ):
            self.assertEqual(aur.select_aur_provider("old", [c1, c2], kind="replaces"), c1)

        # Interactive TTY: EOFError returns None
        _buf_eof, con_eof = _con(is_terminal=True)
        with (
            patch("apt_pac.aur.ui.console", con_eof),
            patch("sys.stdin.isatty", return_value=True),
            patch.object(con_eof, "input", side_effect=EOFError),
        ):
            self.assertIsNone(aur.select_aur_provider("virt", [c1, c2]))

    def test_aur_resolver_provides_replaces_official_and_cached_reuse(self):
        # 1. AUR dep provided by another AUR package + reused by second dep
        app_info = {
            "Name": "my-app",
            "PackageBase": "my-app",
            "Version": "1.0-1",
            "Depends": ["virt-lib>=2.0", "old-off", "old-aur"],
        }
        prov_info = {
            "Name": "virt-lib-git",
            "PackageBase": "virt-lib-git",
            "Version": "2.1.r1.abc-1",
            "Provides": ["virt-lib=2.1"],
            "Depends": [],
        }
        rep_aur_info = {
            "Name": "new-aur",
            "PackageBase": "new-aur",
            "Version": "3.0-1",
            "Replaces": ["old-aur"],
            "Depends": ["virt-lib"],  # satisfied by already-cached virt-lib-git
        }
        official_rep = SimpleNamespace(name="new-off", replaces=["old-off"])

        def fake_get_info(names):
            mapping = {"my-app": [app_info]}
            return mapping.get(names[0], [])

        with (
            patch("apt_pac.aur.is_installed", return_value=False),
            patch("apt_pac.aur.is_in_official_repos", return_value=False),
            patch(
                "apt_pac.alpm_helper.find_official_replacement",
                side_effect=lambda n: official_rep if n == "old-off" else None,
            ),
            patch("apt_pac.aur.get_aur_info", side_effect=fake_get_info),
            patch(
                "apt_pac.aur.find_aur_providers",
                side_effect=lambda d: [prov_info] if d == "virt-lib>=2.0" else [],
            ) as mock_find_prov,
            patch(
                "apt_pac.aur.find_aur_replacements",
                side_effect=lambda n: [rep_aur_info] if n == "old-aur" else [],
            ),
            patch("apt_pac.aur.ui.console.print"),
        ):
            resolver = aur.AurResolver(auto_confirm=True)
            queue = resolver.resolve(["my-app"])

        self.assertEqual([p["Name"] for p in queue], ["virt-lib-git", "new-aur", "my-app"])
        self.assertIn("new-off", resolver.official_deps)
        # virt-lib reused from cache; find_aur_providers called only for virt-lib>=2.0 and old-aur
        self.assertEqual(
            [c.args[0] for c in mock_find_prov.call_args_list],
            ["virt-lib>=2.0", "old-aur"],
        )

    def test_install_command_fallbacks_official_rep_aur_prov_aur_rep_and_missing(self):
        mock_cfg = MagicMock()
        mock_cfg.get.side_effect = (
            lambda s, k, d=None: "apt-pac"
            if k == "show_output"
            else (1 if k == "verbosity" else d)
        )

        # 1. Official replacement fallback
        off_rep = SimpleNamespace(name="official-new")
        with (
            patch("apt_pac.commands.get_config", return_value=mock_cfg),
            patch("os.getuid", return_value=0, create=True),
            patch("apt_pac.commands.alpm_helper.get_available_updates", return_value=[]),
            patch("apt_pac.commands.aur.is_in_official_repos", return_value=False),
            patch("apt_pac.commands.aur.get_aur_info", return_value=[]),
            patch("apt_pac.commands.alpm_helper.find_official_replacement", return_value=off_rep),
            patch("apt_pac.commands.show_summary", return_value=False) as mock_sum,
            patch("apt_pac.commands.console"),
        ):
            commands.execute_command("install", ["-s", "old-official"])
        self.assertIn("official-new", mock_sum.call_args.args[1])

        # 2. AUR Provides fallback
        with (
            patch("apt_pac.commands.get_config", return_value=mock_cfg),
            patch("os.getuid", return_value=1000, create=True),
            patch("apt_pac.commands.alpm_helper.get_available_updates", return_value=[]),
            patch("apt_pac.commands.aur.is_in_official_repos", return_value=False),
            patch("apt_pac.commands.aur.get_aur_info", return_value=[]),
            patch("apt_pac.commands.alpm_helper.find_official_replacement", return_value=None),
            patch(
                "apt_pac.commands.aur.find_aur_providers",
                return_value=[{"Name": "virt-provider", "Version": "1.0-1"}],
            ),
            patch("apt_pac.commands.show_summary") as mock_sum,
            patch("apt_pac.commands.console"),
        ):
            commands.execute_command("install", ["-s", "virt-target"])
        self.assertEqual(
            mock_sum.call_args.kwargs["aur_new"], [("virt-provider", "AUR")]
        )

        # 3. AUR Replaces fallback
        with (
            patch("apt_pac.commands.get_config", return_value=mock_cfg),
            patch("os.getuid", return_value=1000, create=True),
            patch("apt_pac.commands.alpm_helper.get_available_updates", return_value=[]),
            patch("apt_pac.commands.aur.is_in_official_repos", return_value=False),
            patch("apt_pac.commands.aur.get_aur_info", return_value=[]),
            patch("apt_pac.commands.alpm_helper.find_official_replacement", return_value=None),
            patch("apt_pac.commands.aur.find_aur_providers", return_value=[]),
            patch(
                "apt_pac.commands.aur.find_aur_replacements",
                return_value=[{"Name": "replacement-aur", "Version": "2.0-1"}],
            ),
            patch("apt_pac.commands.show_summary") as mock_sum,
            patch("apt_pac.commands.console"),
        ):
            commands.execute_command("install", ["-s", "old-aur-pkg"])
        self.assertEqual(
            mock_sum.call_args.kwargs["aur_new"], [("replacement-aur", "AUR")]
        )

        # 4. Nothing found -> exit 100
        with (
            patch("apt_pac.commands.get_config", return_value=mock_cfg),
            patch("os.getuid", return_value=0, create=True),
            patch("apt_pac.commands.alpm_helper.get_available_updates", return_value=[]),
            patch("apt_pac.commands.aur.is_in_official_repos", return_value=False),
            patch("apt_pac.commands.aur.get_aur_info", return_value=[]),
            patch("apt_pac.commands.alpm_helper.find_official_replacement", return_value=None),
            patch("apt_pac.commands.aur.find_aur_providers", return_value=[]),
            patch("apt_pac.commands.aur.find_aur_replacements", return_value=[]),
            patch("apt_pac.commands.console") as mock_con,
        ):
            with self.assertRaises(SystemExit) as cm:
                commands.execute_command("install", ["nonexistent-xyz"])
        self.assertEqual(cm.exception.code, 100)
        printed = " ".join(str(c) for c in mock_con.print.call_args_list)
        self.assertIn("Unable to locate package", printed)


if __name__ == "__main__":
    unittest.main()
