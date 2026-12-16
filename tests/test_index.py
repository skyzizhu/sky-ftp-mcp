from copy import deepcopy
import ftplib
import pytest
from ftp_mcp import config, search, index_db, versions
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
        assert index_db.keypath("one",site)!=index_db.keypath("one",site.model_copy(update={field:new}))
    with pytest.raises(ValueError):
        run("files",query="x",path="../")
    with pytest.raises(PermissionError):
        run("files",query="x",path="/.ssh")


def test_refresh_and_ttl(data,monkeypatch):
    store,run,site=data
    index_db.configure("one",site,15,False,0)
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
    index_db.invalidate("one",site,["/A/新方案.md"])
    assert run("status")["index"]["pending"]==1
    assert paths(run("files",query="新方案"))==["/A/新方案.md"]
    store.data["/r"]=[r for r in store.data["/r"] if r["name"]!="A"]
    index_db.invalidate("one",site,["/A"])
    assert paths(run("files",query="方案"))==["/AB/方案V100.docx"]


def test_moving_parent_of_scoped_index(data):
    store,run,site=data
    run("refresh",path="/A/甲")
    assert run("local_status")["index"]["files"]==3
    index_db.invalidate("one",site,["/A","/new/A"])
    assert run("local_status")["index"]["files"]==0
    assert run("local_status",path="/A/甲")["index"]["state"]=="missing"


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
    index_db.configure("one",site,2,False,15)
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
    index_db.clear_local("one",site)
    info=run("local_status")["index"]
    assert info["files"]==0 and info["state"]=="missing" and info["schedule_seconds"]==0
    assert info["ttl_seconds"]==120 and not info["refresh_on_miss"]
    for ttl,period in [(0,15),(15,4),(1441,0),(5,1441)]:
        with pytest.raises(ValueError):
            index_db.configure("one",site,ttl,True,period)


def test_due_claim_and_cancellation(data,monkeypatch):
    from ftp_mcp import maintenance as m
    store,run,site=data
    clock=[10000.0]
    monkeypatch.setattr(search.time,"time",lambda:clock[0])
    assert not m.claim("one",site)
    index_db.configure("one",site,15,True,5)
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
    index_db.configure("one",site,15,True,0)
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
    index_db.configure("one",site,60,False,5)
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


def test_revision_prefix_and_title_fragments(data):
    store,run,_=data
    title="示范园区能耗监测技术规范"
    labels=["1.0.0","1.0.1","1.0.2","1.0.2","1.0.3","1.0.10"]
    names=[f"{v} 《{title}》{extra}.docx" for v,extra in
           zip(labels,["",""," 甲组"," 甲组 0121"," 乙组",""])]
    store.data["/r/A"] += [entry(n,"file") for n in names]
    for q in ["能耗监测",title,names[0],"1.0.0 "+title,"《"+title+"》"]:
        hits=run("versions",query=q)["entries"]
        assert [h["version_hint"].split()[0] for h in hits]==list(reversed(labels))
        assert {h["version_group"] for h in hits}=={title}
        assert hits[0]["match_basis"]==("partial_title" if q=="能耗监测" else "exact_title")
    store.data["/r/A"] += [entry("项目42-能耗监测-v2.docx","file"),entry(title+".pdf","file")]
    run("refresh",restart=True)
    assert len(run("versions",query=title,match="exact")["entries"])==7
    assert len(run("versions",query=names[0])["entries"])==6
    assert {r["version_group"] for r in run("versions",query="能耗监测")["entries"]}=={title,"项目42能耗监测"}
    store.data["/r/A"].append(entry("A-"+title+".pdf","file"))
    assert run("versions",query=title,limit=1,restart=True)["entries"][0]["match_basis"]=="exact_title"
    assert versions.file_fields("《规范》1.2.3.docx")[1:3]==("规范","1.2.3")
    assert versions.file_fields("20260201-规范-定稿.pdf")[1:3]==("规范","20260201 定稿")
    assert versions.file_fields("文件.7z")[0]=="7z"


