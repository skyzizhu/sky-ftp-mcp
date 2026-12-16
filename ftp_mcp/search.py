"""Local listing index. One SQLite file per configured remote identity, no file bodies."""
from collections import OrderedDict
from contextlib import closing
from datetime import datetime, timezone
import fnmatch
import ftplib
import hashlib
import json
from pathlib import PurePosixPath
import re
import sqlite3
import time
import unicodedata

from . import config
from .files import Files, checked, child, join

TTL = 15 * 60
MISS_COOLDOWN = 60
AUTO_SECONDS = 4
MAX_DEPTH = 64
BATCH = 64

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
    key = json.dumps([server, *[getattr(site,k) for k in fields]],ensure_ascii=False)
    # Limit the pathname for Windows SQLite journal/WAL sidecars in long profile directories.
    return config.HOME/"index-v1"/(hashlib.sha256(key.encode()).hexdigest()[:32]+".db")


def open_db(server,site):
    path = keypath(server,site)
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    db = sqlite3.connect(path,timeout=8)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    db.executescript(SCHEMA)
    db.create_function("fold",1,fold,deterministic=True)
    return db


def fold(text):
    return unicodedata.normalize("NFKC", text).casefold()


def timestamp(epoch):
    if not epoch:
        return None
    return datetime.fromtimestamp(epoch,timezone.utc).isoformat(timespec="seconds")


def policy(db):
    return db.execute("SELECT * FROM policy WHERE id=1").fetchone()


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
    for table in ("items","dirs","rounds","miss_checks"):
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


# Strip only recognizable trailing revision markers, never an arbitrary project number.
REVISION = re.compile(
    r"[\s_.\-（(\[【]*("
    r"(?:v(?:er(?:sion)?)?|rev|修订版?|版本|第)\s*\d+(?:\.\d+){0,4}版?"
    r"|20\d{2}[-._年]?(?:0[1-9]|1[0-2])[-._月]?(?:0[1-9]|[12]\d|3[01])日?"
    r"|初稿|草稿|修订稿|修订版|送审稿|评审稿|定稿|最终稿|最终版|正式版|终稿|final|draft"
    r")[\s）)\]】]*$",re.I)


def family_parts(stem):
    stem = unicodedata.normalize("NFKC",stem).strip()
    labels = []
    number = ""
    while match := REVISION.search(stem):
        rest = stem[:match.start()].strip()
        if not rest:
            break
        tag = match[1]
        if tag.lower().startswith(("v","rev","第","版本","修订")) and not number:
            number = ".".join(n.zfill(10) for n in re.findall(r"\d+",tag))
        labels.append(tag)
        stem = rest
    return re.sub(r"[\s_-]+","",fold(stem)), " ".join(reversed(labels)),number


def file_fields(name):
    ext = PurePosixPath(name).suffix
    stem = name.removesuffix(ext)
    return fold(ext.lstrip(".")), *family_parts(stem)


def relative(path):
    return "/"+"/".join(checked(path))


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
            if path != "/" and db.execute("SELECT 1 FROM dirs WHERE path=?",(path,)).fetchone():
                # A moved/deleted directory must not keep old descendants in search.
                drop_branch(db,path)
                db.execute("DELETE FROM items WHERE path=?",(path,))


def drop_branch(db,path):
    lo,hi = bounds(path)
    db.execute("DELETE FROM items WHERE path>=? AND path<?",(lo,hi))
    db.execute("DELETE FROM dirs WHERE path=? OR (path>=? AND path<?)",(path,lo,hi))
    db.execute("DELETE FROM rounds WHERE base=? OR (base>=? AND base<?)",(path,lo,hi))


class Stale(Exception):
    pass


