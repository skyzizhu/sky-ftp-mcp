from copy import deepcopy
import ftplib
import pytest
from ftp_mcp import config, search
from ftp_mcp.transport import entry


class Store:
    def __init__(self):
        self.calls=[]
        self.data={"/r":[entry(x,"dir") for x in ["A","AB","空","市%场_部"]],
                   "/r/A":[entry("甲","dir"),entry("方案V2.DOCX","file",2,"20260505")],
                   "/r/A/甲":[entry("方案-V10.docx","file",11,"20260601"),
                            entry("方案（最终版）.docx","file",12,"20260701"),
                            entry("方案2026-07-01.pdf","file",120,"20260702")],
                   "/r/AB":[entry("方案V100.docx","file",100,"20261001")],
                   "/r/空":[],
                   "/r/市%场_部":[entry("年度 预算.xlsx","file",20)]}

    def list(self,path):
        self.calls.append(path)
        result=self.data[path]
        if isinstance(result,Exception):
            raise result
        return deepcopy(result)

    def get(self,*args):
        raise AssertionError("Indexing cannot read file bodies")


@pytest.fixture
def data(tmp_path,monkeypatch):
    monkeypatch.setattr(config,"HOME",tmp_path)
    site=config.Site(user="tester",host="example.invalid",port=21,root="/r",protocol="ftps")
    store=Store()
    def run(*args,**kwargs):
        return search.Index(site,store,"one").execute(*args,**kwargs)
    return store,run,site


def paths(result):
    return [r["path"] for r in result["entries"]]


def test_reuse_and_filter(data):
    store,run,site=data
    result=run("files",query="方案 docx",limit=2)
    assert result["coverage"]=="complete" and result["index"]["files"]==6
    assert result["next_offset"]==2 and len(store.calls)==len(store.data)
    pages=paths(result)+paths(run("files",query="方案 docx",offset=2))
    assert len(set(pages))==4
    store.calls.clear()
    res=run("files",query="方案-v10.DOCX",match="exact")
    assert paths(res)==["/A/甲/方案-V10.docx"] and res["scanned_now"]==0
    assert store.calls==["/r","/r/A","/r/A/甲"]
    assert paths(run("files",query="甲 方案",extension=".pdf,docx",in_path=True,sort="modified"))[0].endswith(".pdf")
    assert paths(run("files",query="*v?.docx",match="glob"))==["/A/方案V2.DOCX"]
    assert paths(run("files",path="/市%场_部",query="预算"))==["/市%场_部/年度 预算.xlsx"]
    assert paths(run("directories",query="甲"))==["/A/甲"]
    assert paths(run("directories",query="空"))==["/空"]
    assert paths(run("directories",query="A",match="exact"))==["/A"]
    assert not paths(run("files",query="' OR 1=1 --"))
    assert not paths(run("files",query="A",path="/空",in_path=True))
    assert paths(run("tree",max_depth=1,dirs_only=True))==["/A","/AB","/市%场_部","/空"]


def test_tree_scope_and_versions(data):
    store,run,_=data
    assert paths(run("tree",path="/A",max_depth=1,dirs_only=True))==["/A/甲"]
    assert store.calls==["/r","/r/A"]
    assert run("status")["index"]["state"]=="missing"
    assert run("status",path="/A")["index"]["state"]=="building"
    result=run("versions",path="/A",query="方案V2.docx")
    assert [r["version_hint"] for r in result["entries"]]==["V10","V2","最终版"]
    assert len(paths(run("versions",path="/A",query="方案")))==4
    assert len(paths(run("versions",query="方案")))==5
    assert run("status")["index"]["state"]=="ready"


def test_permissions_and_metadata(data):
    store,run,site=data
    store.data["/r"] += [entry("../outside","dir"),entry(".ssh","dir"),entry("symlink","other"),
                         entry(".env","file"),entry("secret.key","file"),entry("无权","dir")]
    store.data["/r/无权"]=ftplib.error_perm("550 denied")
    result=run("files",query="方案")
    assert result["coverage"]=="partial" and result["index"]["inaccessible"]==1
    assert result["index"]["skipped"]==5
    assert "/r/.ssh" not in store.calls and "/r/symlink" not in store.calls
    store.data["/r/A"]=PermissionError("revoked")
    res=run("files",query="V10.")
    assert not paths(res) and res["coverage"]=="partial" and res["index"]["inaccessible"]==2
    store.data["/r"]=PermissionError("revoked")
    with pytest.raises(PermissionError):
        run("files",query="方案")
    for field,new in [("user","someone"),("host","new.invalid"),("secret_id","0"*32),("root","/r/A")]:
        assert search.keypath("one",site)!=search.keypath("one",site.model_copy(update={field:new}))
    with pytest.raises(ValueError):
        run("files",query="x",path="../")
    with pytest.raises(PermissionError):
        run("files",query="x",path="/.ssh")


