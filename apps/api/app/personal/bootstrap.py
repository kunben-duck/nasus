"""Source launcher only. Do not import any application dependencies before the environment is ready."""
from __future__ import annotations

from contextlib import contextmanager
from importlib import metadata, util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

REQUIREMENTS = Path(__file__).with_name("requirements.txt")


def inspect_requirements(path):
    """Run in a short-lived interpreter so updates never leave stale imports in the server."""
    try:
        from packaging.requirements import Requirement
    except ImportError:
        # packaging itself is pinned in the lock file. A new venv need not have it yet.
        return ["packaging"], []
    missing, pins = [], {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        req = Requirement(line)
        if req.marker and not req.marker.evaluate():
            continue
        pins[req.name] = line
        try:
            if metadata.version(req.name) not in req.specifier:
                missing.append(req.name)
        except metadata.PackageNotFoundError:
            missing.append(req.name)
    # Metadata alone can survive a partial install. Check the same import
    # used by browser_runtime, without launching a browser or opening a page.
    if not missing and "playwright" in pins:
        try:
            from playwright.async_api import async_playwright  # noqa: F401
            import playwright
        except ImportError:
            return [], [pins[name] for name in ("playwright", "greenlet", "pyee") if name in pins]
        driver = Path(playwright.__file__).parent / "driver"
        node = driver / ("node.exe" if os.name == "nt" else "node")
        if not (driver / "package" / "cli.js").is_file() or not node.is_file():
            return [], [pins["playwright"]]
    return missing, []


def _inspect():
    check = subprocess.run([sys.executable, __file__, str(REQUIREMENTS)], capture_output=True)
    if not check.returncode:
        try:
            return json.loads(check.stdout)
        except ValueError:
            pass
    raise SystemExit("[nasus] 无法核对个人版 Python 依赖，请检查解释器和 requirements.txt。")


@contextmanager
def _install_lock():
    # filelock is one of the packages we may still have to install.
    with (Path(sys.prefix) / ".nasus-install.lock").open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            def acquire():
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            def acquire():
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        deadline = time.monotonic() + 300
        while True:
            try:
                acquire()
                break
            except BlockingIOError:
                pass
            except PermissionError:
                if os.name != "nt":
                    raise
            if time.monotonic() >= deadline:
                raise SystemExit("[nasus] 等待另一个启动进程安装依赖超时，请稍后重试。")
            time.sleep(0.5)
        yield


def _run(*args):
    # Inherit enterprise pip config, certificates, proxies and offline sources.
    # Never echo installer output containing mirror URLs or credentials.
    env = os.environ.copy()
    # pip otherwise splits a local directory such as "D:\Nasus Offline" into two sources.
    links = env.get("PIP_FIND_LINKS", "")
    if " " in links and "://" not in links and Path(links).is_dir():
        env["PIP_FIND_LINKS"] = Path(links).absolute().as_uri()
    with subprocess.Popen([sys.executable, "-m", *args], stdout=subprocess.DEVNULL,
                          stderr=subprocess.PIPE, env=env) as proc:
        while True:
            try:
                _, error = proc.communicate(timeout=30)
                break
            except subprocess.TimeoutExpired:
                print("[nasus] 正在等待安装完成，首次下载依赖可能需要几分钟…", flush=True)
    if not proc.returncode:
        return
    if args[0] == "ensurepip":
        reason = "无法初始化 pip，请检查此 Python 的 ensurepip / venv 组件和虚拟环境写入权限。"
    elif b"permission denied" in error.lower() or b"winerror 5" in error.lower():
        reason = "无法写入虚拟环境，请先退出运行中的个人版并检查目录权限。"
    else:
        reason = ("请检查 pip 镜像、网络和证书，确认镜像中有所需版本。"
                  "离线环境可配置 PIP_NO_INDEX=1 和 PIP_FIND_LINKS 指向本机 wheel 目录。")
        pin = re.search(rb"No matching distribution found for ([\w.-]+==[\w.+-]+)", error)
        if pin and pin[1] in REQUIREMENTS.read_bytes():
            reason = f"未找到可安装的 {pin[1].decode()}。" + reason
    raise SystemExit(f"[nasus] 依赖安装失败。{reason}\n当前解释器 {sys.executable}")


def prepare():
    if getattr(sys, "frozen", False):
        return
    if not any(_inspect()):
        print("[nasus] Python 依赖已就绪，跳过安装。", flush=True)
        return
    if sys.prefix == sys.base_prefix:
        # A custom system interpreter can still run an already provisioned
        # environment. Do not change its shared packages on an upgrade.
        import venv
        target = REQUIREMENTS.parents[4] / ".nasus" / "personal-venv"
        python = target / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if not python.exists():
            venv.create(target, with_pip=False)
        if not (target / "pyvenv.cfg").is_file() or python.absolute() == Path(sys.executable).absolute():
            raise SystemExit("[nasus] 个人版虚拟环境不可用，请检查 .nasus/personal-venv。")
        print(f"[nasus] 系统解释器缺少依赖，使用个人版独立环境 {python}", flush=True)
        raise SystemExit(subprocess.call([str(python), "-m", "apps.api.app.personal", *sys.argv[1:]]))

    with _install_lock():
        missing, broken = _inspect()
        if not missing and not broken:
            return
        print(f"[nasus] 正在按 requirements.txt 补齐个人版依赖 · {sys.executable}", flush=True)
        if util.find_spec("pip") is None:
            print("[nasus] 正在通过 Python 自带的 ensurepip 初始化 pip…", flush=True)
            _run("ensurepip", "--upgrade")
        pip = ("pip", "install", "--disable-pip-version-check", "--no-input")
        if missing:
            if missing == ["packaging"]:
                print("[nasus] 正在初始化版本检查组件并安装个人版依赖…", flush=True)
            else:
                print(f"[nasus] 缺少或版本不符 {len(missing)} 项 · " + "、".join(missing[:10]), flush=True)
            _run(*pip, "-r", str(REQUIREMENTS))
            missing, broken = _inspect()
        if broken:
            print("[nasus] Playwright 组件不完整，正在修复驱动依赖…", flush=True)
            _run(*pip, "--force-reinstall", "--no-deps", *broken)
            missing, broken = _inspect()
        if missing or broken:
            raise SystemExit("[nasus] 安装后复检未通过，请检查当前环境中的 " + "、".join((missing or broken)[:10]))
        print("[nasus] 个人版 Python 依赖安装完成，复检通过。", flush=True)


if __name__ == "__main__":
    print(json.dumps(inspect_requirements(Path(sys.argv[1]))))