class Index(Files):
    def __init__(self,site,store,server):
        super().__init__(site,store)
        self.server = server
        self.cache = OrderedDict()
        self.blocked = set()

    def rows(self,path,refresh=False):
        # Bound memory while retaining frequently used ancestor listings.
        if path in self.blocked:
            raise Stale
        try:
            data = super().rows(path,refresh)
        except (ftplib.error_perm,PermissionError,FileNotFoundError,NotADirectoryError):
            self.blocked.add(path)
            raise Stale from None
        self.cache.move_to_end(path)
        if len(self.cache)>32:
            self.cache.popitem(last=False)
        return data

    def listing_for(self,path):
        try:
            remote,_ = self.lookup(path,"dir")
            return self.rows(remote)
        except (Stale,FileNotFoundError,FileExistsError,ValueError,PermissionError) as exc:
            if path==self.base:
                raise PermissionError("无法列举指定搜索目录，请检查路径、权限与目录格式") from exc
            return None

    def index_one(self,path,level,raw):
        db = self.db
        old = {r[0] for r in db.execute("SELECT path FROM items WHERE parent=? AND kind='dir'",(path,))}
        db.execute("DELETE FROM items WHERE parent=?",(path,))
        skipped = 0
        rows,folders = [],[]
        if raw is not None:
            for name,item in raw.items():
                try:
                    dest = join(path,child(name))
                    if len(dest)>4096 or item["type"] not in ("file","dir"):
                        raise ValueError
                except (ValueError,PermissionError):
                    skipped += 1
                    continue
                if item["type"]=="dir":
                    old.discard(dest)
                    if level+1 < MAX_DEPTH:
                        folders.append((dest,level+1))
                    else:
                        skipped += 1
                    attrs = ("","","","")
                else:
                    attrs = file_fields(name)
                rows.append((dest,path,level+1,item["type"],name,fold(name),*attrs,
                             item.get("size"),item.get("modified")))
        for gone in old:
            drop_branch(db,gone)
        db.executemany("INSERT OR IGNORE INTO dirs(path,depth) VALUES (?,?)",folders)
        db.executemany("INSERT INTO items VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",rows)
        db.execute("UPDATE dirs SET scanned=?,failed=?,skipped=? WHERE path=?",
                   (time.time(),int(raw is None),skipped,path))

    def scan(self,seconds,restart,rebuild=False):
        stop = time.monotonic()+seconds
        db = self.db
        self.listing_for(self.base)  # Check the request scope before changing its index.
        with db:
            db.execute("BEGIN IMMEDIATE")
            self.check_ticket()
            if rebuild:
                reset_data(db)
                db.execute("UPDATE policy SET ticket='', resume=0, due=? WHERE interval>0",
                           (time.time()+self.settings["interval"],))
            db.execute("INSERT OR IGNORE INTO dirs(path,depth) VALUES (?,?)",(self.base,self.level))
            if restart:
                db.execute("UPDATE dirs SET scanned=0 WHERE "+self.scope,self.params)
                db.execute("DELETE FROM rounds WHERE base=? AND levels=?",self.round)
        done = 0
        first_pass=True
        while first_pass or time.monotonic()<stop:
            first_pass=False
            self.check_ticket()
            todo = db.execute("SELECT path,depth,scanned FROM dirs WHERE scanned<=? AND "+self.scope+
                              " ORDER BY scanned,depth,path LIMIT ?",(self.cutoff,*self.params,BATCH)).fetchall()
            if not todo:
                break
            for path,level,prior in todo:
                if done and time.monotonic()>=stop:
                    break
                # Network I/O must not hold the SQLite writer lock. Another client
                # may have refreshed, moved or cleared the directory in the meantime.
                revision = db.execute("PRAGMA data_version").fetchone()[0]
                if not db.execute("SELECT 1 FROM dirs WHERE path=? AND scanned=?",(path,prior)).fetchone():
                    continue
                raw = self.listing_for(path)
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    self.check_ticket()
                    if db.execute("PRAGMA data_version").fetchone()[0]!=revision:
                        self.cache.clear()
                        self.blocked.clear()
                        break
                    if db.execute("SELECT 1 FROM dirs WHERE path=? AND scanned=?",(path,prior)).fetchone():
                        self.index_one(path,level,raw)
                        done += 1
        return done

    def check_ticket(self):
        if self.ticket and policy(self.db)["ticket"]!=self.ticket:
            raise InterruptedError("定时任务已取消")

    def set_round(self,max_depth,restart):
        # Freeze the TTL boundary over *all* calls of a long build. Otherwise
        # early directories expire before a large site can ever finish.
        self.round = self.base,max_depth or 0
        row = self.db.execute("SELECT cutoff,finished FROM rounds WHERE base=? AND levels=?",self.round).fetchone()
        self.resuming = bool(not restart and row and not row["finished"])
        if self.resuming or (not restart and row and row["finished"]>self.cutoff):
            self.cutoff = row["cutoff"]

    def save_round(self,pending):
        # Only long-running, multi-call builds need a fixed cutoff. Normal
        # incremental refreshes must not extend the age of unrelated directories.
        if not self.resuming and not pending:
            return
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO rounds VALUES(?,?,?,?)",
                            (*self.round,self.cutoff,0 if pending else time.time()))

    def status(self):
        info = self.db.execute("""SELECT count(*) AS directories,
                    coalesce(sum(scanned<=?),0) AS pending,
                    coalesce(sum(failed),0) AS failed,
                    coalesce(sum(skipped),0) AS skipped,
                    max(scanned) AS latest FROM dirs WHERE """+self.scope,
                    (self.cutoff,*self.params)).fetchone()
        state = ("missing" if not info["directories"] or not self.db.execute(
                   "SELECT 1 FROM dirs WHERE path=?",(self.base,)).fetchone()
                 else "building" if info["pending"] else "partial" if info["failed"] or info["skipped"] else "ready")
        files = self.db.execute("SELECT count(*) FROM items WHERE kind='file' AND "+self.within,
                                self.within_params).fetchone()[0]
        return dict(state=state,files=files,directories=info["directories"],pending=info["pending"],
                    inaccessible=info["failed"],skipped=info["skipped"],last_scan=timestamp(info["latest"]),
                    ttl_seconds=self.settings["ttl"], refresh_on_miss=bool(self.settings["on_miss"]),
                    schedule_seconds=self.settings["interval"],next_scheduled=timestamp(self.settings["due"]),
                    last_scheduled_result=self.settings["last_result"] or None)

    def filters(self,mode,query,match,in_path,extension,dirs_only,sort):
        clauses = [self.within]
        values = list(self.within_params)
        if mode!="tree" or dirs_only:
            clauses.append("kind=?")
            values.append("dir" if mode=="directories" or dirs_only else "file")
        if mode=="versions":
            if "/" in query or "\\" in query:
                raise ValueError("请将文件名和搜索目录分别传入 filename 和 path")
            stem = fold(query)
            # A bare version like V1.2 has no document extension.
            suffix = PurePosixPath(stem).suffix
            if suffix and not suffix[1:].isdigit() and not REVISION.fullmatch(suffix[1:]):
                stem,extension = stem.removesuffix(suffix),suffix
            family,_,_ = family_parts(stem)
            if not family:
                raise ValueError("请提供文件名或标题")
            clauses.append("family=?")
            values.append(family)
        elif mode!="tree":
            needle = fold(query)
            field = "fold(path)" if in_path else "folded"
            if match=="exact":
                clauses.append(field+"=?")
                values.append(needle)
            elif match=="glob":
                # fnmatch also supports ?, [abc] and escaped literal wildcards.
                self.db.create_function("wildcard",1,lambda value:fnmatch.fnmatchcase(value,needle))
                clauses.append("wildcard("+field+")")
            else:
                for term in needle.split():
                    clauses.append("instr("+field+",?)>0")
                    values.append(term)
        if extension:
            extensions = sorted({fold(t.strip().lstrip(".")) for t in extension.split(",")} - {""})
            if not extensions or len(extensions)>20 or any(not re.fullmatch(r"[\w+-]{1,32}",t) for t in extensions):
                raise ValueError("扩展名用英文逗号分隔，最多 20 种")
            clauses.append("ext IN ("+",".join("?" for _ in extensions)+")")
            values.extend(extensions)
        order = "modified DESC,path" if sort=="modified" else "path"
        if mode=="versions":
            order = "verkey DESC,modified DESC,path"
        return " AND ".join(clauses),values,order

    def page(self,mode,sql,values,order,match,in_path,offset,limit):
        # SQLite may otherwise prefer a full ordered path scan for LIMIT.
        hint = (" INDEXED BY families" if mode=="versions" else
                " INDEXED BY names" if match=="exact" and not in_path else "")
        rows = self.db.execute("SELECT path,kind,depth,tag FROM items"+hint+" WHERE "+sql+
                               " ORDER BY "+order+" LIMIT ? OFFSET ?",(*values,limit+1,offset)).fetchall()
        hits = []
        stale = verified = 0
        deadline = time.monotonic()+AUTO_SECONDS
        for r in rows[:limit]:
            if verified and time.monotonic()>=deadline:
                break
            verified += 1
            try:
                _,live = self.lookup(r["path"],r["kind"])
            except (Stale,FileNotFoundError,PermissionError,FileExistsError,ValueError):
                stale += 1
                continue
            hit = dict(live,path=r["path"],depth=r["depth"]-self.level)
            if mode=="versions":
                hit["version_hint"] = r["tag"] or None
            hits.append(hit)
        return dict(entries=hits,offset=offset,next_offset=offset+verified if len(rows)>verified else None,
                    stale_skipped=stale)

    def execute(self,mode,path="/",query="",match="contains",in_path=False,extension="",
                offset=0,limit=50,sort="path",max_depth=None,dirs_only=False,seconds=AUTO_SECONDS,restart=False,
                rebuild=False,ticket=None):
        self.ticket = ticket
        query = query.strip()
        if mode in ("files","directories","versions") and not 1<=len(query)<=256:
            raise ValueError("请输入 1 至 256 字的文件名、关键词或通配符")
        if not 1<=limit<=200 or not 0<=offset<=2**63-1 or not 1<=seconds<=30:
            raise ValueError("limit 为 1..200，offset 非负，seconds 为 1..30")
        self.base = relative(path)
        self.level = depth(self.base)
        if self.level>=MAX_DEPTH or max_depth is not None and not 1<=max_depth<=MAX_DEPTH-self.level:
            raise ValueError("深度超出范围，站点最多支持 64 层")
        if rebuild and (mode!="refresh" or self.base!="/" or max_depth is not None):
            raise ValueError("重建只适用于整个站点")
        restart = restart or rebuild
        self.params = self.base,*bounds(self.base)
        self.scope = "(path=? OR (path>=? AND path<?))"
        self.within = "path>=? AND path<?"
        self.within_params = bounds(self.base)
        if max_depth is not None:
            self.scope += " AND depth<?"
            self.params += (self.level+max_depth,)
            self.within += " AND depth<=?"
            self.within_params += (self.level+max_depth,)
        with closing(open_db(self.server,self.s)) as self.db:
            self.settings = policy(self.db)
            self.cutoff = time.time()-self.settings["ttl"]
            self.set_round(max_depth,restart)
            sql,values,order = self.filters(mode,query,match,in_path,extension,dirs_only,sort)
            result = dict(server=self.server,path=self.base)
            if mode in ("status","local_status") or offset:
                if mode!="local_status":
                    self.listing_for(self.base)
                result["scanned_now"] = 0
            else:
                result["scanned_now"] = self.scan(seconds,restart,rebuild)
            info = result["index"] = self.status()
            if mode not in ("status","local_status") and not offset:
                self.save_round(info["pending"])
            if mode in ("files","directories","versions","tree"):
                args = mode,sql,values,order,match,in_path,offset,limit
                result.update(self.page(*args))
                # One retry on a cached first-page miss, never on empty trailing
                # pages, trees, incomplete builds or a just-completed first scan.
                if (mode!="tree" and not offset and not result["entries"] and result["next_offset"] is None
                        and not info["pending"] and not result["scanned_now"] and self.settings["on_miss"]):
                    if reserve_miss(self.db,self.base):
                        result["miss_refresh"]="retried"
                        self.set_round(max_depth,True)
                        result["scanned_now"] = self.scan(seconds,True)
                        info = result["index"] = self.status()
                        self.save_round(info["pending"])
                        result.update(self.page(*args))
                    else:
                        result["miss_refresh"]="cooldown"
                if mode=="versions":
                    result["note"] = "按标题和文件名后缀推测版本，按版本号、修改时间排序。请核实项目及审批状态。"
            result["coverage"] = "complete" if info["state"]=="ready" and not result.get("stale_skipped") else "partial"
            if info["state"]=="missing":
                result["hint"] = "该范围尚未建立索引，请调用 ftp_refresh_index 或从 offset=0 开始搜索。"
            elif info["pending"]:
                result["hint"] = "索引未完成。用相同范围继续扫描，完成后从 offset=0 重新查。"
            elif result.get("stale_skipped") or info["inaccessible"]:
                result["hint"] = "部分路径已变化或不可访问。检查权限，必要时 ftp_refresh_index(restart=true)。"
            elif info["skipped"]:
                result["hint"] = "已跳过受保护名称、无法识别的类型、链接或超出深度限制的条目。"
            return result