def test_refresh_and_ttl(data,monkeypatch):
    store,run,site=data
    search.configure("one",site,15,False,0)
    run("refresh")
    store.data["/r/空"].append(entry("新增.doc","file"))
    assert not paths(run("files",query="新增"))
    run("refresh",restart=True,path="/空")
    assert paths(run("files",query="新增"))==["/空/新增.doc"]
    store.data["/r/空"]=[]
    res=run("files",query="新增")
    assert not paths(res) and res["stale_skipped"]==1
    store.data["/r/AB"]=[entry("更新.doc","file")]
    later=search.time.time()+search.TTL+1
    monkeypatch.setattr(search.time,"time",lambda:later)
    assert run("status")["index"]["pending"]==len(store.data)
    assert paths(run("files",query="更新"))==["/AB/更新.doc"]
    assert run("status")["index"]["files"]==6


def test_resume_and_invalidate(data,monkeypatch):
    store,run,site=data
    ticks=iter(range(1000))
    monkeypatch.setattr(search.time,"monotonic",lambda:next(ticks))
    result=run("refresh",seconds=1)
    assert result["index"]["pending"]>0 and result["coverage"]=="partial"
    for _ in range(10):
        result=run("refresh",seconds=1)
        if result["index"]["state"]=="ready":
            break
    assert result["coverage"]=="complete"
    store.data["/r/A"].append(entry("新方案.md","file"))
    search.invalidate("one",site,["/A/新方案.md"])
    assert run("status")["index"]["pending"]==1
    assert paths(run("files",query="新方案"))==["/A/新方案.md"]
    store.data["/r"]=[r for r in store.data["/r"] if r["name"]!="A"]
    search.invalidate("one",site,["/A"])
    assert paths(run("files",query="方案"))==["/AB/方案V100.docx"]


def test_scan_round_longer_than_ttl(data,monkeypatch):
    store,run,_=data
    ticks=iter(range(1000))
    clock=[10000.0]
    monkeypatch.setattr(search.time,"monotonic",lambda:next(ticks))
    monkeypatch.setattr(search.time,"time",lambda:clock[0])
    for _ in range(len(store.data)):
        clock[0]+=search.TTL+1
        result=run("refresh",seconds=1)
    assert result["index"]["state"]=="ready"
    assert run("status")["index"]["pending"]==0
    assert run("files",query="预算")["scanned_now"]==0
    assert run("files",query="不存在")["miss_refresh"]=="cooldown"
    clock[0]+=search.TTL+1
    assert run("status")["index"]["pending"]==len(store.data)


def test_missing_directory_and_permissions(data):
    store,run,_=data
    run("refresh")
    store.data["/r/A"]=PermissionError("revoked")
    result=run("refresh",restart=True)
    assert result["index"]["inaccessible"]==1
    assert result["index"]["files"]==2
    assert not paths(run("files",query="V10."))
    with pytest.raises(PermissionError):
        run("files",query="方案",path="/A")


@pytest.mark.parametrize("args",[dict(query=""),dict(query="x",offset=-1),dict(query="x",limit=999),
                                  dict(query="x",extension="a/b"),dict(query="x",max_depth=0)])
def test_invalid_query(data,args):
    with pytest.raises(ValueError):
        data[1]("files",**args)
    assert not data[0].calls


def test_external_file_miss_and_scope(data,monkeypatch):
    store,run,site=data
    run("refresh")
    store.data["/r/空"].append(entry("新增.doc","file"))
    store.calls.clear()
    res=run("files",path="/空",query="新增")
    assert res["miss_refresh"]=="retried" and paths(res)==["/空/新增.doc"]
    assert all(p in ("/r","/r/空") for p in store.calls)
    res=run("files",path="/空",query="不存在")
    assert res["miss_refresh"]=="cooldown" and res["scanned_now"]==0
    assert "miss_refresh" not in run("files",path="/空",query="不存在",offset=1)
    assert "miss_refresh" not in run("tree",path="/空",dirs_only=True)
    later=search.time.time()+61
    monkeypatch.setattr(search.time,"time",lambda:later)
    store.data["/r/空"].append(entry("年报V2.docx","file"))
    assert paths(run("versions",query="年报",path="/空"))==["/空/年报V2.docx"]
    assert "miss_refresh" not in run("files",query="新增")
    assert search.Index(site,None,"two").execute("local_status")["index"]["state"]=="missing"


