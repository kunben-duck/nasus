"""Find local desktop browsers without starting a driver, shell or browser."""
from __future__ import annotations

import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import subprocess
import sys


_WINDOWS = {"chrome.exe": "Google Chrome", "msedge.exe": "Microsoft Edge", "chromium.exe": "Chromium"}
_MAC = ("Google Chrome", "Microsoft Edge", "Chromium", "Google Chrome for Testing")
_LINUX = {
    "google-chrome": "Google Chrome", "google-chrome-stable": "Google Chrome", "chrome": "Google Chrome",
    "microsoft-edge": "Microsoft Edge", "microsoft-edge-stable": "Microsoft Edge", "msedge": "Microsoft Edge",
    "chromium": "Chromium", "chromium-browser": "Chromium",
}


def _name(path):
    if sys.platform == "win32":
        item = PureWindowsPath(path)
        if item.name.lower() == "chrome.exe" and any(p.lower() == "chromium" for p in item.parts):
            return "Chromium"
        return _WINDOWS.get(item.name.lower())
    name = Path(path).name
    if sys.platform == "darwin":
        return name if name in _MAC else None
    return _LINUX.get(name)


def _check_local(path):
    if (not path or path.startswith(("//", "\\")) or any(ord(c) < 32 for c in path)
            or '"' in path or "://" in path or re.search(r"\s+--?\S", path)):
        raise ValueError("invalid_path")
    if sys.platform == "win32":
        # Reject UNC, device names, alternate streams and mapped network drives
        # before asking the filesystem about a user-supplied executable.
        p = PureWindowsPath(path)
        if (not p.is_absolute() or not re.fullmatch("[a-zA-Z]:", p.drive) or ":" in path[2:]
                or any(PureWindowsPath(part).is_reserved() for part in p.parts[1:])):
            raise ValueError("invalid_path")
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(p.anchor) == 4:
            raise ValueError("invalid_path")
    elif not path.startswith("/") or path.startswith(("/dev/", "/proc/", "/sys/")):
        raise ValueError("invalid_path")


def _program(path):
    """Reject data files and renamed scripts. Linux packages also ship system launchers."""
    with path.open("rb") as stream:
        magic = stream.read(4)
        if sys.platform == "win32":
            if magic[:2] != b"MZ":
                return False
            stream.seek(60)
            stream.seek(int.from_bytes(stream.read(4), "little"))
            return stream.read(4) == b"PE\0\0"
        if sys.platform == "darwin":
            return magic.hex() in {"cffaedfe", "feedfacf", "cafebabe", "cafebabf"}
        return magic == b"\x7fELF" or (
            magic.startswith(b"#!") and (path.stat().st_uid == 0 or not os.access(path, os.W_OK))
            and str(path.parent) in {"/usr/bin", "/usr/local/bin", "/opt/google/chrome", "/opt/microsoft/msedge"}
        )


def _validate(path: str, *, override=False) -> str:
    _check_local(path)
    item = Path(path)
    if sys.platform == "darwin" and item.suffix.lower() == ".app":
        item = item / "Contents" / "MacOS" / item.stem
    if not override and not _name(item):
        raise ValueError("unsupported_browser")
    try:
        target = item.resolve(strict=True)
        _check_local(str(target))
        if not stat.S_ISREG(target.stat().st_mode):
            raise ValueError("not_found")
        if not os.access(target, os.X_OK):
            raise ValueError("permission_denied")
        if not override and (not _name(target) or not _program(target)):
            raise ValueError("unsupported_browser")
    except PermissionError:
        raise ValueError("permission_denied") from None
    except (OSError, RuntimeError):
        raise ValueError("not_found") from None
    return str(item)


def validate(path: str) -> str:
    """Validate a selected executable, never a command line. Errors contain no path."""
    return _validate(path)


def validate_override(path: str) -> str:
    """The launcher's own environment may name a custom Chromium build."""
    return _validate(path, override=True)


