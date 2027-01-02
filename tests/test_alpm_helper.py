"""Coverage tests for src/apt_pac/alpm_helper.py."""

import subprocess
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pyalpm

from apt_pac import alpm_helper


def _fake_pkg(
    name="foo",
    version="1.0-1",
    desc="demo",
    arch="x86_64",
    url="https://example.org",
    licenses=None,
    groups=None,
    provides=None,
    depends=None,
    optdepends=None,
    conflicts=None,
    replaces=None,
    size=1024,
    isize=2048,
    packager="pack",
    builddate=1700000000,
    installdate=1700000100,
    reason=pyalpm.PKG_REASON_EXPLICIT,
    has_scriptlet=False,
    validation=None,
    db_name="core",
    required_by=None,
    optional_for=None,
    md5sum="abc",
    sha256sum="def",
):
    pkg = types.SimpleNamespace(
        name=name,
        version=version,
        desc=desc,
        arch=arch,
        url=url,
        licenses=licenses or [],
        groups=groups or [],
        provides=provides or [],
        depends=depends or [],
        optdepends=optdepends or [],
        conflicts=conflicts or [],
        replaces=replaces or [],
        size=size,
        isize=isize,
        packager=packager,
        builddate=builddate,
        installdate=installdate,
        reason=reason,
        has_scriptlet=has_scriptlet,
        validation=validation,
        db=types.SimpleNamespace(name=db_name) if db_name else None,
        md5sum=md5sum,
        sha256sum=sha256sum,
        compute_requiredby=lambda: required_by or [],
        compute_optionalfor=lambda: optional_for or [],
    )
    if validation is not None:
        pkg.validation = validation
    return pkg


class TestPacmanConfAndHandle:
    def test_pacman_conf_and_repos_errors(self):
        with patch("subprocess.run", side_effect=OSError("missing")):
            assert alpm_helper._pacman_conf("RootDir") == []
            assert alpm_helper._pacman_conf_repos() == []

        with patch(
            "subprocess.run",
            return_value=subprocess.CompletedProcess(
                ["pacman-conf"], 0, stdout="core\nextra\ninvalid name!\n"
            ),
        ):
            assert alpm_helper._pacman_conf_repos() == ["core", "extra"]

    def test_get_handle_fallback_sync_dir(self, tmp_path):
        sync_dir = tmp_path / "sync"
        sync_dir.mkdir()
        (sync_dir / "core.db").write_bytes(b"")
        (sync_dir / "extra.db").write_bytes(b"")

        fake_handle = MagicMock()
        fake_handle.register_syncdb.side_effect = [None, RuntimeError("bad db")]

        alpm_helper.reset_handle()
        try:
            with patch.object(
                alpm_helper,
                "_pacman_conf",
                side_effect=lambda k: [str(tmp_path)] if k == "DBPath" else [],
            ), patch.object(
                alpm_helper, "_pacman_conf_repos", return_value=[]
            ), patch("pyalpm.Handle", return_value=fake_handle):
                h = alpm_helper.get_handle()
                assert h is fake_handle
                assert h.cachedirs == ["/var/cache/pacman/pkg/"]
                assert h.register_syncdb.call_count == 2
        finally:
            alpm_helper.reset_handle()