def test_upgrade_in_place_without_crawl(data):
    from contextlib import closing
    store,run,site=data
    store.data["/r/A"].append(entry("1.0.1 《服务指南》 甲.docx","file",5,"20260101160000"))
    index_db.configure("one",site,31,False,60)
    run("refresh")
    with closing(index_db.open_db("one",site)) as db,db:
        db.execute("PRAGMA user_version=0")
        db.execute("UPDATE items SET family='old',tag='',verkey='',modified='20260101160000' WHERE size=5")
        db.execute("UPDATE items SET name='PASSWORD.txt',path='/PASSWORD.txt' WHERE size=100")
        db.execute("UPDATE items SET name='账号和密码',path='/账号和密码' WHERE path='/空'")
        db.execute("UPDATE dirs SET path='/账号和密码' WHERE path='/空'")
    store.calls.clear()
    info=run("local_status")["index"]
    assert not store.calls and info["ttl_seconds"]==31*60 and info["schedule_seconds"]==3600
    assert info["files"]==6 and info["pending"]==0 and info["skipped"]==2
    result=run("versions",query="服务指南")
    assert result["scanned_now"]==0 and result["entries"][0]["version_hint"]=="1.0.1"
    with closing(index_db.open_db("one",site)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0]==1
        assert not db.execute("SELECT * FROM dirs WHERE path='/账号和密码'").fetchone()
        assert not db.execute("SELECT * FROM items WHERE path='/PASSWORD.txt'").fetchone()


def test_filters_time_size_and_stable_order(data):
    store,run,_=data
    store.data["/r/空"] = [
        entry("A.log","file",4,"20261201000000.900"),
        entry("B.log","file",4,"2026-12-01T08:00:01+08:00"),
        entry("C.log","file",0,"20261130235959"),
        entry("D.log","file",None,"bad timestamp")]
    def logs(**opts):
        return [x["name"] for x in run("files",query=".log",**opts)["entries"]]
    assert logs(sort="size")==["A.log","B.log","C.log","D.log"]
    assert logs(sort="size",order="asc")==["C.log","A.log","B.log","D.log"]
    assert logs(sort="modified")==["B.log","A.log","C.log","D.log"]
    assert logs(sort="name",order="desc")==["D.log","C.log","B.log","A.log"]
    assert logs(min_size=4,max_size=4,modified_after="2026-12-01",
                modified_before="2026-12-01T08:00:01+08:00")==["A.log"]
    assert logs(max_size=0)==["C.log"]
    assert logs(modified_before="2026-12-01")==["C.log"]
    filtered=run("statistics",query="log",modified_before="2026-12-01",top_n=1)
    assert filtered["metadata_unavailable"]==1 and filtered["coverage"]=="partial"
    assert filtered["files"]==1 and not filtered["ranking_complete"]
    for opts in [dict(min_size=-1),dict(max_size=2**63),dict(max_size=4,min_size=5),
                 dict(modified_before="bad"),dict(modified_after="2026-02-30"),
                 dict(modified_before="2026-01-01",modified_after="2026-01-01"),
                 dict(sort="invalid"),dict(order="invalid")]:
        with pytest.raises(ValueError):
            logs(**opts)
    store.data["/r/空"][0]["size"]=100
    result=run("files",query=".log",max_size=4)
    assert result["stale_skipped"]==1 and result["coverage"]=="partial"
    assert all(r["size"]<=4 for r in result["entries"])


def test_statistics_whole_index_even_with_group_pagination(data):
    store,run,_=data
    big=856*1024**2
    store.data["/r/A/甲"].append(entry("深层.pptx","file",big,"20261231235959"))
    store.data["/r"] += [entry("甲.ppt","file",None),entry("乙.pptx","file",2,"2026-05-02T03:30:00Z")]
    result=run("statistics",limit=1,top_n=2)
    assert result["files"]==9 and result["known_bytes"]==big+267
    assert result["unknown_size"]==1 and result["unknown_modified"]==2
    assert result["next_offset"]==1 and result["groups"][0]["bucket"]=="docx"
    assert result["empty_directories"]==1
    assert [x["size"] for x in result["largest"]]==[big,120] and not result["ranking_complete"]
    assert run("statistics",offset=1,limit=1)["files"]==9
    result=run("statistics",group_by="directory",extension="ppt,pptx")
    assert [(g["bucket"],g["files"]) for g in result["groups"]]==[("/",2),("/A",1)]
    result=run("statistics",group_by="month",path="/A",min_size=100,top_n=1)
    assert result["files"]==2 and result["ranking_complete"]
    assert result["largest"][0]["path"]=="/A/甲/深层.pptx"
    assert [g["bucket"] for g in result["groups"]]==["2026-07","2026-12"]
    assert run("statistics",group_by="size")["groups"][0]["bucket"]=="<1 MiB"
    assert run("statistics",query="方案",modified_after="2026-06-01",extension="docx")["files"]==3
    assert run("statistics",path="/空",group_by="none")["files"]==0
    assert run("statistics",path="/A",group_by="directory")["groups"][0]["bucket"]=="/A/甲"
    store.data["/r/A/甲"]=PermissionError()
    result=run("statistics",restart=True,top_n=2)
    assert result["coverage"]=="partial" and not result["ranking_complete"]
    assert result["empty_directories"]==1 and result["index"]["inaccessible"]==1


