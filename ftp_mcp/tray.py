"""Windows notification area for the settings window only. Tk pumps Win32 messages."""
from collections import deque
from contextlib import suppress
import hashlib
import os
import time

import win32api
import win32con as wc
import win32event
import win32gui as gui
import winerror

from . import APP_NAME, config

NOTIFY = wc.WM_APP + 1
RESTORE = wc.WM_APP + 2
OPEN, EXIT = 1, 2


def window_class():
    profile = os.path.normcase(os.path.abspath(config.HOME))
    return "CCTeamFTP.Settings." + hashlib.sha256(profile.encode()).hexdigest()[:24]


class SettingsTray:
    def __init__(self, app):
        self.app = app
        self.root = app.root
        self.name = window_class()
        self.instance = win32api.GetModuleHandle(None)
        self.lock = self.hwnd = self.atom = self.icon = None
        self.pending = deque()

    def start(self):
        # A Local mutex separates desktop sessions. A second launch restores the
        # window even if the first process is just finishing its initialization.
        self.lock = win32event.CreateMutex(None, False, "Local\\" + self.name)
        if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
            for _ in range(40):
                hwnd = gui.FindWindow(self.name, None)
                if hwnd:
                    gui.PostMessage(hwnd, RESTORE, 0, 0)
                    return False
                time.sleep(.05)
            raise RuntimeError("设置窗口仍在启动，请稍后重试。")

        cls = gui.WNDCLASS()
        cls.hInstance = self.instance
        cls.lpszClassName = self.name
        cls.lpfnWndProc = {
            NOTIFY: self.notify,
            RESTORE: self.activate,
            gui.RegisterWindowMessage("TaskbarCreated"): self.restart,
        }
        self.atom = gui.RegisterClass(cls)
        # A hidden top-level window also receives Explorer's restart broadcast.
        self.hwnd = gui.CreateWindow(self.name, APP_NAME, 0, 0, 0, 0, 0,
                                     0, 0, self.instance, None)
        self.root.protocol("WM_DELETE_WINDOW", self.hide)
        self.root.after(100, self.dispatch)
        return True

    def ensure_icon(self):
        if not self.app.in_tray:
            return False
        if not self.icon:
            # Tk supplies its taskbar icon through the wrapper window or its class.
            # Copy the handle so cleanup never destroys an icon owned by Tk.
            try:
                window = gui.GetParent(self.root.winfo_id())
                source = (gui.SendMessage(window, wc.WM_GETICON, wc.ICON_BIG, 0)
                          or gui.GetClassLong(window, wc.GCL_HICON)
                          or gui.SendMessage(window, wc.WM_GETICON, wc.ICON_SMALL, 0)
                          or gui.GetClassLong(window, wc.GCL_HICONSM))
                if not source:
                    return False
                self.icon = gui.CopyIcon(source)
            except gui.error:
                return False
        flags = gui.NIF_ICON | gui.NIF_MESSAGE | gui.NIF_TIP
        data = (self.hwnd, 1, flags, NOTIFY, self.icon, APP_NAME + " · 双击打开设置，右键退出")
        for operation in (gui.NIM_MODIFY, gui.NIM_ADD):
            try:
                gui.Shell_NotifyIcon(operation, data)
                return True
            except gui.error:
                pass
        return False

    def remove_icon(self):
        if self.app.in_tray:
            with suppress(gui.error):
                gui.Shell_NotifyIcon(gui.NIM_DELETE, (self.hwnd, 1))
            self.app.in_tray = False

    def hide(self):
        if self.app.in_tray:
            return
        self.app.mask_password()
        self.app.in_tray = True
        self.root.withdraw()
        if not self.ensure_icon():
            self.show()
            self.root.iconify()

    def show(self):
        self.remove_icon()
        self.root.deiconify()
        self.root.lift()
        target = self.root.grab_current() or self.root
        target.focus_force()
        check, self.app.pending_check = self.app.pending_check, None
        if check:
            self.root.after_idle(check)

    def activate(self, *_):
        self.pending.append(self.show)
        return 0

    def restart(self, *_):
        self.pending.append(self.reinstall)
        return 0

    def reinstall(self):
        if self.app.in_tray and not self.ensure_icon():
            self.show()

    def notify(self, hwnd, msg, icon_id, event):
        if not self.app.in_tray or icon_id != 1:
            return 0
        if event == wc.WM_LBUTTONDBLCLK:
            self.activate()
        elif event == wc.WM_RBUTTONUP:
            self.pending.append(self.menu)
        return 0

    def dispatch(self):
        # Never call Tk from a Win32 window procedure. It may be invoked inside
        # Tcl's message pump while _tkinter has released its interpreter state.
        if self.pending:
            action = self.pending.popleft()
            try:
                if action() == EXIT:
                    return
            except gui.error:
                # Keep the window reachable if Explorer exits during a menu.
                self.show()
        self.root.after(100, self.dispatch)

    def menu(self):
        if not self.app.in_tray:
            return
        popup = gui.CreatePopupMenu()
        try:
            gui.AppendMenu(popup, wc.MF_STRING, OPEN, "打开设置(&O)")
            gui.AppendMenu(popup, wc.MF_SEPARATOR, 0, "")
            gui.AppendMenu(popup, wc.MF_STRING, EXIT, "退出(&X)")
            x,y = gui.GetCursorPos()
            with suppress(gui.error):
                gui.SetForegroundWindow(self.hwnd)
            choice = gui.TrackPopupMenu(popup, wc.TPM_RETURNCMD | wc.TPM_NONOTIFY |
                                        wc.TPM_RIGHTBUTTON, x, y, 0, self.hwnd, None)
            gui.PostMessage(self.hwnd, wc.WM_NULL, 0, 0)
        finally:
            gui.DestroyMenu(popup)
        if choice == OPEN:
            self.show()
        elif choice == EXIT:
            self.root.destroy()
            return EXIT

    def close(self):
        if self.hwnd:
            self.remove_icon()
            with suppress(gui.error):
                gui.DestroyWindow(self.hwnd)
            self.hwnd = None
        if self.icon:
            gui.DestroyIcon(self.icon)
            self.icon = None
        if self.atom:
            gui.UnregisterClass(self.name, self.instance)
            self.atom = None
        if self.lock:
            self.lock.Close()
            self.lock = None
