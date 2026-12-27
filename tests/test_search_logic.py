import os
import sys
import unittest
from unittest.mock import MagicMock, patch

# Add src to path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

import apt_pac.aur as aur
import apt_pac.commands as commands


class TestSearchLogic(unittest.TestCase):
    @patch("urllib.request.urlopen")
    def test_aur_rpc_rejects_short_search_without_request(self, mock_urlopen):
        self.assertEqual(aur.search_aur("a"), [])
        mock_urlopen.assert_not_called()

    @patch("apt_pac.aur._set_cached")
    @patch("apt_pac.aur._get_cached", return_value=None)
    @patch("urllib.request.urlopen")
    def test_aur_search_by_field(
        self, mock_urlopen, mock_get_cached, mock_set_cached
    ):
        import json

        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.read.return_value = json.dumps(
            {
                "version": 5,
                "type": "search",
                "resultcount": 0,
                "results": [],
            }
        ).encode("utf-8")
        mock_response.__enter__.return_value = mock_response
        mock_urlopen.return_value = mock_response

        self.assertEqual(aur.search_aur("python", by="keywords"), [])
        request = mock_urlopen.call_args.args[0]
        self.assertIn("/rpc/v5/search/python?by=keywords", request.full_url)

    @patch("urllib.request.urlopen")
    def test_aur_suggestions(self, mock_urlopen):
        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.read.return_value = b'["yay", "yazi"]'
        mock_response.__enter__.return_value = mock_response
        mock_urlopen.return_value = mock_response

        self.assertEqual(aur.suggest_aur("ya"), ["yay", "yazi"])
        request = mock_urlopen.call_args.args[0]
        self.assertIn("/rpc/v5/suggest/ya", request.full_url)

    @patch("apt_pac.aur._set_cached")
    @patch("apt_pac.aur._get_cached", return_value=None)
    @patch("urllib.request.urlopen")
    def test_aur_info_uses_canonical_v5_query(
        self, mock_urlopen, mock_get_cached, mock_set_cached
    ):
        import json

        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.read.return_value = json.dumps(
            {
                "version": 5,
                "type": "multiinfo",
                "resultcount": 1,
                "results": [{"Name": "yay"}],
            }
        ).encode("utf-8")
        mock_response.__enter__.return_value = mock_response
        mock_urlopen.return_value = mock_response

        self.assertEqual(aur.get_aur_info(["yay"]), [{"Name": "yay"}])
        request = mock_urlopen.call_args.args[0]
        self.assertIn("/rpc/v5/info?", request.full_url)
        self.assertIn("arg%5B%5D=yay", request.full_url)
        self.assertNotIn("type=info", request.full_url)
        self.assertNotIn("v=5", request.full_url)

    @patch("apt_pac.aur._set_cached")
    @patch("apt_pac.aur._get_cached", return_value=None)
    @patch("urllib.request.urlopen")
    def test_aur_info_batches_large_requests(
        self, mock_urlopen, mock_get_cached, mock_set_cached
    ):
        import json

        def make_response(batch_number):
            mock_response = MagicMock()
            mock_response.status = 200
            mock_response.read.return_value = json.dumps(
                {
                    "version": 5,
                    "type": "multiinfo",
                    "resultcount": 1,
                    "results": [{"Name": f"batch-{batch_number}"}],
                }
            ).encode("utf-8")
            mock_response.__enter__.return_value = mock_response
            return mock_response

        mock_urlopen.side_effect = [make_response(1), make_response(2)]

        results = aur.get_aur_info([f"package-{i}" for i in range(201)])

        self.assertEqual(mock_urlopen.call_count, 2)
        self.assertEqual(results, [{"Name": "batch-1"}, {"Name": "batch-2"}])
        first_request = mock_urlopen.call_args_list[0].args[0]
        second_request = mock_urlopen.call_args_list[1].args[0]
        self.assertLessEqual(first_request.full_url.count("arg%5B%5D"), 200)
        self.assertLessEqual(second_request.full_url.count("arg%5B%5D"), 200)

    def test_aur_info_batches_respect_uri_limit(self):
        batches = aur._aur_info_batches(
            ["p" * 100] * 50
        )

        self.assertGreater(len(batches), 1)
        for batch in batches:
            params = [("arg[]", name) for name in batch]
            uri = f"{aur.AUR_RPC_URL}info?{aur.urllib.parse.urlencode(params)}"
            self.assertLessEqual(len(uri), aur.AUR_INFO_URI_LIMIT)

    @patch("apt_pac.aur._set_cached")
    @patch("apt_pac.aur._get_cached", return_value=None)
    @patch("urllib.request.urlopen")
    def test_aur_rpc_error_is_not_cached(
        self, mock_urlopen, mock_get_cached, mock_set_cached
    ):
        import json

        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.read.return_value = json.dumps(
            {
                "version": 5,
                "type": "error",
                "resultcount": 0,
                "results": [],
                "error": "Incorrect by field specified.",
            }
        ).encode("utf-8")
        mock_response.__enter__.return_value = mock_response
        mock_urlopen.return_value = mock_response

        self.assertEqual(aur.search_aur("ab"), [])
        self.assertEqual(aur._last_rpc_error, "Incorrect by field specified.")
        mock_set_cached.assert_not_called()

    @patch("apt_pac.aur._set_cached")
    @patch("apt_pac.aur._get_cached", return_value=None)
    @patch("urllib.request.urlopen")
    def test_aur_rpc_too_many_results(
        self, mock_urlopen, mock_get_cached, mock_set_cached
    ):
        import json

        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.read.return_value = json.dumps(
            {
                "version": 5,
                "type": "search",
                "resultcount": 5000,
                "results": [],
            }
        ).encode("utf-8")
        mock_response.__enter__.return_value = mock_response
        mock_urlopen.return_value = mock_response

        self.assertEqual(aur.search_aur("py"), [])
        self.assertEqual(
            aur._last_rpc_error,
            "AUR search returned too many results; refine your search.",
        )
        mock_set_cached.assert_not_called()

    @patch("apt_pac.aur._set_cached")
    @patch("apt_pac.aur._get_cached", return_value=None)
    @patch("urllib.request.urlopen")
    def test_aur_rpc_live(self, mock_urlopen, mock_get_cached, mock_set_cached):
        """Test AUR RPC search parsing offline with mocked response."""
        import json

        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.read.return_value = json.dumps(
            {
                "version": 5,
                "type": "search",
                "resultcount": 1,
                "results": [{"Name": "google-chrome", "Version": "133.0-1"}],
            }
        ).encode("utf-8")
        mock_response.__enter__.return_value = mock_response
        mock_urlopen.return_value = mock_response

        results = aur.search_aur("google-chrome")
        found = any(p["Name"] == "google-chrome" for p in results)
        self.assertTrue(len(results) > 0)
        self.assertTrue(found)

    @patch("apt_pac.ui.console.print")
    @patch("apt_pac.commands.alpm_helper")
    def test_command_dispatch_official(self, mock_alpm, mock_print):
        """Test normal search (Official only)"""
        print("\nTesting Dispatch: --official...")

        # Mock alpm search
        mock_pkg = MagicMock()
        mock_pkg.name = "firefox"
        mock_pkg.version = "133.0-1"
        mock_pkg.desc = "Fast browser"
        mock_pkg.db.name = "extra"

        mock_alpm.search_packages.return_value = [mock_pkg]

        # Mock config object
        mock_config = MagicMock()
        mock_config.get.side_effect = (
            lambda section, option, default=None: "apt-pac"
            if option == "show_output"
            else default
        )

        with patch("apt_pac.commands.get_config", return_value=mock_config):
            commands.execute_command("search", ["firefox", "--official"])

        # Verify alpm_helper was called
        mock_alpm.search_packages.assert_called_with("firefox")
        print("  ALPM search called correctly.")

    @patch("apt_pac.aur.search_aur")
    @patch("subprocess.run")
    @patch("apt_pac.ui.console.print")
    def test_command_dispatch_aur(self, mock_print, mock_run, mock_aur_search):
        """Test AUR search flag"""
        print("\nTesting Dispatch: --aur...")

        mock_aur_search.return_value = [
            {"Name": "google-chrome", "Version": "1.0", "NumVotes": 100}
        ]

        # Mock pacman to do nothing (it shouldn't be called for search if scope is aur)
        # Wait, my logic calls pacman regardless of scope?
        # Checking implementation:
        # if scope in ["both", "official"]: call pacman
        # So if scope == "aur", pacman is NOT called for search.

        mock_config = MagicMock()
        mock_config.get.side_effect = (
            lambda section, option, default=None: "apt-pac"
            if option == "show_output"
            else default
        )

        with patch("apt_pac.commands.get_config", return_value=mock_config):
            commands.execute_command("search", ["google-chrome", "--aur"])

        # Verify AUR was called
        mock_aur_search.assert_called_with("google-chrome")
        print("  AUR search called correctly.")

        # Verify pacman was NOT called for search results
        # Note: subprocess might be called for other things? No.
        # Check call args of mock_run.
        # Actually execute_command builds 'pacman_cmd' at start.
        # But invocation of subprocess.run(pacman_cmd...) is inside `if scope in...`

        # Ensure 'pacman -Ss' was NOT run
        for call in mock_run.call_args_list:
            args = call[0][0]
            if "pacman" in args and "-Ss" in args:
                self.fail("Pacman -Ss should not be called in --aur mode")


if __name__ == "__main__":
    unittest.main()
