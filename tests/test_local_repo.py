"""Offline unit tests for src/apt_pac/local_repo.py and `apt-pac repo`."""

import io
import subprocess
import tarfile
from pathlib import Path
from unittest.mock import patch

import pytest
from rich.console import Console

from apt_pac import commands, local_repo, ui


def _con():
    return Console(theme=ui.custom_theme, width=100, color_system=None)


def _make_repo_db(db_path: Path, entries: list[tuple[str, str]], compression: str = "w:gz"):
    """Create a realistic pacman repo database tarball for testing."""
    with tarfile.open(db_path, compression) as tf:
        for dirname, desc_text in entries:
            data = desc_text.encode("utf-8")
            info = tarfile.TarInfo(name=f"{dirname}/desc")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        # Also include a non-desc file to verify filtering
        extra = b"files"
        fi = tarfile.TarInfo(name="skipme/files")
        fi.size = len(extra)
        tf.addfile(fi, io.BytesIO(extra))


class TestLocalRepoHelpers:
    def test_valid_repo_name_and_snippet(self, tmp_path):
        assert local_repo.is_valid_repo_name("myrepo") is True
        assert local_repo.is_valid_repo_name("local-aur_1.0+test") is True
        assert local_repo.is_valid_repo_name("") is False
        assert local_repo.is_valid_repo_name("-bad") is False
        assert local_repo.is_valid_repo_name("..") is False
        assert local_repo.is_valid_repo_name("bad/name") is False

        db = local_repo.get_repo_db_path(tmp_path, "myrepo")
        assert db == tmp_path / "myrepo.db.tar.gz"
        snippet = local_repo.format_pacman_conf_snippet("myrepo", tmp_path)
        assert "[myrepo]" in snippet
        assert f"Server = file://{tmp_path.resolve()}" in snippet

    def test_init_local_repo_paths(self, tmp_path):
        repo_dir = tmp_path / "repo"
        ok, msg = local_repo.init_local_repo(repo_dir, "bad/name")
        assert not ok and "Invalid repository name" in msg

        ok, msg = local_repo.init_local_repo(repo_dir, "myrepo", simulate=True)
        assert ok and "repo-add" in msg

        with patch("shutil.which", return_value=None):
            ok, msg = local_repo.init_local_repo(repo_dir, "myrepo")
            assert not ok and "repo-add not found" in msg

        with patch("shutil.which", return_value="/usr/bin/repo-add"), patch(
            "subprocess.run", side_effect=OSError("exec failed")
        ):
            ok, msg = local_repo.init_local_repo(repo_dir, "myrepo")
            assert not ok and "exec failed" in msg

        with patch("shutil.which", return_value="/usr/bin/repo-add"), patch(
            "subprocess.run", return_value=subprocess.CompletedProcess(["repo-add"], 1, "", "")
        ):
            ok, msg = local_repo.init_local_repo(repo_dir, "myrepo")
            assert not ok and "Failed to initialize" in msg

        with patch("shutil.which", return_value="/usr/bin/repo-add"), patch(
            "subprocess.run", return_value=subprocess.CompletedProcess(["repo-add"], 0, "ok", "")
        ):
            ok, msg = local_repo.init_local_repo(repo_dir, "myrepo")
            assert ok and msg.endswith("myrepo.db.tar.gz")

        # Existing DB short-circuits cleanly
        (repo_dir / "myrepo.db.tar.gz").write_bytes(b"")
        ok, msg = local_repo.init_local_repo(repo_dir, "myrepo")
        assert ok and msg.endswith("myrepo.db.tar.gz")

        with patch.object(Path, "mkdir", side_effect=OSError("perm denied")):
            ok, msg = local_repo.init_local_repo(tmp_path / "ro", "myrepo")
            assert not ok and "perm denied" in msg

    def test_add_and_remove_packages(self, tmp_path):
        repo_dir = tmp_path / "repo"
        src_dir = tmp_path / "src"
        src_dir.mkdir()
        pkg = src_dir / "demo-1.0-1-x86_64.pkg.tar.zst"
        pkg.write_bytes(b"pkgdata")

        assert not local_repo.add_packages_to_repo(repo_dir, "bad!", [pkg])[0]
        assert not local_repo.add_packages_to_repo(repo_dir, "myrepo", [])[0]
        assert not local_repo.add_packages_to_repo(repo_dir, "myrepo", [src_dir / "nope"])[0]

        ok, msg = local_repo.add_packages_to_repo(repo_dir, "myrepo", [pkg], simulate=True)
        assert ok and "repo-add" in msg

        with patch("shutil.which", return_value="/usr/bin/repo-add"), patch(
            "subprocess.run", return_value=subprocess.CompletedProcess(["repo-add"], 0, "", "")
        ) as run_mock:
            ok, _ = local_repo.add_packages_to_repo(repo_dir, "myrepo", [pkg])
            assert ok
            assert (repo_dir / pkg.name).is_file()
            run_mock.assert_called_once()

        # Adding a package already inside repo_dir should not fail on copy
        in_repo = repo_dir / pkg.name
        with patch("shutil.which", return_value="/usr/bin/repo-add"), patch(
            "subprocess.run", return_value=subprocess.CompletedProcess(["repo-add"], 0, "", "")
        ):
            assert local_repo.add_packages_to_repo(repo_dir, "myrepo", [in_repo])[0]

        with patch.object(Path, "mkdir", side_effect=OSError("disk full")):
            assert not local_repo.add_packages_to_repo(tmp_path / "bad", "myrepo", [pkg])[0]

        # Remove validation & execution
        assert not local_repo.remove_packages_from_repo(repo_dir, "bad!", ["demo"])[0]
        assert not local_repo.remove_packages_from_repo(repo_dir, "myrepo", [])[0]
        assert not local_repo.remove_packages_from_repo(repo_dir, "myrepo", ["demo"])[0]
        ok, msg = local_repo.remove_packages_from_repo(repo_dir, "myrepo", ["demo"], simulate=True)
        assert ok and "repo-remove" in msg

        (repo_dir / "myrepo.db.tar.gz").write_bytes(b"")
        with patch("shutil.which", return_value="/usr/bin/repo-remove"), patch(
            "subprocess.run", return_value=subprocess.CompletedProcess(["repo-remove"], 0, "", "")
        ):
            assert local_repo.remove_packages_from_repo(repo_dir, "myrepo", ["demo"])[0]

    def test_list_repo_packages_tarball_and_errors(self, tmp_path):
        assert not local_repo.list_repo_packages(tmp_path, "bad!")[0]
        assert not local_repo.list_repo_packages(tmp_path, "missing")[0]

        db_gz = tmp_path / "myrepo.db.tar.gz"
        _make_repo_db(
            db_gz,
            [
                ("zeta-2.0-1", "%NAME%\nzeta\n\n%VERSION%\n2.0-1\n\n%ARCH%\nany\n\n%DESC%\nZ tool\n"),
                ("alpha-1.0-1", "%NAME%\nalpha\n\n%VERSION%\n1.0-1\n\n%ARCH%\nx86_64\n\n%DESC%\nA tool\n"),
            ],
        )
        ok, pkgs, err = local_repo.list_repo_packages(tmp_path, "myrepo")
        assert ok and err == ""
        assert [p["name"] for p in pkgs] == ["alpha", "zeta"]

        # Fallback to .db filename
        alt_dir = tmp_path / "alt"
        alt_dir.mkdir()
        _make_repo_db(alt_dir / "alt.db", [("solo-1.0-1", "%NAME%\nsolo\n%VERSION%\n1.0-1\n")])
        ok, pkgs, _ = local_repo.list_repo_packages(alt_dir, "alt")
        assert ok and pkgs[0]["name"] == "solo"

        # Corrupt archive
        bad_dir = tmp_path / "bad"
        bad_dir.mkdir()
        (bad_dir / "bad.db.tar.gz").write_bytes(b"not a tar")
        ok, pkgs, err = local_repo.list_repo_packages(bad_dir, "bad")
        assert not ok and pkgs == [] and err

        # Member where extractfile returns None is skipped cleanly
        with patch.object(tarfile.TarFile, "extractfile", return_value=None):
            ok, pkgs, err = local_repo.list_repo_packages(tmp_path, "myrepo")
        assert ok and pkgs == [] and err == ""


