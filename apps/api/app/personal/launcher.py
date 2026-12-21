"""Run the browser app and native tray in one process."""
from __future__ import annotations

import argparse
import os
import socket
import sqlite3
import sys
import time
import webbrowser
from contextlib import closing
from datetime import datetime
from pathlib import Path
from threading import Thread

import uvicorn
from filelock import FileLock, Timeout

from .api import create_app
from .storage import Workspace, default_home
from .workflow import SHUTDOWN_GRACE


def choose_folder():
    """Open the native picker from the tray, never from an arbitrary web request."""
    if sys.platform == "darwin":
        from AppKit import NSApplication, NSModalResponseOK, NSOpenPanel
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        panel = NSOpenPanel.openPanel()
        panel.setCanChooseDirectories_(True)
        panel.setCanChooseFiles_(False)
        panel.setPrompt_("备份至此处")
        if panel.runModal() == NSModalResponseOK:
            return Path(panel.URL().path())
    else:
        from tkinter import Tk, filedialog
        window = Tk()
        window.withdraw()
        try:
            folder = filedialog.askdirectory(parent=window, title="选择本机备份目录")
            return Path(folder) if folder else None
        finally:
            window.destroy()
    return None


def backup_database(workspace, directory):
    name = "Nasus-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    target = directory / (name + ".sqlite3")
    temporary = directory / (name + ".partial")
    temporary.touch(mode=0o600, exist_ok=False)
    try:
        with closing(workspace.connect()) as source, closing(sqlite3.connect(temporary)) as backup:
            source.backup(backup)
            if backup.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise sqlite3.DatabaseError("备份校验失败")
        temporary.rename(target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def portal() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "portal"
    return Path(__file__).resolve().parents[4] / "output" / "personal" / "portal"


def _browser_cache():
    if sys.platform == "win32":
        # The Playwright driver also validates HTTPS when testing an authenticated
        # application. Include trusted enterprise roots without disabling validation.
        os.environ.setdefault("NODE_USE_SYSTEM_CA", "1")
    # When frozen, Playwright otherwise selects a private .local-browsers
    # directory inside the bundle. This package ships only its driver.
    if not getattr(sys, "frozen", False) or "PLAYWRIGHT_BROWSERS_PATH" in os.environ:
        return
    if sys.platform == "win32":
        cache = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        cache = Path.home() / "Library" / "Caches"
    else:
        return
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(cache / "ms-playwright")


def run_tray(url, workspace, icon_file, server):
    import pystray
    from PIL import Image

    def show_folder():
        home = workspace.path.parent
        if sys.platform == "win32":
            os.startfile(home)
        else:
            import subprocess
            subprocess.Popen(["open", str(home)])

    def backup(icon):
        try:
            directory = choose_folder()
            if directory:
                target = backup_database(workspace, directory)
                icon.notify("已备份到 " + target.name)
        except (ImportError, OSError, sqlite3.Error):
            icon.notify("备份失败，请检查目录权限和可用空间。")

    def quit_app(icon):
        server.should_exit = True
        icon.stop()

    icon = pystray.Icon("Nasus Personal", Image.open(icon_file).resize((64, 64)), "nasus 个人版",
                        pystray.Menu(
                            pystray.MenuItem("nasus 个人版 · 运行中", None, enabled=False),
                            pystray.MenuItem("打开 nasus", lambda: webbrowser.open(url), default=True),
                            pystray.MenuItem("打开数据目录", show_folder),
                            pystray.MenuItem("备份本机数据库…", backup),
                            pystray.Menu.SEPARATOR,
                            pystray.MenuItem("退出 nasus", quit_app),
                        ))
    icon.run()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=Path, default=default_home())
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--no-tray", action="store_true")
    parser.add_argument("--port", type=int, default=17658)
    args = parser.parse_args()
    _browser_cache()
    home = args.data_dir.resolve()
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    marker = home / "running.port"
    lock = FileLock(str(home / "running.lock"))
    try:
        lock.acquire(timeout=0)
    except Timeout:
        for _ in range(100):
            if marker.exists():
                port = marker.read_text().strip()
                if port.isdigit() and 0 < int(port) < 65536:
                    url = "http://127.0.0.1:" + port
                    print(url, flush=True)
                    if not args.no_browser:
                        webbrowser.open(url)
                    return
            time.sleep(0.1)
        raise SystemExit("nasus 正在启动或退出，请稍后重试。")

    try:
        marker.unlink(missing_ok=True)
        with socket.socket() as sock:
            if sys.platform == "win32":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", args.port))
            except OSError:
                sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            origin = f"http://127.0.0.1:{port}"
            web = portal()
            workspace = Workspace(home)
            app = create_app(workspace, web, origin)
            cfg = uvicorn.Config(app, host="127.0.0.1", port=port, ws="none",
                                 log_config=None, access_log=False, timeout_graceful_shutdown=3)
            server = uvicorn.Server(cfg)
            thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            try:
                while not server.started:
                    if not thread.is_alive():
                        raise SystemExit("本机服务启动失败。")
                    time.sleep(0.05)
                marker.write_text(str(port), encoding="ascii")
                print(origin, flush=True)
                if not args.no_browser:
                    webbrowser.open(origin)
                if args.no_tray:
                    while thread.is_alive():
                        # A KeyboardInterrupt inside Thread.join on Python 3.12
                        # can mark the server stopped before its shutdown hook.
                        time.sleep(0.25)
                else:
                    run_tray(origin, workspace, web / "nasus.png", server)
            except KeyboardInterrupt:
                pass
            finally:
                server.should_exit = True
                thread.join(SHUTDOWN_GRACE + 6)
    finally:
        marker.unlink(missing_ok=True)
        lock.release()
