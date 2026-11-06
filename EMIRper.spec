# -*- mode: python ; coding: utf-8 -*-

import os
import shutil

a = Analysis(
    ['src/EMI-Report.py'],
    pathex=['src'],
    binaries=[],
    # template/ 里既有 2.1 EMI 模板也有 2.2 谐波模板，一起随包分发
    datas=[('template', 'template')],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='EMIRper',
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
    icon=['logo\\acbel-1.jpg'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='EMIRper',
)

# ---- 打包后把 template/ 复制到 exe 同级目录 ----
# 谐波窗口启动时优先用 exe 旁边的 template/，现场换模板不用重新打包。
_source = os.path.join(SPECPATH, 'template')
_target = os.path.join(DISTPATH, 'EMIRper', 'template')
if os.path.isdir(_source):
    shutil.copytree(_source, _target, dirs_exist_ok=True)
    print(f'[spec] template 已复制到 {_target}')
