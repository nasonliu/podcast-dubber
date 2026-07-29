# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the Podcast Dubber Windows desktop app."""

import os

from PyInstaller.utils.hooks import collect_all

SPEC_DIR = os.path.abspath(SPECPATH)
REPO_ROOT = os.path.dirname(SPEC_DIR)

datas, binaries, hiddenimports = collect_all("webview")
sherpa_datas, sherpa_binaries, sherpa_hiddenimports = collect_all("sherpa_onnx")
datas += sherpa_datas
binaries += sherpa_binaries
hiddenimports += sherpa_hiddenimports
datas += [(os.path.join(REPO_ROOT, "src", "podcast_dubber", "web"), "podcast_dubber/web")]
hiddenimports += ["numpy", "proxy_tools"]

a = Analysis(
    [os.path.join(SPEC_DIR, "app_entry.py")],
    pathex=[os.path.join(REPO_ROOT, "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PodcastDubber",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=os.path.join(SPEC_DIR, "icon.ico"),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="PodcastDubber",
)
