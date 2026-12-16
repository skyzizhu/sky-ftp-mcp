from contextlib import contextmanager
import os
import re
import ssl
import threading
import time
import tkinter as tk
from unittest.mock import Mock

import pytest

from ftp_mcp import config, setup

pytestmark = pytest.mark.skipif(not os.getenv("TEST_SETUP_GUI"),reason="requires Tk desktop")


@pytest.fixture
def ui(tmp_path,monkeypatch):
    monkeypatch.setattr(setup,"documents_folder",lambda:tmp_path/"重定向 文档")
    monkeypatch.setattr(config,"HOME",tmp_path)
    monkeypatch.setattr(config,"FILE",tmp_path/"sites.json")
    fake_vault=Mock()
    fake_vault.get_password.return_value="fixture-only"
    monkeypatch.setattr(config,"vault",lambda:fake_vault)
    monkeypatch.setattr(setup,"vault",lambda:fake_vault)
    monkeypatch.setattr(setup.messagebox,"showerror",Mock())
    monkeypatch.setattr(setup.messagebox,"askyesno",Mock(return_value=False))
    root=tk.Tk()
    root.withdraw()
    app=setup.App(root)
    for k,v in dict(name="demo",host="localhost",user="test",pw="fixture-only",root="/files").items():
        app.v[k].set(v)
    try:
        yield app
    finally:
        root.destroy()


def until(app,condition):
    end=time.monotonic()+5
    while time.monotonic()<end:
        app.root.update()
        if condition():
            return
        time.sleep(.01)
    pytest.fail(app.status.get())


def test_default_folder_and_open_button(ui, tmp_path, monkeypatch):
    folder = tmp_path / "重定向 文档" / "CC Team FTP"
    assert ui.v["local"].get() == str(folder)
    assert not folder.exists()
    opened = Mock()
    monkeypatch.setattr(setup, "open_folder", opened)
    ui.open_button.invoke()
    opened.assert_called_once_with(folder)
    assert folder.is_dir() and not setup.sites()
    custom = tmp_path / "个人 传输文件"
    custom.mkdir()
    picker = Mock(return_value=str(custom))
    monkeypatch.setattr(setup.filedialog, "askdirectory", picker)
    ui.browse()
    assert picker.call_args.kwargs["initialdir"] == str(folder)
    ui.open_button.invoke()
    opened.assert_called_with(custom)
    for invalid in ("", "relative", str(tmp_path / "absent"), str(tmp_path.anchor)):
        ui.v["local"].set(invalid)
        ui.open_button.invoke()
    assert opened.call_count == 2 and setup.messagebox.showerror.call_count == 4
    assert not (tmp_path / "absent").exists()
    ui.reset()
    assert ui.v["local"].get() == str(folder)


def test_legacy_and_custom_local_folders(ui, tmp_path, monkeypatch):
    @contextmanager
    def dial(site, secret):
        yield Mock()
    monkeypatch.setattr(setup, "connect", dial)
    folder = tmp_path / "重定向 文档" / "CC Team FTP"
    legacy = config.Site(protocol="ftps", host="localhost", port=21, user="me",
                         secret_id="a"*32, write=True)
    custom = legacy.model_copy(update={"local": str(tmp_path)})
    setup.save({"custom":custom, "old":legacy})
    ui.reset()
    ui.pick.set("custom")
    ui.select()
    assert ui.v["local"].get() == str(tmp_path)
    ui.pick.set("old")
    ui.select()
    assert ui.v["local"].get() == str(folder)
    assert ui.matches_saved("old", legacy)
    ui.test()
    until(ui, lambda: "连接成功" in ui.status.get())
    assert not folder.exists() and not setup.sites()["old"].local
    ui.persist()
    until(ui, lambda: "连接成功" in ui.status.get())
    assert folder.is_dir() and setup.sites()["old"].local == str(folder)
    assert setup.sites()["custom"] == custom


def test_save_test_and_recheck(ui,monkeypatch):
    store=Mock()
    @contextmanager
    def dial(site,secret):
        assert setup.sites()["demo"]==site
        assert secret=="fixture-only"
        yield store
    monkeypatch.setattr(setup,"connect",dial)
    assert "CC Team FTP" in ui.root.title()
    ui.save_button.invoke()
    assert "已保存" in ui.status.get() and "正在测试" in ui.status.get()
    assert ui.tabs.index("current")==1
    until(ui,lambda:"连接成功" in ui.status.get())
    assert re.search(r"demo.*已保存.*根目录可访问.*\d\d:\d\d:\d\d",ui.status.get())
    store.list.assert_called_once_with("/files")
    store.list.side_effect=PermissionError("no list access fixture-only")
    ui.recheck.invoke()
    until(ui,lambda:"失败" in ui.status.get())
    assert "已保存" in ui.status.get() and ui.tabs.index("current")==0
    assert "fixture-only" not in str(setup.messagebox.showerror.call_args)
    ui.reset()
    assert "成功" not in ui.status.get() and "失败" not in ui.status.get()
    ui.pick.set("demo")
    ui.select()
    assert "失败" in ui.status.get()
    ui.v["host"].set("example.invalid")
    assert "待测试" in ui.status.get() and "失败" not in ui.status.get()


