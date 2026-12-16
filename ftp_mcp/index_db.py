"""Local SQLite lifecycle, migration, invalidation and refresh policy."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import sqlite3
import time

from . import config
from .files import checked, child
from .metadata import normalized_time
from .versions import file_fields, fold

JOB_LEASE = 120
MISS_COOLDOWN = 60

# Each directory is both a queue item and a record of the last listing attempt.
# Paths are relative to the configured root, including a leading slash.
SCHEMA = """
CREATE TABLE IF NOT EXISTS policy (
    id INTEGER PRIMARY KEY CHECK(id=1), ttl INTEGER NOT NULL DEFAULT 900,
    on_miss INTEGER NOT NULL DEFAULT 1, interval INTEGER NOT NULL DEFAULT 0,
    due REAL NOT NULL DEFAULT 0, ticket TEXT DEFAULT '', resume INTEGER DEFAULT 0,
    last_result TEXT DEFAULT ''
);
INSERT OR IGNORE INTO policy(id) SELECT 1 WHERE NOT EXISTS (SELECT 1 FROM policy);
CREATE TABLE IF NOT EXISTS miss_checks (base TEXT PRIMARY KEY, checked REAL NOT NULL);
CREATE TABLE IF NOT EXISTS refresh_job (
    id INTEGER PRIMARY KEY CHECK(id=1), job_id TEXT, path TEXT, state TEXT,
    updated REAL, scanned INTEGER DEFAULT 0, error TEXT
);
CREATE TABLE IF NOT EXISTS dirs (
    path TEXT PRIMARY KEY, depth INTEGER NOT NULL, scanned REAL DEFAULT 0,
    failed INTEGER DEFAULT 0, skipped INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS due ON dirs(scanned,depth,path);
CREATE TABLE IF NOT EXISTS rounds (
    base TEXT, levels INTEGER, cutoff REAL, finished REAL,
    PRIMARY KEY(base,levels)
);
CREATE TABLE IF NOT EXISTS items (
    path TEXT PRIMARY KEY, parent TEXT, depth INTEGER, kind TEXT, name TEXT,
    folded TEXT, ext TEXT, family TEXT, tag TEXT, verkey TEXT,
    size INTEGER, modified TEXT
);
CREATE INDEX IF NOT EXISTS parent_idx ON items(parent);
CREATE INDEX IF NOT EXISTS names ON items(kind,folded);
CREATE INDEX IF NOT EXISTS kind_paths ON items(kind,path);
CREATE INDEX IF NOT EXISTS families ON items(family,ext);
CREATE INDEX IF NOT EXISTS extensions ON items(kind,ext);
CREATE INDEX IF NOT EXISTS chronology ON items(kind,modified DESC,path);
"""

# A path prefix ending in slash has the exclusive upper bound ending in '0'.
# A binary range avoids LIKE wildcards in user-supplied directory names.
def bounds(base):
    return base.rstrip("/")+"/", base.rstrip("/")+"0"


def keypath(server,site):
    fields = ("protocol","host","port","root","user","secret_id","password_env","encoding","pin","tls_sha256")
    identity = [server, *[getattr(site,k) for k in fields]]
    if site.exclude_patterns != config.DEFAULT_EXCLUDES:
        identity.append(site.exclude_patterns)
    key = json.dumps(identity,ensure_ascii=False)
    # Limit the pathname for Windows SQLite journal/WAL sidecars in long profile directories.
    return config.HOME/"index-v1"/(hashlib.sha256(key.encode()).hexdigest()[:32]+".db")


def open_db(server,site):
    path = keypath(server,site)
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    db = sqlite3.connect(path,timeout=8)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        db.executescript(SCHEMA)
        db.create_function("fold",1,fold,deterministic=True)
        migrate(db,site)
    except Exception:
        db.close()
        raise
    return db


def timestamp(epoch):
    if not epoch:
        return None
    return datetime.fromtimestamp(epoch,timezone.utc).isoformat(timespec="seconds")


def policy(db):
    return db.execute("SELECT * FROM policy WHERE id=1").fetchone()


def current_job(db):
    row = db.execute("SELECT job_id,path,state,updated,scanned,error FROM refresh_job").fetchone()
    if not row:
        return None
    job = dict(row)
    if job["state"] in ("running","stopping") and not 0<=time.time()-job["updated"]<JOB_LEASE:
        job["state"] = "interrupted"
    job["updated"] = timestamp(job["updated"])
    return job


def active_job(db):
    job = current_job(db)
    return job if job and job["state"] in ("running","stopping") else None


def configure(server,site,minutes,on_miss,interval):
    """Settings live beside the index, not in a shared sites.json or a password store."""
    if not 1<=minutes<=1440 or (interval!=0 and not 5<=interval<=1440):
        raise ValueError("有效期为 1–1440 分钟，定时更新为 5–1440 分钟或关闭")
    with closing(open_db(server,site)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        previous=policy(db)
        if previous["ttl"]!=minutes*60:
            db.execute("DELETE FROM rounds WHERE finished>0")
        if previous["interval"]!=interval*60:
            db.execute("UPDATE policy SET interval=?,due=?,ticket='',resume=0,last_result=''",
                       (interval*60,time.time()+interval*60 if interval else 0))
        db.execute("UPDATE policy SET ttl=?,on_miss=?",(minutes*60,int(on_miss)))


def reset_data(db):
    for table in ("items","dirs","rounds","miss_checks","refresh_job"):
        db.execute("DELETE FROM "+table)


def clear_local(server,site):
    """Only clear this local metadata DB. Disable scheduling to prevent immediate recreation."""
    with closing(open_db(server,site)) as db, db:
        db.execute("PRAGMA secure_delete=ON")
        db.execute("BEGIN IMMEDIATE")
        reset_data(db)
        db.execute("UPDATE policy SET interval=0,due=0,ticket='',resume=0,last_result=''")


def reserve_miss(db,base):
    now=time.time()
    with db:
        db.execute("BEGIN IMMEDIATE")
        # Don't restart a large scan immediately after the Agent resumes it
        # and reissues the original query. That scan may itself take minutes.
        row=db.execute("SELECT finished FROM rounds WHERE base=? AND levels=0",(base,)).fetchone()
        if row and now-MISS_COOLDOWN<row["finished"]<=now:
            return False
        db.execute("DELETE FROM miss_checks WHERE checked<=? OR checked>?",(now-MISS_COOLDOWN,now))
        return db.execute("INSERT OR IGNORE INTO miss_checks VALUES(?,?)",(base,now)).rowcount==1


def relative(path,patterns=()):
    return "/"+"/".join(checked(path,patterns))


def depth(path):
    return 0 if path=="/" else path.count("/")


def invalidate(server,site,paths):
    """Queue changed parents only. A newly discovered directory queues its own children."""
    dbfile = keypath(server,site)
    if not dbfile.is_file():
        return
    with closing(sqlite3.connect(dbfile,timeout=8)) as db, db:
        for raw in paths:
            try:
                path = relative(raw)
            except (ValueError,PermissionError):
                continue
            parent = path.rpartition("/")[0] or "/"
            while True:
                if db.execute("UPDATE dirs SET scanned=0 WHERE path=?",(parent,)).rowcount or parent=="/":
                    break
                parent = parent.rpartition("/")[0] or "/"
            if path != "/":
                # A deep scoped crawl can exist without any row for this parent.
                drop_branch(db,path)
                db.execute("DELETE FROM items WHERE path=?",(path,))


def drop_branch(db,path):
    lo,hi = bounds(path)
    db.execute("DELETE FROM items WHERE path>=? AND path<?",(lo,hi))
    db.execute("DELETE FROM dirs WHERE path=? OR (path>=? AND path<?)",(path,lo,hi))
    db.execute("DELETE FROM rounds WHERE base=? OR (base>=? AND base<?)",(path,lo,hi))
    db.execute("DELETE FROM miss_checks WHERE base=? OR (base>=? AND base<?)",(path,lo,hi))


def migrate(db,site):
    """Upgrade existing 1.0.2 metadata transactionally, with no FTP calls."""
    if db.execute("PRAGMA user_version").fetchone()[0]>=1:
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA user_version").fetchone()[0]>=1:
            return
        # A scoped crawl may have recorded a directory without an item for its parent.
        for (path,) in db.execute("SELECT path FROM dirs ORDER BY depth").fetchall():
            try:
                checked(path,site.exclude_patterns)
            except (PermissionError,ValueError):
                drop_branch(db,path)
        last = ""
        while batch := db.execute("SELECT path,parent,name,kind,modified FROM items WHERE path>? "
                                  "ORDER BY path LIMIT 512",(last,)).fetchall():
            last = batch[-1]["path"]
            updates = []
            for path,parent,name,kind,modified in batch:
                try:
                    child(name,site.exclude_patterns)
                except (PermissionError,ValueError):
                    db.execute("DELETE FROM items WHERE path=?",(path,))
                    db.execute("UPDATE dirs SET skipped=skipped+1 WHERE path=?",(parent,))
                    continue
                if kind=="file":
                    updates.append((*file_fields(name),normalized_time(modified),path))
            db.executemany("UPDATE items SET ext=?,family=?,tag=?,verkey=?,modified=? WHERE path=?",updates)
        db.execute("PRAGMA user_version=1")
