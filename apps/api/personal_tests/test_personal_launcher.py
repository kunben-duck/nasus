"""Frozen desktop and source builds should use the same Playwright install."""
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from apps.api.app.personal.launcher import _browser_cache


class BrowserCacheTests(TestCase):
    def cache(self, platform, home, *, frozen=True, override=None):
        with (patch.dict(os.environ, LOCALAPPDATA=str(home / "本地 数据")),
              patch.object(sys, "platform", platform),
              patch.object(sys, "frozen", frozen, create=True),
              patch.object(Path, "home", return_value=home)):
            os.environ.pop("PLAYWRIGHT_BROWSERS_PATH", None)
            if override is not None:
                os.environ["PLAYWRIGHT_BROWSERS_PATH"] = override
            _browser_cache()
            return os.environ.get("PLAYWRIGHT_BROWSERS_PATH")

    def test_windows_user_cache(self):
        with TemporaryDirectory() as directory:
            home = Path(directory)
            self.assertEqual(self.cache("win32", home), str(home / "本地 数据" / "ms-playwright"))

    def test_macos_user_cache(self):
        with TemporaryDirectory() as directory:
            home = Path(directory)
            self.assertEqual(self.cache("darwin", home), str(home / "Library" / "Caches" / "ms-playwright"))

    def test_keep_explicit_configuration_and_source_defaults(self):
        with TemporaryDirectory() as directory:
            home = Path(directory)
            self.assertEqual(self.cache("win32", home, override="0"), "0")
            self.assertIsNone(self.cache("win32", home, frozen=False))
