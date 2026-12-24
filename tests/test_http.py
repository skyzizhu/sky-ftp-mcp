import asyncio
import json
import os
import socket
import subprocess
import sys
import threading
import time
import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.handlers import FTPHandler
from pyftpdlib.servers import FTPServer
from ftp_mcp.config import Site


@pytest.fixture
def download_site(tmp_path):
    remote, local = tmp_path/"remote", tmp_path/"local"
    remote.mkdir()
    local.mkdir()
    (remote/"example.txt").write_bytes(b"example")

    class Handler(FTPHandler):
        authorizer = DummyAuthorizer()
    password = os.urandom(16).hex()
    Handler.authorizer.add_user("test", password, str(remote), perm="elr")
    ftp = FTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=ftp.serve_forever, kwargs=dict(timeout=.05, handle_exit=False), daemon=True)
    thread.start()
    try:
        site = Site(protocol="ftp", host="127.0.0.1", port=ftp.socket.getsockname()[1],
                    user="test", root="/", local=str(local), download=True, password_env="TEST_FTP_SECRET")
        (tmp_path/"sites.json").write_text(json.dumps({"demo":site.model_dump()}))
        yield password
    finally:
        ftp.close_all()
        thread.join(timeout=2)


def test_http(tmp_path, download_site):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}/mcp"
    token = os.urandom(24).hex()
    cmd = [os.environ["TEST_EXE"]] if "TEST_EXE" in os.environ else [sys.executable,"-m","ftp_mcp.server"]
    env=dict(os.environ,FTP_MCP_TOKEN=token,FTP_MCP_HOME=str(tmp_path),TEST_FTP_SECRET=download_site)
    job=None
    if os.name=="nt" and "TEST_EXE" in os.environ:
        # A one-file bootloader runs the HTTP server in a child process.
        import win32job
        job=win32job.CreateJobObject(None,"cc-ftp-test-"+os.urandom(16).hex())
        env.update(TEMP=str(tmp_path),TMP=str(tmp_path))
    p = subprocess.Popen([*cmd,"--http","--port",str(port)],env=env)
    async def probe():
        async with httpx.AsyncClient(headers={"Authorization":"Bearer "+token},trust_env=False) as client:
            async with streamable_http_client(url,http_client=client) as (r,w,_):
                async with ClientSession(r,w) as session:
                    await session.initialize()
                    assert len((await session.list_tools()).tools)==22
                    assert (await session.call_tool("ftp_search_files",{"server":"none","query":"a"})).isError
                    result = await session.call_tool("ftp_list_servers",{})
                    assert not result.isError
                    result = await session.call_tool("ftp_download_file", {
                        "server":"demo", "remote_path":"/example.txt",
                        "local_path":"copy.txt", "include_local_path":True})
                    assert not result.isError
                    payload = json.loads(result.content[0].text)
                    assert "local_absolute_path" not in payload
                    assert str(tmp_path) not in str(payload) and tmp_path.name not in str(payload)
                    assert (tmp_path/"local"/"copy.txt").read_bytes() == b"example"
    try:
        if job is not None:
            win32job.AssignProcessToJobObject(job,p._handle)
        with httpx.Client(trust_env=False,timeout=0.75) as client:
            for _ in range(150):
                assert p.poll() is None
                try:
                    assert client.get(url).status_code==401
                    break
                except (httpx.ConnectError, httpx.ConnectTimeout):
                    time.sleep(.2)
            assert client.get(url,headers={"Origin":"https://example.org","Authorization":"Bearer "+token}).status_code==401
        asyncio.run(probe())
    finally:
        if job is not None:
            win32job.TerminateJobObject(job,0)
            job.Close()
        if p.poll() is None:
            p.terminate()
        p.wait(10)
