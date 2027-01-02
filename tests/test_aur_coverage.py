"""Comprehensive coverage tests for uncovered branches in src/apt_pac/aur.py."""

import io
import json
import subprocess
import tarfile
import time
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from apt_pac import aur


class TestPackageValidationAndErrors:
    def test_is_valid_package_all_paths(self, tmp_path):
        assert aur.is_valid_package(str(tmp_path / "missing.pkg.tar.zst")) is False

        # Valid tar with .PKGINFO
        valid_tar = tmp_path / "good.tar.gz"
        with tarfile.open(valid_tar, "w:gz") as tf:
            data = b"pkgname = demo\n"
            info = tarfile.TarInfo(".PKGINFO")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        assert aur.is_valid_package(str(valid_tar)) is True

        # Valid tar without .PKGINFO
        bad_tar = tmp_path / "empty.tar.gz"
        with tarfile.open(bad_tar, "w:gz") as tf:
            data = b"hello"
            info = tarfile.TarInfo("README")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        assert aur.is_valid_package(str(bad_tar)) is False

        # Corrupt tar -> bsdtar succeeds / fails / OSError -> pacman succeeds / fails / OSError
        corrupt = tmp_path / "corrupt.pkg.tar.zst"
        corrupt.write_bytes(b"not a tar")

        with patch("shutil.which", side_effect=lambda x: "/usr/bin/bsdtar" if x == "bsdtar" else None), patch(
            "subprocess.run", return_value=subprocess.CompletedProcess(["bsdtar"], 0)
        ):
            assert aur.is_valid_package(str(corrupt)) is True

        with patch("shutil.which", side_effect=lambda x: "/usr/bin/bsdtar" if x == "bsdtar" else None), patch(
            "subprocess.run", return_value=subprocess.CompletedProcess(["bsdtar"], 1)
        ):
            assert aur.is_valid_package(str(corrupt)) is False

        with patch("shutil.which", return_value="/usr/bin/tool"), patch(
            "subprocess.run", side_effect=[OSError("no bsdtar"), subprocess.CompletedProcess(["pacman"], 0)]
        ):
            assert aur.is_valid_package(str(corrupt)) is True

        with patch("shutil.which", return_value="/usr/bin/tool"), patch(
            "subprocess.run", side_effect=[OSError("no bsdtar"), OSError("no pacman")]
        ):
            assert aur.is_valid_package(str(corrupt)) is False

        with patch("tarfile.open", side_effect=OSError("io error")):
            assert aur.is_valid_package(str(valid_tar)) is False

    def test_cyclic_dependency_error_separators(self):
        with patch("apt_pac.aur.ui.is_linux_console", return_value=True):
            err = aur.CyclicDependencyError(["a", "b", "a"])
            assert "a -> b -> a" in str(err)
        with patch("apt_pac.aur.ui.is_linux_console", return_value=False):
            err = aur.CyclicDependencyError(["a", "b", "a"])
            assert "a → b → a" in str(err)


