"""Coverage tests for src/apt_pac/sources.py."""

import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

from rich.console import Console

from apt_pac import sources, ui


def _capture_console():
    return Console(theme=ui.custom_theme, width=100, force_terminal=False, no_color=True)


class TestSrcinfoParser:
    def test_parse_srcinfo_missing_and_unreadable(self, tmp_path):
        assert sources._parse_srcinfo(tmp_path / "missing") is None
        p = tmp_path / ".SRCINFO"
        p.write_text("# only comment\n\nno_equals\nempty =\n", encoding="utf-8")
        assert sources._parse_srcinfo(p) is None

        with patch.object(Path, "read_text", side_effect=OSError("denied")):
            assert sources._parse_srcinfo(p) is None

    def test_parse_srcinfo_valid_with_lists_and_scalars(self, tmp_path):
        p = tmp_path / ".SRCINFO"
        p.write_text(
            "pkgbase = demo\n"
            "pkgname = demo\n"
            "pkgver = 1.0\n"
            "pkgrel = 2\n"
            "makedepends = cmake\n"
            "makedepends = cmake\n"
            "makedepends = ninja\n"
            "makedepends_x86_64 = nasm\n",
            encoding="utf-8",
        )
        data = sources._parse_srcinfo(p)
        assert data == {
            "pkgbase": "demo",
            "pkgname": ["demo"],
            "pkgver": "1.0",
            "pkgrel": "2",
            "makedepends": ["cmake", "ninja"],
        }


class TestSourcesHelpers:
    def test_check_pkgctl_available(self, monkeypatch):
        con = _capture_console()
        with patch.object(ui, "console", con), patch("shutil.which", return_value=None):
            assert sources.check_pkgctl_available() is False
        with patch("shutil.which", return_value="/usr/bin/pkgctl"):
            assert sources.check_pkgctl_available() is True

    def test_get_sources_dir(self, tmp_path):
        cfg_none = MagicMock()
        cfg_none.get_cache_dir.return_value = None
        with patch.object(sources, "get_config", return_value=cfg_none):
            assert sources.get_sources_dir() is None

        cfg_ok = MagicMock()
        cfg_ok.get_cache_dir.return_value = tmp_path
        with patch.object(sources, "get_config", return_value=cfg_ok):
            d = sources.get_sources_dir()
            assert d == tmp_path / "sources" / "abs"
            assert d.is_dir()

    def test_check_package_in_repos(self):
        with patch(
            "subprocess.run",
            return_value=subprocess.CompletedProcess(["pacman"], 0),
        ):
            assert sources.check_package_in_repos("vim") is True
        with patch(
            "subprocess.run",
            return_value=subprocess.CompletedProcess(["pacman"], 1),
        ):
            assert sources.check_package_in_repos("nope") is False
        with patch("subprocess.run", side_effect=OSError("missing")):
            assert sources.check_package_in_repos("vim") is False

    def test_get_source_dir_abs_and_aur(self, tmp_path):
        cfg_none = MagicMock()
        cfg_none.get_cache_dir.return_value = None
        with patch.object(sources, "get_config", return_value=cfg_none):
            assert sources.get_source_dir("foo") is None

        cfg_ok = MagicMock()
        cfg_ok.get_cache_dir.return_value = tmp_path
        aur_dir = tmp_path / "sources" / "aur" / "foo"
        aur_dir.mkdir(parents=True)
        (aur_dir / "PKGBUILD").write_text("pkgname=foo\n", encoding="utf-8")
        with patch.object(sources, "get_config", return_value=cfg_ok):
            assert sources.get_source_dir("foo") == aur_dir
            assert sources.get_source_dir("missing") is None


