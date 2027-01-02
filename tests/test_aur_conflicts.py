import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from apt_pac import aur, commands


class TestAurConflicts(unittest.TestCase):
    def test_parse_dep_spec_and_satisfies_constraint(self):
        self.assertEqual(aur.parse_dep_spec("yay"), ("yay", None, None))
        self.assertEqual(aur.parse_dep_spec("foo=1.2.3"), ("foo", "=", "1.2.3"))
        self.assertEqual(aur.parse_dep_spec("foo>=1.0-1"), ("foo", ">=", "1.0-1"))
        self.assertEqual(aur.parse_dep_spec("foo<=2.0"), ("foo", "<=", "2.0"))
        self.assertEqual(aur.parse_dep_spec("foo>1.0"), ("foo", ">", "1.0"))
        self.assertEqual(aur.parse_dep_spec("foo<2.0"), ("foo", "<", "2.0"))
        self.assertEqual(aur.parse_dep_spec(""), ("", None, None))

        self.assertTrue(aur.satisfies_constraint("1.5-1", None, None))
        self.assertFalse(aur.satisfies_constraint("", "=", "1.0-1"))
        self.assertTrue(aur.satisfies_constraint("1.0-1", "=", "1.0-1"))
        self.assertFalse(aur.satisfies_constraint("1.1-1", "=", "1.0-1"))
        self.assertTrue(aur.satisfies_constraint("2.0-1", ">=", "2.0-1"))
        self.assertTrue(aur.satisfies_constraint("2.1-1", ">", "2.0-1"))
        self.assertFalse(aur.satisfies_constraint("2.0-1", ">", "2.0-1"))
        self.assertTrue(aur.satisfies_constraint("1.9-1", "<=", "2.0-1"))
        self.assertTrue(aur.satisfies_constraint("1.9-1", "<", "2.0-1"))
        self.assertFalse(aur.satisfies_constraint("2.0-1", "<", "2.0-1"))

    def test_intra_queue_direct_provides_self_and_versioned_conflicts(self):
        # Symmetric direct conflict deduplicated to one entry
        q_direct = [
            {"Name": "yay", "Version": "12.4-1", "Conflicts": ["yay-git"]},
            {"Name": "yay-git", "Version": "12.4.r1.abc-1", "Conflicts": ["yay"]},
        ]
        found = aur.detect_aur_conflicts(q_direct, installed_packages=[])
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].scope, "queue")

        # Provides conflict (yay-bin provides yay, yay-git conflicts yay)
        q_prov = [
            {"Name": "yay-bin", "Version": "12.4-1", "Provides": ["yay"]},
            {"Name": "yay-git", "Version": "12.4.r1.abc-1", "Conflicts": ["yay"]},
        ]
        found_prov = aur.detect_aur_conflicts(q_prov, installed_packages=[])
        self.assertEqual(len(found_prov), 1)
        self.assertEqual(found_prov[0].package, "yay-git")
        self.assertEqual(found_prov[0].target, "yay-bin")

        # Self-exclusion: yay-git providing yay and conflicting yay does not self-conflict
        q_self = [
            {
                "Name": "yay-git",
                "Version": "12.4.r1.abc-1",
                "Provides": ["yay"],
                "Conflicts": ["yay"],
            }
        ]
        self.assertEqual(aur.detect_aur_conflicts(q_self, installed_packages=[]), [])

        # Versioned conflict matching vs non-matching
        q_ver_hit = [
            {"Name": "foo", "Version": "1.5-1"},
            {"Name": "bar", "Version": "2.0-1", "Conflicts": ["foo<2.0"]},
        ]
        self.assertEqual(len(aur.detect_aur_conflicts(q_ver_hit, installed_packages=[])), 1)

        q_ver_miss = [
            {"Name": "foo", "Version": "2.0-1"},
            {"Name": "bar", "Version": "2.0-1", "Conflicts": ["foo<2.0"]},
        ]
        self.assertEqual(aur.detect_aur_conflicts(q_ver_miss, installed_packages=[]), [])

        # Versioned provide matches versioned conflict; unversioned provide does not
        q_vprov_hit = [
            {"Name": "libfoo-git", "Version": "1.0-1", "Provides": ["libfoo=1.5"]},
            {"Name": "app", "Version": "1.0-1", "Conflicts": ["libfoo<2.0"]},
        ]
        self.assertEqual(len(aur.detect_aur_conflicts(q_vprov_hit, installed_packages=[])), 1)

        q_vprov_miss = [
            {"Name": "libfoo-git", "Version": "1.0-1", "Provides": ["libfoo"]},
            {"Name": "app", "Version": "1.0-1", "Conflicts": ["libfoo<2.0"]},
        ]
        self.assertEqual(aur.detect_aur_conflicts(q_vprov_miss, installed_packages=[]), [])

    def test_official_and_installed_forward_and_reverse_conflicts(self):
        queue = [
            {
                "Name": "custom-git",
                "Version": "1.0-1",
                "Provides": ["custom"],
                "Conflicts": ["old-tool"],
            }
        ]
        off_map = {
            "old-tool": SimpleNamespace(
                name="old-tool", version="1.0-1", provides=[], conflicts=[]
            ),
            "new-official": SimpleNamespace(
                name="new-official", version="2.0-1", provides=[], conflicts=["custom"]
            ),
        }
        with patch(
            "apt_pac.alpm_helper.get_package", side_effect=lambda n: off_map.get(n)
        ):
            off_conflicts = aur.detect_aur_conflicts(
                queue,
                official_deps={"old-tool", "new-official"},
                installed_packages=[],
            )
        self.assertEqual(len(off_conflicts), 2)
        self.assertTrue(any(not c.reverse and c.target == "old-tool" for c in off_conflicts))
        self.assertTrue(any(c.reverse and c.target == "new-official" for c in off_conflicts))

        local_pkgs = [
            SimpleNamespace(name="old-tool", version="1.0-1", provides=[], conflicts=[]),
            SimpleNamespace(
                name="other-installed", version="3.0-1", provides=[], conflicts=["custom"]
            ),
            SimpleNamespace(
                name="custom-git", version="0.9-1", provides=[], conflicts=["custom"]
            ),  # same-name upgrade must be ignored
        ]
        inst_conflicts = aur.detect_aur_conflicts(
            queue, official_deps=set(), installed_packages=local_pkgs
        )
        self.assertEqual(len(inst_conflicts), 2)
        self.assertTrue(all(c.scope == "installed" for c in inst_conflicts))
        self.assertTrue(any(not c.reverse and c.target == "old-tool" for c in inst_conflicts))
        self.assertTrue(any(c.reverse and c.target == "other-installed" for c in inst_conflicts))

    def test_installer_aborts_on_fatal_conflict_before_build_or_download(self):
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

            queue = [
                {"Name": "yay", "Version": "12.4-1", "Conflicts": ["yay-git"]},
                {"Name": "yay-git", "Version": "12.4.r1.abc-1", "Conflicts": ["yay"]},
            ]
            with (
                patch("apt_pac.alpm_helper.get_installed_packages", return_value=[]),
                patch.object(installer, "_build_pkg") as mock_build,
                patch.object(installer, "_download_source_silent") as mock_dl,
                patch("apt_pac.aur.print_error") as mock_err,
            ):
                with self.assertRaises(SystemExit) as cm:
                    installer.install(["yay", "yay-git"], build_queue=queue, skip_summary=True)
                self.assertEqual(cm.exception.code, 1)
                mock_build.assert_not_called()
                mock_dl.assert_not_called()
                self.assertTrue(mock_err.called)

    def test_installer_installed_conflict_prompts_and_auto_confirm(self):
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

            queue = [
                {"Name": "yay-git", "Version": "12.4.r1.abc-1", "Conflicts": ["yay"]},
            ]
            local_pkgs = [
                SimpleNamespace(name="yay", version="12.4-1", provides=[], conflicts=[])
            ]

            # Empty Enter defaults to No -> SystemExit(0), no build
            with (
                patch("apt_pac.alpm_helper.get_installed_packages", return_value=local_pkgs),
                patch("apt_pac.aur.ui.console.input", return_value=""),
                patch("apt_pac.aur.ui.console.print"),
                patch.object(installer, "_build_pkg") as mock_build,
            ):
                with self.assertRaises(SystemExit) as cm:
                    installer.install(["yay-git"], build_queue=queue, skip_summary=True)
                self.assertEqual(cm.exception.code, 0)
                mock_build.assert_not_called()

            # Explicit 'y' proceeds to build
            with (
                patch("apt_pac.alpm_helper.get_installed_packages", return_value=local_pkgs),
                patch("apt_pac.aur.ui.console.input", return_value="y"),
                patch("apt_pac.aur.ui.console.print"),
                patch.object(
                    installer, "_build_pkg", return_value=[root / "yay-git.pkg.tar.zst"]
                ) as mock_build,
                patch("apt_pac.commands.run_pacman_with_apt_output", return_value=True),
                patch("apt_pac.aur.vcs.record_installed_vcs"),
            ):
                installer.install(["yay-git"], build_queue=queue, skip_summary=True)
                mock_build.assert_called_once()

            # auto_confirm=True warns and proceeds
            with (
                patch("apt_pac.alpm_helper.get_installed_packages", return_value=local_pkgs),
                patch("apt_pac.aur.ui.console.print") as mock_print,
                patch.object(
                    installer, "_build_pkg", return_value=[root / "yay-git.pkg.tar.zst"]
                ) as mock_build,
                patch("apt_pac.commands.run_pacman_with_apt_output", return_value=True),
                patch("apt_pac.aur.vcs.record_installed_vcs"),
            ):
                installer.install(
                    ["yay-git"],
                    build_queue=queue,
                    skip_summary=True,
                    auto_confirm=True,
                )
                mock_build.assert_called_once()
                printed = " ".join(str(c) for c in mock_print.call_args_list)
                self.assertIn("--noconfirm", printed)

    def test_upgrade_aborts_early_on_fatal_aur_conflict(self):
        mock_cfg = MagicMock()
        mock_cfg.get.side_effect = (
            lambda s, k, d=None: "apt-pac"
            if k == "show_output"
            else (1 if k == "verbosity" else d)
        )
        conflict_queue = [
            {"Name": "yay", "Version": "12.4-1", "Conflicts": ["yay-git"]},
            {"Name": "yay-git", "Version": "12.4.r1.abc-1", "Conflicts": ["yay"]},
        ]
        with (
            patch("apt_pac.commands.get_config", return_value=mock_cfg),
            patch("os.getuid", return_value=0, create=True),
            patch("apt_pac.commands.sync_databases"),
            patch("apt_pac.commands.alpm_helper.reset_handle"),
            patch("apt_pac.commands.alpm_helper.get_available_updates", return_value=[]),
            patch("apt_pac.commands.alpm_helper.get_installed_packages", return_value=[]),
            patch(
                "apt_pac.commands.aur.check_updates",
                return_value=[
                    {"name": "yay", "current": "12.3-1", "new": "12.4-1"},
                    {"name": "yay-git", "current": "12.3.r1-1", "new": "12.4.r1.abc-1"},
                ],
            ),
            patch("apt_pac.commands.aur.AurResolver") as mock_resolver_cls,
            patch("apt_pac.commands.show_summary") as mock_summary,
            patch("apt_pac.commands.run_pacman_with_apt_output") as mock_run_apt,
            patch("apt_pac.aur.print_error") as mock_err,
            patch("apt_pac.commands.console"),
        ):
            mock_resolver_cls.return_value.resolve.return_value = conflict_queue
            mock_resolver_cls.return_value.official_deps = set()

            with self.assertRaises(SystemExit) as cm:
                commands.execute_command("upgrade", [])
            self.assertEqual(cm.exception.code, 1)
            mock_summary.assert_not_called()
            mock_run_apt.assert_not_called()
            self.assertTrue(mock_err.called)


if __name__ == "__main__":
    unittest.main()
