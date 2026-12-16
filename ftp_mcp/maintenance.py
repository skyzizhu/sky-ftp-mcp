"""Cooperative metadata refresh for the settings window and running MCP processes."""
from contextlib import closing, contextmanager
import logging
import random
import threading
import time
import uuid

from . import config
from .search import Index, MAX_DEPTH
from .index_db import keypath, open_db, policy, active_job, current_job, relative, depth
from .transport import connect

log = logging.getLogger("ftp_mcp.audit")
LEASE = 120
POLL = 15


def local_status(alias,site):
    return Index(site,None,alias).execute("local_status")["index"]


def start_refresh(alias,site,path,seconds,restart):
    """Reserve one on-demand job per local index, even across MCP processes."""
    path = relative(path,site.exclude_patterns)
    if depth(path)>=MAX_DEPTH or not 1<=seconds<=30:
        raise ValueError("目录深度须小于 64，seconds 为 1..30")
    job_id = uuid.uuid4().hex
    with closing(open_db(alias,site)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        job = active_job(db)
        if job:
            return dict(server=alias,started=False,job=job,hint="已有后台任务，未重复启动。请检查任务路径。")
        db.execute("INSERT OR REPLACE INTO refresh_job(id,job_id,path,state,updated) VALUES(1,?,?,'running',?)",
                   (job_id,path,time.time()))
        job = current_job(db)
    worker = threading.Thread(target=refresh_loop,args=(alias,site,path,seconds,restart,job_id),
                              daemon=True,name="ftp-refresh")
    try:
        worker.start()
    except RuntimeError:
        update_job(alias,site,job_id,"failed",error="启动后台线程失败")
        raise
    return dict(server=alias,started=True,job=job,hint="用 ftp_index_status 查询同一路径。保持 MCP 进程运行。")


def cancel_refresh(alias,site,job_id):
    with closing(open_db(alias,site)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        job = active_job(db)
        if not job or job["job_id"]!=job_id:
            raise ValueError("任务已结束或标识不匹配，请刷新索引状态")
        db.execute("UPDATE refresh_job SET state='stopping'")
        return dict(server=alias,job=current_job(db),hint="当前网络请求结束后停止。已扫描目录会保留。")


def update_job(alias,site,job_id,state,error=None):
    with closing(open_db(alias,site)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        job = active_job(db)
        if not job or job["job_id"]!=job_id:
            return False
        if job["state"]=="stopping":
            state,error = "cancelled",None
        db.execute("UPDATE refresh_job SET state=?,updated=?,error=?",(state,time.time(),error))
        return state=="running"


def refresh_loop(alias,site,path,seconds,restart,job_id):
    try:
        while True:
            if config.sites().get(alias)!=site:
                raise InterruptedError
            with connect(site) as store:
                result = Index(site,store,alias).execute("refresh",path=path,seconds=min(5,seconds),
                                                       restart=restart,job_id=job_id)
            restart = False
            state = "running" if result["index"]["pending"] else result["index"]["state"]
            if not update_job(alias,site,job_id,state):
                log.info("%r background index %s",alias,state)
                return
    except InterruptedError:
        update_job(alias,site,job_id,"cancelled")
    except Exception as exc:
        log.warning("%r background index failed %s",alias,type(exc).__name__)
        update_job(alias,site,job_id,"failed",error="请检查连接、路径与权限 ("+type(exc).__name__+")")


def claim(alias,site):
    """Only one Agent on a machine claims the same due batch. No login for disabled sites."""
    if not keypath(alias,site).is_file():
        return None
    with closing(open_db(alias,site)) as db,db:
        now = time.time()
        settings = policy(db)
        if not settings["interval"] or settings["due"]>now:
            return None
        ticket = uuid.uuid4().hex
        db.execute("BEGIN IMMEDIATE")
        row = policy(db)
        if not row["interval"] or row["due"]>now or active_job(db):
            return None
        db.execute("UPDATE policy SET due=?,ticket=?,last_result='running'",(now+LEASE,ticket))
        return ticket, bool(row["resume"])


def finish(alias,site,ticket,outcome):
    """A short lease recovers from crashes. Reconfiguration invalidates an old ticket."""
    with closing(open_db(alias,site)) as db,db:
        db.execute("BEGIN IMMEDIATE")
        row = policy(db)
        if row["ticket"]!=ticket:
            return
        more = outcome=="building"
        # Spread periodic work between workstations, including failed login retries.
        delay = 2 if more else row["interval"]+random.uniform(0,30)
        db.execute("UPDATE policy SET ticket='', due=?,resume=?,last_result=? WHERE ticket=?",
                   (time.time()+delay,int(more),outcome,ticket))


def tick(alias,site):
    job = claim(alias,site)
    if not job:
        return False
    ticket,resume = job
    outcome = "failed"
    try:
        if config.sites().get(alias)!=site:
            return False
        with connect(site) as store:
            index=Index(site,store,alias)
            result=index.execute("refresh",seconds=4,restart=not resume,ticket=ticket)
            outcome=result["index"]["state"]
        log.info("%r scheduled index %s",alias,outcome)
        return outcome=="building"
    except Exception as exc:
        log.warning("%r scheduled index failed %s",alias,type(exc).__name__)
        return False
    finally:
        finish(alias,site,ticket,outcome)


def loop(stop):
    # No Windows service or login task. Work is scoped to the MCP process.
    delay=random.uniform(1,POLL)
    while not stop.wait(delay):
        delay=POLL
        try:
            records=config.sites()
        except Exception as exc:
            log.warning("index schedule config %s",type(exc).__name__)
            continue
        for alias,site in records.items():
            if stop.is_set():
                return
            try:
                if tick(alias,site):
                    delay=2
            except Exception as exc:
                log.warning("%r index scheduler %s",alias,type(exc).__name__)


@contextmanager
def scheduler():
    stop=threading.Event()
    worker=threading.Thread(target=loop,args=(stop,),daemon=True,name="ftp-index")
    worker.start()
    try:
        yield
    finally:
        stop.set()
        worker.join(timeout=1)


def manual(alias,site,action,stop,report):
    """Refresh one station in bounded batches, allowing cancellation and UI progress."""
    if config.sites().get(alias)!=site:
        raise ValueError("站点已更改，请重新选择")
    if action not in ("refresh","resume","rebuild"):
        raise ValueError("未知索引操作")
    with connect(site) as store:
        first=True
        while not stop.is_set():
            if config.sites().get(alias)!=site:
                raise ValueError("站点配置已更改，已停止本次更新")
            result=Index(site,store,alias).execute("refresh",seconds=2,
                    restart=first and action=="refresh",rebuild=first and action=="rebuild")
            first=False
            report(result["index"])
            if not result["index"]["pending"]:
                return
