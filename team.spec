from PyInstaller.utils.hooks import copy_metadata, collect_submodules

a = Analysis(['launcher.py'], datas=copy_metadata('mcp'), hiddenimports=[
    'keyring.backends.Windows','win32cred','_cffi_backend','paramiko',
    'uvicorn.logging','uvicorn.loops.asyncio','uvicorn.protocols.http.h11_impl',
    'uvicorn.lifespan.on'] + collect_submodules('uvicorn.protocols'),
    excludes=['pytest','pyftpdlib','OpenSSL','setuptools._vendor.pytest'])
pyz = PYZ(a.pure)
def app(name,console):
    return EXE(pyz,a.scripts,[],exclude_binaries=True,name=name,console=console,upx=False)
server=app('ftp-mcp',True)
gui=app('CC Team FTP',False)
collect=COLLECT(server,gui,a.binaries,a.datas,upx=False,name='CC Team FTP')