class TestDownloadSource:
    def test_download_source_early_failures(self, tmp_path):
        with patch.object(sources, "check_pkgctl_available", return_value=False):
            assert sources.download_source("vim", verbose=True) is None

        with patch.object(sources, "check_pkgctl_available", return_value=True), patch.object(
            sources, "get_sources_dir", return_value=None
        ):
            assert sources.download_source("vim") is None

        with patch.object(sources, "check_pkgctl_available", return_value=True), patch.object(
            sources, "get_sources_dir", return_value=tmp_path
        ), patch.object(sources, "check_package_in_repos", return_value=False):
            assert sources.download_source("missing") is None

    def test_download_source_update_and_clone_outcomes(self, tmp_path):
        existing = tmp_path / "vim"
        existing.mkdir()
        (existing / "old").write_text("x", encoding="utf-8")

        def fake_clone_ok(cmd, cwd=None, capture_output=True, text=True):
            target = Path(cwd) / cmd[-1]
            target.mkdir(parents=True, exist_ok=True)
            (target / "PKGBUILD").write_text("pkgname=vim\n", encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with patch.object(sources, "check_pkgctl_available", return_value=True), patch.object(
            sources, "get_sources_dir", return_value=tmp_path
        ), patch.object(sources, "check_package_in_repos", return_value=True):
            with patch("subprocess.run", side_effect=fake_clone_ok):
                assert sources.download_source("vim") == existing

            # Fresh clone OSError
            with patch("subprocess.run", side_effect=OSError("no exec")):
                assert sources.download_source("nano") is None

            # Non-zero return code with stderr
            with patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(
                    ["pkgctl"], 1, stdout="", stderr="clone failed\n"
                ),
            ):
                assert sources.download_source("nano") is None

            # Return code 0 but missing PKGBUILD
            with patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(["pkgctl"], 0, stdout="", stderr=""),
            ):
                assert sources.download_source("incomplete") is None


class TestParsePkgbuild:
    def test_parse_makedepends_srcinfo_and_bash_fallback(self, tmp_path):
        pkg_dir = tmp_path / "a"
        pkg_dir.mkdir()
        pkgbuild = pkg_dir / "PKGBUILD"
        with patch.object(sources, "_get_pkgbuild_cache_path", return_value=None):
            assert sources.parse_pkgbuild_makedepends(pkgbuild) == []

            (pkg_dir / ".SRCINFO").write_text(
                "pkgname = a\nmakedepends = gcc\nmakedepends = make\n",
                encoding="utf-8",
            )
            assert sources.parse_pkgbuild_makedepends(pkgbuild) == ["gcc", "make"]

            # Remove .SRCINFO -> bash fallback
            (pkg_dir / ".SRCINFO").unlink()
            pkgbuild.write_text("makedepends=(cmake ninja)\n", encoding="utf-8")
            with patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(
                    ["bash"], 0, stdout="cmake\nninja\n", stderr=""
                ),
            ):
                assert sources.parse_pkgbuild_makedepends(pkgbuild) == ["cmake", "ninja"]

            with patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(["bash"], 1, stdout="", stderr=""),
            ):
                assert sources.parse_pkgbuild_makedepends(pkgbuild) == []

            with patch(
                "subprocess.run",
                side_effect=subprocess.TimeoutExpired(["bash"], 5),
            ):
                assert sources.parse_pkgbuild_makedepends(pkgbuild) == []

    def test_parse_pkgbuild_info_srcinfo_and_bash_fallback(self, tmp_path):
        pkg_dir = tmp_path / "b"
        pkg_dir.mkdir()
        pkgbuild = pkg_dir / "PKGBUILD"
        with patch.object(sources, "_get_pkgbuild_cache_path", return_value=None):
            assert sources.parse_pkgbuild_info(pkgbuild) == {}

            (pkg_dir / ".SRCINFO").write_text(
                "pkgname = b\npkgver = 2.0\ndepends = glibc\ndepends = zlib\n",
                encoding="utf-8",
            )
            info = sources.parse_pkgbuild_info(pkgbuild)
            assert info == {"pkgname": "b", "pkgver": "2.0", "depends": ["glibc", "zlib"]}

            (pkg_dir / ".SRCINFO").unlink()
            pkgbuild.write_text("pkgname=b\n", encoding="utf-8")
            fake_out = (
                "pkgname:\n"
                "b\n"
                "---\n"
                "depends:\n"
                "glibc\n"
                "zlib\n"
                "---\n"
                "arch:\n"
                "x86_64\n"
                "aarch64\n"
                "pkgname:\n"
                "b2\n"
                "pkgver:\n"
                "3.0\n"
                "---\n"
            )
            with patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(["bash"], 0, stdout=fake_out, stderr=""),
            ):
                parsed = sources.parse_pkgbuild_info(pkgbuild)
                assert parsed["pkgname"] == "b2"
                assert parsed["depends"] == ["glibc", "zlib"]
                assert parsed["arch"] == ["x86_64", "aarch64"]

            with patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(["bash"], 1, stdout="", stderr=""),
            ):
                assert sources.parse_pkgbuild_info(pkgbuild) == {}

            with patch("subprocess.run", side_effect=subprocess.TimeoutExpired(["bash"], 5)):
                assert sources.parse_pkgbuild_info(pkgbuild) == {}


