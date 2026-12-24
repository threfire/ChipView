# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all, collect_submodules
from PyInstaller.utils.win32.versioninfo import VSVersionInfo, FixedFileInfo, StringFileInfo, StringTable, StringStruct, VarFileInfo, VarStruct
from pathlib import Path
import re

app_version = re.search(r"^APP_VERSION = '([^']+)'", Path('chip_view.py').read_text(encoding='utf-8'), re.M)[1]
version_tuple = tuple(int(value) for value in app_version.split('.')) + (0,)
version_resource = VSVersionInfo(ffi=FixedFileInfo(filevers=version_tuple, prodvers=version_tuple,
    mask=0x3f, flags=0, OS=0x40004, fileType=1, subtype=0, date=(0, 0)), kids=[
    StringFileInfo([StringTable('040904B0', [StringStruct('FileDescription', 'ChipView SWD Debug Tool'),
        StringStruct('ProductName', 'ChipView'), StringStruct('FileVersion', app_version),
        StringStruct('ProductVersion', app_version), StringStruct('OriginalFilename', 'ChipView.exe')])]),
    VarFileInfo([VarStruct('Translation', [0x0409, 1200])])])
datas = [('assets/chipview.png', 'assets'),
         ('assets/agent.png', 'assets'),
         ('CHANGELOG.md', '.'),
         ('agent_skill/chipview-debug/SKILL.md', 'agent_skill/chipview-debug'),
         ('assets/chipview.ico', 'assets'),
         ('packs/Keil.STM32G4xx_DFP.2.2.0.pack', 'packs'),
         ('packs/Keil.STM32F1xx_DFP.2.2.0.pack', 'packs'),
         ('packs/Keil.STM32F4xx_DFP.2.17.0.pack', 'packs')]
binaries = []
hiddenimports = []
for package in ('pyocd', 'cmsis_pack_manager', 'libusb_package', 'mcp'):
    package_data, package_binary, package_imports = collect_all(package)
    datas += package_data
    binaries += package_binary
    hiddenimports += package_imports
hiddenimports += collect_submodules('usb.backend')
hiddenimports += collect_submodules('hid')
a = Analysis(['chip_view.py'], pathex=[], binaries=binaries, datas=datas,
             hiddenimports=hiddenimports, hookspath=[], hooksconfig={}, runtime_hooks=[],
             excludes=['matplotlib', 'numpy', 'scipy', 'IPython', 'PyQt5', 'PyQt6', 'PySide2', 'PySide6',
                       'pytest', 'jupyter_client', 'jupyter_core', 'pandas', 'sympy', 'paramiko'], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name='ChipView', debug=False,
          bootloader_ignore_signals=False, strip=False, upx=True, console=False,
          icon='assets/chipview.ico', version=version_resource)