class TestConflictsAndPrompts:
    def test_conflict_helpers_edge_cases(self):
        assert aur.parse_dep_spec("pkg=") == ("pkg=", None, None)
        assert aur.satisfies_constraint("1.0", "~=", "0.9") is False
        assert aur._pkg_matches_conflict("", "1.0", [], "foo") is False

        # detect_aur_conflicts with missing names, get_package error, installed error
        with patch("apt_pac.alpm_helper.get_package", side_effect=RuntimeError("fail")), patch(
            "apt_pac.alpm_helper.get_installed_packages", side_effect=RuntimeError("fail")
        ):
            assert (
                aur.detect_aur_conflicts(
                    [{"Name": ""}, {"Name": "a", "Conflicts": ["b"]}, {"Name": "b"}, {"Name": "c"}],
                    official_deps={"dep1"},
                )
                == [
                    aur.AurConflict(
                        package="a",
                        target="b",
                        constraint="b",
                        scope="queue",
                        reverse=False,
                    )
                ]
            )

        # local installed reverse conflict + official conflict with reverse
        loc = types.SimpleNamespace(name="locpkg", version="1.0", provides=[], conflicts=["a"])
        off = types.SimpleNamespace(name="offpkg", version="1.0", provides=[], conflicts=["a"])
        with patch("apt_pac.alpm_helper.get_package", return_value=off), patch(
            "apt_pac.alpm_helper.get_installed_packages", return_value=[loc]
        ):
            res = aur.detect_aur_conflicts(
                [{"Name": "a", "Version": "1.0", "Provides": [], "Conflicts": []}],
                official_deps={"offpkg"},
            )
            assert any(c.scope == "official" and c.reverse for c in res)
            assert any(c.scope == "installed" and c.reverse for c in res)

    def test_confirm_helpers_and_conflict_messages(self):
        with patch.object(aur.ui.console, "input", side_effect=EOFError()):
            assert aur._confirm_no_aur("q? ") is False
            assert aur._confirm_yes_aur("q? ") is False
        with patch.object(aur.ui.console, "input", return_value="yes"):
            assert aur._confirm_no_aur("q? ") is True
        with patch.object(aur.ui.console, "input", return_value=True):
            assert aur._confirm_no_aur("q? ") is True
            assert aur._confirm_yes_aur("q? ") is True

        # Reverse fatal conflict raises PackageConflictError
        rev_c = aur.AurConflict("a", "b", "a", "official", reverse=True)
        with patch.object(aur, "detect_aur_conflicts", return_value=[rev_c]), patch.object(
            aur, "print_error"
        ):
            with pytest.raises(aur.PackageConflictError):
                aur.check_aur_conflicts([{"Name": "a"}])

        # Reverse installed conflict aborted interactively
        rev_inst = aur.AurConflict("a", "loc", "a", "installed", reverse=True)
        with patch.object(aur, "detect_aur_conflicts", return_value=[rev_inst]), patch.object(
            aur, "_confirm_no_aur", return_value=False
        ):
            assert aur.check_aur_conflicts([{"Name": "a"}], auto_confirm=False) is False


class TestCacheAndRpc:
    def test_cache_load_save_ttl(self, tmp_path):
        cache_file = tmp_path / "sub" / "rpc_cache.json"
        mock_cfg = MagicMock()
        mock_cfg.get.return_value = 30
        with patch.object(aur, "CACHE_FILE", cache_file), patch.object(
            aur, "get_config", return_value=mock_cfg
        ):
            # Corrupt cache
            cache_file.parent.mkdir(parents=True)
            cache_file.write_text("{bad", encoding="utf-8")
            assert aur._load_cache() == {}

            # Save as root chowns cache file and parent
            fake_pw = types.SimpleNamespace(pw_uid=1000, pw_gid=1000)
            with patch("os.getuid", return_value=0), patch.object(
                aur, "_get_real_build_user", return_value="alice"
            ), patch("pwd.getpwnam", return_value=fake_pw), patch("os.chown") as chown_mock:
                aur._save_cache({"k": {"timestamp": time.time(), "data": [{"Name": "x"}]}})
                assert chown_mock.call_count == 2

            # Save exception ignored
            with patch("builtins.open", side_effect=OSError("ro")):
                aur._save_cache({"k": {}})

            # TTL = 0 disables cache get/set
            mock_cfg.get.return_value = 0
            assert aur._get_cached("k") is None
            aur._set_cached("k2", [])

    def test_search_aur_suggestions_and_info_errors(self):
        mock_cfg = MagicMock()
        mock_cfg.get.return_value = 0
        with patch.object(aur, "get_config", return_value=mock_cfg):
            # Too short & invalid field
            assert aur.search_aur("a") == []
            assert aur.search_aur("ab", by="invalid") == []

            # HTTP != 200 and RPC error
            resp_500 = MagicMock(status=500)
            resp_500.__enter__.return_value = resp_500
            with patch("urllib.request.urlopen", return_value=resp_500):
                assert aur.search_aur("vim") == []

            resp_err = MagicMock(status=200)
            resp_err.read.return_value = json.dumps({"type": "error", "error": "oops"}).encode()
            resp_err.__enter__.return_value = resp_err
            with patch("urllib.request.urlopen", return_value=resp_err):
                assert aur.search_aur("vim") == []
                assert aur._last_rpc_error == "oops"

            # Suggestions short / 404 / error / pkgbase
            assert aur.suggest_pkgbase("a") == []
            with patch("urllib.request.urlopen", return_value=resp_500):
                assert aur.suggest_pkgbase("yay") == []
            with patch("urllib.request.urlopen", side_effect=OSError("offline")):
                assert aur.suggest_pkgbase("yay") == []

            # _aur_info_batches splits long URI
            long_names = [f"very-long-package-name-{i}-" + "x" * 120 for i in range(40)]
            batches = aur._aur_info_batches(long_names)
            assert len(batches) > 1

            # get_aur_info empty / cached / 500 / error / exception
            assert aur.get_aur_info([]) == []
            with patch.object(aur, "_get_cached", return_value=[{"Name": "cached"}]):
                assert aur.get_aur_info(["cached"]) == [{"Name": "cached"}]
            with patch("urllib.request.urlopen", return_value=resp_500):
                assert aur.get_aur_info(["pkg1"]) == []
            with patch("urllib.request.urlopen", return_value=resp_err):
                assert aur.get_aur_info(["pkg1"]) == []
                assert aur._last_rpc_error == "oops"
            with patch("urllib.request.urlopen", side_effect=OSError("net")):
                assert aur.get_aur_info(["pkg1"]) == []


