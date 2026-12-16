import os, time, tempfile, ssl, tkinter as tk
from unittest.mock import patch
from contextlib import contextmanager

with tempfile.TemporaryDirectory() as d:
    os.environ["FTP_MCP_HOME"]=d
    from ftp_mcp import setup
    digest="AB"*32
    @contextmanager
    def fake_connect(site,pw):
        if not site.tls_sha256:
            e=ssl.SSLCertVerificationError("self-signed")
            e.verify_code=18
            raise e
        assert site.tls_sha256==digest
        class Store:
            def list(self,path):
                return []
        yield Store()
    root=tk.Tk()
    root.withdraw()
    a=setup.App(root)
    for k,v in dict(name="mock",host="127.0.0.1",user="demo",pw="temporary").items():
        a.v[k].set(v)
    with patch.object(setup,"connect",fake_connect),patch.object(setup,"inspect_certificate",return_value=(digest,"2030-01-01")),patch.object(setup.messagebox,"askyesno",side_effect=[False,True]) as question,patch.object(setup.messagebox,"showerror",side_effect=AssertionError):
        for expected in ("",digest):
            a.test()
            for i in range(120):
                root.update()
                if a.test_button.instate(["!disabled"]):
                    break
                time.sleep(.01)
            assert a.v["tls_sha256"].get()==expected
        assert question.call_count==2 and "成功" in a.status.get()
        assert question.call_args.kwargs["default"]=="no"
        a.v["port"].set("2121")
        assert not a.v["tls_sha256"].get()
    root.destroy()
    print("GUI decline, confirm, retry, endpoint reset passed")
