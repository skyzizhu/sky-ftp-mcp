import asyncio
import datetime
import ipaddress
import json
import os
import socket
import ssl
import sys
import threading
from pathlib import Path

import paramiko as ssh
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pyftpdlib.handlers import TLS_FTPHandler
from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.servers import FTPServer
from ftp_mcp.config import Site
from ftp_mcp.transport import inspect_certificate,connect,certificate_info


async def verify(tmp,protocol,port,pin="",tls_sha256=""):
    local=tmp/"local"
    local.mkdir()
    (local/"in").write_bytes(b"test data")
    site=dict(host="127.0.0.1",port=port,protocol=protocol,pin=pin,user="tester",password_env="TEST_SECRET",
              tls_sha256=tls_sha256,local=str(local),download=True,write=True)
    bad=dict(site,pin="SHA256:"+"X"*43)
    if tls_sha256:
        bad=dict(site,tls_sha256="00"*32)
    (tmp/"sites.json").write_text(json.dumps({"demo":site,"badpin":bad}))
    env=dict(FTP_MCP_HOME=str(tmp),TEST_SECRET="testpw",PYTHONUTF8="1",SSL_CERT_FILE=str(tmp/"ca.pem"))
    if tls_sha256:
        env.pop("SSL_CERT_FILE")
    cmd=[os.environ["TEST_EXE"],"--mcp"] if "TEST_EXE" in os.environ else [sys.executable,"-m","ftp_mcp.server"]
    async with stdio_client(StdioServerParameters(command=cmd[0],args=cmd[1:],env=env)) as (r,w):
        from mcp.types import ElicitResult
        async def approve(ctx, params):
            assert "/archive/data" in params.message
            return ElicitResult(action="accept", content={"confirm": True})
        async with ClientSession(r,w,elicitation_callback=approve) as session:
            await session.initialize()
            if pin:
                result=await session.call_tool("ftp_list",{"server":"badpin"})
                assert result.isError and pin in str(result)
            if tls_sha256:
                result=await session.call_tool("ftp_list",{"server":"badpin"})
                assert result.isError and "指纹不符" in str(result)
            for op,lp in [("upload","in"),("download","out")]:
                result=await session.call_tool("ftp_"+op+"_file",dict(server="demo",local_path=lp,remote_path="/data"))
                assert not result.isError,result.content
            result=await session.call_tool("ftp_search_files",dict(server="demo",query="DATA"))
            assert not result.isError,result.content
            assert json.loads(result.content[0].text)["entries"][0]["path"]=="/data"
            (tmp/"remote"/"archive").mkdir()
            move=dict(server="demo",source="/data",destination_dir="/archive")
            plan=await session.call_tool("ftp_move",move)
            assert not plan.isError
            result=await session.call_tool("ftp_move",dict(move, dry_run=False,
                                              preview_id=json.loads(plan.content[0].text)["preview_id"]))
            assert not result.isError,result.content
            assert (tmp/"remote"/"archive"/"data").read_bytes()==b"test data"
    assert (local/"out").read_bytes()==b"test data"


