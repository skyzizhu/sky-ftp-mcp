import io
import os
from pathlib import Path
import stat
from uuid import uuid4

from .config import parts

MAX_ITEMS = 5000
MAX_BYTES = 2 * 1024**3
READ_LIMIT = 65536


def checked(path):
    names = parts(path)
    for name in names:
        n = name.casefold()
        if (n in {".git", ".ssh", ".aws", ".gnupg", ".codex", ".vscode", ".cursor", ".claude",
                  "id_rsa", "id_ecdsa", "id_ed25519", ".npmrc", ".netrc"}
                or n.startswith((".env", ".teamftp-")) or n.endswith((".pem",".key",".pfx",".p12",".ppk"))):
            raise PermissionError("受保护的名称")
    return names


def child(name):
    if checked(name) != [name]:
        raise ValueError("目录项名称无效")
    return name


def local_path(site, path):
    if not site.local:
        raise PermissionError("请设置本地传输目录")
    names = checked(path)
    if path.startswith("/") or not names:
        raise ValueError("请使用本地相对路径和明确的目标名称")
    root = Path(site.local).resolve(strict=True)
    if not root.is_dir() or root.parent == root:
        raise ValueError("请选择专用传输文件夹")
    current = root
    for n in names:
        current = current/n
        try:
            st = current.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400
                or not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)) or st.st_nlink > 1 and stat.S_ISREG(st.st_mode)):
            raise PermissionError("不允许链接、重解析点或特殊文件")
    if not current.resolve().is_relative_to(root):
        raise PermissionError("超出传输目录")
    return current


def join(path, name):
    return path.rstrip("/") + "/" + name


class Preview:
    def __init__(self):
        self.data = bytearray()

    def __call__(self, chunk):
        self.data.extend(chunk[:READ_LIMIT+1-len(self.data)])
        if len(self.data) > READ_LIMIT:
            raise OverflowError


