"""Application boundary for tool authorization, connection lifetime and audit events."""
from contextlib import nullcontext
import ftplib
import logging
import sqlite3
import ssl
from threading import Lock

from pydantic import ValidationError

from . import approval
from .config import sites
from .files import Files
from .maintenance import cancel_refresh, start_refresh
from .search import Index
from .index_db import invalidate
from .transport import connect

audit = logging.getLogger("ftp_mcp.audit")
audit.propagate = False
audit.setLevel(logging.INFO)
lock = Lock()

# Only application actions in this table can dispatch to the file layer.
ACTIONS = {
    "lookup": (None, Files.lookup),
    "listing": (None, Files.listing),
    "read": (None, Files.read),
    "create": ("write", Files.create),
    "rename": ("write", Files.rename),
    "move": ("write", Files.move),
    "delete": ("delete", Files.delete),
    "upload": ("write", Files.transfer),
    "download": ("download", Files.transfer),
}
INDEX_MODES = {"files","directories","versions","tree","local_status","refresh","statistics"}
JOBS = {"start_refresh":start_refresh, "cancel_refresh":cancel_refresh}


def dispatch(server,site,method,args,options):
    if method in JOBS:
        return JOBS[method](server,site,**options)
    if method.startswith("index_") and method[6:] in INDEX_MODES:
        connection = nullcontext() if method=="index_local_status" else connect(site)
        with connection as store:
            result = Index(site,store,server).execute(method[6:],**options)
            if "coverage" in result:
                partial = result["coverage"] != "complete"
                more = result.get("next_offset") is not None
                result["more_pages"] = more
                if partial:
                    result["scope_notice"] = "仅当前可见范围的部分结果，不能断言查全、不存在或给出全站总数和排名。"
                elif more:
                    result["scope_notice"] = "扫描已完成，仍有下一页。请按 next_offset 继续。"
                if method == "index_versions":
                    result["approval_verified"] = False
            return result
    if method not in ACTIONS:
        raise ValueError("未知文件操作")
    plan = options.pop("_approved", None)
    guarded = method in ("rename","delete","move") or (
        method in ("upload","download") and options.get("directory") is True)
    preview = options.get("dry_run") is True
    if guarded and not preview:
        if not isinstance(plan, approval.Plan):
            raise PermissionError("操作需先预览并确认")
        key = approval.request_key(server, method, args)
        plan.verify(key, site)
    if method in ("upload","download"):
        options["up"] = method=="upload"
    with connect(site) as store:
        fs = Files(site,store)
        try:
            if guarded and not preview:
                fs.verify_plan = lambda snapshot: plan.verify(key, site, snapshot)
            result = ACTIONS[method][1](fs,*args,**options)
            if guarded and preview:
                return approval.issue(server, site, method, args, fs.snapshot, result)
            if guarded:
                result["executed"] = True
            return result
        finally:
            if fs.changed:
                try:
                    invalidate(server,site,fs.changed)
                except (sqlite3.Error,OSError):
                    # A completed remote mutation must not look like a failed one.
                    audit.warning("%r index invalidation failed",server)


def run(server,method,*args,**options):
    permission = ACTIONS[method][0] if method in ACTIONS else None
    # Local polling and cancellation need no remote operation lock.
    with (nullcontext() if method in JOBS or method=="index_local_status" else lock):
        try:
            site = sites().get(server)
            if not site:
                raise ValueError("未知站点，请调用 ftp_list_servers")
            if permission and not getattr(site,permission):
                raise PermissionError("站点未开启权限 "+permission)
            result = dispatch(server,site,method,args,options)
            stage = "preview" if options.get("dry_run") else "ok"
            audit.info("%r %s %s %s", server, permission or "read", method, stage)
            return result
        except Exception as exc:
            audit.warning("%r %s %s %s", server, permission or "read", method, type(exc).__name__)
            if isinstance(exc, (ValidationError,UnicodeError)):
                msg = "配置或字符编码不正确，请检查站点和读取编码"
            elif isinstance(exc, ssl.SSLCertVerificationError):
                msg = "FTPS 证书验证失败，请在 CC Team FTP 中测试连接，向管理员核对证书指纹"
            elif isinstance(exc, ssl.SSLError):
                msg = "TLS 握手或证书验证失败"
            elif isinstance(exc, ftplib.Error):
                msg = "FTP 请求失败，状态码 "+str(exc)[:3]
            elif isinstance(exc, sqlite3.Error):
                msg = "目录索引暂时不可用，请检查本机存储空间、目录权限及其他正在进行的扫描"
            elif isinstance(exc, (ValueError,PermissionError,FileExistsError,FileNotFoundError)) and not getattr(exc,"errno",None):
                msg = str(exc)
            else:
                msg = "连接或操作失败，请检查站点、权限、路径及网络 ("+type(exc).__name__+")"
            raise ValueError(msg) from None