class TestInstalledUpdatesAndDownload:
    def test_installed_helpers_and_check_updates_edges(self):
        fake_pkg = types.SimpleNamespace(name="yay", version="1.0-1")
        with patch("apt_pac.alpm_helper.get_installed_packages", return_value=[fake_pkg]):
            assert aur.get_installed_packages() == {"yay": "1.0-1"}
            assert aur.get_installed_aur_packages() == ["yay"]
        with patch("apt_pac.alpm_helper.get_installed_packages", side_effect=RuntimeError("boom")):
            assert aur.get_installed_packages() == {}
            assert aur.get_installed_aur_packages() == []

        with patch.object(aur, "get_installed_aur_packages", return_value=[]):
            assert aur.check_updates() == []

        with patch.object(aur, "get_installed_aur_packages", return_value=["yay"]), patch(
            "apt_pac.alpm_helper.get_pacman_conf", side_effect=RuntimeError("no conf")
        ), patch.object(aur, "get_installed_packages", return_value={"yay": "1.0-1"}), patch.object(
            aur, "get_aur_info", side_effect=RuntimeError("rpc fail")
        ), patch.object(aur, "print_error") as err_mock, patch.object(
            aur.vcs, "prune_vcs_db"
        ):
            assert aur.check_updates(verbose=True, check_vcs=False) == []
            err_mock.assert_called_once()

    def test_build_user_and_download_aur_source(self, tmp_path):
        mock_cfg = MagicMock()
        mock_cfg.get.return_value = "builder"
        mock_cfg.cache_dir = None
        assert aur.get_real_build_user(mock_cfg) == "builder"
        with patch.object(aur, "get_config", return_value=mock_cfg):
            assert aur.download_aur_source("yay") is None

        # Existing git dir pull fails -> re-clones
        target = tmp_path / "yay"
        (target / ".git").mkdir(parents=True)
        with patch(
            "subprocess.run",
            side_effect=[subprocess.CalledProcessError(1, "git"), subprocess.CompletedProcess(["git"], 0)],
        ):
            assert aur.download_aur_source("yay", target_dir=target) == target

        # Incomplete dir without .git -> removes and clones, clone fails -> None
        incomplete = tmp_path / "inc"
        incomplete.mkdir()
        with patch("subprocess.run", side_effect=subprocess.CalledProcessError(1, "git")):
            assert aur.download_aur_source("inc", target_dir=incomplete) is None

    def test_providers_replacements_and_resolver_edges(self):
        with patch.object(aur, "search_aur", return_value=[]):
            assert aur.find_aur_providers("") == []
            assert aur.find_aur_replacements("") == []
        with patch.object(aur, "search_aur", return_value=[{"Name": "a"}]):
            with patch.object(aur, "get_aur_info", return_value=[]):
                assert aur.find_aur_providers("virt") == []
                assert aur.find_aur_replacements("old") == []
        assert aur.select_aur_provider("x", []) is None

        # Resolver edge cases: empty dep, cycle on real_name, already visited real_name
        resolver = aur.AurResolver(auto_confirm=True)
        resolver._visit("")
        resolver.aur_info_cache["alias"] = {"Name": "real", "PackageBase": "real", "Depends": []}
        resolver.visiting.add("real")
        with pytest.raises(aur.CyclicDependencyError):
            resolver._visit("alias")
        resolver.visiting.clear()
        resolver.visited.add("real")
        resolver._visit("alias")
        assert "alias" in resolver.visited

        # Unresolvable dep exits 1
        resolver2 = aur.AurResolver(auto_confirm=True)
        with patch.object(aur, "is_installed", return_value=False), patch.object(
            aur, "is_in_official_repos", return_value=False
        ), patch("apt_pac.alpm_helper.find_official_replacement", return_value=None), patch.object(
            aur, "get_aur_info", return_value=[]
        ), patch.object(aur, "find_aur_providers", return_value=[]), patch.object(
            aur, "find_aur_replacements", return_value=[]
        ), patch.object(aur, "print_error"):
            with pytest.raises(SystemExit) as exc:
                resolver2._visit("nonexistent")
            assert exc.value.code == 1


