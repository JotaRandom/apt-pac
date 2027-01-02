"""Coverage tests for subcommands in src/apt_pac/commands.py (L1923-3544)."""

import io
import os
import subprocess
import types
from unittest.mock import MagicMock, patch

import pyalpm
import pytest
from rich.console import Console

from apt_pac import commands, ui


def _con(width=100):
    buf = io.StringIO()
    c = Console(
        file=buf,
        theme=ui.custom_theme,
        width=width,
        force_terminal=False,
        no_color=True,
    )
    return c, buf


def _fake_pkg(
    name="foo",
    version="1.0-1",
    arch="x86_64",
    repo="core",
    reason=pyalpm.PKG_REASON_EXPLICIT,
    requiredby=None,
):
    return types.SimpleNamespace(
        name=name,
        version=version,
        arch=arch,
        db=types.SimpleNamespace(name=repo) if repo else None,
        reason=reason,
        compute_requiredby=lambda: requiredby or [],
    )


class TestCmdList:
    def _cfg(self, show_output="apt-pac"):
        cfg = MagicMock()
        cfg.get.side_effect = lambda s, k, d=None: (
            show_output if k == "show_output" else d
        )
        return cfg

    def test_list_help(self):
        con, buf = _con()
        with patch.object(commands, "console", con):
            assert commands._cmd_list(["--help"], self._cfg(), 0) is None
        assert "Usage:" in buf.getvalue()

    def test_list_upgradable_all_states(self):
        con, buf = _con()
        sync_pkg = _fake_pkg("pkg1", "2.0-1", arch="any", repo="multilib")
        with patch.object(commands, "console", con), patch.object(
            commands.alpm_helper,
            "get_available_updates",
            return_value=[("pkg1", "3.0-1", "2.0-1")],
        ), patch.object(
            commands.alpm_helper, "get_package", return_value=sync_pkg
        ):
            commands._cmd_list(["--upgradable", "pkg*"], self._cfg(), 0)
            commands._cmd_list(["--upgradable"], self._cfg(), 2)
        out = buf.getvalue()
        assert "pkg1" in out and "upgradable from" in out

        con2, buf2 = _con()
        with patch.object(commands, "console", con2), patch.object(
            commands.alpm_helper, "get_available_updates", return_value=[]
        ):
            commands._cmd_list(["--upgradable"], self._cfg(), 0)
        assert "All packages are up to date" in buf2.getvalue()

    def test_list_installed_manual_all_versions_and_repo(self):
        con, buf = _con()
        p_exp = _fake_pkg("exp", "1.0-1", arch="x86_64", repo="core")
        p_orph = _fake_pkg("orph", "1.0-1", arch="x86_64", repo="core", reason=pyalpm.PKG_REASON_DEPEND)
        p_dep = _fake_pkg("dep", "1.0-1", arch="x86_64", repo="core", reason=pyalpm.PKG_REASON_DEPEND, requiredby=["exp"])
        p_aur = _fake_pkg("aurpkg", "1.0-1", arch="x86_64", repo="local")
        p_dep_free = _fake_pkg("depfree", "1.0-1", arch="any", repo="extra", reason=pyalpm.PKG_REASON_DEPEND)

        with patch.object(commands, "console", con), patch.object(
            commands.alpm_helper,
            "get_installed_packages",
            side_effect=lambda explicit_only=False: [p_exp] if explicit_only else [p_exp, p_orph, p_dep, p_aur, p_dep_free],
        ), patch.object(
            commands.alpm_helper, "get_orphan_packages", return_value=[p_orph]
        ), patch.object(
            commands.alpm_helper, "get_package", return_value=p_exp
        ), patch.object(
            commands.alpm_helper, "get_all_repo_packages", return_value=[p_exp]
        ), patch.object(
            commands.aur, "check_updates", return_value=[{"name": "aurpkg"}]
        ):
            commands._cmd_list(["--installed"], self._cfg(), 0)
            commands._cmd_list(["--installed"], self._cfg(), 2)
            commands._cmd_list(["--manual-installed"], self._cfg(), 0)
            commands._cmd_list(["--manual-installed"], self._cfg(), 2)
            commands._cmd_list(["--all-versions"], self._cfg(), 0)
            commands._cmd_list(["--all-versions"], self._cfg(), 2)
            commands._cmd_list([], self._cfg(), 0)
            commands._cmd_list([], self._cfg(), 2)

        out = buf.getvalue()
        assert "orphan" in out and "outdated" in out and "installed by exp" in out

        # --repo flag variants
        with patch.object(commands, "console", con), patch.object(
            commands, "print_error"
        ), pytest.raises(SystemExit):
            commands._cmd_list(["--repo="], self._cfg(), 0)

        with patch("shutil.which", return_value="/usr/bin/paclist"):
            assert commands._cmd_list(["--repo=core"], self._cfg("pacman"), 0) == ["paclist", "core"]
        with patch("shutil.which", return_value=None):
            assert commands._cmd_list(["--repo", "core"], self._cfg("pacman"), 0) == ["pacman", "-Sl", "core"]

        db_core = types.SimpleNamespace(name="core", pkgcache=[p_exp])
        handle = MagicMock()
        handle.get_syncdbs.return_value = [db_core]
        with patch.object(commands, "console", con), patch.object(
            commands.alpm_helper, "get_handle", return_value=handle
        ), patch.object(
            commands.alpm_helper, "get_installed_packages", return_value=[p_exp]
        ):
            commands._cmd_list(["--repo=core"], self._cfg(), 0)
            commands._cmd_list(["--repo=core"], self._cfg(), 2)
            with patch.object(commands, "print_error"), pytest.raises(SystemExit):
                commands._cmd_list(["--repo=missing"], self._cfg(), 0)


