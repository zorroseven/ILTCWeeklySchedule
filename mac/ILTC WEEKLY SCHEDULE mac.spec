# -*- mode: python ; coding: utf-8 -*-
# The Mac app: ONE program with Python inside. The window (pywebview) and
# the worker are the same executable - started with --worker it runs
# schedule_worker - so the worker has the app's Accessibility permission.
# Build with:  bash mac/build_app.sh

import os
ROOT = os.path.abspath(os.path.join(SPECPATH, '..'))

a = Analysis(
    [os.path.join(ROOT, 'ILTC_WEEKLY_SCHEDULE.py')],
    pathex=[ROOT],
    binaries=[],
    datas=[(os.path.join(ROOT, 'gui.html'), '.')]
          + ([(os.path.join(ROOT, 'build', 'starter_config.json'), '.')]
             if os.path.exists(os.path.join(ROOT, 'build', 'starter_config.json')) else []),
    hiddenimports=['schedule_worker', 'site_core', 'infloww_core', 'mac_auto', 'uia_util',
                   'Quartz', 'ApplicationServices', 'AppKit', 'Foundation', 'WebKit',
                   'webview.platforms.cocoa'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['uiautomation', 'comtypes'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='ILTC WEEKLY SCHEDULE',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='ILTC WEEKLY SCHEDULE')

app = BUNDLE(
    coll,
    name='ILTC WEEKLY SCHEDULE.app',
    icon=None,
    bundle_identifier='com.iltc.weeklyschedule',
    info_plist={
        'CFBundleDisplayName': 'ILTC WEEKLY SCHEDULE',
        'CFBundleShortVersionString': '1.2',
        'NSHighResolutionCapable': True,
        'LSMinimumSystemVersion': '11.0',
        'NSAppleEventsUsageDescription': 'Reads the scheduling site in Chrome and fills in Infloww.',
    },
)