class TestAurInstallerCoverage:
    def _make_installer(self, tmp_path):
        mock_cfg = MagicMock()
        mock_cfg.cache_dir = tmp_path
        mock_cfg.get.return_value = "auto"
        with patch("os.getuid", return_value=1000), patch.object(
            aur, "get_config", return_value=mock_cfg
        ):
            return aur.AurInstaller()

    def test_init_root_fallbacks(self, tmp_path):
        mock_cfg = MagicMock()
        mock_cfg.cache_dir = None
        with patch("os.getuid", return_value=0), patch.object(
            aur, "get_config", return_value=mock_cfg
        ), patch.object(aur, "_get_real_build_user", return_value="ghost"), patch(
            "pwd.getpwnam", side_effect=KeyError("ghost")
        ), pytest.raises(SystemExit):
            aur.AurInstaller()

        with patch("os.getuid", return_value=0), patch.object(
            aur, "get_config", return_value=mock_cfg
        ), patch.object(aur, "_get_real_build_user", return_value=None), pytest.raises(SystemExit):
            aur.AurInstaller()

        with patch("os.getuid", return_value=1000), patch.object(
            aur, "get_config", return_value=mock_cfg
        ), pytest.raises(SystemExit):
            aur.AurInstaller()

    def test_install_cyclic_empty_conflict_and_abort(self, tmp_path):
        installer = self._make_installer(tmp_path)
        with patch.object(aur.AurResolver, "resolve", side_effect=aur.CyclicDependencyError(["a", "b", "a"])), patch.object(
            aur, "print_error"
        ):
            with pytest.raises(SystemExit) as exc:
                installer.install(["a"])
            assert exc.value.code == 1

        # Empty queue returns cleanly
        installer.install([], build_queue=[])

        # User aborts on installed conflict -> exit 0
        with patch.object(aur, "check_aur_conflicts", return_value=False):
            with pytest.raises(SystemExit) as exc:
                installer.install(["a"], build_queue=[{"Name": "a"}], skip_summary=True)
            assert exc.value.code == 0

        # Fatal conflict -> exit 1
        with patch.object(aur, "check_aur_conflicts", side_effect=aur.PackageConflictError([])):
            with pytest.raises(SystemExit) as exc:
                installer.install(["a"], build_queue=[{"Name": "a"}], skip_summary=True)
            assert exc.value.code == 1

        # Missing built pkg file -> exit 1
        with patch.object(aur, "check_aur_conflicts", return_value=True), patch.object(
            installer, "_build_pkg", return_value=[]
        ), patch.object(aur, "print_error"):
            with pytest.raises(SystemExit) as exc:
                installer.install(
                    ["a"], build_queue=[{"Name": "a", "PackageBase": "a"}], skip_summary=True
                )
            assert exc.value.code == 1

    def test_detect_missing_gpg_keys_all_sources(self, tmp_path):
        installer = self._make_installer(tmp_path)
        pkg_dir = tmp_path / "pkg"
        pkg_dir.mkdir()

        # From output
        assert installer._detect_missing_gpg_keys(
            "ERROR: unknown public key ABCDEF1234567890", pkg_dir, None
        ) == ["ABCDEF1234567890"]

        # From .SRCINFO
        (pkg_dir / ".SRCINFO").write_text("validpgpkeys = 1111222233334444\n", encoding="utf-8")
        with patch("os.getuid", return_value=0), patch(
            "subprocess.run", return_value=subprocess.CompletedProcess(["gpg"], 1)
        ):
            assert installer._detect_missing_gpg_keys("", pkg_dir, "alice") == [
                "1111222233334444"
            ]

        # From PKGBUILD fallback + OSError ignored
        (pkg_dir / ".SRCINFO").unlink()
        (pkg_dir / "PKGBUILD").write_text(
            "validpgpkeys=('AAAABBBBCCCCDDDD')\n", encoding="utf-8"
        )
        with patch("os.getuid", return_value=1000), patch("subprocess.run", side_effect=OSError("no gpg")):
            assert installer._detect_missing_gpg_keys("", pkg_dir, None) == []

    def test_build_pkg_errors_and_gpg_retry(self, tmp_path):
        installer = self._make_installer(tmp_path)
        pkg_info = {"Name": "demo", "PackageBase": "demo"}
        pkg_dir = installer.build_dir / "demo"
        pkg_dir.mkdir(parents=True)
        (pkg_dir / "old.pkg.tar.zst").write_bytes(b"old")

        # Download fails
        with patch.object(installer, "_download_source_silent", return_value=False), pytest.raises(
            SystemExit
        ):
            installer._build_pkg(pkg_info, False, True)

        # Review aborts
        with patch.object(installer, "_download_source_silent", return_value=True), patch(
            "apt_pac.pkgbuild_review.review_pkgbuild", return_value=False
        ), pytest.raises(SystemExit):
            installer._build_pkg(pkg_info, False, True)

        # Root without SUDO_USER aborts
        with patch.object(installer, "_download_source_silent", return_value=True), patch(
            "apt_pac.pkgbuild_review.review_pkgbuild", return_value=True
        ), patch("os.getuid", return_value=0), patch.object(
            aur, "_get_real_build_user", return_value=None
        ), pytest.raises(SystemExit):
            installer._build_pkg(pkg_info, False, True)

        # OSError launching makepkg
        with patch.object(installer, "_download_source_silent", return_value=True), patch(
            "apt_pac.pkgbuild_review.review_pkgbuild", return_value=True
        ), patch("os.getuid", return_value=1000), patch(
            "subprocess.run", side_effect=OSError("no makepkg")
        ), pytest.raises(SystemExit):
            installer._build_pkg(pkg_info, False, True)

        # GPG import fails
        err_gpg = subprocess.CalledProcessError(
            1, "makepkg", stderr=b"unknown public key DEADBEEF12345678"
        )
        with patch.object(installer, "_download_source_silent", return_value=True), patch(
            "apt_pac.pkgbuild_review.review_pkgbuild", return_value=True
        ), patch("os.getuid", return_value=1000), patch(
            "subprocess.run", side_effect=[err_gpg, subprocess.CalledProcessError(1, "gpg")]
        ), pytest.raises(SystemExit):
            installer._build_pkg(pkg_info, False, True)

        # GPG import succeeds, rebuild succeeds
        built = pkg_dir / "demo-1.0-1-x86_64.pkg.tar.zst"
        built.write_bytes(b"pkg")
        with patch.object(installer, "_download_source_silent", return_value=True), patch(
            "apt_pac.pkgbuild_review.review_pkgbuild", return_value=True
        ), patch("os.getuid", return_value=0), patch.object(
            aur, "_get_real_build_user", return_value="alice"
        ), patch.object(installer, "_collect_built_packages", return_value=[built]), patch(
            "subprocess.run",
            side_effect=[
                subprocess.CompletedProcess(["chown"], 0),
                err_gpg,
                subprocess.CompletedProcess(["gpg"], 0),
                subprocess.CompletedProcess(["makepkg"], 0),
            ],
        ):
            assert installer._build_pkg(pkg_info, False, True) == [built]

        # Generic CalledProcessError with no missing keys
        with patch.object(installer, "_download_source_silent", return_value=True), patch(
            "apt_pac.pkgbuild_review.review_pkgbuild", return_value=True
        ), patch("os.getuid", return_value=1000), patch(
            "subprocess.run", side_effect=subprocess.CalledProcessError(1, "makepkg")
        ), pytest.raises(SystemExit):
            installer._build_pkg(pkg_info, False, True)

    def test_download_source_silent_paths(self, tmp_path):
        installer = self._make_installer(tmp_path)
        tdir = tmp_path / "srcpkg"
        (tdir / ".git").mkdir(parents=True)
        with patch("subprocess.run", return_value=subprocess.CompletedProcess(["git"], 0)):
            assert installer._download_source_silent("srcpkg", tdir, False) is True
        # Non-git existing dir gets recreated
        tdir2 = tmp_path / "srcpkg2"
        tdir2.mkdir()
        with patch("subprocess.run", return_value=subprocess.CompletedProcess(["git"], 0)):
            assert installer._download_source_silent("srcpkg2", tdir2, True) is True
        # Error returns False
        with patch("subprocess.run", side_effect=OSError("no git")):
            assert installer._download_source_silent("srcpkg3", tmp_path / "s3", False) is False