@pytest.mark.parametrize("protocol",["ftps","ftps-implicit"])
@pytest.mark.parametrize("pinned",[False,True])
def test_ftps(tmp_path,protocol,pinned):
    root=tmp_path/"remote"
    root.mkdir()
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    name=x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME,"localhost")])
    now=datetime.datetime.now(datetime.timezone.utc)
    cert=(x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
          .serial_number(x509.random_serial_number()).not_valid_before(now-datetime.timedelta(days=1))
          .not_valid_after(now+datetime.timedelta(days=1))
          .add_extension(x509.SubjectAlternativeName([x509.DNSName("ftp.internal")] if pinned else [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),False)
          .add_extension(x509.BasicConstraints(ca=True,path_length=None),True)
          .sign(key,hashes.SHA256()))
    (tmp_path/"ca.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (tmp_path/"key.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM,
             serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
    seen=[]
    class Handler(TLS_FTPHandler):
        def ftp_USER(self,line):
            seen.append(line)
            super().ftp_USER(line)
        authorizer=DummyAuthorizer()
        tls_control_required=tls_data_required=True
        certfile=str(tmp_path/"ca.pem")
        keyfile=str(tmp_path/"key.pem")
        def handle(self):
            if protocol=="ftps-implicit":
                self.secure_connection(self.ssl_context)
            else:
                super().handle()
        def handle_ssl_established(self):
            if protocol=="ftps-implicit":
                super().handle()
    Handler.authorizer.add_user("tester","testpw",str(root),perm="elradfmwMT")
    server=FTPServer(("127.0.0.1",0),Handler)
    threading.Thread(target=server.serve_forever,kwargs=dict(timeout=.05,handle_exit=False),daemon=True).start()
    try:
        port=server.socket.getsockname()[1]
        fingerprint=""
        if pinned:
            site=Site(host="127.0.0.1",port=port,protocol=protocol,user="tester")
            with pytest.raises(ssl.SSLCertVerificationError,match="self-signed"):
                with connect(site,"testpw"):
                    pass
            fingerprint,expiry=inspect_certificate(site)
            assert fingerprint==cert.fingerprint(hashes.SHA256()).hex().upper()
            assert expiry==cert.not_valid_after_utc.date().isoformat()
            assert not seen
        asyncio.run(verify(tmp_path,protocol,port,tls_sha256=fingerprint))
        assert seen==["tester"]*5  # separate move preview and execution
    finally:
        server.close_all()


def test_expired():
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    name=x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME,"expired")])
    now=datetime.datetime.now(datetime.timezone.utc)
    cert=(x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
          .serial_number(x509.random_serial_number()).not_valid_before(now-datetime.timedelta(days=5))
          .not_valid_after(now-datetime.timedelta(days=1)).sign(key,hashes.SHA256()))
    with pytest.raises(ValueError,match="过期"):
        certificate_info(cert.public_bytes(serialization.Encoding.DER))


def test_sftp(tmp_path):
    root=tmp_path/"remote"
    root.mkdir()
    class Auth(ssh.ServerInterface):
        def check_auth_password(self,user,pw):
            return ssh.AUTH_SUCCESSFUL if (user,pw)==("tester","testpw") else ssh.AUTH_FAILED
        def check_channel_request(self,kind,id):
            return ssh.OPEN_SUCCEEDED if kind=="session" else ssh.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED
    def path(p):
        if p in ("/archive","/archive/data"):
            return root/p[1:]
        assert p.startswith("/") and p[1:] and not any(c in p[1:] for c in "/\\:")
        assert p[1:] not in [".",".."]
        return root/p[1:]
    class Storage(ssh.SFTPServerInterface):
        def list_folder(self,p):
            folder=root if p=="/" else path(p)
            return [ssh.SFTPAttributes.from_stat(x.stat(),x.name) for x in folder.iterdir()]
        def open(self,p,flags,attr):
            h=ssh.SFTPHandle(flags)
            if flags & os.O_WRONLY:
                h.writefile=path(p).open("xb")
            else:
                h.readfile=path(p).open("rb")
            return h
        def rename(self,src,dst):
            path(src).rename(path(dst))
            return ssh.SFTP_OK
    key=ssh.RSAKey.generate(2048)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        sock.listen()
        def serve():
            for i in range(6):  # includes rejected pin and separate move preview
                conn,_=sock.accept()
                t=ssh.Transport(conn)
                t.add_server_key(key)
                t.set_subsystem_handler("sftp",ssh.SFTPServer,Storage)
                try:
                    t.start_server(server=Auth())
                    t.join(15)
                except (EOFError,ConnectionError,ssh.SSHException):
                    # The first client deliberately rejects the server key before
                    # authentication. Windows can report this as a reset during KEX.
                    if i!=0:
                        raise
                finally:
                    t.close()
        threading.Thread(target=serve,daemon=True).start()
        asyncio.run(verify(tmp_path,"sftp",sock.getsockname()[1],key.fingerprint))
