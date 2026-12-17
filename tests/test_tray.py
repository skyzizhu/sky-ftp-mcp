"""Windows settings lifecycle, isolated from real credentials and MCP processes."""
import os
import sys
import time
from unittest.mock import Mock

import pytest

from ftp_mcp.app_icon import ico_file


def test_icon_directory():
    data = ico_file()
    assert data[:6] == b"\0\0\1\0\1\0"
    assert int.from_bytes(data[14:18], "little") == len(data) - 22
    assert int.from_bytes(data[18:22], "little") == 22


@pytest.mark.skipif(sys.platform != "win32" or not os.getenv("TEST_SETUP_GUI"),
                    reason="requires a Windows desktop")
def test_tray_lifecycle(tmp_path,monkeypatch):
    from ftp_mcp import config, setup, tray
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(config, "FILE", tmp_path/"sites.json")
    root = setup.tk.Tk()
    root.withdraw()
    root.attributes("-alpha", 0)
    monkeypatch.setattr(root, "focus_force", Mock())
    app = setup.App(root)
    app.v["name"].set("edited")
    app.v["pw"].set("test-value")
    handler = tray.SettingsTray(app)
    gui, wc = tray.gui, tray.wc
    errors = []
    root.report_callback_exception = lambda *args: errors.append(args)
    notify = Mock(wraps=gui.Shell_NotifyIcon)
    copy_icon = Mock(wraps=gui.CopyIcon)
    monkeypatch.setattr(gui,"Shell_NotifyIcon",notify)
    monkeypatch.setattr(gui,"CopyIcon",copy_icon)

    def tray_present():
        # NIM_MODIFY succeeds only if Explorer actually has this tray icon.
        try:
            gui.Shell_NotifyIcon(gui.NIM_MODIFY,(handler.hwnd,1,0))
        except gui.error:
            return False
        return True

    def wait_for(predicate):
        deadline = time.monotonic()+3
        while not predicate():
            root.update()
            assert not errors, errors
            assert time.monotonic() < deadline
            time.sleep(.01)

    def close_window():
        root.tk.call(root.protocol("WM_DELETE_WINDOW"))
        assert root.state()=="withdrawn" and app.in_tray
        assert tray_present()

    exited = False
    try:
        assert handler.start()
        hwnd = handler.hwnd
        root.deiconify()
        root.update()
        handler.reinstall()
        notify.assert_not_called()
        assert not tray_present()
        root.iconify()
        root.update()
        assert root.state()=="iconic" and not tray_present()
        root.deiconify()
        root.update()
        top = gui.GetParent(root.winfo_id())
        taskbar_icon = (gui.SendMessage(top,wc.WM_GETICON,wc.ICON_BIG,0)
                        or gui.GetClassLong(top,wc.GCL_HICON))
        app.toggle_password()
        assert not app.password_entry.cget("show")
        close_window()
        copy_icon.assert_called_once_with(taskbar_icon)
        added = [args.args[1] for args in notify.call_args_list if args.args[0]==gui.NIM_ADD]
        assert len(added)==1 and added[0][4]==handler.icon
        assert app.password_entry.cget("show")=="*"
        assert app.v["pw"].get()=="test-value"
        assert not config.FILE.exists()
        pending = app.pending_check = Mock()
        second = tray.SettingsTray(app)
        try:
            assert second.start() is False
        finally:
            second.close()
        wait_for(lambda: pending.called)
        assert app.v["name"].get()=="edited" and not app.in_tray
        assert not tray_present()
        assert app.pending_check is None
        close_window()
        gui.Shell_NotifyIcon(gui.NIM_DELETE,(hwnd,1))
        gui.PostMessage(hwnd,gui.RegisterWindowMessage("TaskbarCreated"),0,0)
        wait_for(tray_present)
        assert app.in_tray
        gui.PostMessage(hwnd,tray.NOTIFY,1,wc.WM_LBUTTONDBLCLK)
        wait_for(lambda: not app.in_tray)
        assert root.state()=="normal" and not tray_present()
        with monkeypatch.context() as patch:
            patch.setattr(handler, "ensure_icon", lambda:False)
            handler.hide()
            root.update()
            assert root.state()=="iconic" and not app.in_tray and not tray_present()
            root.deiconify()
            root.update()
        close_window()
        monkeypatch.setattr(gui, "SetForegroundWindow", Mock())
        menu = Mock(side_effect=[tray.OPEN,tray.EXIT])
        monkeypatch.setattr(gui, "TrackPopupMenu",menu)
        gui.PostMessage(hwnd,tray.NOTIFY,1,wc.WM_RBUTTONUP)
        wait_for(lambda: not app.in_tray)
        assert not tray_present()
        close_window()
        gui.PostMessage(hwnd,tray.NOTIFY,1,wc.WM_RBUTTONUP)
        wait_for(app.index_panel.stop.is_set)
        exited = True
        assert menu.call_count==2 and not errors
    finally:
        handler.close()
        if not exited:
            root.destroy()
    assert not gui.IsWindow(hwnd)
    assert not app.in_tray
