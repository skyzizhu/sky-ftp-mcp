import asyncio
import hashlib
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
        return [os.environ["TEST_EXE"],"--mcp"]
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
            from mcp.types import ElicitResult
            prompts = []
            async def approve(ctx, params):
                assert "demo" in params.message
                prompts.append(params.message)
                return ElicitResult(action="accept", content={"confirm": True})

            async with ClientSession(r,w,elicitation_callback=approve) as session:
                assert (await session.initialize()).serverInfo.name=="CC Team FTP"
                tools = await session.list_tools()
                assert len(tools.tools)==22
                assert {"ftp_search_files","ftp_search_directories","ftp_get_tree","ftp_find_versions",
                        "ftp_index_status","ftp_refresh_index","ftp_statistics","ftp_cancel_refresh"} <= {t.name for t in tools.tools}
                async def call(name,fail=False,**kw):
                    if name!="list_servers":
                        kw.setdefault("server","demo")
                    result=await session.call_tool("ftp_"+name,kw)
                    assert result.isError==fail, (name,result.content)
                    assert "test-only" not in str(result)
                    if not fail:
                        return json.loads(result.content[0].text)
                async def execute(name, **kw):
                    preview = await call(name, **kw)
                    assert preview["dry_run"] and not preview["executed"]
                    before = len(prompts)
                    result = await call(name, **kw, dry_run=False, preview_id=preview["preview_id"])
                    assert len(prompts) == before + 1 and result["executed"]
                    return result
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
                await call("rename",True,source="/项目/sub/空",target="/项目/新",dry_run=False)
                assert (base/"项目/sub/空").exists()
                await execute("rename",source="/项目/sub/空",target="/项目/新")
                assert not (await call("search_files",query="空"))["entries"]
                assert (await call("search_files",query="新"))["entries"][0]["path"]=="/项目/新"
                assert (await call("stat",path="/项目/新"))["size"]==0
                assert (await call("list",path="/项目",kind="dir"))["total"]==1
                await call("delete",True,path="/项目",kind="dir")
                await execute("delete",path="/项目/sub",kind="dir")
                await call("delete",True,path="/项目/新",kind="file",dry_run=False)
                assert (base/"项目/新").exists()
                await execute("delete",path="/项目/新",kind="file")
                assert not (await call("search_files",query="新"))["entries"]
                uploaded=await call("upload_file",local_path="测试.txt",remote_path="/项目/t")
                digest=hashlib.sha256((local/"测试.txt").read_bytes()).hexdigest()
                assert uploaded["sha256"]==digest
                await call("upload_file",True,local_path="测试.txt",remote_path="/项目/t")
                assert (await call("read_file",path="/项目/t"))["untrusted_text"]=="你好 MCP"
                await call("download_file",True,remote_path="/项目/t",local_path="out/doc",expected_sha256="0"*64)
                assert not list((local/"out").iterdir())
                downloaded=await call("download_file",remote_path="/项目/t",local_path="out/doc",expected_sha256=digest)
                assert downloaded["sha256"]==digest
                assert "local_absolute_path" not in downloaded
                request = dict(remote_path="/项目/t", local_path="out/项目 原件.txt",
                               include_local_path=True, expected_sha256=digest)
                await call("download_file", True, server="ro", **request)
                preview = await call("download_file", dry_run=True, **request)
                assert "local_absolute_path" not in preview
                located = await call("download_file", **request)
                actual = Path(located["local_absolute_path"])
                assert actual.is_absolute() and actual == local.resolve() / request["local_path"]
                assert hashlib.sha256(actual.read_bytes()).hexdigest() == digest
                assert (local/"out/doc").read_bytes()==(local/"测试.txt").read_bytes()
                await call("download_file",True,remote_path="/项目/t",local_path="out/doc")
                await call("download_file",True,remote_path="/项目/t",local_path="../bad")
                await call("read_file",True,path="../outside")
                await call("delete",True,path="/",kind="dir")
                await call("upload_directory",local_path="目录",remote_path="/tree")
                assert not (base/"tree").exists()
                await execute("upload_directory",local_path="目录",remote_path="/tree")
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
                top=await call("search_files",sort="size",order="desc",min_size=1,limit=1)
                assert top["entries"][0]["path"]=="/tree/blob"
                stats=await call("statistics",group_by="extension",top_n=1,limit=1)
                assert stats["files"]==4 and stats["largest"][0]["size"]==len(binary)
                assert stats["next_offset"]==1 and stats["ranking_complete"]
                await call("statistics",True,modified_after="bad")
                job=await call("refresh_index",background=True,restart=True)
                for _ in range(100):
                    status=await call("index_status")
                    if status["job"]["state"]!="running":
                        break
                    await asyncio.sleep(.05)
                assert status["job"]["job_id"]==job["job"]["job_id"] and status["job"]["state"]=="ready"
                await call("cancel_refresh",True,job_id=job["job"]["job_id"])
                (base/"外部新增").mkdir()
                (base/"外部新增"/"交付.docx").write_bytes(b"from another client")
                added=await call("search_files",query="交付")
                assert added["miss_refresh"]=="retried"
                assert added["entries"][0]["path"]=="/外部新增/交付.docx"
                (tmp_path/"term-map.json").write_text(json.dumps([["TESTAB","外部新增","测试别名"]]),encoding="utf8")
                mapped=await call("search_files",query="TESTAB 交付",in_path=True)
                assert mapped["term_mapping"]=="applied" and mapped["entries"]==added["entries"]
                found=await call("search_directories",query="测试别名")
                assert found["entries"][0]["path"]=="/外部新增"
                literal=await call("search_files",query="TESTAB 交付",in_path=True,use_mapping=False)
                assert literal["term_mapping"]=="literal" and not literal["entries"]
                assert (await call("search_files",query="不存在"))["miss_refresh"]=="cooldown"
                await execute("download_directory",local_path="copy",remote_path="/tree")
                assert (local/"copy/blob").read_bytes()==binary
                assert (local/"copy/空").is_dir()
                assert (await call("move",source="/项目/t",destination_dir="/tree"))["path"]=="/tree/t"
                assert (base/"项目/t").exists() and not (base/"tree/t").exists()
                await call("move",True,server="ro",source="/项目/t",destination_dir="/",dry_run=False)
                await call("move",True,source="/tree",destination_dir="/tree/空",dry_run=False)
                await call("move",True,source="/tree",destination_dir="/不存在",dry_run=False)
                await call("move",True,source="/",destination_dir="/项目",dry_run=False)
                await call("move",True,source="/tree",destination_dir="/项目/t",dry_run=False)
                await execute("move",source="/项目/t",destination_dir="/tree")
                assert (base/"tree/t").is_file() and not (base/"项目/t").exists()
                await call("create_file",path="/项目/t")
                await call("move",True,source="/tree/t",destination_dir="/项目",dry_run=False)
                assert (base/"项目/t").stat().st_size==0 and (base/"tree/t").stat().st_size>0
                assert (await call("move",source="/tree/",destination_dir="/项目/"))["dry_run"]
                assert (await execute("move",source="/tree",destination_dir="/项目"))["type"]=="dir"
                assert (base/"项目/tree/空").is_dir() and not (base/"tree").exists()
                moved=await call("search_files",query="blob")
                assert [item["path"] for item in moved["entries"]]==["/项目/tree/blob"]
                assert (await execute("move",source="/项目/tree",destination_dir="/"))["path"]=="/tree"
                assert (await call("delete",path="/tree/blob",kind="file",dry_run=True))["dry_run"]
                assert (await call("rename",source="/tree/blob",target="/tree/new",dry_run=True))["dry_run"]
                assert (base/"tree/blob").read_bytes()==binary and not (base/"tree/new").exists()
                (base/"账号和密码.txt").write_bytes(b"fixture")
                await call("read_file",True,path="/账号和密码.txt")
                await call("download_file",True,remote_path="/账号和密码.txt",local_path="copy/no")
                assert (await call("list"))["skipped"]==1
                assert (await call("refresh_index",restart=True))["coverage"]=="partial"
                assert not (await call("search_files",query="密码"))["entries"]
    try:
        asyncio.run(check())
    finally:
        ftp.close_all()
        if "TEST_VAULT" in os.environ:
            vault().delete_password(VAULT+"."+sid,"test")
