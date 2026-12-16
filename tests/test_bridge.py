import asyncio
import json
import os
from pathlib import Path
import sys
import threading
import tomllib
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.handlers import FTPHandler
from pyftpdlib.servers import FTPServer
from ftp_mcp.config import filezilla, Site
from ftp_mcp.files import checked
from ftp_mcp.setup import snippet, FORMATS

def command():
    if "TEST_EXE" in os.environ:
        return [os.environ["TEST_EXE"]]
    return [sys.executable,"-m","ftp_mcp.server"]


@pytest.mark.parametrize("bad",["../a","a/../../b","C:/bad","x\\y","NUL.txt"," a.",".env.local",
                                "a/.ssh/key","a\nb","data:stream","a/.git/config"])
def test_guard(bad):
    with pytest.raises((ValueError,PermissionError)):
        checked(bad)


def test_import(tmp_path):
    xml = tmp_path/"sites.xml"
    xml.write_text("<FileZilla3><Servers><Folder><Server><Name>站点</Name><Host>localhost</Host>"
                   "<Protocol>1</Protocol><User>demo</User><Port>22</Port><Pass>NO</Pass>"
                   "</Server></Folder></Servers></FileZilla3>",encoding="utf8")
    assert filezilla(xml) == [("站点",dict(protocol="sftp",host="localhost",user="demo",port="22"))]
    assert tomllib.loads(snippet(FORMATS[0]))["mcp_servers"]["team_ftp"]
    assert json.loads(snippet(FORMATS[1]))["mcpServers"]["team_ftp"]
    assert json.loads(snippet(FORMATS[2]))["servers"]["team_ftp"]["type"]=="stdio"


def test_stdio(tmp_path):
    remote = tmp_path/"remote"
    base = remote/"scope"
    base.mkdir(parents=True)
    (remote/"outside").write_bytes(b"private")
    local = tmp_path/"local"
    (local/"目录"/"空").mkdir(parents=True)
    binary = bytes(range(256))*1024
    (local/"目录"/"blob").write_bytes(binary)
    (local/"测试.txt").write_text("你好 MCP", encoding="utf8")
    class Handler(FTPHandler):
        authorizer = DummyAuthorizer()
    Handler.authorizer.add_user("test","test-only",str(remote),perm="elradfmwMT")
    ftp = FTPServer(("127.0.0.1",0),Handler)
    threading.Thread(target=ftp.serve_forever,kwargs=dict(timeout=.05,handle_exit=False),daemon=True).start()
    site = Site(protocol="ftp",host="127.0.0.1",port=ftp.socket.getsockname()[1],user="test",
                root="/scope",local=str(local),password_env="TEST_FTP_SECRET").model_dump()
    (tmp_path/"sites.json").write_text(json.dumps({"ro":site,"demo":dict(site,write=True,download=True,delete=True)}))
    env = dict(FTP_MCP_HOME=str(tmp_path),TEST_FTP_SECRET="test-only",PYTHONUTF8="1")
    if "TEST_VAULT" in os.environ:
        from ftp_mcp.config import VAULT,vault
        import uuid
        sid = uuid.uuid4().hex
        vault().set_password(VAULT+"."+sid,"test","test-only")
        site.update(secret_id=sid,password_env="")
        (tmp_path/"sites.json").write_text(json.dumps({"ro":site,"demo":dict(site,write=True,download=True,delete=True)}))
    async def check():
        cmd,*args = command()
        async with stdio_client(StdioServerParameters(command=cmd,args=args,env=env)) as (r,w):
            async with ClientSession(r,w) as session:
                assert (await session.initialize()).serverInfo.name=="CC Team FTP"
                tools = await session.list_tools()
                assert len(tools.tools)==19
                assert {"ftp_search_files","ftp_search_directories","ftp_get_tree","ftp_find_versions",
                        "ftp_index_status","ftp_refresh_index"} <= {t.name for t in tools.tools}
                async def call(name,fail=False,**kw):
                    if name!="list_servers":
                        kw.setdefault("server","demo")
                    result=await session.call_tool("ftp_"+name,kw)
                    assert result.isError==fail, (name,result.content)
                    assert "test-only" not in str(result)
                    if not fail:
                        return json.loads(result.content[0].text)
                assert len((await call("list_servers"))["servers"])==2
                assert (await call("test_connection"))["entries"]==0
                assert (await call("index_status"))["index"]["state"]=="missing"
                assert (await call("refresh_index"))["index"]["state"]=="ready"
                await call("create_file",True,path="deny",server="ro")
                await call("create_directory",path="/项目/sub")
                await call("create_file",path="/项目/sub/空")
                assert (await call("search_files",query="空"))["entries"][0]["path"]=="/项目/sub/空"
                assert (await call("search_directories",query="项目"))["entries"][0]["path"]=="/项目"
                assert (await call("get_tree",path="/项目",max_depth=1))["entries"][0]["depth"]==1
                await call("rename",source="/项目/sub/空",target="/项目/新")
                assert not (await call("search_files",query="空"))["entries"]
                assert (await call("search_files",query="新"))["entries"][0]["path"]=="/项目/新"
                assert (await call("stat",path="/项目/新"))["size"]==0
                assert (await call("list",path="/项目",kind="dir"))["total"]==1
                await call("delete",True,path="/项目",kind="dir")
                await call("delete",path="/项目/sub",kind="dir")
                await call("delete",path="/项目/新",kind="file")
                assert not (await call("search_files",query="新"))["entries"]
                await call("upload_file",local_path="测试.txt",remote_path="/项目/t")
                await call("upload_file",True,local_path="测试.txt",remote_path="/项目/t")
                assert (await call("read_file",path="/项目/t"))["untrusted_text"]=="你好 MCP"
                await call("download_file",remote_path="/项目/t",local_path="out/doc")
                assert (local/"out/doc").read_bytes()==(local/"测试.txt").read_bytes()
                await call("download_file",True,remote_path="/项目/t",local_path="out/doc")
                await call("download_file",True,remote_path="/项目/t",local_path="../bad")
                await call("read_file",True,path="../outside")
                await call("delete",True,path="/",kind="dir")
                await call("upload_directory",local_path="目录",remote_path="/tree")
                assert not (base/"tree").exists()
                await call("upload_directory",local_path="目录",remote_path="/tree",dry_run=False)
                assert (await call("search_files",query="bl*",match="glob"))["entries"][0]["size"]==len(binary)
                await call("search_files",True,query="blob",path="../")
                await call("search_files",True,query="blob",limit=1000)
                assert not (await call("search_files",query="outside",server="ro"))["entries"]
                (base/"方案V10.docx").touch()
                (base/"方案V2.docx").touch()
                assert (await call("refresh_index",restart=True))["index"]["state"]=="ready"
                versions=await call("find_versions",filename="方案.docx")
                assert [r["version_hint"] for r in versions["entries"]]==["V10","V2"]
                assert versions["scanned_now"]==0
                (base/"外部新增").mkdir()
                (base/"外部新增"/"交付.docx").write_bytes(b"from another client")
                added=await call("search_files",query="交付")
                assert added["miss_refresh"]=="retried"
                assert added["entries"][0]["path"]=="/外部新增/交付.docx"
                assert (await call("search_files",query="不存在"))["miss_refresh"]=="cooldown"
                await call("download_directory",local_path="copy",remote_path="/tree",dry_run=False)
                assert (local/"copy/blob").read_bytes()==binary
                assert (local/"copy/空").is_dir()
    try:
        asyncio.run(check())
    finally:
        ftp.close_all()
        if "TEST_VAULT" in os.environ:
            vault().delete_password(VAULT+"."+sid,"test")
