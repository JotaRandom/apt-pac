import io
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from rich.console import Console

from apt_pac import commands


class TestProgressBar(unittest.TestCase):
    def setUp(self):
        # Capture console output to verify rendering if needed
        self.console = Console(file=io.StringIO(), force_terminal=True, width=100)
        # Patch the global console in commands to use our captured console
        self.console_patcher = patch("apt_pac.commands.console", self.console)
        self.console_patcher.start()

    def tearDown(self):
        self.console_patcher.stop()

    @patch("subprocess.run")
    @patch("subprocess.Popen")
    def test_run_pacman_progress_bar_candy(self, mock_popen, mock_run):
        # Simulate pacman output with multiple downloads
        simulated_stdout = [
            "( 1/2) downloading package1-1.0-1-x86_64.pkg.tar.zst...",
            "( 2/2) downloading package2-2.0-1-x86_64.pkg.tar.zst...",
            "checking keyring...",
            "checking package integrity...",
            "loading package files...",
            "checking for file conflicts...",
            "( 1/2) checking available disk space...",
            "( 1/2) installing package1...",
            "( 2/2) installing package2...",
        ]

        # Setup mock process for Popen (the main pacman command)
        process = MagicMock()
        process.stdout.readline.side_effect = simulated_stdout + [""]
        process.poll.return_value = 0
        process.returncode = 0
        mock_popen.return_value = process

        # Setup mock run for sync call (just ensure it succeeds)
        mock_run.return_value.returncode = 0

        # Mock Progress to verify tasks are added/updated
        with patch("apt_pac.commands.Progress") as MockProgress:
            mock_progress_instance = MockProgress.return_value
            mock_progress_instance.__enter__.return_value = mock_progress_instance
            mock_progress_instance.add_task.return_value = 1  # Task ID

            # Call the function
            success = commands.run_pacman_with_apt_output(
                ["pacman", "-S", "foo"], total_pkgs=2
            )

            self.assertTrue(success)

            # Verify Progress initialized with correct columns and expand=True
            # TextColumn(desc), TotalCountColumn, CandyBarColumn, TextColumn(pct)
            args, kwargs = MockProgress.call_args
            self.assertTrue(len(args) >= 4)
            self.assertTrue(kwargs.get("expand"))

            # Verify add_task called with total=2
            mock_progress_instance.add_task.assert_called_with(
                description="Processing", total=2
            )

            # Verify updates happened
            calls = mock_progress_instance.update.call_args_list

            # Should see "Downloading package1"
            desc_updates = [c for c in calls if "description" in c.kwargs]
            has_download = any(
                "Downloading package1" in c.kwargs["description"] for c in desc_updates
            )
            self.assertTrue(
                has_download, "Did not find update for Downloading package1"
            )

            # Should see "Installing package1"
            has_install = any(
                "Installing package1" in c.kwargs["description"] for c in desc_updates
            )
            self.assertTrue(has_install, "Did not find update for Installing package1")

    @patch("subprocess.run")
    @patch("subprocess.Popen")
    def test_run_pacman_progress_bar_ansi(self, mock_popen, mock_run):
        """Test parsing of ANSI-colored output."""
        # Simulate colored output
        # "\x1b[1mcore\x1b[0m downloading..."
        # "\x1b[1mmultilib.db\x1b[0m downloading..."
        simulated_stdout = [
            ":: Syncing databases...",
            "\x1b[1mcore\x1b[0m downloading...",
            "\x1b[1mmultilib.db\x1b[0m downloading...",
            "",
        ]

        process = MagicMock()
        process.stdout.readline.side_effect = simulated_stdout + [""]
        process.poll.return_value = 0
        process.returncode = 0
        mock_popen.return_value = process

        with patch("apt_pac.commands.Progress") as MockProgress:
            mock_progress_instance = MockProgress.return_value
            mock_progress_instance.__enter__.return_value = mock_progress_instance
            mock_progress_instance.add_task.return_value = 1

            commands.run_pacman_with_apt_output(["pacman", "-Fy"], total_pkgs=None)

            calls = mock_progress_instance.update.call_args_list
            desc_updates = [c.kwargs.get("description", "") for c in calls]

            # Should match "Downloading core" (case insensitive match on core/Downloading)
            # The code uppercases "Downloading" but preserves package name case from parts?
            # parts = line_clean.split(). "core"
            # desc = "Downloading core"

            # Check for core
            has_core = any("Downloading core" in d for d in desc_updates)
            self.assertTrue(
                has_core,
                f"Failed to parse 'core downloading...'. Updates: {desc_updates}",
            )

            # Check for multilib.db
            has_multi = any("Downloading multilib.db" in d for d in desc_updates)
            self.assertTrue(
                has_multi,
                f"Failed to parse 'multilib.db downloading...'. Updates: {desc_updates}",
            )

    def test_progress_bar_fits_terminal_width_and_explicit_bar_width(self):
        from rich.cells import cell_len
        from rich.progress import Progress, TextColumn
        from rich.table import Column

        for w in (40, 60, 80, 100, 120):
            buf = io.StringIO()
            con = Console(
                file=buf,
                width=w,
                height=24,
                force_terminal=True,
                color_system=None,
            )
            desc_min = min(18, max(8, w // 4))
            desc_max = max(12, min(32, w // 3))
            cols = (
                TextColumn(
                    "[bold blue]{task.description}",
                    table_column=Column(
                        no_wrap=True,
                        min_width=desc_min,
                        max_width=desc_max,
                        overflow="ellipsis",
                    ),
                ),
                commands.TotalCountColumn(),
                commands.CandyBarColumn(bar_width=None),
                TextColumn(
                    "[white]{task.percentage:>3.0f}%",
                    table_column=Column(no_wrap=True, min_width=4),
                ),
            )
            prog = Progress(*cols, console=con, transient=True, expand=True)
            tid = prog.add_task(
                "Downloading linux-firmware-20260101.pkg.tar.zst 45%", total=10
            )
            prog.update(tid, completed=3)
            table = prog.make_tasks_table(prog.tasks)
            lines = con.render_lines(table, con.options, pad=False)
            self.assertEqual(len(lines), 1)
            txt = "".join(seg.text for seg in lines[0])
            self.assertLessEqual(cell_len(txt), w)
            self.assertIn("[3/10]", txt)
            self.assertIn("]", txt)
            self.assertIn("30%", txt)

        # Explicit bar_width honored and clamped to max_width when narrower
        col = commands.CandyBarColumn(bar_width=20)
        task = MagicMock()
        task.completed = 5
        task.total = 10
        task.get_time.return_value = 0.0
        bar = col.render(task)
        self.assertEqual(bar.width, 20)

        con_w = Console(file=io.StringIO(), width=80, height=24, force_terminal=True, color_system=None)
        opts_wide = MagicMock()
        opts_wide.max_width = 50
        m_wide = bar.__rich_measure__(con_w, opts_wide)
        self.assertEqual((m_wide.minimum, m_wide.maximum), (20, 20))
        rendered_wide = list(bar.__rich_console__(con_w, opts_wide))[0].plain
        self.assertEqual(cell_len(rendered_wide), 20)

        opts_narrow = MagicMock()
        opts_narrow.max_width = 10
        m_narrow = bar.__rich_measure__(con_w, opts_narrow)
        self.assertEqual((m_narrow.minimum, m_narrow.maximum), (10, 10))
        rendered_narrow = list(bar.__rich_console__(con_w, opts_narrow))[0].plain
        self.assertEqual(cell_len(rendered_narrow), 10)


if __name__ == "__main__":
    unittest.main()
