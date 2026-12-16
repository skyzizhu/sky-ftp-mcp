"""Cooperative metadata refresh for the settings window and running MCP processes."""
from contextlib import closing, contextmanager
import logging
import random
import threading
import time
import uuid

from . import config
from .search import Index, keypath, open_db, policy
from .transport import connect

log = logging.getLogger("ftp_mcp.audit")
LEASE = 120
POLL = 15


def local_status(alias,site):
    return Index(site,None,alias).execute("local_status")["index"]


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
        if not row["interval"] or row["due"]>now:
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
