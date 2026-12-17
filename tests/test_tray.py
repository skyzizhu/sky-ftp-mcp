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
    confirm = Mock(return_value=False)
    monkeypatch.setattr(tray.messagebox, "askyesno", confirm)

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

    exited = False
    try:
        assert handler.start()
        assert handler.ensure_icon()
        hwnd = handler.hwnd
        app.toggle_password()
        assert not app.password_entry.cget("show")
        close_window()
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
        assert app.pending_check is None
        close_window()
        gui.Shell_NotifyIcon(gui.NIM_DELETE,(hwnd,1))
        gui.PostMessage(hwnd,gui.RegisterWindowMessage("TaskbarCreated"),0,0)
        wait_for(lambda: bool(handler.pending))
        wait_for(lambda: not handler.pending)
        assert app.in_tray
        gui.PostMessage(hwnd,tray.NOTIFY,1,wc.WM_LBUTTONDBLCLK)
        wait_for(lambda: not app.in_tray)
        assert root.state()=="normal"
        with monkeypatch.context() as patch:
            patch.setattr(handler, "ensure_icon", lambda:False)
            handler.hide()
            assert confirm.called and not app.in_tray
        close_window()
        monkeypatch.setattr(gui, "SetForegroundWindow", Mock())
        menu = Mock(side_effect=[tray.OPEN,tray.EXIT])
        monkeypatch.setattr(gui, "TrackPopupMenu",menu)
        gui.PostMessage(hwnd,tray.NOTIFY,1,wc.WM_RBUTTONUP)
        wait_for(lambda: not app.in_tray)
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