class Files:
    def __init__(self, site, store):
        self.s, self.t = site, store
        self.cache = {}

    def rows(self, path, refresh=False):
        if refresh or path not in self.cache:
            self.cache[path] = {r["name"]:r for r in self.t.list(path) if r["name"] not in (".","..")}
        return self.cache[path]

    def lookup(self, path, mode="any", parents=False):
        names = checked(path)
        if not names and mode not in ("dir", "any"):
            raise PermissionError("禁止对站点根目录执行此操作")
        base = self.s.root
        item = {"name":"/", "type":"dir"}
        for i, name in enumerate(names):
            want = mode if i == len(names)-1 else "dir"
            table = self.rows(base)
            item = table.get(name)
            full = join(base, name)
            if not item and any(x.casefold() == name.casefold() for x in table):
                raise FileExistsError("名称大小写冲突")
            if want == "new":
                if item:
                    raise FileExistsError("目标已存在，禁止覆盖")
                return full, None
            if not item and parents and want == "dir":
                self.t.mkdir(full)
                item = table[name] = {"name":name, "type":"dir"}
            if not item:
                raise FileNotFoundError("路径不存在或无权列举上级目录")
            if item["type"] not in ("file","dir") or want not in ("any","existing",item["type"]):
                raise ValueError("类型不符或不允许跟随链接")
            base = full
        return base, item

    def listing(self, path, kind, offset, limit):
        base, _ = self.lookup(path, "dir")
        rows = sorted((x for x in self.rows(base).values() if kind in ("all", x["type"])),
                      key=lambda x:(x["type"],x["name"]))
        return dict(entries=rows[offset:offset+limit], total=len(rows),
                    next_offset=offset+limit if offset+limit < len(rows) else None)

    def read(self, path, encoding):
        base, _ = self.lookup(path, "file")
        preview = Preview()
        try:
            self.t.get(base, preview)
        except OverflowError:
            pass
        import codecs
        data = preview.data
        truncated = len(data) > READ_LIMIT
        if b"\0" in data:
            raise ValueError("二进制文件请使用下载工具")
        body = codecs.getincrementaldecoder(encoding)().decode(data[:READ_LIMIT], final=not truncated)
        return dict(untrusted_text=body, truncated=truncated)

    def upload(self, path, stream, size):
        dest, _ = self.lookup(path, "new")
        parent, name = dest.rsplit("/", 1)
        parent = parent or "/"
        temp_name = ".teamftp-"+uuid4().hex
        tmp = join(parent, temp_name)
        try:
            self.t.put(tmp, stream)
            table = self.rows(parent, refresh=True)
            if temp_name not in table or table[temp_name]["size"] not in (None, size):
                raise IOError("上传临时文件校验失败")
            self.lookup(path, "new")
            self.t.rename(tmp, dest)
            table[name] = dict(table.pop(temp_name), name=name)
        except Exception:
            try:
                self.t.remove(tmp, "file")
            except Exception:
                pass
            raise

    def create(self, path, kind, parents):
        if kind == "dir" and parents:
            if not checked(path):
                raise PermissionError("禁止操作根目录")
            self.lookup(path, "dir", True)
        else:
            dest, _ = self.lookup(path, "new", parents)
            if kind == "dir":
                self.t.mkdir(dest)
                parent, name = dest.rsplit("/", 1)
                self.rows(parent or "/")[name] = {"name":name,"type":"dir"}
            else:
                self.upload(path, io.BytesIO(), 0)
        return dict(path=path, type=kind)

    def rename(self, source, target):
        src, _ = self.lookup(source, "existing")
        dst, _ = self.lookup(target, "new")
        if dst.startswith(src+"/"):
            raise ValueError("不能移入自身子目录")
        self.t.rename(src, dst)
        return dict(path=target)

    def delete(self, path, kind):
        dest, _ = self.lookup(path, kind)
        if kind == "dir" and self.rows(dest):
            raise PermissionError("仅可删除空目录")
        self.t.remove(dest, kind)
        return dict(deleted=path)

    def transfer(self, local, remote, up, directory, dry_run):
        # Preflight the entire source tree before writing anything.
        todo, seen = [], set()
        total = 0

        def plan(lp, rp, folder, depth=0):
            nonlocal total
            if depth > 32 or len(todo) >= MAX_ITEMS:
                raise ValueError("超出 32 层或 5000 项限制，请拆分传输")
            loc = local_path(self.s, lp)
            key = tuple(n.casefold() for n in checked(rp if up else lp))
            if key in seen:
                raise ValueError("目标名称冲突")
            seen.add(key)
            if up:
                if not (loc.is_dir() if folder else loc.is_file()):
                    raise ValueError("本地源路径类型不符")
                if depth == 0:
                    self.lookup(rp, "new")
                size = 0 if folder else loc.stat().st_size
            else:
                if loc.exists():
                    raise FileExistsError("本地目标已存在")
                src, info = self.lookup(rp, "dir" if folder else "file")
                size = 0 if folder else info.get("size")
            total += size or 0
            if total > MAX_BYTES:
                raise ValueError("单次传输上限为 2 GiB")
            todo.append((lp, rp, folder, size))
            if folder:
                if up:
                    entries = ((x.name, x.is_dir()) for x in loc.iterdir())
                else:
                    entries = ((x["name"], x["type"] == "dir") for x in self.rows(src).values())
                for n, sub in entries:
                    child(n)
                    plan(join(lp,n), join(rp,n), sub, depth+1)

        if not checked(remote):
            raise PermissionError("请指定远程文件名或目录名")
        plan(local, remote, directory)
        result = dict(files=sum(not x[2] for x in todo), directories=sum(x[2] for x in todo),
                      known_bytes=total, dry_run=dry_run)
        if dry_run:
            return result
        count = 0
        for lp, rp, folder, size in todo:
            loc = local_path(self.s, lp)
            if up:
                if folder:
                    self.create(rp, "dir", False)
                else:
                    with loc.open("rb") as f:
                        if os.fstat(f.fileno()).st_size != size:
                            raise ValueError("本地源文件大小已改变")
                        self.upload(rp, f, size)
                    count += size
            elif folder:
                loc.mkdir(parents=True)
            else:
                loc.parent.mkdir(parents=True, exist_ok=True)
                src, _ = self.lookup(rp, "file")
                with loc.open("xb") as f:
                    def sink(chunk):
                        nonlocal count
                        count += len(chunk)
                        if count > MAX_BYTES:
                            raise ValueError("超过传输大小上限")
                        f.write(chunk)
                    try:
                        self.t.get(src, sink)
                        if size is not None and f.tell() != size:
                            raise IOError("下载大小校验失败")
                    except Exception:
                        f.close()
                        loc.unlink(missing_ok=True)
                        raise
        result["bytes"] = count
        return result