class TestQueries:
    def _mock_handle(self, sync_dbs=None, local_pkgs=None):
        handle = MagicMock()
        handle.get_syncdbs.return_value = sync_dbs or []
        localdb = MagicMock()
        localdb.pkgcache = local_pkgs or []
        local_map = {p.name: p for p in (local_pkgs or [])}
        localdb.get_pkg.side_effect = lambda name: local_map.get(name)
        handle.get_localdb.return_value = localdb
        return handle

    def test_search_packages_variants_and_regex_error(self):
        p = _fake_pkg("foo")
        db_core = MagicMock(name="core")
        db_core.name = "core"
        db_core.search.side_effect = [pyalpm.error("bad regex"), [p]]

        db_extra = MagicMock(name="extra")
        db_extra.name = "extra"
        db_extra.search.side_effect = [pyalpm.error("bad"), pyalpm.error("still bad")]

        handle = self._mock_handle(sync_dbs=[db_core, db_extra])
        with patch.object(alpm_helper, "get_handle", return_value=handle):
            assert alpm_helper.search_packages([]) == []
            assert alpm_helper.search_packages(["c++"], repos=["core", "extra"]) == [p]
            db_core.search.side_effect = [[p]]
            assert alpm_helper.search_packages("foo bar", repos=["core"]) == [p]

    def test_get_package_and_installed_filters(self):
        p_explicit = _fake_pkg("exp", reason=pyalpm.PKG_REASON_EXPLICIT)
        p_dep = _fake_pkg("dep", reason=pyalpm.PKG_REASON_DEPEND)
        p_foreign = _fake_pkg("aurpkg", reason=pyalpm.PKG_REASON_EXPLICIT)

        db_core = MagicMock()
        db_core.name = "core"
        db_core.pkgcache = [p_explicit, p_dep]
        db_core.get_pkg.side_effect = lambda n: p_explicit if n == "exp" else None

        handle = self._mock_handle(
            sync_dbs=[db_core], local_pkgs=[p_explicit, p_dep, p_foreign]
        )
        with patch.object(alpm_helper, "get_handle", return_value=handle):
            assert alpm_helper.get_package("exp", repo="core") is p_explicit
            assert alpm_helper.get_package("exp", repo="missing") is None
            assert alpm_helper.get_package("exp") is p_explicit
            assert alpm_helper.get_package("nope") is None

            assert alpm_helper.get_installed_packages(foreign_only=True) == [p_foreign]
            assert alpm_helper.get_installed_packages(explicit_only=True) == [
                p_explicit,
                p_foreign,
            ]
            assert alpm_helper.get_installed_packages(deps_only=True) == [p_dep]

    def test_is_installed_official_and_replacement(self):
        p = _fake_pkg("newpkg", replaces=["oldpkg>=1.0"])
        db_core = MagicMock()
        db_core.name = "core"
        db_core.pkgcache = [p]
        db_core.get_pkg.side_effect = lambda n: p if n == "newpkg" else None

        handle = self._mock_handle(sync_dbs=[db_core], local_pkgs=[p])
        with patch.object(alpm_helper, "get_handle", return_value=handle):
            assert alpm_helper.is_package_installed("newpkg") is True
            with patch("pyalpm.find_satisfier", return_value=p):
                assert alpm_helper.is_package_installed("virtual") is True
                assert alpm_helper.is_in_official_repos("virtual") is True
            with patch("pyalpm.find_satisfier", return_value=None):
                assert alpm_helper.is_in_official_repos("missing") is False
            assert alpm_helper.is_in_official_repos("newpkg") is True

            assert alpm_helper.find_official_replacement("") is None
            assert alpm_helper.find_official_replacement("oldpkg") is p
            assert alpm_helper.find_official_replacement("other") is None

        with patch.object(alpm_helper, "get_handle", side_effect=RuntimeError("boom")):
            assert alpm_helper.find_official_replacement("oldpkg") is None

    def test_list_cached_packages_edge_cases(self, tmp_path):
        missing = tmp_path / "missing"
        assert alpm_helper.list_cached_packages("foo", cache_dirs=[missing]) == []
        good = tmp_path / "good"
        good.mkdir()
        (good / "subdir").mkdir()
        with patch.object(Path, "iterdir", side_effect=OSError("denied")):
            assert alpm_helper.list_cached_packages("foo", cache_dirs=[good]) == []

        (good / "foo-1.0-1-x86_64.pkg.tar.zst").write_bytes(b"")
        (good / "subdir2").mkdir()
        assert len(alpm_helper.list_cached_packages("foo", cache_dirs=[good])) == 1
        assert alpm_helper.find_cached_package("", "1.0", cache_dirs=[good]) is None
        assert alpm_helper.find_cached_package("foo", "", cache_dirs=[good]) is None