def _app_paths():
    import winreg
    for product in _WINDOWS:
        key = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{product}"
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                try:
                    with winreg.OpenKey(hive, key, 0, winreg.KEY_READ | view) as entry:
                        value, kind = winreg.QueryValueEx(entry, "")
                        if kind in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
                            yield os.path.expandvars(value.strip().strip('"'))
                except OSError:
                    continue


def _installed():
    if sys.platform == "win32":
        for name, filename in (("Google/Chrome", "chrome.exe"), ("Microsoft/Edge", "msedge.exe"),
                               ("Chromium", "chrome.exe")):
            for var in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "LOCALAPPDATA"):
                if root := os.environ.get(var):
                    yield str(PureWindowsPath(root, name, "Application", filename))
        yield from _app_paths()
    elif sys.platform == "darwin":
        for app in _MAC:
            for root in (Path("/Applications"), Path.home() / "Applications"):
                yield str(root / (app + ".app") / "Contents" / "MacOS" / app)
    else:
        for name in _LINUX:
            for root in ("/usr/bin", "/usr/local/bin"):
                yield str(Path(root, name))


def _cached_chromium():
    """Read only the bundled driver's revision. Never guess based on cache age."""
    try:
        import playwright
        driver = Path(playwright.__file__).parent / "driver" / "package"
        data = json.loads((driver / "browsers.json").read_text(encoding="utf-8"))
        revision = next(b["revision"] for b in data["browsers"] if b["name"] == "chromium")
        if not str(revision).isdigit():
            return ""
        if sys.platform == "win32":
            base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
            relative = "chrome-win64/chrome.exe"
        elif sys.platform == "darwin":
            base = Path.home() / "Library" / "Caches"
            arch = "arm64" if os.uname().machine == "arm64" else "x64"
            relative = f"chrome-mac-{arch}/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
        else:
            base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
            relative = "chrome-linux/chrome" if os.uname().machine == "aarch64" else "chrome-linux64/chrome"
        cache = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
        root = Path(cache) if cache else base / "ms-playwright"
        if cache == "0":
            root = driver / ".local-browsers"
        if not root.is_absolute():
            root = Path(os.environ.get("INIT_CWD") or os.getcwd()) / root
        return str(root / f"chromium-{revision}" / relative)
    except (ImportError, ValueError, KeyError, OSError, StopIteration, TypeError, RuntimeError):
        return ""


def discover(manual: str = "", override: str = "", playwright_path: str = "") -> list[dict]:
    """Configured paths stay visible after removal. Never list stale cache entries."""
    rows, seen = [], set()

    def add(path, source):
        if not path:
            return
        try:
            path = validate_override(path) if source == "environment" else validate(path)
            key = os.path.normcase(os.path.realpath(path))
            available = True
        except ValueError:
            if source not in ("manual", "environment"):
                return
            key = os.path.normcase(path)
            available = False
        if key not in seen:
            seen.add(key)
            name = "Playwright Chromium" if source == "playwright" else _name(path) or "Chromium"
            rows.append(dict(name=name, path=path, source=source, available=available))

    add(manual, "manual")
    add(override, "environment")
    add(playwright_path or _cached_chromium(), "playwright")
    for path in _installed():
        add(path, "system")
    return rows


def choose() -> str:
    """Open a native picker; the result still needs validation before use."""
    try:
        if sys.platform == "darwin":
            script = '''try
                return POSIX path of (choose file with prompt "选择测试浏览器" of type {"com.apple.application-bundle", "public.unix-executable"})
            on error number -128
                return ""
            end try'''
            result = subprocess.run(["/usr/bin/osascript", "-e", script], capture_output=True, text=True,
                                    timeout=180, check=True)
            return result.stdout.strip()
        from tkinter import Tk, filedialog
        root = Tk()
        try:
            root.withdraw()
            pattern = "*.exe" if sys.platform == "win32" else "*"
            return filedialog.askopenfilename(parent=root, title="选择测试浏览器",
                                              filetypes=[("Chrome / Edge / Chromium", pattern)]) or ""
        finally:
            root.destroy()
    except Exception:
        raise RuntimeError("picker_unavailable") from None
