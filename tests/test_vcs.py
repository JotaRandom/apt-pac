import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from apt_pac import aur, commands, vcs


class TestVcs(unittest.TestCase):
    def test_is_vcs_package(self):
        for pkg in ("yay-git", "foo-svn", "bar-hg", "baz-bzr", "qux-darcs", "FOO-GIT"):
            self.assertTrue(vcs.is_vcs_package(pkg), pkg)
        for pkg in ("yay", "git", "python-gitpython", "subversion"):
            self.assertFalse(vcs.is_vcs_package(pkg), pkg)

    def test_parse_vcs_source_and_srcinfo(self):
        # Standard git with rename and branch
        s1 = vcs.parse_vcs_source("repo::git+https://example.com/app.git#branch=main")
        self.assertEqual(
            s1,
            vcs.VcsSource(protocol="git", url="https://example.com/app.git", branch="main"),
        )
        # Signed git URI
        s2 = vcs.parse_vcs_source("git+https://example.com/app.git?signed")
        self.assertEqual(
            s2,
            vcs.VcsSource(protocol="git", url="https://example.com/app.git", branch="HEAD"),
        )
        # Bare git://, svn+, hg+, bzr+, lp:
        self.assertEqual(
            vcs.parse_vcs_source("git://example.com/a.git").protocol, "git"
        )
        self.assertEqual(
            vcs.parse_vcs_source("svn+https://example.com/svn/trunk").protocol, "svn"
        )
        self.assertEqual(
            vcs.parse_vcs_source("hg+https://example.com/hg/repo").protocol, "hg"
        )
        self.assertEqual(
            vcs.parse_vcs_source("bzr+https://example.com/bzr/repo").protocol, "bzr"
        )
        self.assertEqual(
            vcs.parse_vcs_source("lp:some-project").protocol, "bzr"
        )
        # Pinned refs and non-VCS sources must be ignored
        self.assertIsNone(vcs.parse_vcs_source("git+https://example.com/a.git#commit=abc1234"))
        self.assertIsNone(vcs.parse_vcs_source("git+https://example.com/a.git#tag=v1.0"))
        self.assertIsNone(vcs.parse_vcs_source("svn+https://example.com/svn#revision=42"))
        self.assertIsNone(vcs.parse_vcs_source("https://example.com/app-1.0.tar.gz"))
        self.assertIsNone(vcs.parse_vcs_source("local.patch"))

        srcinfo = (
            "pkgbase = demo-git\n"
            "\tsource = git+https://example.com/demo.git#branch=dev\n"
            "\tsource_x86_64 = git+https://example.com/demo.git#branch=dev\n"
            "\tsource = git+https://example.com/pinned.git#tag=v2.0\n"
            "\tsource = fix.patch\n"
            "\tsource = svn+https://example.com/assets\n"
        )
        parsed = vcs.parse_srcinfo_vcs_sources(srcinfo)
        self.assertEqual(
            parsed,
            [
                vcs.VcsSource("git", "https://example.com/demo.git", "dev"),
                vcs.VcsSource("svn", "https://example.com/assets", "HEAD"),
            ],
        )

    def test_extract_commit_from_version(self):
        self.assertEqual(
            vcs.extract_commit_from_version("2027.01.02.r148.b08b565-1"), "b08b565"
        )
        self.assertEqual(vcs.extract_commit_from_version("1.2.r40.g9a8b7c6-1"), "9a8b7c6")
        self.assertEqual(vcs.extract_commit_from_version("2:1.0.r3.g1234567-1"), "1234567")
        # Pure numeric calendar dates must NOT be mistaken for commit SHAs
        self.assertIsNone(vcs.extract_commit_from_version("20270102-1"))
        self.assertIsNone(vcs.extract_commit_from_version("1.0.0-1"))
        self.assertIsNone(vcs.extract_commit_from_version(""))

    def test_get_remote_revision_protocols_and_errors(self):
        with patch("apt_pac.vcs.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(
                returncode=0, stdout="deadbeef1234567890\trefs/heads/main\n"
            )
            rev = vcs.get_remote_revision(
                vcs.VcsSource("git", "https://example.com/repo.git", "main")
            )
            self.assertEqual(rev, "deadbeef1234567890")
            self.assertEqual(
                mock_run.call_args.args[0],
                ["git", "ls-remote", "https://example.com/repo.git", "refs/heads/main"],
            )

        with (
            patch("apt_pac.vcs.shutil.which", return_value="/usr/bin/svn"),
            patch("apt_pac.vcs.subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0, stdout="456\n")
            self.assertEqual(
                vcs.get_remote_revision(vcs.VcsSource("svn", "https://example.com/svn")),
                "456",
            )

        with (
            patch("apt_pac.vcs.shutil.which", return_value="/usr/bin/hg"),
            patch("apt_pac.vcs.subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0, stdout="abcdef123456\n")
            self.assertEqual(
                vcs.get_remote_revision(vcs.VcsSource("hg", "https://example.com/hg")),
                "abcdef123456",
            )

        with (
            patch("apt_pac.vcs.shutil.which", return_value="/usr/bin/bzr"),
            patch("apt_pac.vcs.subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0, stdout="99\n")
            self.assertEqual(
                vcs.get_remote_revision(vcs.VcsSource("bzr", "lp:demo")),
                "99",
            )

        # Error handling
        with patch("apt_pac.vcs.subprocess.run", side_effect=OSError("no git")):
            self.assertIsNone(
                vcs.get_remote_revision(vcs.VcsSource("git", "https://example.com/x.git"))
            )

    def test_check_vcs_updates_hash_and_db_flows(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "vcs.json"
            aur_dir = root / "aur"
            pkg_dir = aur_dir / "demo-git"
            pkg_dir.mkdir(parents=True)
            (pkg_dir / ".SRCINFO").write_text(
                "pkgbase = demo-git\n"
                "\tsource = git+https://example.com/demo.git\n",
                encoding="utf-8",
            )

            infos = [{"Name": "demo-git", "PackageBase": "demo-git", "Version": "1.0.r1.aaaaaaa-1"}]

            # 1. First run, local hash matches remote -> no update, seeds vcs.json
            with patch(
                "apt_pac.vcs.get_remote_revision",
                return_value="aaaaaaa111111111111111111111111111111111",
            ):
                upds = vcs.check_vcs_updates(
                    infos,
                    {"demo-git": "1.0.r1.aaaaaaa-1"},
                    db_path=db_path,
                    local_aur_dir=aur_dir,
                )
            self.assertEqual(upds, [])
            db = vcs.load_vcs_db(db_path)
            self.assertEqual(
                db["demo-git"]["sources"][0]["sha"],
                "aaaaaaa111111111111111111111111111111111",
            )

            # 2. Subsequent run, remote advanced -> update reported with short SHA
            with patch(
                "apt_pac.vcs.get_remote_revision",
                return_value="bbbbbbb222222222222222222222222222222222",
            ):
                upds = vcs.check_vcs_updates(
                    infos,
                    {"demo-git": "1.0.r1.aaaaaaa-1"},
                    db_path=db_path,
                    local_aur_dir=aur_dir,
                )
            self.assertEqual(
                upds,
                [
                    {
                        "name": "demo-git",
                        "current": "1.0.r1.aaaaaaa-1",
                        "new": "latest (bbbbbbb)",
                        "vcs": True,
                    }
                ],
            )

            # 3. Record installed revision -> no longer outdated
            with patch(
                "apt_pac.vcs.get_remote_revision",
                return_value="bbbbbbb222222222222222222222222222222222",
            ):
                vcs.record_installed_vcs("demo-git", pkg_dir, infos[0], db_path=db_path)
                upds = vcs.check_vcs_updates(
                    infos,
                    {"demo-git": "1.0.r2.bbbbbbb-1"},
                    db_path=db_path,
                    local_aur_dir=aur_dir,
                )
            self.assertEqual(upds, [])

            # 4. Date-only version on first run seeds baseline without false positive
            db_path2 = root / "vcs2.json"
            with patch(
                "apt_pac.vcs.get_remote_revision",
                return_value="ccccccc333333333333333333333333333333333",
            ):
                upds = vcs.check_vcs_updates(
                    infos,
                    {"demo-git": "20270102-1"},
                    db_path=db_path2,
                    local_aur_dir=aur_dir,
                )
            self.assertEqual(upds, [])
            self.assertTrue(db_path2.is_file())

            # 5. prune_vcs_db removes uninstalled entries
            vcs.prune_vcs_db(set(), db_path=db_path2)
            self.assertEqual(vcs.load_vcs_db(db_path2), {})

    def test_aur_check_updates_vcs_integration_and_disable_flag(self):
        with (
            patch("apt_pac.aur.get_installed_aur_packages", return_value=["demo-git"]),
            patch("apt_pac.aur.get_installed_packages", return_value={"demo-git": "2.0.r5.abcdef0-1"}),
            patch(
                "apt_pac.aur.get_aur_info",
                return_value=[{"Name": "demo-git", "PackageBase": "demo-git", "Version": "1.0-1"}],
            ),
            patch("apt_pac.aur.version_compare", return_value=1),
            patch(
                "apt_pac.aur.vcs.check_vcs_updates",
                return_value=[
                    {
                        "name": "demo-git",
                        "current": "2.0.r5.abcdef0-1",
                        "new": "latest (1234567)",
                        "vcs": True,
                    }
                ],
            ) as mock_vcs_chk,
            patch("apt_pac.aur.vcs.prune_vcs_db"),
        ):
            res_on = aur.check_updates(verbose=False, check_vcs=True)
            self.assertEqual(len(res_on), 1)
            self.assertEqual(res_on[0]["new"], "latest (1234567)")
            mock_vcs_chk.assert_called_once()

            mock_vcs_chk.reset_mock()
            res_off = aur.check_updates(verbose=False, check_vcs=False)
            self.assertEqual(res_off, [])
            mock_vcs_chk.assert_not_called()

    def test_upgrade_passes_no_devel_and_formats_vcs_version(self):
        mock_cfg = MagicMock()
        mock_cfg.get.side_effect = (
            lambda s, k, d=None: "apt-pac"
            if k == "show_output"
            else (1 if k == "verbosity" else d)
        )
        with (
            patch("apt_pac.commands.get_config", return_value=mock_cfg),
            patch("os.getuid", return_value=0, create=True),
            patch("apt_pac.commands.sync_databases"),
            patch("apt_pac.commands.alpm_helper.reset_handle"),
            patch("apt_pac.commands.alpm_helper.get_available_updates", return_value=[]),
            patch(
                "apt_pac.commands.aur.check_updates",
                return_value=[
                    {
                        "name": "demo-git",
                        "current": "1.0.r1.aaaaaaa-1",
                        "new": "latest (bbbbbbb)",
                        "vcs": True,
                    }
                ],
            ) as mock_chk,
            patch("apt_pac.commands.aur.AurResolver") as mock_resolver_cls,
            patch(
                "apt_pac.commands.aur.get_resolved_package_info",
                return_value=[("demo-git", "1.0-1")],
            ),
            patch("apt_pac.commands.show_summary", return_value=False) as mock_summary,
            patch("apt_pac.commands.console"),
        ):
            mock_resolver_cls.return_value.resolve.return_value = [{"Name": "demo-git"}]
            mock_resolver_cls.return_value.official_deps = set()

            commands.execute_command("upgrade", ["--no-devel", "--aur"])
            mock_chk.assert_called_with(verbose=False, check_vcs=False)
            self.assertEqual(
                mock_summary.call_args.kwargs["aur_upgrades"],
                [("demo-git", "1.0.r1.aaaaaaa-1", "latest (bbbbbbb)")],
            )


if __name__ == "__main__":
    unittest.main()
