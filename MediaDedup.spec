# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_data_files
from PyInstaller.utils.hooks import collect_submodules

datas = []
hiddenimports = ['ocrmac', 'ocrmac.ocrmac', 'PyQt5.QtCore', 'PyQt5.QtGui', 'PyQt5.QtWidgets', 'PyQt5.QtMultimedia', 'PyQt5.QtMultimediaWidgets', 'objc', 'Vision', 'Quartz', 'CoreML', 'Cocoa', 'send2trash']
datas += collect_data_files('ocrmac')
hiddenimports += collect_submodules('core')
hiddenimports += collect_submodules('ui')
hiddenimports += collect_submodules('ocrmac')


a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=['rthook_cv2_native.py'],
    excludes=['tkinter', 'PyQt6', 'PySide6'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='MediaDedup',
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
    name='MediaDedup',
)
app = BUNDLE(
    coll,
    name='MediaDedup.app',
    icon='assets/MediaDedup.icns',
    bundle_identifier='com.local.mediadedup',
)