class TestCompilerCacheAndResolvedInfo:
    def test_compiler_cache_edge_paths(self, tmp_path, monkeypatch):
        # _resolve_build_user_home as root with pwd hit and KeyError
        fake_pw = types.SimpleNamespace(pw_dir=str(tmp_path / "alice"))
        with patch("os.getuid", return_value=0), patch.object(
            aur, "_get_real_build_user", return_value="alice"
        ), patch("pwd.getpwnam", return_value=fake_pw):
            assert aur._resolve_build_user_home() == tmp_path / "alice"
        with patch("os.getuid", return_value=0), patch.object(
            aur, "_get_real_build_user", return_value="ghost"
        ), patch("pwd.getpwnam", side_effect=KeyError("ghost")):
            assert aur._resolve_build_user_home() == Path.home()

        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
        paths = aur._get_makepkg_conf_paths()
        assert paths[1] == tmp_path / "xdg" / "pacman" / "makepkg.conf"

        # ccache unreadable file ignored
        bad_conf = tmp_path / "makepkg.conf"
        bad_conf.write_text("BUILDENV=(ccache)\n", encoding="utf-8")
        with patch.object(Path, "read_text", side_effect=OSError("denied")):
            assert aur.is_ccache_enabled_in_makepkg([bad_conf]) is False

        # sccache: makepkg.conf missing/unreadable, cargo invalid TOML regex fallback
        cargo_cfg = tmp_path / "config.toml"
        cargo_cfg.write_text('not toml\nrustc-wrapper = "sccache"\n', encoding="utf-8")
        assert aur.is_sccache_enabled(conf_paths=[tmp_path / "missing"], cargo_config_path=cargo_cfg) is True

        with patch.object(Path, "read_text", side_effect=OSError("denied")):
            assert aur.is_sccache_enabled(conf_paths=[bad_conf], cargo_config_path=cargo_cfg) is False

    def test_get_resolved_package_info_fallbacks(self):
        with patch(
            "subprocess.run",
            return_value=subprocess.CompletedProcess(
                ["pacman"], 0, stdout="off1 2.0-1\nplainline\n"
            ),
        ):
            res = aur.get_resolved_package_info([{"Name": "foo", "Version": "1.0-1"}], {"off1"})
            assert ("foo", "1.0-1") in res
            assert ("off1", "2.0-1") in res
            assert ("plainline", "") in res

        fake_resolver = types.SimpleNamespace(aur_info_cache={})
        with patch(
            "subprocess.run",
            return_value=subprocess.CompletedProcess(["pacman"], 1, stdout=""),
        ):
            res2 = aur.get_resolved_package_info([{"Name": "foo", "Version": "1.0-1"}], {"off1"})
            assert res2 == [("foo", "1.0-1"), ("off1", "")]

        with patch("subprocess.run", side_effect=OSError("no pacman")):
            res3 = aur.get_resolved_package_info([], {"off1"})
            assert res3 == [("off1", "")]