class TestCmdRepo:
    def test_repo_help_renders_brackets(self):
        con = _con()
        with patch.object(commands, "console", con), patch.object(ui, "console", con):
            with con.capture() as cap:
                commands._cmd_repo(["--help"])
        out = cap.get()
        assert "[args...]" in out
        assert "init <dir> <name>" in out
        assert "add <dir> <name> <pkg.tar.zst>..." in out

    def test_repo_error_paths(self, tmp_path):
        con = _con()
        with patch.object(commands, "console", con), patch.object(ui, "console", con):
            for argv in (
                ["unknown"],
                ["init", str(tmp_path)],
                ["add", str(tmp_path), "myrepo"],
                ["remove", str(tmp_path), "myrepo"],
            ):
                with pytest.raises(SystemExit):
                    commands._cmd_repo(argv)

            # Backend errors
            with patch.object(local_repo, "init_local_repo", return_value=(False, "fail")):
                with pytest.raises(SystemExit):
                    commands._cmd_repo(["init", str(tmp_path), "myrepo"])
            with patch.object(local_repo, "add_packages_to_repo", return_value=(False, "fail")):
                with pytest.raises(SystemExit):
                    commands._cmd_repo(["add", str(tmp_path), "myrepo", "a.pkg.tar.zst"])
            with patch.object(local_repo, "remove_packages_from_repo", return_value=(False, "fail")):
                with pytest.raises(SystemExit):
                    commands._cmd_repo(["remove", str(tmp_path), "myrepo", "pkg"])
            with patch.object(local_repo, "list_repo_packages", return_value=(False, [], "fail")):
                with pytest.raises(SystemExit):
                    commands._cmd_repo(["list", str(tmp_path), "myrepo"])

    def test_repo_subcommands_happy_and_simulate(self, tmp_path):
        con = _con()
        with patch.object(commands, "console", con), patch.object(ui, "console", con):
            with patch.object(local_repo, "init_local_repo", return_value=(True, str(tmp_path / "r.db.tar.gz"))):
                with con.capture() as cap:
                    commands._cmd_repo(["init", str(tmp_path), "myrepo"])
                assert "[myrepo]" in cap.get()
                with con.capture() as cap:
                    commands._cmd_repo(["init", str(tmp_path), "myrepo"], is_simulation=True)
                assert "Simulation:" in cap.get()

            with patch.object(local_repo, "add_packages_to_repo", return_value=(True, "ok")):
                commands._cmd_repo(["add", str(tmp_path), "myrepo", "a.pkg.tar.zst"])
                commands._cmd_repo(["add", str(tmp_path), "myrepo", "a.pkg.tar.zst"], is_simulation=True)

            with patch.object(local_repo, "remove_packages_from_repo", return_value=(True, "ok")):
                commands._cmd_repo(["remove", str(tmp_path), "myrepo", "demo"])
                commands._cmd_repo(["remove", str(tmp_path), "myrepo", "demo"], is_simulation=True)

            with patch.object(local_repo, "list_repo_packages", return_value=(True, [], "")):
                with con.capture() as cap:
                    commands._cmd_repo(["list", str(tmp_path), "myrepo"])
                assert "no packages" in cap.get()

            sample = [{"name": "demo", "version": "1.0-1", "arch": "any", "desc": "Demo pkg"}]
            with patch.object(local_repo, "list_repo_packages", return_value=(True, sample, "")):
                with con.capture() as cap:
                    commands._cmd_repo(["list", str(tmp_path), "myrepo"])
                out = cap.get()
                assert "demo" in out and "1.0-1" in out

    def test_execute_command_dispatches_repo(self, tmp_path):
        with patch.object(commands, "_cmd_repo") as repo_mock:
            commands.execute_command("repo", ["--no-log", "--help"])
            repo_mock.assert_called_once_with(["--help"], is_simulation=False)
