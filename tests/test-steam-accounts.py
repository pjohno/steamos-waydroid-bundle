#!/usr/bin/env python3
"""Exercise account selection without changing a real Steam installation."""
import importlib.util
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("shortcuts", Path(__file__).resolve().parents[1] / "extras/icon.py")
shortcuts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(shortcuts)


class AccountTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.root = self.home / ".local/share/Steam"
        (self.root / "config").mkdir(parents=True)
        self.login = self.root / "config/loginusers.vdf"
        self.login.write_text('"users" { "76561197995170640" { "PersonaName" "My account" "MostRecent" "0" } '
                              '"76561199360471779" { "PersonaName" "Other account" "MostRecent" "1" } }')
        self.path = self.root / "userdata/34904912/config/shortcuts.vdf"
        self.path.parent.mkdir(parents=True)
        with self.path.open("wb") as fp:
            shortcuts.write_binary_vdf(fp, {"shortcuts": {"0": {
                "AppName": "Waydroid Test", "Exe": "Android_Waydroid_Test_Cage.sh"}}})

    def test_account_isolation_and_alternate_root(self):
        self.assertEqual(shortcuts.steam_accounts(self.home), {
            "34904912": "My account", "1400206051": "Other account"})
        selected = shortcuts.account_shortcuts_path(self.home, "34904912")
        self.assertEqual(selected, self.path)
        self.assertEqual(len(shortcuts.matching_shortcuts(selected, "waydroid-test")), 1)
        other = shortcuts.account_shortcuts_path(self.home, "1400206051")
        self.assertEqual(shortcuts.matching_shortcuts(other, "waydroid-test"), [])

    def test_chooser(self):
        with patch.object(shortcuts.subprocess, "run", side_effect=[
            subprocess.CompletedProcess([], 0, "34904912\n"),
        ]) as run:
            self.assertEqual(shortcuts.select_steam_account(self.home), "34904912")
            chooser = run.call_args_list[0].args[0]
            self.assertIn("My account", chooser)
            self.assertEqual(chooser[chooser.index("1400206051") - 1], "TRUE")
            self.assertEqual(run.call_count, 1)

    def test_cancel_or_invalid_selection(self):
        for status, output in [(1, ""), (0, ""), (0, "123")]:
            with patch.object(shortcuts.subprocess, "run", return_value=
                              subprocess.CompletedProcess([], status, output)):
                with self.assertRaises(ValueError):
                    shortcuts.select_steam_account(self.home)
    def test_single_account_without_prompt(self):
        self.login.unlink()
        with patch.object(shortcuts.subprocess, "run") as run:
            self.assertEqual(shortcuts.select_steam_account(self.home), "34904912")
            run.assert_not_called()

    def test_symlink_roots_deduplicated(self):
        (self.home / ".steam").mkdir()
        (self.home / ".steam/root").symlink_to(self.root, target_is_directory=True)
        self.assertEqual(len(shortcuts.steam_roots(self.home)), 1)

    def test_invalid_id(self):
        for value in ("../34904912", "0", "4294967296", "-1"):
            with self.assertRaises(ValueError):
                shortcuts.account_shortcuts_path(self.home, value)


class OfflineTests(unittest.TestCase):
    def setUp(self):
        AccountTests.setUp(self)
        self.artwork = Path(__file__).resolve().parents[1] / "extras/icons"
        self.main = self.home / "Android_Waydroid"
        self.main.mkdir()
        (self.main / "waydroid.img").touch()
        (self.main / "Android_Waydroid_Cage.sh").touch()
        self.original_is_file = Path.is_file
        original = self.original_is_file
        self.file_patch = patch.object(Path, "is_file", lambda path:
                                       str(path) == "/usr/bin/steamos-nested-desktop" or original(path))
        self.file_patch.start()
        self.addCleanup(self.file_patch.stop)
        self.running = patch.object(shortcuts, "steam_running", return_value=False).start()
        self.addCleanup(patch.stopall)

    def test_idempotent_creation_preserves_entries_and_account(self):
        before = self.path.read_bytes()
        other = shortcuts.account_shortcuts_path(self.home, "1400206051")
        shortcuts.install_offline_shortcuts(self.home, self.path, self.artwork)
        _, entries = shortcuts.load_shortcuts(self.path)
        self.assertEqual(len(entries), 3)
        self.assertEqual(self.path.with_suffix(".vdf.waydroid-backup").read_bytes(), before)
        for target in ("waydroid", "nested-desktop"):
            matches = shortcuts.matching_shortcuts(self.path, target)
            self.assertEqual(len(matches), 1)
            self.assertTrue(Path(shortcuts.field(matches[0], "icon")).is_file())
            self.assertGreaterEqual(shortcuts.shortcut_app_id(matches[0]), 2**31)
        shortcuts.install_offline_shortcuts(self.home, self.path, self.artwork)
        self.assertEqual(len(shortcuts.load_shortcuts(self.path)[1]), 3)
        self.assertFalse(other.exists())

    def test_missing_database_created(self):
        self.path.unlink()
        shortcuts.install_offline_shortcuts(self.home, self.path, self.artwork)
        self.assertEqual(len(shortcuts.load_shortcuts(self.path)[1]), 2)

    def test_running_steam_blocks_all_writes(self):
        before = self.path.read_bytes()
        self.running.return_value = True
        with self.assertRaises(ValueError):
            shortcuts.install_offline_shortcuts(self.home, self.path, self.artwork)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse((self.path.parent / "grid").exists())

    def test_restart_before_database_replace(self):
        before = self.path.read_bytes()
        self.running.return_value = True
        with self.assertRaises(ValueError):
            shortcuts.write_shortcuts(self.path, {"shortcuts": {}}, [], require_steam_stopped=True)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse(any(path.name.startswith("tmp") for path in self.path.parent.iterdir()))

    def test_corrupt_database_not_overwritten(self):
        self.path.write_bytes(b"\xffbroken")
        with self.assertRaises(ValueError):
            shortcuts.install_offline_shortcuts(self.home, self.path, self.artwork)
        self.assertEqual(self.path.read_bytes(), b"\xffbroken")

    def test_shutdown_prompt_single_account(self):
        self.login.unlink()
        with patch.object(shortcuts.subprocess, "run", return_value=
                          subprocess.CompletedProcess([], 0)) as run:
            self.assertEqual(shortcuts.setup_offline_shortcuts(self.home, self.artwork), 0)
            self.assertIn("Exit Steam to set up shortcuts", run.call_args_list[0].args[0])

    def test_steam_left_running_shows_warning(self):
        self.login.unlink()
        self.running.return_value = True
        before = self.path.read_bytes()
        with patch.object(shortcuts.subprocess, "run", return_value=
                          subprocess.CompletedProcess([], 0)) as run:
            self.assertEqual(shortcuts.setup_offline_shortcuts(self.home, self.artwork), 1)
            self.assertIn("--warning", run.call_args_list[-1].args[0])
        self.assertEqual(self.path.read_bytes(), before)

    def test_skip_shutdown_prompt(self):
        self.login.unlink()
        before = self.path.read_bytes()
        with patch.object(shortcuts.subprocess, "run", return_value=
                          subprocess.CompletedProcess([], 1)):
            self.assertEqual(shortcuts.setup_offline_shortcuts(self.home, self.artwork), 0)
        self.assertEqual(self.path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
