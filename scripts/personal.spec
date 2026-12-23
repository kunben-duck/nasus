import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules, copy_metadata

root = Path(SPECPATH).parent
mac = sys.platform == "darwin"
name = "Nasus Personal"
logo = str(root / "apps/portal/public/nasus.png")

# Model adapters use distribution versions and lazy imports. The checkpoint
# namespace is shared by several wheels and isn't discovered from langgraph.
metadata = dict.fromkeys(
    entry
    for package in ("deepagents", "langchain-openai", "langgraph-checkpoint-sqlite")
    for entry in copy_metadata(package, recursive=True)
)
agent_modules = [
    module
    for package in ("deepagents", "langchain_core", "langchain_openai", "langgraph", "langgraph.checkpoint")
    for module in collect_submodules(package, on_error="raise")
]
a = Analysis(
    [str(root / "scripts/personal_entry.py")],
    pathex=[str(root)],
    datas=[
        (str(root / "output/personal/portal"), "portal"),
        *copy_metadata("keyring"), *copy_metadata("playwright"), *metadata, *collect_data_files("langchain_openai"),
    ],
    binaries=collect_dynamic_libs("sqlite_vec"),
    hiddenimports=[
        *agent_modules, "tiktoken_ext.openai_public",
        # Playwright's PyInstaller hook includes the driver. The desktop
        # launcher chooses an installed Chromium engine at runtime.
        "playwright.async_api",
        "pystray._darwin" if mac else "pystray._win32",
        "keyring.backends.macOS" if mac else "keyring.backends.Windows",
        "uvicorn.logging", "uvicorn.loops.auto", "uvicorn.loops.asyncio",
        "uvicorn.protocols.http.auto", "uvicorn.protocols.http.h11_impl",
        "uvicorn.lifespan.on",
    ],
    excludes=["pytest", "sqlalchemy", "temporalio"] + (["tkinter"] if mac else []),
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name=name, console=False, icon=logo)
bundle = COLLECT(exe, a.binaries, a.datas, name=name)
if mac:
    app = BUNDLE(bundle, name=name + ".app", icon=logo, bundle_identifier="studio.nasus.personal")
