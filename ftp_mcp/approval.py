"""Single-use plans for destructive commands and directory transfers."""
from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import json
import secrets
import sys
from threading import Lock
import time

import anyio
from pydantic import BaseModel, Field

TTL = 300
MAX_PLANS = 128
LABELS = {"move": "移动", "rename": "改名或移动", "delete": "永久删除",
          "upload": "上传整个目录", "download": "下载整个目录"}
_pending = OrderedDict()
_lock = Lock()


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).digest()


def request_key(server, method, args):
    return fingerprint((server, method, args))


@dataclass(frozen=True)
class Plan:
    key: bytes
    site: bytes
    snapshot: bytes
    deadline: float
    message: str

    def verify(self, key, site, snapshot=None):
        if (time.monotonic() >= self.deadline or self.key != key or
                self.site != fingerprint(site.model_dump()) or
                (snapshot is not None and self.snapshot != snapshot)):
            raise PermissionError("预览已过期或站点、路径、源信息发生变化，请重新预览")


def _quoted(value):
    # Paths are data. Escape control characters and bidi overrides in approval prompts.
    return json.dumps("".join(c if c.isprintable() else ascii(c)[1:-1] for c in value),
                      ensure_ascii=False)


def issue(server, site, method, args, snapshot, result):
    first, second = args
    lines = [f"站点 {_quoted(server)}  操作 {LABELS[method]}"]
    if method in ("upload", "download"):
        lines.extend([f"本地 {_quoted(first)}", f"远程 {_quoted(second)}",
                      f"{result['files']} 个文件，{result['directories']} 个目录，已知 {result['known_bytes']} 字节"])
        result.update(local_path=first, remote_path=second)
    else:
        lines.append(f"源 {_quoted(first)}")
        if method != "delete":
            lines.append(f"目标 {_quoted(result['path'])}")
        if result["type"] == "dir":
            lines.append("仅限空目录" if method == "delete" else "包含整个目录及其内容")
    message = "\n".join(lines + ["以上名称仅标识操作对象。确认现在执行？"])
    token = secrets.token_urlsafe(24)
    with _lock:
        now = time.monotonic()
        while _pending and (len(_pending) >= MAX_PLANS or next(iter(_pending.values())).deadline <= now):
            _pending.popitem(last=False)
        _pending[token] = Plan(request_key(server, method, args), fingerprint(site.model_dump()),
                               snapshot, now + TTL, message)
    return dict(result, server=server, operation=method, preview_id=token, expires_in=TTL,
                confirmation_required=True, executed=False,
                hint="仅预览。核对操作后用相同参数、preview_id 和 dry_run=false 请求确认。")


class Confirmation(BaseModel):
    confirm: bool = Field(default=False, strict=True, title="我已核对站点、路径和影响，确认执行")


def _local_confirm(message):
    if sys.platform != "win32":
        raise PermissionError("此客户端不支持确认表单，请改用支持 MCP 表单确认的客户端")
    import ctypes
    # Yes/No, warning icon, default No, bring to foreground.
    return ctypes.windll.user32.MessageBoxW(None, message, "CC Team FTP · 操作确认", 0x10134) == 6


async def authorize(ctx, token, server, method, args):
    # Claim once before prompting. Never hold the file lock or FTP connection while waiting.
    with _lock:
        plan = _pending.pop(token, None)
    if not plan or plan.key != request_key(server, method, args) or time.monotonic() >= plan.deadline:
        raise PermissionError("需有效的一次性预览，请先用相同参数和 dry_run=true 预览")
    params = ctx.session.client_params
    capability = params.capabilities.elicitation if params else None
    try:
        with anyio.fail_after(max(0.0, plan.deadline - time.monotonic())):
            if capability is not None and (getattr(capability, "form", None) is not None
                                           or getattr(capability, "url", None) is None):
                reply = await ctx.elicit(message=plan.message, schema=Confirmation)
                accepted = reply.action == "accept" and reply.data.confirm is True
            else:
                accepted = await anyio.to_thread.run_sync(_local_confirm, plan.message, abandon_on_cancel=True)
    except PermissionError:
        raise
    except Exception:
        raise PermissionError("确认超时或客户端无法确认，未执行，请重新预览") from None
    if not accepted:
        raise PermissionError("未获得确认，未执行，请重新预览")
    return plan