class TestCheckPkgnamesStatsClean:
    def test_cmd_check_all_paths(self):
        con, buf = _con()
        with patch.object(commands, "console", con), patch.object(
            ui, "console", con
        ):
            # pacman -Dk OSError
            with patch("subprocess.run", side_effect=OSError("no pacman")), pytest.raises(
                SystemExit
            ):
                commands._cmd_check([])

            # pacman -Dk error, -Qk OSError
            with patch(
                "subprocess.run",
                side_effect=[
                    subprocess.CompletedProcess(["pacman"], 1, stdout="bad db"),
                    OSError("no pacman"),
                ],
            ), pytest.raises(SystemExit):
                commands._cmd_check([])

            # Warnings + --no-lddd
            with patch(
                "subprocess.run",
                side_effect=[
                    subprocess.CompletedProcess(["pacman"], 0, stdout=""),
                    subprocess.CompletedProcess(["pacman"], 0, stdout="pkg: warning missing\n"),
                ],
            ):
                commands._cmd_check(["--no-lddd"])

            # lddd broken, clean, OSError
            with patch("shutil.which", return_value="/usr/bin/lddd"):
                with patch(
                    "subprocess.run",
                    side_effect=[
                        subprocess.CompletedProcess(["pacman"], 0, stdout=""),
                        subprocess.CompletedProcess(["pacman"], 0, stdout=""),
                        subprocess.CompletedProcess(["lddd"], 0, stdout="broken.so\n"),
                    ],
                ):
                    commands._cmd_check([])
                with patch(
                    "subprocess.run",
                    side_effect=[
                        subprocess.CompletedProcess(["pacman"], 0, stdout=""),
                        subprocess.CompletedProcess(["pacman"], 0, stdout=""),
                        subprocess.CompletedProcess(["lddd"], 0, stdout=""),
                    ],
                ):
                    commands._cmd_check([])
                with patch(
                    "subprocess.run",
                    side_effect=[
                        subprocess.CompletedProcess(["pacman"], 0, stdout=""),
                        subprocess.CompletedProcess(["pacman"], 0, stdout=""),
                        OSError("lddd failed"),
                    ],
                ):
                    commands._cmd_check([])
        out = buf.getvalue()
        assert "Database errors" in out and "Broken libraries" in out

    def test_cmd_pkgnames_all_paths(self):
        con, buf = _con()
        pkgs = [_fake_pkg("alpha", "1.0-1"), _fake_pkg("alpine", "2.0-1")]
        with patch.object(commands, "console", con), patch.object(
            ui, "console", con
        ), patch.object(commands.alpm_helper, "get_all_repo_packages", return_value=pkgs):
            commands._cmd_pkgnames(["alp"], 0)
            commands._cmd_pkgnames(["alp"], 2)
            commands._cmd_pkgnames(["zzz"], 0)
            commands._cmd_pkgnames([], 0)
            commands._cmd_pkgnames([], 2)
        with patch.object(commands, "console", con), patch.object(
            commands.alpm_helper, "get_all_repo_packages", return_value=[]
        ):
            commands._cmd_pkgnames([], 0)
        assert "No packages found matching" in buf.getvalue()

    def test_cmd_clean_and_autoclean(self, tmp_path):
        con, _buf = _con()
        cache_dir = tmp_path / "cache"
        sources_dir = cache_dir / "sources"
        sources_dir.mkdir(parents=True)
        cfg = types.SimpleNamespace(cache_dir=cache_dir)
        with patch.object(commands, "console", con), patch.object(
            ui, "console", con
        ), patch("subprocess.run", return_value=subprocess.CompletedProcess(["pacman"], 0)):
            commands._cmd_clean(cfg)
        assert not sources_dir.exists()

        # OSError launching pacman -Scc
        with patch.object(commands, "console", con), patch.object(
            ui, "console", con
        ), patch("subprocess.run", side_effect=OSError("no pacman")), pytest.raises(SystemExit):
            commands._cmd_clean(cfg)

        # Removal OSError (only on sources_dir, not system download-* dirs)
        sources_dir.mkdir(parents=True)
        def fail_sources(p, *a, **kw):
            if str(p) == str(sources_dir):
                raise OSError("ro")
        with patch.object(commands, "console", con), patch.object(
            ui, "console", con
        ), patch("subprocess.run"), patch("shutil.rmtree", side_effect=fail_sources):
            commands._cmd_clean(cfg)

        # autoclean exception
        with patch.object(commands, "console", con), patch.object(
            ui, "console", con
        ), patch.object(commands.alpm_helper, "clean_cache", side_effect=RuntimeError("boom")):
            commands._cmd_autoclean(False, 0)


