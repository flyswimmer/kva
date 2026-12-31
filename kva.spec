# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec — one command on every OS: `pyinstaller kva.spec`.

Produces a single-file console executable `dist/kva` (`dist/kva.exe` on Windows).
Cannot cross-compile: build on each target OS (see .github/workflows/release.yml).
"""
from PyInstaller.utils.hooks import collect_all

datas = [("kva/_vendor", "kva/_vendor")]
binaries = []
# unittest.mock: imported lazily by the vendored client's self_test(); invisible
# to static analysis because the client is loaded from a data file at runtime.
hiddenimports = ["unittest.mock"]
# ddgs is imported lazily inside search.py; primp is its native backend.
for pkg in ("ddgs", "primp"):
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception:
        pass  # search still works: Bing scrape and stdlib fallbacks need no deps

a = Analysis(
    ["run_kva.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy", "PIL", "pytest"],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="kva",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    icon=None,
    version=None,
)