class TestHandlers:
    def test_handle_apt_source(self, tmp_path):
        pkg_dir = tmp_path / "demo"
        with patch.object(sources, "download_source", return_value=pkg_dir):
            assert sources.handle_apt_source("demo", [], verbose=True) is True

        with patch.object(sources, "download_source", return_value=None), patch(
            "apt_pac.aur.download_aur_source", return_value=pkg_dir
        ):
            assert sources.handle_apt_source("demo-aur", [], verbose=True) is True

        with patch.object(sources, "download_source", return_value=None), patch(
            "apt_pac.aur.download_aur_source", return_value=None
        ):
            assert sources.handle_apt_source("nope", [], verbose=True) is False

    def test_handle_build_dep(self, tmp_path):
        pkg_dir = tmp_path / "demo"
        pkg_dir.mkdir()
        (pkg_dir / "PKGBUILD").write_text("", encoding="utf-8")

        # Cached + no deps
        with patch.object(sources, "get_source_dir", return_value=pkg_dir), patch.object(
            sources, "parse_pkgbuild_makedepends", return_value=[]
        ):
            assert sources.handle_build_dep("demo", verbose=True) is True

        # Not cached -> ABS fails -> AUR fails
        with patch.object(sources, "get_source_dir", return_value=None), patch.object(
            sources, "download_source", return_value=None
        ), patch("apt_pac.aur.download_aur_source", return_value=None):
            assert sources.handle_build_dep("missing") is False

        # Not cached -> ABS succeeds -> installs makedepends
        with patch.object(sources, "get_source_dir", return_value=None), patch.object(
            sources, "download_source", return_value=pkg_dir
        ), patch.object(
            sources, "parse_pkgbuild_makedepends", return_value=["cmake"]
        ), patch("apt_pac.commands.execute_command") as exec_mock:
            assert sources.handle_build_dep("demo", verbose=True) is True
            exec_mock.assert_called_once_with("install", ["cmake"])

        # Install fails -> returns False
        with patch.object(sources, "get_source_dir", return_value=pkg_dir), patch.object(
            sources, "parse_pkgbuild_makedepends", return_value=["cmake"]
        ), patch("apt_pac.commands.execute_command", side_effect=RuntimeError("boom")):
            assert sources.handle_build_dep("demo") is False

    def test_handle_showsrc(self, tmp_path):
        pkg_dir = tmp_path / "demo"
        pkg_dir.mkdir()
        (pkg_dir / "PKGBUILD").write_text("", encoding="utf-8")

        with patch.object(sources, "get_source_dir", return_value=None), patch.object(
            sources, "download_source", return_value=None
        ), patch("apt_pac.aur.download_aur_source", return_value=None):
            assert sources.handle_showsrc("missing", verbose=True) is False

        with patch.object(sources, "get_source_dir", return_value=pkg_dir), patch.object(
            sources, "parse_pkgbuild_info", return_value={}
        ):
            assert sources.handle_showsrc("demo", verbose=True) is False

        with patch.object(sources, "get_source_dir", return_value=None), patch.object(
            sources, "download_source", return_value=pkg_dir
        ), patch.object(
            sources, "parse_pkgbuild_info", return_value={"pkgname": "demo", "pkgver": "1"}
        ), patch.object(sources, "print_showsrc_info") as print_mock:
            assert sources.handle_showsrc("demo", verbose=True) is True
            print_mock.assert_called_once_with("demo", {"pkgname": "demo", "pkgver": "1"}, pkg_dir)