def test_external_move_and_delete(data):
    store,run,_=data
    run("refresh")
    store.data["/r/A"]=[r for r in store.data["/r/A"] if r["name"]!="甲"]
    store.data["/r/AB"].append(entry("已归档","dir"))
    store.data["/r/AB/已归档"]=store.data.pop("/r/A/甲")
    # An obsolete hit must be checked using the live parent before retrying.
    result=run("files",query="方案-V10.")
    assert paths(result)==["/AB/已归档/方案-V10.docx"]
    assert result["miss_refresh"]=="retried"
    assert paths(run("directories",query="已归档"))==["/AB/已归档"]
    store.data["/r/AB/已归档"]=[]
    assert not paths(run("files",query="方案-V10."))
    run("refresh",restart=True)
    assert run("status")["index"]["files"]==3


def test_policy_ttl_rebuild_clear(data,monkeypatch):
    store,run,site=data
    search.configure("one",site,2,False,15)
    assert run("refresh")["index"]["ttl_seconds"]==120
    later=search.time.time()+121
    monkeypatch.setattr(search.time,"time",lambda:later)
    assert run("status")["index"]["pending"]==len(store.data)
    assert run("refresh",rebuild=True)["index"]["files"]==6
    assert run("status")["index"]["schedule_seconds"]==900
    store.data["/r"]=PermissionError("denied")
    with pytest.raises(PermissionError):
        run("refresh",rebuild=True)
    assert run("local_status")["index"]["files"]==6
    search.clear_local("one",site)
    info=run("local_status")["index"]
    assert info["files"]==0 and info["state"]=="missing" and info["schedule_seconds"]==0
    assert info["ttl_seconds"]==120 and not info["refresh_on_miss"]
    for ttl,period in [(0,15),(15,4),(1441,0),(5,1441)]:
        with pytest.raises(ValueError):
            search.configure("one",site,ttl,True,period)


def test_due_claim_and_cancellation(data,monkeypatch):
    from ftp_mcp import maintenance as m
    store,run,site=data
    clock=[10000.0]
    monkeypatch.setattr(search.time,"time",lambda:clock[0])
    assert not m.claim("one",site)
    search.configure("one",site,15,True,5)
    assert not m.claim("one",site)
    clock[0]+=301
    token,resume=m.claim("one",site)
    assert not resume and not m.claim("one",site)
    m.finish("one",site,token,"building")
    clock[0]+=3
    token,resume=m.claim("one",site)
    assert resume and not m.claim("one",site)
    clock[0]+=m.LEASE+1
    other,_=m.claim("one",site)
    assert other!=token
    with pytest.raises(InterruptedError):
        run("refresh",ticket=token)
    search.configure("one",site,15,True,0)
    with pytest.raises(InterruptedError):
        run("refresh",ticket=other)
    m.finish("one",site,other,"failed")
    assert not m.claim("one",site)
    assert not run("local_status")["index"]["last_scheduled_result"]


def test_schedule_updates_even_with_long_ttl(data,monkeypatch):
    from contextlib import nullcontext
    from ftp_mcp import maintenance as m
    store,run,site=data
    clock=[10000.0]
    monkeypatch.setattr(search.time,"time",lambda:clock[0])
    monkeypatch.setattr(config,"sites",lambda:{"one":site})
    monkeypatch.setattr(m,"connect",lambda s:nullcontext(store))
    search.configure("one",site,60,False,5)
    run("refresh")
    store.data["/r/空"].append(entry("会议资料.doc","file"))
    assert not paths(run("files",query="会议"))
    clock[0]+=305
    m.tick("one",site)
    assert paths(run("files",query="会议"))==["/空/会议资料.doc"]
    assert run("status")["index"]["last_scheduled_result"]=="ready"
    clock[0]+=335
    store.data["/r"]=PermissionError()
    m.tick("one",site)
    assert run("local_status")["index"]["last_scheduled_result"]=="failed"
    assert not m.claim("one",site)