class TestCleanCacheAndFormatting:
    def test_clean_cache_missing_dir_and_oserror(self, tmp_path):
        cache = tmp_path / "cache"
        cache.mkdir()
        for ver in ("1.0", "2.0", "3.0", "4.0"):
            (cache / f"pkg-{ver}-1-x86_64.pkg.tar.zst").write_bytes(b"1234")
        (cache / "pkg-1.0-1-x86_64.pkg.tar.zst.sig").write_bytes(b"sig")
        (cache / "subdir").mkdir()

        missing = tmp_path / "nope"
        with patch.object(alpm_helper, "get_cache_dirs", return_value=[missing, cache]):
            with patch("os.remove", side_effect=OSError("ro")):
                freed = alpm_helper.clean_cache(keep=2, dry_run=False, verbose=True)
                assert freed == 8

            freed_real = alpm_helper.clean_cache(keep=2, dry_run=False, verbose=False)
            assert freed_real == 8
            assert not (cache / "pkg-1.0-1-x86_64.pkg.tar.zst.sig").exists()

    def test_format_helpers_and_package_info(self):
        assert alpm_helper.format_size(None) == "0 B"
        assert alpm_helper.format_size(512) == "512 B"
        assert "KiB" in alpm_helper.format_size(2048)
        assert "MiB" in alpm_helper.format_size(2 * 1024 * 1024)
        assert "GiB" in alpm_helper.format_size(2 * 1024 * 1024 * 1024)

        assert alpm_helper.format_timestamp(None) == "Unknown"
        assert alpm_helper.format_timestamp("bad") == "Unknown"
        assert alpm_helper.format_timestamp(1700000000) != "Unknown"

        assert alpm_helper.format_optdeps([]) == "None"
        assert "dep1: why" in alpm_helper.format_optdeps(["dep1: why"])

        sync_pkg = _fake_pkg(
            optdepends=["opt: reason"],
            licenses=["MIT"],
            groups=["base"],
            provides=["vfoo"],
            depends=["glibc"],
            conflicts=["bad"],
            replaces=["old"],
        )
        sync_out = alpm_helper.format_sync_package(sync_pkg)
        assert "Repository      : core" in sync_out
        assert "MD5 Sum         : abc" in sync_out
        assert "SHA-256 Sum     : def" in sync_out

        local_pkg = _fake_pkg(
            reason=pyalpm.PKG_REASON_DEPEND,
            has_scriptlet=True,
            validation=1 | 2 | 4 | 8,
            required_by=["parent"],
            optional_for=["optparent"],
        )
        with patch.multiple(
            pyalpm,
            create=True,
            PKG_VALIDATION_NONE=1,
            PKG_VALIDATION_MD5SUM=2,
            PKG_VALIDATION_SHA256SUM=4,
            PKG_VALIDATION_SIGNATURE=8,
        ):
            local_out = alpm_helper.format_local_package(local_pkg)
            assert "Installed as a dependency" in local_out
            assert "Install Script  : Yes" in local_out
            assert "MD5 Sum" in local_out and "SHA256 Sum" in local_out and "Signature" in local_out

            with patch.object(alpm_helper, "get_package", return_value=sync_pkg):
                txt, src = alpm_helper.get_package_info_formatted("foo")
                assert src == "sync" and "core" in txt

            with patch.object(alpm_helper, "get_package", return_value=None), patch.object(
                alpm_helper, "get_local_package", return_value=local_pkg
            ):
                txt, src = alpm_helper.get_package_info_formatted("foo")
                assert src == "local" and "Install Script" in txt

            with patch.object(alpm_helper, "get_package", return_value=None), patch.object(
                alpm_helper, "get_local_package", return_value=None
            ):
                assert alpm_helper.get_package_info_formatted("missing") == (None, None)

    def test_available_updates_ignore_group_and_all_repo_packages(self):
        p_grp = _fake_pkg("grp-pkg", version="1.0-1", groups=["ignored-grp"])
        db = MagicMock()
        db.pkgcache = [p_grp]
        handle = MagicMock()
        handle.get_localdb.return_value = MagicMock(pkgcache=[p_grp])
        handle.get_syncdbs.return_value = [db]
        with patch.object(alpm_helper, "get_handle", return_value=handle), patch.object(
            alpm_helper,
            "_pacman_conf",
            side_effect=lambda k: ["ignored-grp"] if k == "IgnoreGroup" else [],
        ):
            assert alpm_helper.get_available_updates() == []
            assert alpm_helper.get_all_repo_packages() == [p_grp]