def test_excluded_names_and_subtrees(data,tmp_path):
    from ftp_mcp.files import Files
    store,run,site=data
    blocked=["账号和密码.txt","登录密码.xlsx","PrOd-PASSWORD.csv","Credentials.zip","密钥备份","账号密码"]
    store.data["/r"] += [entry(name,"file",10) for name in blocked]
    store.data["/r"] += [entry("凭据","dir")]
    store.data["/r/凭据"]=[entry("清单.md","file",1)]
    store.data["/r/A"] += [entry("secret.key","file",5)]
    site.local=str(tmp_path)
    fs=Files(site,store)
    assert fs.listing("/","all",0,100)["skipped"]==len(blocked)
    for name in blocked:
        with pytest.raises(PermissionError):
            fs.read("/"+name,"utf-8")
        with pytest.raises(PermissionError):
            fs.transfer("copy","/"+name,False,False,True)
    with pytest.raises(PermissionError):
        fs.transfer("copy","/A",False,True,True)
    assert run("statistics")["files"]==7
    old=index_db.keypath("one",site)
    site.exclude_patterns+=("凭据",)
    assert old!=index_db.keypath("one",site)
    store.calls.clear()
    assert run("statistics")["files"]==6 and "/r/凭据" not in store.calls
    assert not run("files",query="清单")["entries"]
    with pytest.raises(PermissionError):
        run("statistics",path="/凭据")
    with pytest.raises(PermissionError):
        fs.lookup("/凭据/清单.md")
    with pytest.raises(PermissionError):
        fs.lookup("/凭据","new")
    with pytest.raises(PermissionError):
        fs.delete("/A","dir")
    with pytest.raises(ValueError):
        config.Site(**dict(site.model_dump(),exclude_patterns=["a/b"]))


def test_background_progress_dedup_cancel_and_resume(data,monkeypatch):
    import threading
    import time
    from contextlib import nullcontext,closing
    from ftp_mcp import maintenance as m
    store,run,site=data
    monkeypatch.setattr(config,"sites",lambda:{"one":site})
    monkeypatch.setattr(m,"connect",lambda s:nullcontext(store))
    entered,release=threading.Event(),threading.Event()
    original=store.list
    def slow(path):
        if path=="/r/A":
            entered.set()
            assert release.wait(8)
        return original(path)
    def wait_done():
        for _ in range(100):
            res=run("local_status")
            if res["job"]["state"] not in ("running","stopping"):
                return res
            time.sleep(.03)
        pytest.fail("job did not finish")
    store.list=slow
    start=m.start_refresh("one",site,"/",2,True)
    try:
        assert start["started"] and entered.wait(5)
        duplicate=m.start_refresh("one",site,"/A",1,True)
        token=start["job"]["job_id"]
        assert not duplicate["started"] and duplicate["job"]["job_id"]==token
        progress=run("local_status")
        assert progress["index"]["processed_directories"]==1 and progress["index"]["pending"]==4
        partial=run("statistics",top_n=5)
        assert partial["coverage"]=="partial" and not partial["ranking_complete"]
        with pytest.raises(ValueError):
            m.cancel_refresh("one",site,"stale")
        assert m.cancel_refresh("one",site,token)["job"]["state"]=="stopping"
    finally:
        release.set()
    cancelled=wait_done()
    assert cancelled["job"]["state"]=="cancelled" and cancelled["job"]["scanned"]==1
    assert m.start_refresh("one",site,"/",1,False)["started"]
    done=wait_done()
    assert done["job"]["state"]=="ready" and done["job"]["scanned"]==5
    assert done["index"]["files"]==6 and done["coverage"]=="complete"
    store.data["/r"]=PermissionError("private error")
    m.start_refresh("one",site,"/",1,True)
    failed=wait_done()["job"]
    assert failed["state"]=="failed" and "private error" not in failed["error"]
    with closing(index_db.open_db("one",site)) as db,db:
        db.execute("UPDATE refresh_job SET updated=1,state='running'")
    assert run("local_status")["job"]["state"]=="interrupted"
    index_db.clear_local("one",site)
    assert "job" not in run("local_status")
