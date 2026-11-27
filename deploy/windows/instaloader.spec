# -*- mode: python -*-

from PyInstaller.utils.hooks import collect_data_files, copy_metadata

block_cipher = None


a = Analysis(['__main__.py'],
             binaries=[],
             datas=collect_data_files('camoufox') + collect_data_files('fpgen') + copy_metadata('camoufox', recursive=True),
             hiddenimports=[],
             hookspath=[],
             runtime_hooks=[],
             excludes=[],
             win_no_prefer_redirects=False,
             win_private_assemblies=False,
             cipher=block_cipher)
pyz = PYZ(a.pure, a.zipped_data,
             cipher=block_cipher)
exe = EXE(pyz,
          a.scripts,
          a.binaries,
          a.zipfiles,
          a.datas,
          name='instaloader',
          debug=False,
          strip=False,
          upx=False,
          runtime_tmpdir=None,
          console=True , icon='favicon.ico')
