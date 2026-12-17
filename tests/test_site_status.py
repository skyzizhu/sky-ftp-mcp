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


def test_password_preview_is_never_submitted(ui,monkeypatch):
    @contextmanager
    def dial(site,secret):
        assert secret=="fixture-only"
        yield Mock()
    monkeypatch.setattr(setup,"connect",dial)
    entry,button=ui.password_entry,ui.password_button
    assert entry.cget("show")=="*"
    button.invoke()
    assert not entry.cget("show") and entry.get()=="fixture-only"
    ui.test()
    until(ui,lambda:"连接成功" in ui.status.get())
    assert entry.cget("show")=="*" and entry.get()=="fixture-only"
    ui.persist()
    until(ui,lambda:"连接成功" in ui.status.get())
    ui.tabs.select(0)
    ui.root.update()
    saved=setup.sites()["demo"]
    revision=ui.revision
    assert entry.get()=="********" and entry.cget("show")=="*"
    assert not ui.v["pw"].get()
    button.invoke()
    assert entry.get()=="fixture-only" and not entry.cget("show")
    assert ui.details()[2]=="" and ui.matches_saved("demo",saved)
    button.invoke()
    assert entry.get()=="********" and entry.cget("show")=="*"
    assert ui.revision==revision and "连接成功" in ui.status.get()
    button.invoke()
    ui.tabs.select(1)
    ui.root.update()
    assert entry.get()=="********" and "fixture-only" not in ui.password_preview.get()
    ui.persist()
    until(ui,lambda:"连接成功" in ui.status.get())
    assert setup.sites()["demo"].secret_id==saved.secret_id
    setup.vault().set_password.assert_called_once()
    assert "fixture-only" not in config.FILE.read_text("utf8")
    button.invoke()
    ui.v["host"].set("other.invalid")
    assert not entry.get() and entry.cget("show")=="*"
    with pytest.raises(ValueError,match="请填写密码"):
        ui.details()
    ui.select()
    ui.edit_password()
    entry.insert(0,"********")
    assert ui.details()[2]=="********"
    ui.reset()
    assert not entry.get() and entry.cget("show")=="*"


def test_saved_password_access_and_site_switch(ui,monkeypatch):
    site=config.Site(protocol="ftps",host="localhost",port=21,user="me",secret_id="a"*32)
    env=site.model_copy(update={"secret_id":"","password_env":"TEST_FTP_SECRET"})
    setup.save({"demo":site,"other":env})
    ui.reset()
    ui.pick.set("demo")
    ui.select()
    assert not ui.v["download"].get() and not ui.v["write"].get()
    setup.vault().get_password.assert_not_called()
    setup.vault().get_password.side_effect=ValueError("private backend error")
    ui.password_button.invoke()
    assert "private backend error" not in str(setup.messagebox.showerror.call_args)
    assert ui.password_entry.cget("show")=="*"
    setup.vault().get_password.side_effect=None
    ui.password_button.invoke()
    assert ui.password_entry.get()=="fixture-only"
    monkeypatch.setenv("TEST_FTP_SECRET","not-for-display")
    ui.pick.set("other")
    ui.select()
    ui.password_button.invoke()
    assert ui.password_entry.get()=="********" and ui.password_entry.cget("show")=="*"
    assert ui.details()[1].password_env=="TEST_FTP_SECRET"
    ui.reset()
    assert [ui.v[k].get() for k in ("download","write","delete")]==[True,True,False]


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

    assert permissions() == (True, True, False)
    ui.tabs.select(0)
    for key in keys:
        box = ui.permission_boxes[key]
        assert box.cget("style") == "Permission.TCheckbutton"
        box.invoke()
        assert box.instate(["selected"]) == ui.v[key].get() == (key=="delete")
    ui.test()
    until(ui, lambda: "连接成功" in ui.status.get())
    assert "未保存" in ui.status.get()
    assert permissions() == (True, True, False)
    ui.persist()
    until(ui, lambda: "连接成功" in ui.status.get())
    assert permissions() == (False, False, True)
    ui.tabs.select(0)
    for key in keys:
        ui.permission_boxes[key].invoke()
    assert permissions() == (False, False, True)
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
    for box in (panel.miss,panel.auto):
        assert box.cget("style")=="Permission.TCheckbutton"
    assert panel.miss.instate(["selected"]) and not panel.auto.instate(["selected"])
    panel.auto.invoke()
    assert panel.auto.instate(["selected"])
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


def test_mapping_dialog(ui, monkeypatch):
    from ftp_mcp import terms
    monkeypatch.setattr(setup.filedialog, "askopenfilename", lambda **kwargs: "demo.xlsx")
    demo = terms.Vocabulary([(2, ["AA", "公司甲"])])
    monkeypatch.setattr(terms, "read_excel", lambda path: demo)
    ui.edit_terms()
    def children(widget):
        for w in widget.winfo_children():
            yield w
            yield from children(w)
    win = next(w for w in ui.root.winfo_children() if isinstance(w, tk.Toplevel))
    buttons = {w.cget("text"): w for w in children(win) if isinstance(w, setup.ttk.Button)}
    buttons["导入 Excel…"].invoke()
    assert terms.load() is None
    setup.messagebox.askyesno.return_value = True
    buttons["导入 Excel…"].invoke()
    assert terms.load().rows == demo.rows
    buttons["清除映射"].invoke()
    assert terms.load() is None
    buttons["关闭"].invoke()
