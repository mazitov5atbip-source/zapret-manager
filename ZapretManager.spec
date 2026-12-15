# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path

from PyInstaller.utils.hooks import collect_all

ROOT = Path(SPECPATH)
ICON = ROOT / "assets" / "app.ico"
VERSION_FILE = ROOT / "version_info.txt"

yt_datas, yt_binaries, yt_hiddenimports = collect_all("yt_dlp")
seven_zip_datas = [
    ("assets/7z/7z.exe", "assets/7z"),
    ("assets/7z/7z.dll", "assets/7z"),
    ("assets/7z/License.txt", "assets/7z"),
]
warp_datas = [
    ("assets/warp/usque.exe", "assets/warp"),
    ("assets/warp/usque-LICENSE.md", "assets/warp"),
    ("assets/warp/VERSION.txt", "assets/warp"),
]

a = Analysis(
    ["app.py"],
    pathex=[str(ROOT)],
    binaries=yt_binaries,
    datas=yt_datas + seven_zip_datas + warp_datas,
    hiddenimports=yt_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "unittest",
        "pydoc_data",
        "PyQt6.QtQml",
        "PyQt6.QtQuick",
        "PyQt6.QtQuickWidgets",
        "PyQt6.QtWebEngineCore",
        "PyQt6.QtWebEngineWidgets",
        "PyQt6.QtWebEngineQuick",
        "PyQt6.QtWebChannel",
        "PyQt6.QtWebView",
        "PyQt6.QtMultimedia",
        "PyQt6.QtMultimediaWidgets",
        "PyQt6.Qt3DCore",
        "PyQt6.QtDesigner",
        "PyQt6.QtHelp",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="ZapretManager",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ICON) if ICON.is_file() else None,
    version=str(VERSION_FILE) if VERSION_FILE.is_file() else None,
    uac_admin=True,
)
