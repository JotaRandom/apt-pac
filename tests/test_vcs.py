import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from apt_pac import aur, commands, vcs
from apt_pac.config import Config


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

    def test_real_local_git_repo_end_to_end(self):
        if not shutil.which("git"):
            self.skipTest("git is required for local repository test")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "upstream"
            repo.mkdir()
            db_path = root / "vcs.json"
            aur_dir = root / "aur"
            pkg_dir = aur_dir / "local-git"
            pkg_dir.mkdir(parents=True)

            git_env = os.environ.copy()
            git_env.update(
                {
                    "GIT_AUTHOR_NAME": "Test User",
                    "GIT_AUTHOR_EMAIL": "test@example.com",
                    "GIT_COMMITTER_NAME": "Test User",
                    "GIT_COMMITTER_EMAIL": "test@example.com",
                }
            )

            def _git(*args: str) -> str:
                res = subprocess.run(
                    ["git", "-c", "commit.gpgsign=false", *args],
                    cwd=repo,
                    env=git_env,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                return res.stdout.strip()

            _git("init")
            (repo / "README.md").write_text("v1\n", encoding="utf-8")
            _git("add", "README.md")
            _git("commit", "-m", "v1")
            sha1 = _git("rev-parse", "HEAD")

            (pkg_dir / ".SRCINFO").write_text(
                f"pkgbase = local-git\n\tsource = git+file://{repo.as_posix()}\n",
                encoding="utf-8",
            )
            infos = [
                {
                    "Name": "local-git",
                    "PackageBase": "local-git",
                    "Version": f"1.0.r1.{sha1[:7]}-1",
                }
            ]

            upds_initial = vcs.check_vcs_updates(
                infos,
                {"local-git": f"1.0.r1.{sha1[:7]}-1"},
                db_path=db_path,
                local_aur_dir=aur_dir,
            )
            self.assertEqual(upds_initial, [])
            self.assertEqual(vcs.load_vcs_db(db_path)["local-git"]["sources"][0]["sha"], sha1)

            (repo / "README.md").write_text("v2\n", encoding="utf-8")
            _git("add", "README.md")
            _git("commit", "-m", "v2")
            sha2 = _git("rev-parse", "HEAD")
            self.assertNotEqual(sha1, sha2)

            upds_after = vcs.check_vcs_updates(
                infos,
                {"local-git": f"1.0.r1.{sha1[:7]}-1"},
                db_path=db_path,
                local_aur_dir=aur_dir,
            )
            self.assertEqual(
                upds_after,
                [
                    {
                        "name": "local-git",
                        "current": f"1.0.r1.{sha1[:7]}-1",
                        "new": f"latest ({sha2[:7]})",
                        "vcs": True,
                    }
                ],
            )

            vcs.record_installed_vcs("local-git", pkg_dir, infos[0], db_path=db_path)
            self.assertEqual(vcs.load_vcs_db(db_path)["local-git"]["sources"][0]["sha"], sha2)

            upds_final = vcs.check_vcs_updates(
                infos,
                {"local-git": f"1.0.r2.{sha2[:7]}-1"},
                db_path=db_path,
                local_aur_dir=aur_dir,
            )
            self.assertEqual(upds_final, [])

    def test_check_vcs_updates_edge_cases(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "vcs.json"
            aur_dir = root / "aur"
            pkg_dir = aur_dir / "edge-git"
            pkg_dir.mkdir(parents=True)
            (pkg_dir / ".SRCINFO").write_text(
                "pkgbase = edge-git\n\tsource = git+https://example.com/edge.git\n",
                encoding="utf-8",
            )
            infos = [{"Name": "edge-git", "PackageBase": "edge-git", "Version": "1.0.r1.aaaaaaa-1"}]

            # Non-VCS / empty candidates
            self.assertEqual(vcs.check_vcs_updates([], {}, db_path=db_path), [])
            self.assertEqual(
                vcs.check_vcs_updates(
                    [{"Name": "plain-pkg", "Version": "1.0-1"}],
                    {"plain-pkg": "1.0-1"},
                    db_path=db_path,
                ),
                [],
            )

            # First run hash mismatch flags update immediately and prints verbose msg
            with (
                patch(
                    "apt_pac.vcs.get_remote_revision",
                    return_value="bbbbbbb222222222222222222222222222222222",
                ),
                patch("apt_pac.vcs.ui.console.print") as mock_print,
            ):
                upds = vcs.check_vcs_updates(
                    infos,
                    {"edge-git": "1.0.r1.aaaaaaa-1"},
                    verbose=True,
                    db_path=db_path,
                    local_aur_dir=aur_dir,
                )
            self.assertEqual(len(upds), 1)
            self.assertEqual(upds[0]["new"], "latest (bbbbbbb)")
            self.assertTrue(mock_print.called)

            # .SRCINFO with no floating VCS sources returns []
            novcs_dir = aur_dir / "novcs-git"
            novcs_dir.mkdir(parents=True)
            (novcs_dir / ".SRCINFO").write_text(
                "pkgbase = novcs-git\n\tsource = https://example.com/a.tar.gz\n",
                encoding="utf-8",
            )
            self.assertEqual(
                vcs.check_vcs_updates(
                    [{"Name": "novcs-git", "PackageBase": "novcs-git"}],
                    {"novcs-git": "1.0-1"},
                    db_path=db_path,
                    local_aur_dir=aur_dir,
                ),
                [],
            )

            # Remote revision returning None or raising exception skips cleanly
            with patch("apt_pac.vcs.get_remote_revision", return_value=None):
                self.assertEqual(
                    vcs.check_vcs_updates(
                        infos,
                        {"edge-git": "1.0.r1.aaaaaaa-1"},
                        db_path=db_path,
                        local_aur_dir=aur_dir,
                    ),
                    [],
                )
            with patch("apt_pac.vcs.get_remote_revision", side_effect=RuntimeError("boom")):
                self.assertEqual(
                    vcs.check_vcs_updates(
                        infos,
                        {"edge-git": "1.0.r1.aaaaaaa-1"},
                        db_path=db_path,
                        local_aur_dir=aur_dir,
                    ),
                    [],
                )

            # record_installed_vcs no-op edge cases do not create db file
            noop_db = root / "noop.json"
            vcs.record_installed_vcs("plain-pkg", pkg_dir, db_path=noop_db)
            vcs.record_installed_vcs("missing-git", root / "nope", db_path=noop_db)
            vcs.record_installed_vcs("novcs-git", novcs_dir, db_path=noop_db)
            with patch("apt_pac.vcs.get_remote_revision", return_value=None):
                vcs.record_installed_vcs("edge-git", pkg_dir, db_path=noop_db)
            self.assertFalse(noop_db.exists())

    def test_fetch_srcinfo_text_remote_and_errors(self):
        mock_ok = MagicMock(status=200)
        mock_ok.read.return_value = b"pkgbase = demo-git\n"
        mock_ok.__enter__.return_value = mock_ok

        with patch("apt_pac.vcs.urllib.request.urlopen", return_value=mock_ok) as mock_open:
            text = vcs.fetch_srcinfo_text("demo-git", local_aur_dir=None)
        self.assertEqual(text, "pkgbase = demo-git\n")
        req = mock_open.call_args.args[0]
        self.assertIn("aur.archlinux.org/cgit/aur.git/plain/.SRCINFO?h=demo-git", req.full_url)
        self.assertTrue(req.get_header("User-agent").startswith("apt-pac/"))

        mock_404 = MagicMock(status=404)
        mock_404.__enter__.return_value = mock_404
        with patch("apt_pac.vcs.urllib.request.urlopen", return_value=mock_404):
            self.assertIsNone(vcs.fetch_srcinfo_text("demo-git"))

        with patch("apt_pac.vcs.urllib.request.urlopen", side_effect=OSError("offline")):
            self.assertIsNone(vcs.fetch_srcinfo_text("demo-git"))

    def test_get_remote_revision_missing_tools_and_failures(self):
        with patch("apt_pac.vcs.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=1, stdout="")
            self.assertIsNone(
                vcs.get_remote_revision(vcs.VcsSource("git", "https://example.com/a.git"))
            )
            mock_run.return_value = MagicMock(returncode=0, stdout="   \n")
            self.assertIsNone(
                vcs.get_remote_revision(vcs.VcsSource("git", "https://example.com/a.git"))
            )

        for proto, url in (
            ("svn", "https://example.com/svn"),
            ("hg", "https://example.com/hg"),
            ("bzr", "lp:demo"),
        ):
            with (
                patch("apt_pac.vcs.shutil.which", return_value=None),
                patch("apt_pac.vcs.subprocess.run") as mock_run,
            ):
                self.assertIsNone(vcs.get_remote_revision(vcs.VcsSource(proto, url)))
                mock_run.assert_not_called()

            with (
                patch("apt_pac.vcs.shutil.which", return_value=f"/usr/bin/{proto}"),
                patch(
                    "apt_pac.vcs.subprocess.run",
                    return_value=MagicMock(returncode=1, stdout=""),
                ),
            ):
                self.assertIsNone(vcs.get_remote_revision(vcs.VcsSource(proto, url)))

    def test_vcs_db_paths_root_chown_and_corrupt_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mock_cfg = MagicMock()
            mock_cfg.get_cache_dir.return_value = root / "cache"

            # Non-root uses config cache_dir
            with (
                patch("apt_pac.vcs.os.getuid", return_value=1000, create=True),
                patch("apt_pac.vcs.get_config", return_value=mock_cfg),
            ):
                self.assertEqual(vcs.get_vcs_db_path(), root / "cache" / "vcs.json")

            # Returns None when cache_dir is unavailable
            mock_cfg_none = MagicMock()
            mock_cfg_none.get_cache_dir.return_value = None
            with (
                patch("apt_pac.vcs.os.getuid", return_value=1000, create=True),
                patch("apt_pac.vcs.get_config", return_value=mock_cfg_none),
            ):
                self.assertIsNone(vcs.get_vcs_db_path())

            # Root with real build user resolves user cache and chowns on save
            fake_pw = SimpleNamespace(pw_dir=str(root / "home" / "builder"))
            target_db = root / "home" / "builder" / ".cache" / "apt-pac" / "vcs.json"
            with (
                patch("apt_pac.vcs.os.getuid", return_value=0, create=True),
                patch("apt_pac.aur._get_real_build_user", return_value="builder"),
                patch("pwd.getpwnam", return_value=fake_pw),
                patch("apt_pac.vcs.shutil.chown") as mock_chown,
            ):
                self.assertEqual(vcs.get_vcs_db_path(), target_db)
                vcs.save_vcs_db({"a-git": {"pkgbase": "a-git", "sources": []}}, target_db)
                mock_chown.assert_called_once_with(target_db, user="builder")

            # Corrupt JSON returns {}
            corrupt = root / "corrupt.json"
            corrupt.write_text("{not-valid-json", encoding="utf-8")
            self.assertEqual(vcs.load_vcs_db(corrupt), {})

            # prune_vcs_db on non-existent file is a no-op
            absent = root / "absent.json"
            vcs.prune_vcs_db({"x-git"}, absent)
            self.assertFalse(absent.exists())

    def test_aur_installer_records_vcs_for_intermediate_and_final_packages(self):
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
                {"Name": "dep-git", "PackageBase": "dep-git", "Version": "1.0-1"},
                {
                    "Name": "app-git",
                    "PackageBase": "app-git",
                    "Version": "2.0-1",
                    "Depends": ["dep-git"],
                },
                {"Name": "plain-pkg", "PackageBase": "plain-pkg", "Version": "1.0-1"},
            ]

            with (
                patch("os.getuid", return_value=1000, create=True),
                patch.object(
                    installer,
                    "_build_pkg",
                    side_effect=lambda p, v, a: [root / f"{p['Name']}.pkg.tar.zst"],
                ),
                patch("apt_pac.commands.run_pacman_with_apt_output", return_value=True),
                patch("apt_pac.aur.vcs.record_installed_vcs") as mock_record,
            ):
                installer.install(
                    ["app-git", "plain-pkg"],
                    build_queue=queue,
                    skip_summary=True,
                    auto_confirm=True,
                )

            recorded_names = [call.args[0] for call in mock_record.call_args_list]
            self.assertEqual(recorded_names, ["dep-git", "app-git"])

    def test_upgrade_devel_flag_and_config_validation(self):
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
            patch("apt_pac.commands.aur.check_updates", return_value=[]) as mock_chk,
            patch("apt_pac.commands.show_summary", return_value=False),
            patch("apt_pac.commands.console"),
        ):
            commands.execute_command("upgrade", ["--devel", "--aur"])
            mock_chk.assert_called_with(verbose=False, check_vcs=True)

        cfg = Config.__new__(Config)
        sample = {"defaults": {"check_vcs_updates": "not-a-bool"}}
        self.assertTrue(cfg._validate_config(sample))
        self.assertIs(sample["defaults"]["check_vcs_updates"], True)

    def test_vcs_remaining_edge_cases(self):
        self.assertIsNone(vcs.parse_vcs_source(""))
        self.assertIsNone(vcs.parse_vcs_source("name::localfile.patch"))
        self.assertIsNone(vcs.parse_vcs_source("?signed"))
        self.assertEqual(
            vcs.parse_vcs_source("svn://example.com/trunk").protocol, "svn"
        )
        self.assertIsNone(vcs.parse_vcs_source("git+"))
        self.assertIsNone(vcs.extract_commit_from_version("1.0"))
        self.assertIsNone(vcs.extract_commit_from_version("2:1.0-1"))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p_dir = root / "demo-git"
            p_dir.mkdir()
            sinfo = p_dir / ".SRCINFO"
            sinfo.write_text("pkgbase = demo-git\n", encoding="utf-8")
            with (
                patch.object(Path, "read_text", side_effect=OSError("no read")),
                patch("apt_pac.vcs.urllib.request.urlopen", side_effect=OSError("offline")),
            ):
                self.assertIsNone(vcs.fetch_srcinfo_text("demo-git", local_aur_dir=root))

            # record_installed_vcs read OSError
            with patch.object(Path, "read_text", side_effect=OSError("no read")):
                vcs.record_installed_vcs("demo-git", p_dir, db_path=root / "vcs.json")

            # Unknown protocol returns None
            self.assertIsNone(vcs.get_remote_revision(vcs.VcsSource("cvs", "cvs://x")))

            # Root with KeyError from pwd.getpwnam falls back to config cache_dir
            mock_cfg = MagicMock()
            mock_cfg.get_cache_dir.return_value = root / "cache"
            with (
                patch("apt_pac.vcs.os.getuid", return_value=0, create=True),
                patch("apt_pac.aur._get_real_build_user", return_value="ghost"),
                patch("pwd.getpwnam", side_effect=KeyError("ghost")),
                patch("apt_pac.vcs.get_config", return_value=mock_cfg),
            ):
                self.assertEqual(vcs.get_vcs_db_path(), root / "cache" / "vcs.json")

            # save_vcs_db handles None path and OSError chown
            with patch("apt_pac.vcs.get_vcs_db_path", return_value=None):
                vcs.save_vcs_db({"a": {}})
            target = root / "vcs_err.json"
            with (
                patch("apt_pac.vcs.os.getuid", return_value=0, create=True),
                patch("apt_pac.aur._get_real_build_user", return_value="builder"),
                patch("apt_pac.vcs.shutil.chown", side_effect=OSError("no chown")),
            ):
                vcs.save_vcs_db({"a": {}}, target)

            # _source_from_dict rejects invalid items and defaults empty branch
            self.assertIsNone(vcs._source_from_dict({"protocol": "ftp", "url": "x"}))
            self.assertEqual(
                vcs._source_from_dict({"protocol": "git", "url": "u", "branch": ""}).branch,
                "HEAD",
            )
            # parse_srcinfo_vcs_sources ignores blank/comment lines
            self.assertEqual(
                vcs.parse_srcinfo_vcs_sources("# comment\n\nnoeq\n"), []
            )
            # save_vcs_db swallows OSError on write_text
            with patch.object(Path, "write_text", side_effect=OSError("disk full")):
                vcs.save_vcs_db({"a": {}}, target)
            # check_vcs_updates skips non-dict stored source entries
            db_non_dict = root / "nondict.json"
            vcs.save_vcs_db({"edge-git": {"sources": ["not-a-dict"]}}, db_non_dict)
            self.assertEqual(
                vcs.check_vcs_updates(
                    [{"Name": "edge-git", "PackageBase": "edge-git"}],
                    {"edge-git": "1.0-1"},
                    db_path=db_non_dict,
                    local_aur_dir=root,
                ),
                [],
            )


if __name__ == "__main__":
    unittest.main()
