# -*- mode: python ; coding: utf-8 -*-

import sys

sys.path.insert(0, SPECPATH)
from release.ReleaseResources import EXCLUDED_MODULES, bundle_datas, desktop_binaries

# Both entries use the current 50-level formal-server calculator and tables.
runtime_datas = bundle_datas(SPECPATH)
preview_hooks = []
preview_modules = []
if '--replay-preview' in sys.argv:
    from pathlib import Path
    preview_hooks.append(str(Path(SPECPATH) / 'release' / 'replay_preview_hook.py'))
elif '--loot-preview' in sys.argv:
    from pathlib import Path
    from PyInstaller.utils.hooks import copy_metadata

    root = Path(SPECPATH)
    preview_hooks.append(str(root / 'release' / 'loot_preview_hook.py'))
    preview_modules.append('tools.PreviewLootRates')
    runtime_datas += copy_metadata('werkzeug')
    for name in ('templates/loot_rates.html', 'static/loot-rates.css', 'static/loot-rates.js',
                 'static/loot-icons.webp', 'serverFunc/resources/loot-groups.json',
                 'serverFunc/resources/loot-icons.json'):
        runtime_datas.append((str(root / name), str(Path(name).parent)))

a = Analysis(
    ['MainWindow.py'],
    pathex=[],
    binaries=[],
    datas=runtime_datas,
    hiddenimports=preview_modules,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=preview_hooks,
    excludes=list(EXCLUDED_MODULES),
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    desktop_binaries(a.binaries),
    a.datas,
    [],
    name='MainWindow',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    hide_console='hide-early',
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['jx3bla.ico'],
)