class TestPolicyNewsConfigKeyHelp:
    def test_cmd_policy_paths(self):
        con, buf = _con()
        p_core = _fake_pkg("vim", "9.0-1", repo="core")
        db_core = types.SimpleNamespace(
            name="core", get_pkg=lambda n: p_core if n == "vim" else None
        )
        handle = MagicMock()
        handle.get_syncdbs.return_value = [db_core]
        with patch.object(commands, "console", con), patch.object(
            commands.alpm_helper, "get_handle", return_value=handle
        ), patch.object(
            commands.alpm_helper,
            "get_local_package",
            side_effect=lambda n: _fake_pkg("vim", "8.0-1") if n in ("vim", "localonly") else None,
        ):
            commands._cmd_policy([])
            commands._cmd_policy(["vim", "localonly"])
        assert "500 core" in buf.getvalue() and "localonly:" in buf.getvalue()

    def test_cmd_news_error_empty_and_pager_fallback(self):
        con, buf = _con()
        with patch.object(commands, "console", con), patch.object(
            ui, "console", con
        ):
            with patch("urllib.request.urlopen", side_effect=OSError("offline")), pytest.raises(
                SystemExit
            ):
                commands._cmd_news()

            bad_resp = MagicMock()
            bad_resp.read.return_value = b"<not-xml"
            bad_resp.__enter__.return_value = bad_resp
            with patch("urllib.request.urlopen", return_value=bad_resp), pytest.raises(
                SystemExit
            ):
                commands._cmd_news()

            empty_resp = MagicMock()
            empty_resp.read.return_value = b"<rss><channel></channel></rss>"
            empty_resp.__enter__.return_value = empty_resp
            with patch("urllib.request.urlopen", return_value=empty_resp):
                commands._cmd_news()

            old_resp = MagicMock()
            old_resp.read.return_value = (
                b"<rss><channel><item>"
                b"<title>Old</title><link>https://x</link>"
                b"<pubDate>Mon, 01 Jan 2020 00:00:00 GMT</pubDate>"
                b"<description>old item</description>"
                b"</item></channel></rss>"
            )
            old_resp.__enter__.return_value = old_resp
            with patch("urllib.request.urlopen", return_value=old_resp), patch(
                "shutil.which", return_value=None
            ), patch.dict(os.environ, {"PAGER": ""}, clear=False):
                commands._cmd_news()
        assert "Old" in buf.getvalue()

    def test_source_builddep_showsrc_help_edit_sources(self):
        con, _buf = _con()
        with patch.object(commands, "console", con), patch.object(ui, "console", con):
            for fn, kwargs in (
                (commands._cmd_source, {"extra_args": [], "verbose": False}),
                (commands._cmd_build_dep, {"extra_args": [], "verbose": False}),
                (commands._cmd_showsrc, {"extra_args": [], "verbose": False}),
                (commands._cmd_help, {"extra_args": []}),
            ):
                with pytest.raises(SystemExit) as exc:
                    fn(**kwargs)
                assert exc.value.code == 1

            with patch("apt_pac.sources.handle_apt_source", return_value=True), pytest.raises(
                SystemExit
            ) as e1:
                commands._cmd_source(["vim"], False)
            assert e1.value.code == 0

            with patch("apt_pac.sources.handle_build_dep", return_value=False), pytest.raises(
                SystemExit
            ) as e2:
                commands._cmd_build_dep(["vim"], False)
            assert e2.value.code == 1

            with patch("apt_pac.sources.handle_showsrc", return_value=True), pytest.raises(
                SystemExit
            ) as e3:
                commands._cmd_showsrc(["vim"], False)
            assert e3.value.code == 0

            # _cmd_help man missing / OSError / nonzero
            with patch("shutil.which", return_value=None), pytest.raises(SystemExit):
                commands._cmd_help(["vim"])
            with patch("shutil.which", return_value="/usr/bin/man"), patch(
                "subprocess.run", side_effect=OSError("no man")
            ), pytest.raises(SystemExit):
                commands._cmd_help(["vim"])
            with patch("shutil.which", return_value="/usr/bin/man"), patch(
                "subprocess.run", return_value=subprocess.CompletedProcess(["man"], 16)
            ), pytest.raises(SystemExit):
                commands._cmd_help(["nope"])

            # _cmd_edit_sources ok and OSError
            with patch.object(commands, "get_editor", return_value="nano"), patch(
                "subprocess.run", return_value=subprocess.CompletedProcess(["nano"], 0)
            ):
                commands._cmd_edit_sources()
            with patch.object(commands, "get_editor", return_value="nano"), patch(
                "subprocess.run", side_effect=OSError("no nano")
            ), pytest.raises(SystemExit):
                commands._cmd_edit_sources()

    def test_cmd_config_and_apt_key(self, tmp_path):
        con, buf = _con()
        user_cfg = tmp_path / "config.toml"
        user_cfg.write_text("", encoding="utf-8")
        cfg = types.SimpleNamespace(user_config_path=user_cfg)

        with patch.object(commands, "console", con), patch.object(ui, "console", con):
            commands._cmd_config([], cfg)
            commands._cmd_config(["apt-pac"], cfg)
            with patch("shutil.which", return_value=None):
                commands._cmd_config(["nonexistent-tool"], cfg)
            with patch("shutil.which", return_value="/usr/bin/tool"):
                commands._cmd_config(["nonexistent-tool"], cfg)

            # _cmd_apt_key all subcommands
            commands._cmd_apt_key([])
            commands._cmd_apt_key(["add"])
            commands._cmd_apt_key(["del"])
            commands._cmd_apt_key(["bogus"])

            with patch(
                "subprocess.run", return_value=subprocess.CompletedProcess(["pacman-key"], 0)
            ):
                commands._cmd_apt_key(["add", "k.gpg"])
                commands._cmd_apt_key(["list"])
                commands._cmd_apt_key(["del", "1234"])
                commands._cmd_apt_key(["adv", "--recv-keys", "1234"])

            with patch(
                "subprocess.run",
                side_effect=subprocess.CalledProcessError(1, "pacman-key", stderr=b"bad key"),
            ), pytest.raises(SystemExit) as e1:
                commands._cmd_apt_key(["add", "bad.gpg"])
            assert e1.value.code == 1

            with patch(
                "subprocess.run", side_effect=OSError("missing")
            ), pytest.raises(SystemExit) as e2:
                commands._cmd_apt_key(["list"])
            assert e2.value.code == 1
            with patch(
                "subprocess.run", side_effect=OSError("missing")
            ), pytest.raises(SystemExit) as e3:
                commands._cmd_apt_key(["del", "1234"])
            assert e3.value.code == 1

        assert "apt-key" in buf.getvalue()

    def test_search_show_madison_add_repo_depends_rdepends(self):
        con, buf = _con(width=50)
        p_pkg = _fake_pkg("vim", "9.0-1", repo="extra")
        p_pkg.desc = "Vi IMproved"
        p_pkg.depends = []
        p_pkg.optdepends = []

        with patch.object(commands, "console", con), patch.object(
            ui, "console", con
        ), patch.object(
            commands,
            "get_config",
            return_value=types.SimpleNamespace(
                get=lambda s, k, d=None: "pacman" if k == "show_output" else d
            ),
        ):
            # search no query, pacman mode, error, aur error, aur suggestion
            commands._cmd_search_show("search", [], False, False)
            with patch.object(
                commands.alpm_helper, "get_installed_packages", side_effect=RuntimeError("no db")
            ), patch.object(
                commands.alpm_helper, "search_packages", return_value=[p_pkg]
            ), patch.object(commands.aur, "search_aur", return_value=[]), patch.object(
                commands.aur, "suggest_aur", return_value=["vim-git"]
            ):
                commands._cmd_search_show("search", ["vim"], False, False)

            with patch.object(
                commands.alpm_helper, "search_packages", side_effect=RuntimeError("search err")
            ), patch.object(commands.aur, "search_aur", return_value=[]), patch.object(
                commands.aur, "_last_rpc_error", "AUR RPC search error"
            ):
                commands._cmd_search_show("search", ["vim"], False, False)

            # show no query, raw pacman mode, missing official + AUR
            commands._cmd_search_show("show", [], False, False)
            with patch.object(
                commands.alpm_helper,
                "get_package_info_formatted",
                return_value=("Name : vim", "sync"),
            ):
                commands._cmd_search_show("show", ["vim"], False, False)
            with patch.object(
                commands.alpm_helper, "get_package_info_formatted", return_value=(None, None)
            ), patch.object(commands.aur, "get_aur_info", return_value=[]):
                commands._cmd_search_show("show", ["ghost"], False, False)

            # madison no args, narrow console, no rows
            commands._cmd_madison([])
            with patch.object(
                commands.alpm_helper, "get_local_package", return_value=None
            ), patch.object(commands.alpm_helper, "get_package", return_value=None):
                commands._cmd_madison(["ghost"])
            with patch.object(
                commands.alpm_helper, "get_local_package", return_value=p_pkg
            ), patch.object(commands.alpm_helper, "get_package", return_value=p_pkg):
                commands._cmd_madison(["vim"])

            # add-repository user confirms edit as root & non-root OSError
            with patch.object(commands, "_confirm_yes", return_value=True), patch(
                "os.getuid", return_value=0
            ), patch.object(commands, "get_editor", return_value="nano"), patch(
                "subprocess.run", return_value=subprocess.CompletedProcess(["nano"], 0)
            ):
                commands._cmd_add_repository()
            with patch.object(commands, "_confirm_yes", return_value=True), patch(
                "os.getuid", return_value=1000
            ), patch.object(
                commands.aur, "get_privilege_command", side_effect=lambda u, c: ["sudo", *c]
            ), patch.object(commands, "get_editor", return_value="nano"), patch(
                "subprocess.run", side_effect=OSError("no sudo")
            ), pytest.raises(SystemExit):
                commands._cmd_add_repository()

            # depends / rdepends edge cases
            with pytest.raises(SystemExit):
                commands._cmd_depends([])
            with pytest.raises(SystemExit):
                commands._cmd_rdepends([])
            with patch.object(
                commands.alpm_helper, "get_package", return_value=None
            ), patch.object(
                commands.alpm_helper, "get_local_package", return_value=None
            ):
                with pytest.raises(SystemExit):
                    commands._cmd_depends(["ghost"])
                with pytest.raises(SystemExit):
                    commands._cmd_rdepends(["ghost"])
            with patch.object(
                commands.alpm_helper, "get_package", return_value=p_pkg
            ):
                commands._cmd_depends(["vim"])
            p_pkg.compute_optionalfor = lambda: []
            with patch.object(
                commands.alpm_helper, "get_local_package", return_value=p_pkg
            ):
                commands._cmd_rdepends(["vim"])

        assert "Did you mean" in buf.getvalue()

    def test_subcommands_final_lines(self, tmp_path):
        con, buf = _con()
        with patch.object(commands, "console", con), patch.object(ui, "console", con):
            # _cmd_apt_mark empty args, hold, unknown
            assert commands._cmd_apt_mark([]) is None
            assert commands._cmd_apt_mark(["hold", "vim"]) is None
            assert commands._cmd_apt_mark(["bogus"]) is None

            # _cmd_stats cache_dirs error
            with patch.object(
                commands.alpm_helper, "get_all_repo_packages", return_value=[]
            ), patch.object(
                commands.alpm_helper, "get_installed_packages", return_value=[]
            ), patch.object(
                commands.alpm_helper, "get_orphan_packages", return_value=[]
            ), patch.object(
                commands.alpm_helper, "get_cache_dirs", side_effect=RuntimeError("no cache")
            ):
                commands._cmd_stats()

            # _cmd_news all-invalid pubDate -> No news found
            inv_resp = MagicMock()
            inv_resp.read.return_value = (
                b"<rss><channel><item><title>Bad</title><pubDate>not-a-date</pubDate></item></channel></rss>"
            )
            inv_resp.__enter__.return_value = inv_resp
            with patch("urllib.request.urlopen", return_value=inv_resp):
                commands._cmd_news()

            # _cmd_news pager via less and Popen exception fallback
            ok_resp = MagicMock()
            ok_resp.read.return_value = (
                b"<rss><channel><item>"
                b"<title>News</title><link>https://x</link>"
                b"<pubDate>Mon, 01 Jan 2020 00:00:00</pubDate>"
                b"<description>body</description>"
                b"</item></channel></rss>"
            )
            ok_resp.__enter__.return_value = ok_resp
            fake_proc = MagicMock()
            with patch("urllib.request.urlopen", return_value=ok_resp), patch(
                "shutil.which", return_value="/usr/bin/less"
            ), patch("subprocess.Popen", return_value=fake_proc):
                commands._cmd_news()
            fake_proc.communicate.assert_called_once()

            with patch("urllib.request.urlopen", return_value=ok_resp), patch(
                "shutil.which", return_value=None
            ), patch.dict(os.environ, {"PAGER": "cat"}, clear=False), patch(
                "subprocess.Popen", side_effect=OSError("no cat")
            ):
                commands._cmd_news()

            # _cmd_config_diff default interactive branch
            fake_change = MagicMock()
            with patch.object(
                commands.pacnew, "find_system_pacfiles", return_value=[fake_change]
            ), patch.object(
                commands.pacnew, "handle_pacnew_changes"
            ) as h_mock, patch("sys.stdin.isatty", return_value=False):
                commands._cmd_config_diff([str(tmp_path)], auto_confirm=False)
                h_mock.assert_called_once()

            # _cmd_config finding an existing custom config file
            custom_cfg = tmp_path / "myapp.conf"
            custom_cfg.write_text("", encoding="utf-8")
            with patch("os.path.exists", side_effect=lambda p: p == "/etc/myapp.conf"):
                commands._cmd_config(["myapp"], MagicMock())

            # _cmd_apt_key CalledProcessError with str stderr and empty stderr
            with patch(
                "subprocess.run",
                side_effect=subprocess.CalledProcessError(1, "pacman-key", stderr="str err"),
            ), pytest.raises(SystemExit):
                commands._cmd_apt_key(["add", "a.gpg"])
            with patch(
                "subprocess.run",
                side_effect=subprocess.CalledProcessError(1, "pacman-key", stderr=""),
            ), pytest.raises(SystemExit):
                commands._cmd_apt_key(["del", "1234"])

            # _cmd_search_show show in apt-pac mode
            with patch.object(
                commands,
                "get_config",
                return_value=types.SimpleNamespace(
                    get=lambda s, k, d=None: "apt-pac" if k == "show_output" else d
                ),
            ), patch.object(
                commands.alpm_helper,
                "get_package_info_formatted",
                return_value=("Name : vim", "sync"),
            ), patch.object(commands, "format_show") as fmt_mock:
                commands._cmd_search_show("show", ["vim"], False, False)
                fmt_mock.assert_called_once()

