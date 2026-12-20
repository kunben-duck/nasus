import sys
from pathlib import Path
from PyInstaller.utils.hooks import copy_metadata

root = Path(SPECPATH).parent
mac = sys.platform == "darwin"
name = "Nasus Personal"
logo = str(root / "apps/portal/public/nasus.png")
a = Analysis(
    [str(root / "scripts/personal_entry.py")],
    pathex=[str(root)],
    datas=[(str(root / "output/personal/portal"), "portal"), *copy_metadata("keyring")],
    hiddenimports=[
        "pystray._darwin" if mac else "pystray._win32",
        "keyring.backends.macOS" if mac else "keyring.backends.Windows",
        "uvicorn.logging", "uvicorn.loops.auto", "uvicorn.loops.asyncio",
        "uvicorn.protocols.http.auto", "uvicorn.protocols.http.h11_impl",
        "uvicorn.lifespan.on",
    ],
    excludes=["pytest", "sqlalchemy", "temporalio", "langgraph"] + (["tkinter"] if mac else []),
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name=name, console=False, icon=logo)
bundle = COLLECT(exe, a.binaries, a.datas, name=name)
if mac:
    app = BUNDLE(bundle, name=name + ".app", icon=logo, bundle_identifier="studio.nasus.personal")