class TestAurFinalRemainingLines:
    def test_conflicts_cache_search_batches_ignore_and_download(self, tmp_path):
        # _pkg_matches_conflict with empty dep_name
        assert aur._pkg_matches_conflict("foo", "1.0", [], "") is False

        # detect_aur_conflicts skipping empty-name official/local packages
        off_empty = types.SimpleNamespace(name="off", version="1.0", provides=[], conflicts=[])
        loc_empty = types.SimpleNamespace(name="loc", version="1.0", provides=[], conflicts=[])
        with patch("apt_pac.alpm_helper.get_package", return_value=off_empty), patch(
            "apt_pac.alpm_helper.get_installed_packages", return_value=[loc_empty]
        ):
            assert aur.detect_aur_conflicts([{"Name": ""}], official_deps={"off"}) == []

        # _save_cache with pwd.getpwnam KeyError
        cache_file = tmp_path / "c" / "cache.json"
        with patch.object(aur, "CACHE_FILE", cache_file), patch("os.getuid", return_value=0), patch.object(
            aur, "_get_real_build_user", return_value="ghost"
        ), patch("pwd.getpwnam", side_effect=KeyError("ghost")):
            aur._save_cache({"a": {}})

        # search_aur urlopen exception
        mock_cfg = MagicMock()
        mock_cfg.get.return_value = 0
        with patch.object(aur, "get_config", return_value=mock_cfg), patch(
            "urllib.request.urlopen", side_effect=OSError("offline")
        ):
            assert aur.search_aur("vim") == []

        # _aur_info_batches hits AUR_INFO_BATCH_SIZE
        batch_names = [f"p{i}" for i in range(aur.AUR_INFO_BATCH_SIZE + 1)]
        batches = aur._aur_info_batches(batch_names)
        assert len(batches) == 2

        # check_updates when all foreign pkgs match IgnorePkg
        with patch.object(aur, "get_installed_aur_packages", return_value=["yay"]), patch(
            "apt_pac.alpm_helper.get_pacman_conf", return_value=["yay"]
        ):
            assert aur.check_updates() == []

        # _get_real_build_user(None)
        with patch.object(aur, "get_config", return_value=mock_cfg):
            mock_cfg.get.return_value = "auto"
            with patch.dict("os.environ", {"SUDO_USER": "bob"}, clear=False):
                assert aur._get_real_build_user(None) == "bob"

        # download_aur_source force=True and successful git pull
        target = tmp_path / "repo"
        (target / ".git").mkdir(parents=True)
        with patch("subprocess.run", return_value=subprocess.CompletedProcess(["git"], 0)):
            assert aur.download_aur_source("repo", target_dir=target, force=True) == target
        (target / ".git").mkdir(parents=True, exist_ok=True)
        with patch("subprocess.run", return_value=subprocess.CompletedProcess(["git"], 0)):
            assert aur.download_aur_source("repo", target_dir=target, force=False) == target

        # find_aur_providers / find_aur_replacements empty branches
        with patch.object(aur, "search_aur", return_value=[]):
            assert aur.find_aur_providers("virt") == []
            assert aur.find_aur_replacements("old") == []
        with patch.object(aur, "search_aur", return_value=[{"Name": "x"}]), patch.object(
            aur, "get_aur_info", return_value=[]
        ):
            assert aur.find_aur_providers("virt") == []
            assert aur.find_aur_replacements("old") == []

    def test_resolver_and_installer_final_lines(self, tmp_path):
        # Direct cycle, cached provider match, is_installed short-circuit
        r = aur.AurResolver(auto_confirm=True)
        r.visiting.add("a")
        with pytest.raises(aur.CyclicDependencyError):
            r._visit("a")
        r.visiting.clear()
        r.aur_info_cache["impl"] = {"Name": "impl", "Version": "1.0", "Provides": ["virt"]}
        r._visit("virt", force_visit=False)
        assert "virt" in r.visited
        with patch.object(aur, "is_installed", return_value=True):
            r._visit("already-in", force_visit=False)
            assert "already-in" in r.visited

        # AurInstaller.__init__ as root with valid pwd.getpwnam
        mock_cfg = MagicMock()
        mock_cfg.cache_dir = tmp_path
        mock_cfg.get.return_value = "auto"
        fake_pw = types.SimpleNamespace(pw_dir=str(tmp_path / "alice"))
        with patch("os.getuid", return_value=0), patch.object(
            aur, "get_config", return_value=mock_cfg
        ), patch.object(aur, "_get_real_build_user", return_value="alice"), patch(
            "pwd.getpwnam", return_value=fake_pw
        ):
            installer = aur.AurInstaller()
            assert installer.build_dir == tmp_path / "alice" / ".cache" / "apt-pac" / "sources" / "aur"

        # install: official deps with --noconfirm and final pacman install returning False
        built = tmp_path / "demo-1.0-1-x86_64.pkg.tar.zst"
        built.write_bytes(b"pkg")
        with patch("os.getuid", return_value=1000), patch.object(
            aur, "check_aur_conflicts", return_value=True
        ), patch.object(
            installer, "_build_pkg", return_value=[built]
        ), patch(
            "apt_pac.commands.run_pacman_with_apt_output", side_effect=[True, False]
        ), patch.object(aur, "print_error"), pytest.raises(SystemExit) as exc:
            installer.install(
                ["demo"],
                build_queue=[{"Name": "demo", "PackageBase": "demo"}],
                official_deps={"dep1"},
                skip_summary=True,
                auto_confirm=True,
            )
        assert exc.value.code == 1

        # _detect_missing_gpg_keys OSError reading .SRCINFO and PKGBUILD
        pkg_dir = tmp_path / "gpkg"
        pkg_dir.mkdir()
        (pkg_dir / ".SRCINFO").write_text("validpgpkeys = 12345678\n", encoding="utf-8")
        (pkg_dir / "PKGBUILD").write_text("validpgpkeys=('12345678')\n", encoding="utf-8")
        with patch.object(Path, "read_text", side_effect=OSError("no read")):
            assert installer._detect_missing_gpg_keys("", pkg_dir, None) == []

        # _build_pkg: chown OSError, no_color -m, stdout-only CalledProcessError, GPG rebuild fail
        err_stdout = subprocess.CalledProcessError(
            1, "makepkg", output=b"unknown public key DEADBEEF12345678", stderr=b""
        )
        old_no_color = aur.ui.console.no_color
        try:
            aur.ui.console.no_color = True
            with patch.object(installer, "_download_source_silent", return_value=True), patch(
                "apt_pac.pkgbuild_review.review_pkgbuild", return_value=True
            ), patch("os.getuid", return_value=0), patch.object(
                aur, "_get_real_build_user", return_value="alice"
            ), patch(
                "subprocess.run",
                side_effect=[
                    OSError("chown fail"),
                    err_stdout,
                    subprocess.CompletedProcess(["gpg"], 0),
                    subprocess.CalledProcessError(1, "makepkg"),
                ],
            ), pytest.raises(SystemExit) as exc2:
                installer._build_pkg({"Name": "gpkg", "PackageBase": "gpkg"}, False, True)
            assert exc2.value.code == 1
        finally:
            aur.ui.console.no_color = old_no_color

        # ccache missing file & sccache default cargo_config_path=None
        assert aur.is_ccache_enabled_in_makepkg([tmp_path / "missing.conf"]) is False
        with patch.object(aur, "_resolve_build_user_home", return_value=tmp_path / "nohome"):
            assert aur.is_sccache_enabled(conf_paths=[tmp_path / "missing.conf"]) is False
