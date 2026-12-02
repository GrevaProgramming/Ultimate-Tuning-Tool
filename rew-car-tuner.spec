# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for REW Car Tuner standalone Windows distribution."""

from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve()

datas = [
    (str(ROOT / "frontend" / "dist"), "frontend/dist"),
    (str(ROOT / "assets" / "rew-car-tuner.ico"), "assets"),
]
binaries = []
hiddenimports = [
    "backend.app",
    "backend.routes_phase2",
    "backend.routes_phase3",
    "backend.routes_phase4",
    "clr_loader",
    "pythonnet",
    "win32api",
    "win32com.client",
    "scipy.signal",
    "scipy.interpolate",
    "numpy",
]

for pkg in ("uvicorn", "fastapi", "starlette", "pydantic", "webview", "sounddevice"):
    p_datas, p_bins, p_mods = collect_all(pkg)
    datas += p_datas
    binaries += p_bins
    hiddenimports += p_mods

for sub_pkg in ("scipy._lib", "comtypes", "pywinauto"):
    hiddenimports += collect_submodules(sub_pkg)
datas += collect_data_files("webview")

a = Analysis(
    [str(ROOT / "desktop" / "main.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=list(dict.fromkeys(hiddenimports)),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["dev_sim"],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="RewCarTuner",
    icon=str(ROOT / "assets" / "rew-car-tuner.ico"),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="RewCarTuner",
)
