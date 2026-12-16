"""Bounded transfer streams. Never publish a partial or unverified download."""
import hashlib
import os
from pathlib import Path
import tempfile


class UploadReader:
    def __init__(self, source, size):
        self.source = source
        self.remaining = size
        self.digest = hashlib.sha256()

    def read(self, count):
        data = self.source.read(min(count,self.remaining+1))
        if len(data)>self.remaining or not data and self.remaining:
            raise ValueError("上传期间源文件大小发生变化，已中止")
        self.remaining -= len(data)
        self.digest.update(data)
        return data


def download(store,source,target,size,budget,expected):
    digest = hashlib.sha256()
    # Same directory/volume for atomic visibility. Both publication methods
    # fail if another writer has already created the requested filename.
    temp = tempfile.NamedTemporaryFile(dir=target.parent,prefix=".teamftp-",delete=False)
    pending = Path(temp.name)
    try:
        with temp:
            def sink(chunk):
                end = temp.tell()+len(chunk)
                if end>budget:
                    raise ValueError("超过传输大小上限")
                if size is not None and end>size:
                    raise ValueError("下载大小超过服务器声明的值")
                temp.write(chunk)
                digest.update(chunk)

            store.get(source,sink)
            received = temp.tell()
            if size is not None and received!=size:
                raise ValueError("下载大小校验失败")
            if expected and expected!=digest.hexdigest():
                raise ValueError("下载 SHA-256 校验失败，未保存目标文件")
        if os.name=="nt":
            pending.rename(target)
            pending = None
        else:
            os.link(pending,target)
        return received,digest.hexdigest()
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)
