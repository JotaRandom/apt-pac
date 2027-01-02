import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from rich.console import Console

from apt_pac import commands, pacnew


def _con(width=90, color=False):
    buf = io.StringIO()
    con = Console(
        file=buf,
        width=width,
        force_terminal=color,
        no_color=not color,
        color_system="standard" if color else None,
        highlight=False,
    )
    return buf, con


class TestPacnew(unittest.TestCase):
    def test_parse_pacman_config_warnings_and_dedup(self):
        msgs = [
            "/etc/pacman.conf installed as /etc/pacman.conf.pacnew",
            "/etc/hosts saved as /etc/hosts.pacsave",
            "/etc/fstab saved as /etc/fstab.pacorig",
            "/etc/pacman.conf installed as /etc/pacman.conf.pacnew",
            "warning: unrelated warning message",
            "file /etc/custom.conf.pacnew created",
        ]
        changes = pacnew.parse_pacman_config_warnings(msgs)
        self.assertEqual(len(changes), 4)
        self.assertEqual(changes[0].original, Path("/etc/pacman.conf"))
        self.assertEqual(changes[0].pacfile, Path("/etc/pacman.conf.pacnew"))
        self.assertEqual(changes[0].kind, "pacnew")
        self.assertEqual(changes[1].kind, "pacsave")
        self.assertEqual(changes[2].kind, "pacorig")
        self.assertEqual(changes[3].original, Path("/etc/custom.conf"))
        self.assertEqual(changes[3].kind, "pacnew")
        self.assertIsNone(pacnew.parse_pacman_config_warning("   "))

    def test_find_system_pacfiles(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub = root / "conf.d"
            sub.mkdir()
            (root / "a.conf").write_text("x=1\n", encoding="utf-8")
            p_new = root / "a.conf.pacnew"
            p_new.write_text("x=2\n", encoding="utf-8")
            p_save = sub / "b.conf.pacsave"
            p_save.write_text("y=1\n", encoding="utf-8")
            p_orig = sub / "c.conf.pacorig"
            p_orig.write_text("z=1\n", encoding="utf-8")

            found = pacnew.find_system_pacfiles([root])
            self.assertEqual([c.pacfile for c in found], sorted([p_new, p_save, p_orig]))
            self.assertEqual([c.kind for c in found], ["pacnew", "pacsave", "pacorig"])

    def test_print_colored_diff_markup_escape_truncation_identical_binary_and_vt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig = root / "pacman.conf"
            pnew = root / "pacman.conf.pacnew"
            orig.write_text(
                "[options]\nColor\n[core]\nInclude = /etc/pacman.d/mirrorlist\n",
                encoding="utf-8",
            )
            pnew.write_text(
                "[options]\nColor\nParallelDownloads = 5\n[core]\nInclude = /etc/pacman.d/mirrorlist\n",
                encoding="utf-8",
            )
            change = pacnew.PacConfigChange(original=orig, pacfile=pnew, kind="pacnew")

            buf, con = _con(width=90, color=True)
            with patch("apt_pac.ui.is_linux_console", return_value=False):
                ok = pacnew.print_colored_diff(change, target_console=con)
            out = buf.getvalue()
            self.assertTrue(ok)
            self.assertIn("[options]", out)
            self.assertIn("+ParallelDownloads = 5", out)
            self.assertIn("─", out)
            self.assertIn("\x1b[", out)

            # Linux VT uses ASCII '-' rules
            buf_vt, con_vt = _con(width=80, color=False)
            with patch("apt_pac.ui.is_linux_console", return_value=True):
                ok_vt = pacnew.print_colored_diff(change, target_console=con_vt)
            self.assertTrue(ok_vt)
            self.assertNotIn("─", buf_vt.getvalue())
            self.assertIn("---", buf_vt.getvalue())

            # Truncation
            buf_trunc, con_trunc = _con(width=80, color=False)
            pacnew.print_colored_diff(change, max_lines=3, target_console=con_trunc)
            self.assertIn("more lines", buf_trunc.getvalue())

            # Identical files
            pnew.write_text(orig.read_text(encoding="utf-8"), encoding="utf-8")
            buf_eq, con_eq = _con(width=80, color=False)
            ok_eq = pacnew.print_colored_diff(change, target_console=con_eq)
            self.assertTrue(ok_eq)
            self.assertIn("identical", buf_eq.getvalue().lower())

            # Binary file
            pnew.write_bytes(b"\x00\x01\x02binary")
            buf_bin, con_bin = _con(width=80, color=False)
            ok_bin = pacnew.print_colored_diff(change, target_console=con_bin)
            self.assertFalse(ok_bin)
            self.assertIn("Binary configuration file", buf_bin.getvalue())

    def test_print_colored_diff_pacsave_missing_and_existing_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig = root / "service.conf"
            psave = root / "service.conf.pacsave"
            psave.write_text("[service]\nport = 8080\n", encoding="utf-8")
            change = pacnew.PacConfigChange(original=orig, pacfile=psave, kind="pacsave")

            buf, con = _con(width=80, color=False)
            ok = pacnew.print_colored_diff(change, target_console=con)
            self.assertTrue(ok)
            self.assertIn("removed", buf.getvalue().lower())
            self.assertIn("port = 8080", buf.getvalue())

            orig.write_text("[service]\nport = 9090\n", encoding="utf-8")
            buf2, con2 = _con(width=80, color=False)
            ok2 = pacnew.print_colored_diff(change, target_console=con2)
            self.assertTrue(ok2)
            self.assertIn("-port = 8080", buf2.getvalue())
            self.assertIn("+port = 9090", buf2.getvalue())

    def test_prompt_conffile_action_pacnew_flows(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig = root / "app.conf"
            pnew = root / "app.conf.pacnew"
            orig.write_text("old=1\n", encoding="utf-8")
            pnew.write_text("new=2\n", encoding="utf-8")
            change = pacnew.PacConfigChange(original=orig, pacfile=pnew, kind="pacnew")

            # D then N keeps both files
            buf, con = _con(width=90, color=False)
            with patch.object(con, "input", side_effect=["d", "n"]):
                action = pacnew.prompt_conffile_action(change, target_console=con)
            self.assertEqual(action, "kept")
            self.assertIn("+new=2", buf.getvalue())
            self.assertIn("Configuration file", buf.getvalue())
            self.assertTrue(pnew.exists())
            self.assertEqual(orig.read_text(encoding="utf-8"), "old=1\n")

            # auto_confirm keeps original and displays compact diff
            buf_auto, con_auto = _con(width=90, color=False)
            action = pacnew.prompt_conffile_action(
                change, auto_confirm=True, target_console=con_auto
            )
            self.assertEqual(action, "kept")
            self.assertIn("+new=2", buf_auto.getvalue())
            self.assertIn("non-interactive", buf_auto.getvalue().lower())
            self.assertEqual(orig.read_text(encoding="utf-8"), "old=1\n")

            # EOF keeps original safely
            _buf_eof, con_eof = _con(width=90, color=False)
            with patch.object(con_eof, "input", side_effect=EOFError):
                action = pacnew.prompt_conffile_action(change, target_console=con_eof)
            self.assertEqual(action, "kept")

            # E invokes configured editor then N keeps files
            _buf_ed, con_ed = _con(width=90, color=False)
            with (
                patch.object(con_ed, "input", side_effect=["e", "n"]),
                patch("apt_pac.pacnew.subprocess.run") as mock_run,
                patch("apt_pac.pacnew.get_config") as mock_cfg,
            ):
                mock_cfg.return_value.get.return_value = "nano"
                action = pacnew.prompt_conffile_action(change, target_console=con_ed)
            self.assertEqual(action, "kept")
            mock_run.assert_called_once_with(["nano", str(orig), str(pnew)], check=False)

            # Y installs .pacnew over original
            _buf_y, con_y = _con(width=90, color=False)
            with patch.object(con_y, "input", return_value="y"):
                action = pacnew.prompt_conffile_action(change, target_console=con_y)
            self.assertEqual(action, "installed")
            self.assertFalse(pnew.exists())
            self.assertEqual(orig.read_text(encoding="utf-8"), "new=2\n")

            # R removes .pacnew and keeps original
            pnew.write_text("newer=3\n", encoding="utf-8")
            _buf_r, con_r = _con(width=90, color=False)
            with patch.object(con_r, "input", return_value="r"):
                action = pacnew.prompt_conffile_action(change, target_console=con_r)
            self.assertEqual(action, "removed")
            self.assertFalse(pnew.exists())
            self.assertEqual(orig.read_text(encoding="utf-8"), "new=2\n")

    def test_prompt_conffile_action_pacsave_flows(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Case 1: missing original -> Y restores, R removes
            orig = root / "gone.conf"
            psave = root / "gone.conf.pacsave"
            psave.write_text("saved=1\n", encoding="utf-8")
            change = pacnew.PacConfigChange(original=orig, pacfile=psave, kind="pacsave")

            buf_d, con_d = _con(width=90, color=False)
            with patch.object(con_d, "input", side_effect=["d", "y"]):
                action = pacnew.prompt_conffile_action(change, target_console=con_d)
            self.assertEqual(action, "restored")
            self.assertIn("saved=1", buf_d.getvalue())
            self.assertEqual(orig.read_text(encoding="utf-8"), "saved=1\n")
            self.assertFalse(psave.exists())

            orig.unlink()
            psave.write_text("saved=2\n", encoding="utf-8")
            _buf_rm, con_rm = _con(width=90, color=False)
            with patch.object(con_rm, "input", return_value="r"):
                action = pacnew.prompt_conffile_action(change, target_console=con_rm)
            self.assertEqual(action, "removed")
            self.assertFalse(psave.exists())

            # Case 2: existing original -> Y removes backup, R restores backup
            orig.write_text("upstream=1\n", encoding="utf-8")
            psave.write_text("local=2\n", encoding="utf-8")
            _buf_keep, con_keep = _con(width=90, color=False)
            with patch.object(con_keep, "input", return_value="y"):
                action = pacnew.prompt_conffile_action(change, target_console=con_keep)
            self.assertEqual(action, "installed")
            self.assertEqual(orig.read_text(encoding="utf-8"), "upstream=1\n")
            self.assertFalse(psave.exists())

            psave.write_text("local=3\n", encoding="utf-8")
            _buf_res, con_res = _con(width=90, color=False)
            with patch.object(con_res, "input", return_value="r"):
                action = pacnew.prompt_conffile_action(change, target_console=con_res)
            self.assertEqual(action, "restored")
            self.assertEqual(orig.read_text(encoding="utf-8"), "local=3\n")
            self.assertFalse(psave.exists())

    def test_run_pacman_with_apt_output_real_pacnew_non_interactive_and_interactive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig = root / "test.conf"
            pnew = root / "test.conf.pacnew"
            orig.write_text("foo=1\n", encoding="utf-8")
            pnew.write_text("foo=2\n", encoding="utf-8")

            lines = [
                "(1/1) upgrading testpkg (1.0-1 -> 2.0-1)\n",
                f"warning: {orig} installed as {pnew}\n",
                "",
            ]
            mock_proc = MagicMock()
            mock_proc.stdout.readline.side_effect = lines
            mock_proc.returncode = 0

            mock_prog = MagicMock()
            mock_prog.__enter__.return_value = mock_prog
            mock_prog.__exit__.return_value = False
            mock_prog.add_task.return_value = 1

            # Non-interactive -> shows colored diff preview and keeps file
            buf, con = _con(width=90, color=False)
            with (
                patch("subprocess.Popen", return_value=mock_proc),
                patch("subprocess.run"),
                patch("apt_pac.commands.Progress", return_value=mock_prog),
                patch("apt_pac.commands.console", con),
                patch("sys.stdin.isatty", return_value=False),
            ):
                ok = commands.run_pacman_with_apt_output(["pacman", "-Su"])
            out = buf.getvalue()
            self.assertTrue(ok)
            self.assertIn("-foo=1", out)
            self.assertIn("+foo=2", out)
            self.assertTrue(pnew.exists())

            # Interactive -> prompts user and installs on 'y'
            mock_proc2 = MagicMock()
            mock_proc2.stdout.readline.side_effect = lines
            mock_proc2.returncode = 0

            buf_i = io.StringIO()
            con_i = Console(
                file=buf_i,
                width=90,
                force_terminal=True,
                no_color=True,
                color_system=None,
                highlight=False,
            )
            with (
                patch("subprocess.Popen", return_value=mock_proc2),
                patch("subprocess.run"),
                patch("apt_pac.commands.Progress", return_value=mock_prog),
                patch("apt_pac.commands.console", con_i),
                patch("sys.stdin.isatty", return_value=True),
                patch.object(con_i, "input", return_value="y"),
            ):
                ok_i = commands.run_pacman_with_apt_output(["pacman", "-Su"])
            self.assertTrue(ok_i)
            self.assertFalse(pnew.exists())
            self.assertEqual(orig.read_text(encoding="utf-8"), "foo=2\n")

    def test_command_config_diff_list_diff_and_empty(self):
        mock_cfg = MagicMock()
        mock_cfg.get.side_effect = lambda s, k, d=None: 1 if k == "verbosity" else d

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            buf_empty, con_empty = _con(width=90, color=False)
            with (
                patch("apt_pac.commands.get_config", return_value=mock_cfg),
                patch("apt_pac.commands.console", con_empty),
            ):
                commands.execute_command("config-diff", [str(root)])
            self.assertIn("No .pacnew/.pacsave/.pacorig files found.", buf_empty.getvalue())

            orig = root / "foo.conf"
            pnew = root / "foo.conf.pacnew"
            orig.write_text("a=1\n", encoding="utf-8")
            pnew.write_text("a=2\n", encoding="utf-8")

            buf_list, con_list = _con(width=90, color=False)
            with (
                patch("apt_pac.commands.get_config", return_value=mock_cfg),
                patch("apt_pac.commands.console", con_list),
            ):
                commands.execute_command("pacdiff", ["--list", str(root)])
            self.assertIn("[pacnew]", buf_list.getvalue())
            self.assertIn(str(pnew), buf_list.getvalue())

            buf_diff, con_diff = _con(width=90, color=False)
            with (
                patch("apt_pac.commands.get_config", return_value=mock_cfg),
                patch("apt_pac.commands.console", con_diff),
            ):
                commands.execute_command("config-diff", ["--diff", str(root)])
            self.assertIn("-a=1", buf_diff.getvalue())
            self.assertIn("+a=2", buf_diff.getvalue())

    def test_pacnew_error_and_privilege_branches(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p_orig_file = root / "x.conf.pacorig"
            p_orig_file.write_text("orig\n", encoding="utf-8")
            missing = root / "does-not-exist"
            found = pacnew.find_system_pacfiles([p_orig_file, missing])
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0].kind, "pacorig")

            # _is_writable_target as root and non-existent target
            with patch("os.geteuid", return_value=0):
                self.assertTrue(pacnew._is_writable_target(p_orig_file))
            with patch("os.geteuid", return_value=1000), patch("os.access", return_value=True):
                self.assertTrue(pacnew._is_writable_target(missing))

            # _read_text_lines PermissionError as root, non-root cat ok/fail/exc, OSError
            with patch.object(Path, "read_bytes", side_effect=PermissionError("no")):
                with patch("os.geteuid", return_value=0):
                    self.assertEqual(pacnew._read_text_lines(p_orig_file), (None, "unreadable"))
                with patch("os.geteuid", return_value=1000), patch(
                    "apt_pac.pacnew.aur.get_privilege_command", side_effect=lambda u, c: ["sudo", *c]
                ):
                    with patch(
                        "apt_pac.pacnew.subprocess.run",
                        return_value=MagicMock(returncode=0, stdout=b"secret\n"),
                    ):
                        self.assertEqual(pacnew._read_text_lines(p_orig_file), (["secret\n"], None))
                    with patch(
                        "apt_pac.pacnew.subprocess.run",
                        return_value=MagicMock(returncode=1, stdout=b""),
                    ):
                        self.assertEqual(pacnew._read_text_lines(p_orig_file), (None, "unreadable"))
                    with patch(
                        "apt_pac.pacnew.subprocess.run",
                        side_effect=RuntimeError("boom"),
                    ):
                        self.assertEqual(pacnew._read_text_lines(p_orig_file), (None, "unreadable"))

            with patch.object(Path, "read_bytes", side_effect=OSError("io")):
                self.assertEqual(pacnew._read_text_lines(p_orig_file), (None, "unreadable"))

            # _move_file / _remove_file privilege escalation & OSError
            dst = root / "x.conf"
            with patch("apt_pac.pacnew._is_writable_target", return_value=False), patch(
                "apt_pac.pacnew.aur.get_privilege_command", side_effect=lambda u, c: ["sudo", *c]
            ), patch("apt_pac.pacnew.subprocess.run", return_value=MagicMock(returncode=0)):
                self.assertTrue(pacnew._move_file(p_orig_file, dst))
                self.assertTrue(pacnew._remove_file(p_orig_file))

            with patch("apt_pac.pacnew._is_writable_target", return_value=True):
                with patch("apt_pac.pacnew.shutil.move", side_effect=OSError("mv fail")):
                    self.assertFalse(pacnew._move_file(p_orig_file, dst))
                with patch.object(Path, "unlink", side_effect=OSError("rm fail")):
                    self.assertFalse(pacnew._remove_file(p_orig_file))

            # _open_editor empty list and privilege escalation
            with patch("apt_pac.pacnew.subprocess.run") as mock_run:
                pacnew._open_editor([missing])
                mock_run.assert_not_called()

            with patch("apt_pac.pacnew._is_writable_target", return_value=False), patch(
                "apt_pac.pacnew.aur.get_privilege_command", side_effect=lambda u, c: ["sudo", *c]
            ), patch("apt_pac.pacnew.get_config") as mock_cfg, patch(
                "apt_pac.pacnew.subprocess.run"
            ) as mock_run:
                mock_cfg.return_value.get.return_value = "vi"
                pacnew._open_editor([p_orig_file])
                mock_run.assert_called_once_with(["sudo", "vi", str(p_orig_file)], check=False)

            # generate_unified_diff & print_colored_diff error branches
            missing_pac = pacnew.PacConfigChange(original=dst, pacfile=missing, kind="pacnew")
            self.assertEqual(pacnew.generate_unified_diff(missing_pac), (None, "unreadable"))
            buf_u, con_u = _con()
            self.assertFalse(pacnew.print_colored_diff(missing_pac, target_console=con_u))

            missing_orig_pacnew = pacnew.PacConfigChange(
                original=root / "gone.conf", pacfile=p_orig_file, kind="pacnew"
            )
            self.assertEqual(pacnew.generate_unified_diff(missing_orig_pacnew), (None, "unreadable"))

            # Missing original pacsave: binary, unreadable, truncated
            psave = root / "gone.conf.pacsave"
            psave.write_bytes(b"\x00bin")
            ch_save = pacnew.PacConfigChange(original=root / "gone.conf", pacfile=psave, kind="pacsave")
            self.assertFalse(pacnew.print_colored_diff(ch_save, target_console=con_u))

            psave.write_text("l1\nl2\nl3\nl4\n", encoding="utf-8")
            buf_t, con_t = _con()
            self.assertTrue(pacnew.print_colored_diff(ch_save, max_lines=2, target_console=con_t))
            self.assertIn("2 more lines", buf_t.getvalue())

            with patch("apt_pac.pacnew._read_text_lines", return_value=(None, "unreadable")):
                self.assertFalse(pacnew.print_colored_diff(ch_save, target_console=con_u))

            # generate_unified_diff unreadable old/new
            dst.write_text("a\n", encoding="utf-8")
            ch_both = pacnew.PacConfigChange(original=dst, pacfile=psave, kind="pacsave")
            with patch("apt_pac.pacnew._read_text_lines", return_value=(None, "unreadable")):
                self.assertEqual(pacnew.generate_unified_diff(ch_both), (None, "unreadable"))
            with patch(
                "apt_pac.pacnew._read_text_lines",
                side_effect=[(["a\n"], None), (None, "binary")],
            ):
                self.assertEqual(pacnew.generate_unified_diff(ch_both), (None, "binary"))

            # prompt_conffile_action move/remove failures + invalid retry + handle_pacnew_changes skip
            pnew = root / "x.conf.pacnew"
            pnew.write_text("b\n", encoding="utf-8")
            ch_new = pacnew.PacConfigChange(original=dst, pacfile=pnew, kind="pacnew")
            with patch.object(con_u, "input", side_effect=["?", "y"]), patch(
                "apt_pac.pacnew._move_file", return_value=False
            ):
                self.assertEqual(pacnew.prompt_conffile_action(ch_new, target_console=con_u), "kept")
            with patch.object(con_u, "input", return_value="r"), patch(
                "apt_pac.pacnew._remove_file", return_value=False
            ):
                self.assertEqual(pacnew.prompt_conffile_action(ch_new, target_console=con_u), "kept")
            with patch.object(con_u, "input", return_value="y"), patch(
                "apt_pac.pacnew._move_file", return_value=False
            ):
                self.assertEqual(pacnew.prompt_conffile_action(ch_save, target_console=con_u), "kept")
            with patch.object(con_u, "input", return_value="y"), patch(
                "apt_pac.pacnew._remove_file", return_value=False
            ):
                self.assertEqual(pacnew.prompt_conffile_action(ch_both, target_console=con_u), "kept")
            with patch.object(con_u, "input", return_value="r"), patch(
                "apt_pac.pacnew._move_file", return_value=False
            ):
                self.assertEqual(pacnew.prompt_conffile_action(ch_both, target_console=con_u), "kept")

            self.assertEqual(pacnew.handle_pacnew_changes([missing_pac], target_console=con_u), [])
            self.assertIsNone(pacnew._kind_from_path(root / "plain.conf"))


if __name__ == "__main__":
    unittest.main()
