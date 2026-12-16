"""Shared search filters and aggregates over the local metadata snapshot."""
from datetime import datetime, timezone
import re


def normalized_time(value, *, strict=False):
    """MLSD timestamps are UTC. SFTP timestamps and query bounds may include offsets."""
    if not value:
        return None
    try:
        if re.fullmatch(r"[0-9]{14}(?:\.[0-9]+)?",value):
            value = value[:8]+"T"+value[8:]
        moment = datetime.fromisoformat(value)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc).isoformat(timespec="microseconds")
    except (OverflowError,ValueError,TypeError):
        if strict:
            raise ValueError("修改时间请用 YYYY-MM-DD 或 ISO 8601 时间，可带时区，默认 UTC") from None
        return None


def constraints(min_size,max_size,modified_after,modified_before):
    after = normalized_time(modified_after,strict=True)
    before = normalized_time(modified_before,strict=True)
    if after and before and after>=before:
        raise ValueError("开始时间须早于结束时间")
    if any(n is not None and not 0<=n<2**63 for n in (min_size,max_size)):
        raise ValueError("文件大小须为非负 64 位有符号整数，单位为字节")
    if min_size is not None and max_size is not None and min_size>max_size:
        raise ValueError("最小文件大小不能超过最大值")
    return [(clause,value) for clause,value in (
        ("size>=?",min_size),("size<=?",max_size),("modified>=?",after),("modified<?",before)
    ) if value is not None]


def ordering(sort,order):
    fields = {"path":"path","name":"folded","modified":"modified","size":"size"}
    if sort not in fields or order not in ("auto","asc","desc"):
        raise ValueError("排序字段或方向无效")
    desc = order=="desc" or order=="auto" and sort in ("size","modified")
    return fields[sort]+(" DESC" if desc else " ASC")+" NULLS LAST, path"


GROUPS = {
    "extension":"ext",
    "directory":"first_folder(parent)",
    "year":"substr(modified,1,4)",
    "month":"substr(modified,1,7)",
    "day":"substr(modified,1,10)",
    "size":"""CASE WHEN size IS NULL THEN NULL WHEN size<1048576 THEN '<1 MiB'
              WHEN size<10485760 THEN '1–<10 MiB' WHEN size<104857600 THEN '10–<100 MiB'
              WHEN size<1073741824 THEN '100–<1024 MiB' ELSE '>=1 GiB' END""",
}
TOTALS = """count(*) AS files, coalesce(sum(size),0) AS known_bytes,
           count(*)-count(size) AS unknown_size, count(*)-count(modified) AS unknown_modified"""


def statistics(index,sql,values,group_by,limit,offset):
    db = index.db
    result = dict(db.execute("SELECT "+TOTALS+" FROM items WHERE "+sql,values).fetchone())
    # Physical emptiness is independent of filename, extension, size or date filters.
    result["empty_directories"] = db.execute(
        "SELECT count(*) FROM dirs WHERE "+index.scope+
        " AND scanned>? AND failed=0 AND skipped=0 AND NOT EXISTS "
        "(SELECT 1 FROM items WHERE parent=dirs.path)",(*index.params,index.cutoff)).fetchone()[0]
    result.update(source="local_index",group_by=group_by,offset=offset,next_offset=None)
    if group_by=="none":
        return result
    if group_by not in GROUPS:
        raise ValueError("不支持的统计分组")
    if group_by=="directory":
        prefix = index.base.rstrip("/")+"/"
        def folder(parent):
            if parent==index.base:
                return parent
            return prefix+parent[len(prefix):].split("/",1)[0]
        db.create_function("first_folder",1,folder,deterministic=True)
    rows = db.execute("SELECT "+GROUPS[group_by]+" AS bucket,"+TOTALS+
                      " FROM items WHERE "+sql+" GROUP BY bucket ORDER BY files DESC,bucket LIMIT ? OFFSET ?",
                      (*values,limit+1,offset)).fetchall()
    result["groups"] = [dict(r) for r in rows[:limit]]
    if len(rows)>limit:
        result["next_offset"] = offset+limit
    return result
