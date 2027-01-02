"""Offline unit tests for the PKGBUILD/.SRCINFO parse cache in sources.py."""

import json
import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

from apt_pac import sources


def _cfg(cache_dir: Path | None):
    cfg = MagicMock()
    cfg.get_cache_dir.return_value = cache_dir
    return cfg


class TestPkgbuildCache:
    def test_no_cache_dir_and_corrupt_cache_handling(self, tmp_path):
        with patch.object(sources, "get_config", return_value=_cfg(None)):
            assert sources._get_pkgbuild_cache_path() is None
            sources._save_pkgbuild_cache({"version": 1, "entries": {}})
            assert sources._load_pkgbuild_cache() == {"version": 1, "entries": {}}

        cache_file = tmp_path / "pkgbuild_cache.json"
        with patch.object(sources, "get_config", return_value=_cfg(tmp_path)):
            cache_file.write_text("{bad json", encoding="utf-8")
            assert sources._load_pkgbuild_cache() == {"version": 1, "entries": {}}

            cache_file.write_text(json.dumps({"version": 99, "entries": {}}), encoding="utf-8")
            assert sources._load_pkgbuild_cache() == {"version": 1, "entries": {}}

            with patch.object(Path, "write_text", side_effect=OSError("readonly")):
                sources._save_pkgbuild_cache({"version": 1, "entries": {}})

            # Non-existent file returns None fingerprint
            missing = tmp_path / "missing"
            assert sources._file_fingerprint(missing) is None
            assert sources._get_cached_pkgbuild_entry(missing, "info") is None
            sources._set_cached_pkgbuild_entry(missing, "info", {"a": "b"})

    def test_makedepends_cache_hit_and_invalidation(self, tmp_path):
        cache_dir = tmp_path / "cache"
        pkg_dir = tmp_path / "pkg"
        pkg_dir.mkdir()
        pkgbuild = pkg_dir / "PKGBUILD"
        srcinfo = pkg_dir / ".SRCINFO"
        srcinfo.write_text("pkgname = demo\nmakedepends = cmake\n", encoding="utf-8")

        with patch.object(sources, "get_config", return_value=_cfg(cache_dir)):
            assert sources.parse_pkgbuild_makedepends(pkgbuild) == ["cmake"]
            assert (cache_dir / "pkgbuild_cache.json").is_file()

            # Second call hits cache without re-reading .SRCINFO
            with patch.object(sources, "_parse_srcinfo", side_effect=AssertionError("should not parse")):
                assert sources.parse_pkgbuild_makedepends(pkgbuild) == ["cmake"]

            # Modify file content & mtime -> cache invalidates
            srcinfo.write_text("pkgname = demo\nmakedepends = cmake\nmakedepends = ninja\n", encoding="utf-8")
            st = srcinfo.stat()
            os.utime(srcinfo, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
            assert sources.parse_pkgbuild_makedepends(pkgbuild) == ["cmake", "ninja"]

            # Corrupt entry value type is ignored cleanly
            cache_data = sources._load_pkgbuild_cache()
            key = f"makedepends:{srcinfo.resolve()}"
            cache_data["entries"][key] = "not-a-dict"
            sources._save_pkgbuild_cache(cache_data)
            assert sources._get_cached_pkgbuild_entry(srcinfo, "makedepends") is None

    def test_info_cache_hit_and_bash_fallback_cached(self, tmp_path):
        cache_dir = tmp_path / "cache"
        pkg_dir = tmp_path / "pkg"
        pkg_dir.mkdir()
        pkgbuild = pkg_dir / "PKGBUILD"
        pkgbuild.write_text("pkgname=demo\npkgver=1.0\n", encoding="utf-8")

        fake_out = "pkgname:\ndemo\n---\npkgver:\n1.0\n---\n"
        with patch.object(sources, "get_config", return_value=_cfg(cache_dir)):
            with patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(["bash"], 0, stdout=fake_out, stderr=""),
            ) as run_mock:
                info1 = sources.parse_pkgbuild_info(pkgbuild)
                info2 = sources.parse_pkgbuild_info(pkgbuild)
                assert info1 == {"pkgname": "demo", "pkgver": "1.0"}
                assert info2 == info1
                run_mock.assert_called_once()

            # .SRCINFO cache hit for info
            srcinfo = pkg_dir / ".SRCINFO"
            srcinfo.write_text("pkgname = demo\npkgver = 2.0\n", encoding="utf-8")
            assert sources.parse_pkgbuild_info(pkgbuild) == {"pkgname": "demo", "pkgver": "2.0"}
            with patch.object(sources, "_parse_srcinfo", side_effect=AssertionError("should hit cache")):
                assert sources.parse_pkgbuild_info(pkgbuild) == {"pkgname": "demo", "pkgver": "2.0"}

            # Bash fallback makedepends cache hit
            srcinfo.unlink()
            pkgbuild.write_text("pkgname=demo\nmakedepends=(rust cargo)\n", encoding="utf-8")
            with patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(["bash"], 0, stdout="rust\ncargo\n", stderr=""),
            ) as run_mock:
                assert sources.parse_pkgbuild_makedepends(pkgbuild) == ["rust", "cargo"]
                assert sources.parse_pkgbuild_makedepends(pkgbuild) == ["rust", "cargo"]
                run_mock.assert_called_once()
