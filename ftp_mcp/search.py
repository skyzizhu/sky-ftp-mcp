"""Crawl authorized listings, query local metadata, and revalidate candidate paths."""
from collections import OrderedDict
from contextlib import closing
import fnmatch
import ftplib
import re
import time

from . import terms
from .files import Files, child, join
from .index_db import (
    active_job, bounds, current_job, depth, drop_branch, open_db, policy, relative,
    reserve_miss, reset_data, timestamp,
)
from .metadata import normalized_time, constraints, ordering, statistics
from .versions import file_fields, fold, family_parts, split_title

TTL = 15 * 60
AUTO_SECONDS = 4
MAX_DEPTH = 64
BATCH = 64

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
                    dest = join(path,child(name,self.s.exclude_patterns))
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
                             item.get("size"),normalized_time(item.get("modified"))))
        for gone in old:
            drop_branch(db,gone)
        db.executemany("INSERT OR IGNORE INTO dirs(path,depth) VALUES (?,?)",folders)
        db.executemany("INSERT INTO items VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",rows)
        db.execute("UPDATE dirs SET scanned=?,failed=?,skipped=? WHERE path=?",
                   (time.time(),int(raw is None),skipped,path))

    def scan(self,seconds,restart,rebuild=False):
        stop = time.monotonic()+seconds
        db = self.db
        self.check_ticket()
        cache_version = db.execute("PRAGMA data_version").fetchone()[0]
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
                if revision!=cache_version:
                    # A concurrent move can invalidate cached parents between two listings.
                    self.cache.clear()
                    self.blocked.clear()
                    cache_version = revision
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
                        if self.job_id:
                            db.execute("UPDATE refresh_job SET scanned=scanned+1,updated=? WHERE job_id=?",
                                       (time.time(),self.job_id))
                        done += 1
        return done

    def check_ticket(self):
        if self.job_id:
            job = active_job(self.db)
            if not job or job["job_id"]!=self.job_id or job["state"]!="running":
                raise InterruptedError("后台索引更新已停止")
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
            self.db.execute("BEGIN IMMEDIATE")
            self.check_ticket()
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
                    processed_directories=info["directories"]-info["pending"],
                    inaccessible=info["failed"],skipped=info["skipped"],last_scan=timestamp(info["latest"]),
                    ttl_seconds=self.settings["ttl"], refresh_on_miss=bool(self.settings["on_miss"]),
                    schedule_seconds=self.settings["interval"],next_scheduled=timestamp(self.settings["due"]),
                    last_scheduled_result=self.settings["last_result"] or None)

    def filters(self,mode,query,match,in_path,extension,dirs_only,sort,order,bounds_filter):
        # Expand only the search expression. Never rewrite an operation path or an index row.
        self.group_field = "family"
        clauses = [self.within]
        values = list(self.within_params)
        if mode!="tree" or dirs_only:
            clauses.append("kind=?")
            values.append("dir" if mode=="directories" or dirs_only else "file")
        if mode=="versions":
            if "/" in query or "\\" in query:
                raise ValueError("请将文件名和搜索目录分别传入 filename 和 path")
            stem,extension = split_title(fold(query))
            if self.vocabulary:
                self.labels = {}
                stem = self.vocabulary.rewrite(stem, capture=self.labels)
                if "\x01" in stem:
                    self.mapped = True
                    def mapped_family(name):
                        raw, _ = split_title(name)
                        return family_parts(self.vocabulary.rewrite(raw, restrict=self.labels))[0]
                    self.db.create_function("cc_family", 1, mapped_family, deterministic=True)
                    self.group_field = "cc_family(folded)"
            self.family,_,_ = family_parts(stem)
            if not self.family:
                raise ValueError("请提供文件名或标题")
            clauses.append("family=?" if match=="exact" else f"instr({self.group_field},?)>0")
            values.append(self.family)
        elif mode!="tree" and query:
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
                if self.vocabulary:
                    rewritten = self.vocabulary.rewrite(needle)
                    if "\x01" in rewritten:
                        self.mapped = True
                        needle = rewritten
                        self.db.create_function("cc_terms", 1, self.vocabulary.rewrite, deterministic=True)
                for term in needle.split():
                    column = f"cc_terms({field})" if "\x01" in term else field
                    clauses.append("instr("+column+",?)>0")
                    values.append(term)
        if extension:
            extensions = sorted({fold(t.strip().lstrip(".")) for t in extension.split(",")} - {""})
            if not extensions or len(extensions)>20 or any(not re.fullmatch(r"[\w+-]{1,32}",t) for t in extensions):
                raise ValueError("扩展名用英文逗号分隔，最多 20 种")
            clauses.append("ext IN ("+",".join("?" for _ in extensions)+")")
            values.extend(extensions)
        self.unknown_sql = None
        self.check_metadata = bool(bounds_filter) or sort in ("size","modified") or mode=="statistics"
        if bounds_filter:
            # SQL UNKNOWN means a missing timestamp/size could change the outcome.
            predicate = "("+" AND ".join(c for c,_ in bounds_filter)+")"
            self.unknown_sql = " AND ".join([*clauses,predicate+" IS NULL"])
            clauses.append(predicate)
            values.extend(v for _,v in bounds_filter)
        elif sort in ("size","modified"):
            self.unknown_sql = " AND ".join([*clauses,sort+" IS NULL"])
        order = ordering(sort,order)
        if mode=="versions":
            order = f"({self.group_field}=?) DESC,{self.group_field},verkey DESC,modified DESC,path"
            values.append(self.family)
        return " AND ".join(clauses),values,order

    def page(self,mode,sql,values,order,match,in_path,offset,limit):
        # SQLite may otherwise prefer a full ordered path scan for LIMIT.
        hint = (" INDEXED BY families" if mode=="versions" else
                " INDEXED BY names" if match=="exact" and not in_path else "")
        rows = self.db.execute(f"SELECT path,kind,depth,tag,{self.group_field} AS family,size,modified FROM items"+hint+" WHERE "+sql+
                               " ORDER BY "+order+" LIMIT ? OFFSET ?",(*values,limit+1,offset)).fetchall()
        return self.verify(rows,mode,offset,limit)

    def verify(self,rows,mode,offset,limit):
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
            if self.check_metadata and r["kind"]=="file" and (r["size"]!=live.get("size")
                    or r["modified"]!=normalized_time(live.get("modified"))):
                # Never show an out-of-range live result under an obsolete index ranking.
                stale += 1
                continue
            hit = dict(live,path=r["path"],depth=r["depth"]-self.level)
            if mode=="versions":
                hit["version_hint"] = r["tag"] or None
                hit["version_group"] = (self.vocabulary.display_group(r["family"], self.labels) if self.mapped else r["family"])
                hit["match_basis"] = "exact_title" if self.family==r["family"] else "partial_title"
            hits.append(hit)
        return dict(entries=hits,offset=offset,next_offset=offset+verified if len(rows)>verified else None,
                    stale_skipped=stale)

    def missing_metadata(self,values):
        if not self.unknown_sql:
            return 0
        return self.db.execute("SELECT count(*) FROM items WHERE "+self.unknown_sql,values).fetchone()[0]

    def summarize(self,sql,values,group_by,limit,offset,top_n):
        # Read totals, groups, ranking and coverage from one snapshot. Release
        # the reader before making any additional network requests.
        with self.db:
            self.db.execute("BEGIN")
            result = statistics(self,sql,values,group_by,limit,offset)
            result["index"] = self.status()
            result["metadata_unavailable"] = self.missing_metadata(values)
            if top_n:
                largest = self.db.execute("SELECT path,kind,depth,size,modified FROM items WHERE "+sql+
                    " AND size IS NOT NULL ORDER BY size DESC,path LIMIT ?",(*values,top_n)).fetchall()
        if group_by=="directory":
            root,_ = self.lookup(self.base,"dir")
            visible = self.rows(root)
            groups = result["groups"]
            result["groups"] = [g for g in groups if g["bucket"]==self.base or
                 visible.get(g["bucket"].rsplit("/",1)[-1],{}).get("type")=="dir"]
            result["stale_skipped"] = len(groups)-len(result["groups"])
        if top_n:
            verified = self.verify(largest,"statistics",0,top_n)
            result["largest"] = verified["entries"]
            result["ranking_complete"] = len(result["largest"])==len(largest) and not result["unknown_size"]
            result["stale_skipped"] = result.get("stale_skipped",0)+verified["stale_skipped"]
        result["note"] = "总数和字节数按本机索引汇总，未逐项联网核实。分组分页不影响总数。空目录数不受文件筛选影响。"
        if top_n and not result["ranking_complete"]:
            result["note"] += "部分大小未知或路径未复核完，排名不完整。可用 ftp_search_files 按大小分页复核。"
        return result

    def execute(self,mode,path="/",query="",match="contains",in_path=False,extension="",
                offset=0,limit=50,sort="path",max_depth=None,dirs_only=False,seconds=AUTO_SECONDS,restart=False,
                rebuild=False,ticket=None,order="auto",min_size=None,max_size=None,
                modified_after="",modified_before="",group_by="extension",top_n=0,job_id=None,use_mapping=True):
        self.ticket = ticket
        self.job_id = job_id
        query = query.strip()
        if "\x01" in query:
            raise ValueError("关键词中含非法控制字符")
        self.mapped = False
        eligible = bool(query) and mode in ("files", "directories", "statistics", "versions")
        self.vocabulary = terms.load() if eligible and use_mapping and match == "contains" else None
        if len(query)>256 or mode in ("files","directories","versions") and not query:
            raise ValueError("请输入 1 至 256 字的文件名、关键词或通配符")
        if not 0<=top_n<=100:
            raise ValueError("top_n 为 0..100")
        bounds_filter = constraints(min_size,max_size,modified_after,modified_before)
        if not 1<=limit<=200 or not 0<=offset<=2**63-1 or not 1<=seconds<=30:
            raise ValueError("limit 为 1..200，offset 非负，seconds 为 1..30")
        self.base = relative(path,self.s.exclude_patterns)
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
            sql,values,order = self.filters(mode,query,match,in_path,extension,dirs_only,sort,order,bounds_filter)
            result = dict(server=self.server,path=self.base)
            if eligible:
                result["term_mapping"] = ("applied" if self.mapped else "literal" if not use_mapping or
                                          match != "contains" else "unmatched" if self.vocabulary else "not_configured")
            job = current_job(self.db)
            busy = job and job["state"] in ("running","stopping") and not job_id
            if job and not job_id:
                result["job"] = job
            if busy and mode=="refresh" and not rebuild:
                raise ValueError("该站点正在后台刷新，请用 ftp_index_status 查看进度")
            if mode in ("status","local_status") or offset or busy and not rebuild:
                if mode!="local_status":
                    self.listing_for(self.base)
                result["scanned_now"] = 0
            else:
                result["scanned_now"] = self.scan(seconds,restart,rebuild)
            info = result["index"] = self.status()
            if mode not in ("status","local_status") and not offset and not busy:
                self.save_round(info["pending"])
            if mode in ("files","directories","versions","tree"):
                args = mode,sql,values,order,match,in_path,offset,limit
                result.update(self.page(*args))
                # One retry on a cached first-page miss, never on empty trailing
                # pages, trees, incomplete builds or a just-completed first scan.
                if (mode!="tree" and not busy and not offset and not result["entries"] and result["next_offset"] is None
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
                    result["note"] = "按 version_group 分组，组内按数字版本、修改时间降序。部分标题可能匹配多个文档，请核实项目及审批状态。"
                if self.unknown_sql:
                    result["metadata_unavailable"] = self.missing_metadata(values)
            if mode=="statistics":
                result.update(self.summarize(sql,values,group_by,limit,offset,top_n))
                info = result["index"]
            partial = info["state"]!="ready" or busy or result.get("stale_skipped") or result.get("metadata_unavailable")
            result["coverage"] = "partial" if partial else "complete"
            if result.get("ranking_complete") and result["coverage"]=="partial":
                result["ranking_complete"] = False
            if mode=="statistics" and result["coverage"]=="partial":
                result["note"] += "仅为已收录范围，不能当作全量统计或全站排名。"
            if busy:
                result["hint"] = "后台更新中，可用 ftp_index_status 查看任务及待扫目录，结束后请从第一页重新查询。"
            elif info["state"]=="missing":
                result["hint"] = "该范围尚未建立索引，请调用 ftp_refresh_index 或从 offset=0 开始搜索。"
            elif info["pending"]:
                result["hint"] = "索引未完成，目录数仅为已发现数量。可用 ftp_refresh_index(background=true) 续扫，用 ftp_index_status 查看，结束后从 offset=0 重查。"
            elif result.get("stale_skipped") or info["inaccessible"]:
                result["hint"] = "部分路径已变化或不可访问。检查权限，必要时 ftp_refresh_index(restart=true)。"
            elif info["skipped"]:
                result["hint"] = "已跳过受保护名称、无法识别的类型、链接或超出深度限制的条目。"
            elif result.get("metadata_unavailable"):
                result["hint"] = "部分文件缺少大小或修改时间，无法完整筛选或排序。请检查服务器提供的目录信息。"
            return result
