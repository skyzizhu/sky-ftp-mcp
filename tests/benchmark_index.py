"""Optional synthetic directory benchmark. Run from project root with python -m tests.benchmark_index."""
from pathlib import Path
import tempfile
from time import perf_counter
from ftp_mcp import config
from ftp_mcp.search import Index
from ftp_mcp.transport import entry


class Generated:
    calls=0

    def list(self,path):
        self.calls += 1
        if path=="/":
            return [entry(f"项目{i:04d}","dir") for i in range(1000)]
        return [entry(f"{path[1:]}-验收方案{n:02d}-V2.docx","file",n+1,"20261215") for n in range(100)]


def benchmark():
    site=config.Site(host="test.invalid",port=21,user="demo",protocol="ftps")
    store=Generated()
    with tempfile.TemporaryDirectory() as tmp:
        config.HOME=Path(tmp)
        def measure(mode,**kw):
            store.calls=0
            start=perf_counter()
            result=Index(site,store,"demo").execute(mode,**kw)
            print(mode,kw,round(perf_counter()-start,3),"s",store.calls,"directory lists",result["index"])
            return result
        result=measure("refresh",seconds=30)
        while result["index"]["pending"]:
            result=measure("refresh",seconds=30)
        assert result["index"]["files"]==100000
        for match,q in [("contains","项目0987 验收方案52"),("exact","项目0987-验收方案52-V2.docx"),
                        ("glob","项目0987*52*.docx")]:
            result=measure("files",query=q,match=match)
            assert len(result["entries"])==1 and store.calls==2
        assert len(measure("versions",query="项目0987-验收方案52.docx")["entries"])==1
        assert len(measure("files",query="验收",path="/项目0987",limit=100)["entries"])==100


if __name__=="__main__":
    benchmark()
