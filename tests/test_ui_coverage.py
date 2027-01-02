"""Coverage tests for uncovered branches in src/apt_pac/ui.py."""

import io
import os
import shutil
from unittest.mock import MagicMock, patch

from rich.color import ColorSystem
from rich.console import Console

from apt_pac import ui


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


class TestConsoleEnvAndHelpers:
    def test_is_linux_console_tty_and_encoding(self, monkeypatch):
        monkeypatch.setenv("TERM", "xterm-256color")
        with patch("os.ttyname", return_value="/dev/tty1"):
            assert ui.is_linux_console() is True

        with patch("os.ttyname", side_effect=OSError("no tty")):
            fake_con = MagicMock()
            fake_con.encoding = "ascii"
            assert ui.is_linux_console(fake_con) is True
            fake_con.encoding = "utf-8"
            assert ui.is_linux_console(fake_con) is False

    def test_get_terminal_width_fallback(self):
        bad_con = MagicMock()
        bad_con.size.width = 0
        with patch.object(
            shutil, "get_terminal_size", return_value=os.terminal_size((120, 40))
        ):
            assert ui.get_terminal_width(bad_con) == 120
        with patch.object(shutil, "get_terminal_size", side_effect=OSError("no")):
            assert ui.get_terminal_width(bad_con, default=80) == 80

    def test_set_force_colors_vt_and_normal(self):
        fake_con = MagicMock()
        fake_con._detect_color_system.return_value = ColorSystem.TRUECOLOR
        with patch.object(ui, "console", fake_con):
            with patch.object(ui, "is_linux_console", return_value=True):
                ui.set_force_colors(True)
                assert fake_con._color_system == ColorSystem.STANDARD
            with patch.object(ui, "is_linux_console", return_value=False):
                ui.set_force_colors(True)
                assert fake_con._color_system == ColorSystem.TRUECOLOR

    def test_markup_error_fallbacks(self):
        fake_con = MagicMock()

        def fail_markup(*args, **kwargs):
            if not kwargs.get("markup", True):
                return None
            raise ValueError("bad markup")

        fake_con.print.side_effect = fail_markup
        with patch.object(ui, "console", fake_con):
            ui.print_info("[unclosed")
            ui.print_error("[unclosed")
            ui.print_success("[unclosed")
            with ui.status("[unclosed"):
                pass
        assert fake_con.print.call_count == 8


class TestFormatters:
    def test_format_search_results_edge_cases(self):
        con, buf = _con()
        with patch.object(ui, "console", con):
            ui.format_search_results(
                "core/foo 1.0 (base) [installed]\n"
                "  desc 1\n"
                "malformed-header\n"
                "  desc 2\n"
                "orphan-trailing-line\n"
            )
        out = buf.getvalue()
        assert "foo/core" in out
        assert "installed" in out
        assert "malformed-header" in out

    def test_format_aur_search_results_empty_and_badges(self):
        con, buf = _con()
        with patch.object(ui, "console", con):
            ui.format_aur_search_results([])
            assert buf.getvalue() == ""
            ui.format_aur_search_results(
                [
                    {
                        "Name": "yay",
                        "Version": "12.0",
                        "Description": "",
                        "NumVotes": 100,
                        "OutOfDate": 1700000000,
                    }
                ],
                installed_pkgs={"yay"},
            )
        out = buf.getvalue()
        assert "installed" in out
        assert "Out of Date" in out

    def test_print_kv_fields_empty_narrow_and_indented(self):
        con, buf = _con(width=40)
        with patch.object(ui, "console", con):
            ui.print_kv_fields([])
            ui.print_kv_fields(
                [
                    ("Empty", ""),
                    ("Single", "val"),
                    ("Multi", ["a", "b"]),
                ],
                indent=2,
            )
        out = buf.getvalue()
        assert "Empty:" in out and "Single: val" in out and "a" in out and "b" in out

        con_wide, buf_wide = _con(width=100)
        with patch.object(ui, "console", con_wide):
            ui.print_kv_fields([("Key", "Value")], indent=2)
        assert "Key" in buf_wide.getvalue()

    def test_format_show_continuations_and_blocks(self):
        con, buf = _con()
        raw = (
            "Name            : pkg1\n"
            "Description     : line1\n"
            "                  line2\n"
            "                  \n"
            "Install Reason  : Explicitly installed\n"
            "\n"
            "Stray note line\n"
            "Name            : pkg2\n"
            "Install Reason  : Installed as a dependency\n"
        )
        with patch.object(ui, "console", con):
            ui.format_show(raw)
        out = buf.getvalue()
        assert "pkg1" in out and "line1 line2" in out
        assert "yes" in out and "no" in out
        assert "Stray note line" in out

    def test_format_aur_info_and_unix_date(self):
        assert ui._format_unix_date(None) is None
        assert ui._format_unix_date("not-a-timestamp") == "not-a-timestamp"

        con, buf = _con()
        with patch.object(ui, "console", con):
            ui.format_aur_info([])
            ui.format_aur_info(
                [
                    {
                        "Name": "p1",
                        "Version": "1.0",
                        "License": "MIT",
                        "Depends": ["glibc"],
                        "MakeDepends": ["cmake"],
                        "NumVotes": 1,
                        "Popularity": 1.234,
                    },
                    {
                        "Name": "p2",
                        "Version": "2.0",
                        "License": ["GPL", "MIT"],
                        "NumVotes": 2,
                        "Popularity": 0,
                    },
                ]
            )
        out = buf.getvalue()
        assert "p1" in out and "p2" in out and "1.23" in out

    def test_print_columnar_list_edge_cases(self):
        con, buf = _con(width=30)
        with patch.object(ui, "console", con):
            ui.print_columnar_list([])
            ui.print_columnar_list(["[unclosed-markup", "very-long-package-name-item"])
        assert "very-long-package-name-item" in buf.getvalue()

        con_wide, buf_wide = _con(width=80)
        with patch.object(ui, "console", con_wide):
            ui.print_columnar_list(["aa", "bb", "cc", "dd", "ee"])
        assert "ee" in buf_wide.getvalue()

        # Invalid closing markup triggers Text.from_markup exception fallback; 5 items at width=18 pads last row
        con_pad, buf_pad = _con(width=18)
        with patch.object(ui, "console", con_pad):
            ui.print_columnar_list(["[red]a[/blue]", "bb", "cc", "dd", "ee"], indent=0)
        assert "ee" in buf_pad.getvalue()