def test_permissions_apply_only_after_save(ui, monkeypatch, tmp_path):
    from ftp_mcp import server

    @contextmanager
    def dial(site, secret):
        yield Mock()

    monkeypatch.setattr(setup, "connect", dial)
    ui.v["local"].set(str(tmp_path))
    ui.persist()
    until(ui, lambda: "连接成功" in ui.status.get())
    keys = ("download", "write", "delete")
    def permissions():
        site, = server.ftp_list_servers()["servers"]
        return tuple(site[key] for key in keys)

    assert permissions() == (False, False, False)
    ui.tabs.select(0)
    for key in keys:
        box = ui.permission_boxes[key]
        assert box.cget("style") == "Permission.TCheckbutton"
        box.invoke()
        assert box.instate(["selected"]) and ui.v[key].get()
    ui.test()
    until(ui, lambda: "连接成功" in ui.status.get())
    assert "未保存" in ui.status.get()
    assert permissions() == (False, False, False)
    ui.persist()
    until(ui, lambda: "连接成功" in ui.status.get())
    assert permissions() == (True, True, True)
    ui.tabs.select(0)
    ui.permission_boxes["delete"].invoke()
    assert permissions() == (True, True, True)
    ui.persist()
    until(ui, lambda: "连接成功" in ui.status.get())
    assert permissions() == (True, True, False)
    assert not ui.permission_boxes["delete"].instate(["selected"])


def test_sensitive_rules_roundtrip(ui,monkeypatch):
    from tkinter import ttk
    @contextmanager
    def dial(site,secret):
        yield Mock()
    monkeypatch.setattr(setup,"connect",dial)
    assert ui.v["exclude_patterns"].get().split(";")==list(config.DEFAULT_EXCLUDES)
    ui.edit_excludes()
    win=next(w for w in ui.root.winfo_children() if isinstance(w,tk.Toplevel))
    widgets=win.winfo_children()[0].winfo_children()
    editor=next(w for w in widgets if isinstance(w,tk.Text))
    editor.insert("end","\n*财务*")
    next(w for w in widgets if isinstance(w,ttk.Button) and w.cget("text")=="确定").invoke()
    assert not setup.sites()
    ui.persist()
    until(ui,lambda:"连接成功" in ui.status.get())
    saved=setup.sites()["demo"]
    assert saved.exclude_patterns==config.DEFAULT_EXCLUDES+("*财务*",)
    ui.reset()
    ui.pick.set("demo")
    ui.select()
    assert ui.matches_saved("demo",saved) and ui.v["exclude_patterns"].get().endswith("*财务*")


def test_late_result_is_discarded(ui,monkeypatch):
    gate=threading.Event()
    @contextmanager
    def dial(site,secret):
        gate.wait(2)
        yield Mock()
    monkeypatch.setattr(setup,"connect",dial)
    ui.persist()
    ui.reset()
    ui.v["name"].set("other")
    gate.set()
    done=threading.Event()
    ui.root.after(320,done.set)
    until(ui,done.is_set)
    assert "other" in ui.status.get() and "待测试" in ui.status.get()
    assert not ui.results and not setup.messagebox.showerror.called


def test_saved_certificate_confirmation(ui,monkeypatch):
    digest="AB"*32
    @contextmanager
    def dial(site,secret):
        if not site.tls_sha256:
            exc=ssl.SSLCertVerificationError("self-signed")
            exc.verify_code=18
            raise exc
        assert site.tls_sha256==digest
        yield Mock()
    monkeypatch.setattr(setup,"connect",dial)
    monkeypatch.setattr(setup,"inspect_certificate",lambda s:(digest,"2030-01-01"))
    ui.persist()
    until(ui,lambda:"证书未确认" in ui.status.get())
    assert not setup.sites()["demo"].tls_sha256
    setup.messagebox.askyesno.return_value=True
    ui.recheck.invoke()
    until(ui,lambda:"连接成功" in ui.status.get())
    assert setup.sites()["demo"].tls_sha256==digest
    assert not setup.messagebox.showerror.called


def test_index_panel(ui,monkeypatch):
    from ftp_mcp import maintenance
    from ftp_mcp.transport import entry
    class Listing:
        def list(self,path):
            assert path=="/files"
            return [entry("项目清单.xlsx","file",125)]
    @contextmanager
    def dial(site,secret=None):
        yield Listing()
    monkeypatch.setattr(setup,"connect",dial)
    monkeypatch.setattr(maintenance,"connect",dial)
    panel=ui.index_panel
    ui.tabs.select(2)
    ui.root.update()
    assert panel.bound is None
    ui.tabs.select(0)
    ui.persist()
    until(ui,lambda:"连接成功" in ui.status.get())
    ui.tabs.select(2)
    until(ui,lambda:panel.bound is not None and not panel.busy)
    assert "尚未建立" in panel.summary.get()
    assert panel.ttl.get()=="15" and panel.on_miss.get() and not panel.schedule.get()
    panel.auto.invoke()
    panel.interval.set("3")
    panel.save()
    assert "整数分钟" in panel.notice.get()
    panel.interval.set("30")
    panel.ttl.set("10")
    panel.save()
    until(ui,lambda:not panel.busy)
    assert "下次计划" in panel.timing.get()
    panel.start("refresh")
    until(ui,lambda:not panel.busy)
    assert "已就绪" in panel.summary.get() and "文件  1" in panel.summary.get()
    panel.start("clear")
    assert not panel.busy and "已就绪" in panel.summary.get()
    setup.messagebox.askyesno.return_value=True
    panel.start("rebuild")
    until(ui,lambda:not panel.busy)
    panel.start("clear")
    until(ui,lambda:not panel.busy)
    assert "尚未建立" in panel.summary.get() and not panel.schedule.get()
    assert ui.pick.get()=="demo" and panel.ttl.get()=="10"
