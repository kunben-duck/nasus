"""Local-only executable detection and native picker behavior."""
import ctypes
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from apps.api.app.personal import browser_discovery as browsers


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())) / "测试 - 目录"
        self.home.mkdir()
        self.name = {"win32": "chrome.exe", "darwin": "Google Chrome"}.get(sys.platform, "chromium")

    def executable(self, path):
        # Header fixtures only; nothing in these tests starts a browser or driver.
        path.parent.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            path.write_bytes(b"MZ" + bytes(58) + b"\x40\0\0\0PE\0\0")
        elif sys.platform == "darwin":
            path.write_bytes(bytes.fromhex("cffaedfe"))
        else:
            path.write_bytes(b"\x7fELF")
        path.chmod(0o755)
        return str(path)

    def test_source_priority_no_duplicate_entries_and_no_subprocesses(self):
        manual, override, cached, system = (self.executable(self.home / label / self.name)
                                            for label in ("选定", "环境", "缓存", "系统"))
        with (patch.object(browsers, "_installed", return_value=[manual, override, cached, system, system]),
              patch.object(browsers, "_cached_chromium", side_effect=AssertionError),
              patch("subprocess.Popen", side_effect=AssertionError)):
            rows = browsers.discover(manual, override, cached)
        self.assertEqual([r["path"] for r in rows], [manual, override, cached, system])
        self.assertEqual([r["source"] for r in rows], ["manual", "environment", "playwright", "system"])
        self.assertTrue(all(r["name"] and r["available"] for r in rows))

    def test_broken_configuration_visible_without_listing_uninstalled_browsers(self):
        manual, override, cache = (str(self.home / label / self.name) for label in ("m", "e", "p"))
        with patch.object(browsers, "_installed", return_value=[cache]):
            rows = browsers.discover(manual, override, cache)
        self.assertEqual([(r["source"], r["available"]) for r in rows], [("manual", False), ("environment", False)])

    def test_current_driver_revision_only_even_with_multiple_cached_downloads(self):
        driver = self.home / "driver" / "package"
        driver.mkdir(parents=True)
        (driver / "browsers.json").write_text(json.dumps(
            {"browsers": [{"name": "chromium", "revision": "2020"}]}), encoding="utf-8")
        fake = SimpleNamespace(__file__=str(self.home / "__init__.py"))
        with (patch.dict(sys.modules, playwright=fake), patch.object(browsers, "_installed", return_value=[]),
              patch.dict(os.environ, PLAYWRIGHT_BROWSERS_PATH=str(self.home))):
            cached = Path(browsers._cached_chromium())
            self.assertEqual(cached.relative_to(self.home).parts[0], "chromium-2020")
            self.executable(Path(str(cached).replace("chromium-2020", "chromium-2000")))
            self.assertEqual(browsers.discover(), [])
            self.executable(cached)
            self.assertEqual(browsers.discover()[0]["path"], str(cached))
            os.environ["PLAYWRIGHT_BROWSERS_PATH"] = "0"
            self.assertTrue(Path(browsers._cached_chromium()).is_relative_to(driver / ".local-browsers"))

    def test_malformed_values_do_not_touch_the_filesystem(self):
        bad = ("", self.name, "//server/share/chrome.exe", r"\\server\share\chrome.exe",
               r"\\?\C:\tools\chrome.exe", r"\\.\pipe\chrome.exe", "https://invalid/chrome.exe",
               str(self.home / self.name) + " --flag", str(self.home / self.name) + "\x00")
        with patch.object(Path, "resolve", side_effect=AssertionError):
            for path in bad:
                with self.subTest(path=path), self.assertRaisesRegex(ValueError, "^invalid_path$"):
                    browsers.validate(path)

    def test_distinct_missing_access_and_invalid_program_errors(self):
        path = self.home / self.name
        with self.assertRaisesRegex(ValueError, "^not_found$"):
            browsers.validate(str(path))
        path.write_bytes(b"not a browser")
        path.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "^unsupported_browser$"):
            browsers.validate(str(path))
        with patch("os.access", return_value=False), self.assertRaisesRegex(ValueError, "^permission_denied$"):
            browsers.validate(str(path))
        other = self.executable(self.home / "unrelated.exe")
        with self.assertRaisesRegex(ValueError, "^unsupported_browser$"):
            browsers.validate(other)
        self.assertEqual(browsers.validate_override(other), other)

    @unittest.skipIf(sys.platform == "win32", "Symlinks require special Windows privileges")
    def test_symlink_is_not_permission_to_use_an_unrelated_application(self):
        link = self.home / self.name
        link.symlink_to(self.executable(self.home / "other"))
        with self.assertRaisesRegex(ValueError, "^unsupported_browser$"):
            browsers.validate(str(link))

    def test_windows_app_paths_and_both_install_locations(self):
        registry = MagicMock(REG_SZ=1, REG_EXPAND_SZ=2)
        registry.QueryValueEx.return_value = (r'"D:\Apps\Chrome\chrome.exe"', 1)
        env = {"ProgramFiles": r"C:\Program Files", "ProgramFiles(x86)": r"C:\Program Files (x86)",
               "LOCALAPPDATA": r"C:\AppData\Local"}
        with (patch.dict(sys.modules, winreg=registry), patch.object(sys, "platform", "win32"),
              patch.dict(os.environ, env)):
            paths = set(browsers._installed())
            self.assertIn(r"C:\Program Files\Google\Chrome\Application\chrome.exe", paths)
            self.assertIn(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", paths)
            self.assertIn(r"C:\AppData\Local\Chromium\Application\chrome.exe", paths)
            self.assertEqual(browsers._name(r"C:\AppData\Local\Chromium\Application\chrome.exe"), "Chromium")
            self.assertIn(r"D:\Apps\Chrome\chrome.exe", paths)
            registry.OpenKey.side_effect = PermissionError
            self.assertEqual(list(browsers._app_paths()), [])

    def test_windows_devices_streams_and_mapped_network_drives(self):
        with (patch.object(sys, "platform", "win32"), patch.object(ctypes, "windll", create=True) as dll,
              patch.object(Path, "resolve", side_effect=AssertionError)):
            dll.kernel32.GetDriveTypeW.return_value = 4
            for path in (r"C:\COM1\chrome.exe", r"C:\app:stream\msedge.exe", r"S:\chrome.exe"):
                with self.subTest(path=path), self.assertRaisesRegex(ValueError, "^invalid_path$"):
                    browsers.validate(path)
            dll.kernel32.GetDriveTypeW.assert_called_once_with("S:\\")

    def test_cancel_and_native_picker_failure_have_different_results(self):
        tk = MagicMock()
        with patch.object(sys, "platform", "win32"), patch.dict(sys.modules, tkinter=tk):
            tk.filedialog.askopenfilename.return_value = ""
            self.assertEqual(browsers.choose(), "")
            tk.Tk.return_value.destroy.assert_called_once()
            tk.filedialog.askopenfilename.side_effect = RuntimeError("private path")
            with self.assertRaisesRegex(RuntimeError, "^picker_unavailable$"):
                browsers.choose()
            self.assertEqual(tk.Tk.return_value.destroy.call_count, 2)

    def test_mac_picker_uses_no_tk_and_no_shell(self):
        with patch.object(sys, "platform", "darwin"), patch("subprocess.run") as run:
            run.return_value.stdout = "/Applications/Google Chrome.app/\n"
            self.assertEqual(browsers.choose(), "/Applications/Google Chrome.app/")
            self.assertEqual(run.call_args.args[0][0], "/usr/bin/osascript")
            self.assertFalse(run.call_args.kwargs.get("shell"))
