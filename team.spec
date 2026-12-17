from PyInstaller.utils.hooks import copy_metadata, collect_submodules
from pathlib import Path
import runpy

source = Path(SPECPATH)
icon = Path(workpath)/"CC-Team-FTP.ico"
icon.parent.mkdir(parents=True,exist_ok=True)
icon.write_bytes(runpy.run_path(str(source/"ftp_mcp"/"app_icon.py"))["ico_file"]())
licenses = Path(workpath)/"ThirdPartyNotices.txt"
licenses.parent.mkdir(parents=True,exist_ok=True)
licenses.write_text(runpy.run_path(str(source/"release.py"))["notices"](),encoding="utf8")
resources = [(str(licenses),"."),(str(source/"快速上手.txt"),".")]

a = Analysis(['launcher.py'], datas=copy_metadata('mcp')+resources, hiddenimports=[
    'keyring.backends.Windows','win32cred','_cffi_backend','paramiko',
    'uvicorn.logging','uvicorn.loops.asyncio','uvicorn.protocols.http.h11_impl',
    'uvicorn.lifespan.on'] + collect_submodules('uvicorn.protocols'),
    excludes=['pytest','pyftpdlib','OpenSSL','setuptools._vendor.pytest'])
pyz = PYZ(a.pure)
# A console bootloader preserves the Agent's inherited stdin/stdout pipes.
# Hide only the private console created when launching from Explorer.
app = EXE(pyz,a.scripts,a.binaries,a.datas,[],name="CC Team FTP",
          console=True,hide_console="hide-early",upx=False,icon=str(icon))
