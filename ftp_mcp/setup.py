import json
import os
from pathlib import Path
import sys
import shlex
import subprocess
import ssl
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import uuid
from queue import Queue
from datetime import datetime

from . import APP_NAME, __version__
from .index_panel import IndexPanel
from .config import Site, sites, save, vault, password, filezilla, VAULT, DEFAULT_EXCLUDES
from .transport import connect, inspect_certificate

DEFAULT_FORMAT = "通用 · JSON"
FORMATS = ["Codex · TOML", DEFAULT_FORMAT, "VS Code · JSON", "启动命令"]
PORT = {"ftps":21,"sftp":22,"ftps-implicit":990,"ftp":21}
LOGIN_FIELDS = ("host","port","user","protocol","pin","tls_sha256")


def documents_folder():
    """Use the current user's Windows Documents location, including redirected folders."""
    if sys.platform == "win32":
        import ctypes
        # FOLDERID_Documents. SHGetKnownFolderPath allocates the returned string.
        folder_id = uuid.UUID("FDD39AD0-238F-46AF-ADB4-6C85480369C7").bytes_le
        path = ctypes.c_wchar_p()
        try:
            if ctypes.windll.shell32.SHGetKnownFolderPath(folder_id, 0, None, ctypes.byref(path)) == 0 and path.value:
                return Path(path.value)
        finally:
            ctypes.windll.ole32.CoTaskMemFree(path)
    return Path.home() / "Documents"


def open_folder(path):
    if sys.platform == "win32":
        os.startfile(str(path), "explore")
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])


def launch_spec():
    if getattr(sys, "frozen", False):
        return sys.executable, ["--mcp"]
    return sys.executable, ["-m","ftp_mcp.server"]


def snippet(fmt):
    command, args = launch_spec()
    if fmt == FORMATS[0]:
        return "[mcp_servers.team_ftp]\ncommand = "+json.dumps(command,ensure_ascii=False)+"\nargs = "+json.dumps(args)
    if fmt == FORMATS[3]:
        argv = [command, *args]
        return subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)
    code = {"command":command, "args":args}
    if fmt == FORMATS[2]:
        code["type"] = "stdio"
        key = "servers"
    else:
        key = "mcpServers"
    return json.dumps({key:{"team_ftp":code}},ensure_ascii=False,indent=2)


def permission_style(root, style):
    """Replace clam's X with a DPI-scaled tick while keeping ttk keyboard handling."""
    size = max(14, round(root.winfo_fpixels("11p")))
    off, on = (tk.PhotoImage(master=root, width=size, height=size) for _ in range(2))
    off.put("#8296a6", to=(0, 0, size, size))
    off.put("#ffffff", to=(1, 1, size-1, size-1))
    on.put("#086f68", to=(0, 0, size, size))
    # Two diagonal strokes meeting near the lower left.
    for x in range(round(size*.18), round(size*.84)):
        y = round(size*.69 - abs(x - size*.40))
        radius = max(1, size//12)
        on.put("#ffffff", to=(x, y-radius, x+1, y+radius+1))
    style.element_create("Permission.indicator", "image", off, ("selected", on))
    style.layout("Permission.TCheckbutton", [
        ("Checkbutton.padding", {"sticky": "nswe", "children": [
            ("Permission.indicator", {"side": "left", "sticky": "w"}),
            ("Checkbutton.focus", {"side": "left", "children": [
                ("Checkbutton.label", {"sticky": "nswe"})
            ]})
        ]})
    ])
    return off, on


class App:
    def __init__(self, root):
        self.root = root
        self.in_tray = False
        self.pending_check = None
        root.title(f"{APP_NAME}  {__version__}   /   MCP 连接设置")
        root.configure(bg="#eff3f7")
        root.resizable(True,True)
        for name in ("TkDefaultFont","TkTextFont","TkMenuFont"):
            root.tk.call("font","configure",name,"-size",10)
        style = ttk.Style()
        style.theme_use("clam")
        style.configure(".",background="#ffffff",foreground="#183047",padding=3)
        style.configure("TButton",background="#eaf1f7",padding=(10,6),borderwidth=0)
        style.map("TButton",background=[("active","#d2e6ef")])
        style.configure("Save.TButton",background="#086f68",foreground="white")
        style.map("Save.TButton",background=[("active","#07554f")])
        style.configure("Note.TLabel",foreground="#52677c")
        style.configure("Title.TLabel",font="TkHeadingFont",foreground="#086f68")
        style.configure("TEntry",fieldbackground="#f6f9fb")
        wrap = ttk.Frame(root, padding=14)
        wrap.pack(fill="both",expand=True,padx=10,pady=10)
        head = ttk.Frame(wrap)
        head.pack(fill="x")
        ttk.Label(head,text=APP_NAME,font=("Segoe UI",17,"bold")).pack(side="left")
        ttk.Label(head,text="  /   MCP 连接设置",style="Note.TLabel").pack(side="left")
        ttk.Button(head,text="从 FileZilla 导入…",command=self.load_xml).pack(side="right")
        ttk.Button(head,text="术语映射…",command=self.edit_terms).pack(side="right",padx=6)
        self.revision = 0
        self.results = {}
        self.status = tk.StringVar()
        self.banner = tk.Frame(wrap)
        self.banner.pack(fill="x",pady=(7,0))
        self.indicator = tk.Label(self.banner,anchor="w",padx=10,pady=8,textvariable=self.status)
        self.indicator.pack(side="left")
        self.recheck = ttk.Button(self.banner,text="重新测试",command=self.test)
        self.recheck.pack(side="right",padx=4,pady=3)
        tabs = self.tabs = ttk.Notebook(wrap)
        tabs.pack(fill="both",expand=True,pady=(10,0))
        form = ttk.Frame(tabs,padding=10)
        tabs.add(form,text="  1   站点与权限  ")
        form.columnconfigure(1,weight=1)
        form.columnconfigure(3,weight=1)
        self.v = {}
        def field(key,label,row,col=0,span=1,values=None):
            ttk.Label(form,text=label).grid(row=row,column=col,sticky="w",pady=3)
            var = self.v[key] = tk.StringVar()
            if values is None:
                widget = ttk.Entry(form,textvariable=var,width=23)
            else:
                widget = ttk.Combobox(form,textvariable=var,width=20,values=values,state="readonly")
            widget.grid(row=row,column=col+1,columnspan=span,sticky="ew",padx=5,pady=3)
            return widget
        self.pick = field("pick","已存站点",0,values=[])
        self.pick.bind("<<ComboboxSelected>>",lambda e:self.select())
        row = ttk.Frame(form)
        row.grid(row=0,column=2,columnspan=2,sticky="e")
        ttk.Button(row,text="新建",command=self.reset).pack(side="left",padx=3)
        ttk.Button(row,text="移除站点",command=self.remove).pack(side="left")
        field("name","站点别名",1)
        field("protocol","协议",1,2,values=list(PORT)).bind("<<ComboboxSelected>>",
            lambda e:self.v["port"].set(PORT[self.v["protocol"].get()]))
        field("host","主机",2)
        field("port","端口",2,2)
        field("user","用户名",3)
        ttk.Label(form,text="密码").grid(row=3,column=2,sticky="w")
        password_row = ttk.Frame(form,padding=0)
        password_row.grid(row=3,column=3,sticky="ew",padx=5,pady=3)
        password_row.columnconfigure(0,weight=1)
        self.v["pw"] = tk.StringVar()
        # A preview never enters the form values used by details(), save or probe.
        self.password_preview = tk.StringVar()
        self.saved_site = None
        self.password_entry = ttk.Entry(password_row,textvariable=self.v["pw"],width=14,
                                        show="*",exportselection=False)
        self.password_entry.grid(row=0,column=0,sticky="ew")
        self.password_button = ttk.Button(password_row,text="显示",width=4,
                                          command=self.toggle_password)
        self.password_button.grid(row=0,column=1,padx=(5,0))
        self.password_entry.bind("<FocusIn>",self.edit_password)
        self.password_entry.bind("<FocusOut>",self.mask_password)
        tabs.bind("<<NotebookTabChanged>>",self.mask_password,add="+")
        root.bind("<FocusOut>",lambda e: self.mask_password() if e.widget is root else None,add="+")
        field("root","远程根目录",4)
        field("encoding","FTP 编码",4,2,values=["utf-8","gb18030"])
        self.v["pin"] = tk.StringVar()
        self.v["tls_sha256"] = tk.StringVar()
        pin_label = ttk.Label(form)
        pin_label.grid(row=5,column=0,sticky="w")
        pin_box = ttk.Entry(form,width=38)
        pin_box.grid(row=5,column=1,columnspan=3,sticky="ew",padx=5,pady=3)
        def endpoint_changed(*_):
            self.v["tls_sha256"].set("")
            self.v["pin"].set("")
            proto = self.v["protocol"].get()
            ssh = proto == "sftp"
            pin_label.configure(text="SFTP 指纹" if ssh else "FTPS 指纹")
            pin_box.configure(textvariable=self.v["pin" if ssh else "tls_sha256"],
                              state="disabled" if proto=="ftp" else "normal")
        for key in ("protocol","host","port"):
            self.v[key].trace_add("write",endpoint_changed)
        self.default_local = documents_folder() / APP_NAME
        ttk.Label(form,text="本地目录").grid(row=6,column=0,sticky="w",pady=3)
        local_row = ttk.Frame(form,padding=0)
        local_row.grid(row=6,column=1,columnspan=3,sticky="ew",padx=5,pady=3)
        local_row.columnconfigure(0,weight=1)
        self.v["local"] = tk.StringVar()
        ttk.Entry(local_row,textvariable=self.v["local"]).grid(row=0,column=0,sticky="ew")
        ttk.Button(local_row,text="选择目录…",command=self.browse).grid(row=0,column=1,padx=6)
        self.open_button = ttk.Button(local_row,text="打开目录",command=self.open_local)
        self.open_button.grid(row=0,column=2)
        access = ttk.Frame(form)
        access.grid(row=7,column=0,columnspan=4,sticky="w",pady=5)
        ttk.Label(access,text="额外权限",style="Title.TLabel").pack(side="left",padx=(0,8))
        self.permission_icons = permission_style(root, style)
        self.permission_boxes = {}
        for k,label in [("download","下载到本地"),("write","上传、新建、移动和改名"),("delete","删除文件或空目录")]:
            var = self.v[k] = tk.BooleanVar()
            box = self.permission_boxes[k] = ttk.Checkbutton(
                access, text=" "+label, variable=var, style="Permission.TCheckbutton")
            box.pack(side="left",padx=4)
        ttk.Label(form,text="勾选或取消权限后，点击「保存并接入 Agent」，下次调用即生效。「测试连接」不会保存。\n"
                 "新站点默认允许下载和写入，删除需单独开启。密码由系统保管，留空沿用已存密码。\n"
                 "ftps 为显式 TLS，ftps-implicit 为隐式 TLS。普通 ftp 会明文传输。\n"
                 "FTPS 指纹可留空，自签名证书请点「测试连接」核对。SFTP 使用主机指纹或 known_hosts。",
                 style="Note.TLabel",justify="left").grid(row=8,column=0,columnspan=4,sticky="w",pady=5)
        bar = ttk.Frame(form)
        bar.grid(row=9,column=0,columnspan=4,sticky="ew",pady=(5,0))
        self.v["exclude_patterns"] = tk.StringVar()
        ttk.Button(bar,text="敏感名称过滤…",command=self.edit_excludes).pack(side="left")
        self.save_button = ttk.Button(bar,text="保存并接入 Agent",style="Save.TButton",command=self.persist)
        self.save_button.pack(side="right")
        self.test_button = ttk.Button(bar,text="测试连接",command=self.test)
        self.test_button.pack(side="right",padx=6)
        page = ttk.Frame(tabs,padding=9)
        tabs.add(page,text="  2   接入 Agent  ")
        self.build_agent_page(page)
        self.index_panel=IndexPanel(self)
        self.root.bind("<Destroy>",lambda event: self.index_panel.stop.set() if event.widget==root else None,add="+")
        for var in self.v.values():
            var.trace_add("write",self.changed)
        for key in ("pick","name",*LOGIN_FIELDS):
            self.v[key].trace_add("write",self.mask_password)
        self.reset()
        if self.pick["values"]:
            self.pick.current(0)
            self.select()

    def build_agent_page(self,page):
        switch = ttk.Frame(page,padding=0)
        switch.pack(fill="x",pady=(0,5))
        self.modes = []
        for i,title in enumerate(("在 Agent 中填写","手动配置文件")):
            switch.columnconfigure(i,weight=1,uniform="mode")
            button = ttk.Button(switch,text=title,command=lambda i=i:self.show_mode(i))
            button.grid(row=0,column=i,sticky="ew",padx=2)
            self.modes.append(button)
        content = ttk.Frame(page,padding=0)
        content.pack(fill="both",expand=True)
        content.columnconfigure(0,weight=1)
        content.rowconfigure(0,weight=1)
        fields,manual = self.panels = [ttk.Frame(content,padding=0) for _ in range(2)]
        for panel in self.panels:
            panel.grid(row=0,column=0,sticky="nsew")
        self.build_fields(fields)
        self.build_manual(manual)
        ttk.Separator(page).pack(fill="x",pady=(7,3))
        ttk.Label(page,text=f"在 Agent 内启用服务并刷新 MCP，试着问「请列出 {APP_NAME} 的站点」。",
                  style="Note.TLabel").pack(anchor="w")
        self.show_mode(0)

    def show_mode(self,index):
        for i,button in enumerate(self.modes):
            button.configure(style="Save.TButton" if i==index else "TButton")
        self.panels[index].tkraise()
        # Keep the background panel out of the keyboard focus order.
        self.panels[1-index].grid_remove()
        self.panels[index].grid()

    def build_fields(self,page):
        command,args = launch_spec()
        ttk.Label(page,text="在 Agent 的 MCP 设置里选择「添加服务器」，按下表填写。",
                  style="Title.TLabel").pack(anchor="w",pady=(2,4))
        table = ttk.Frame(page,padding=0)
        table.pack(fill="x")
        table.columnconfigure(1,weight=1)
        self.field_buttons = {}
        def row(i,label,value,action=None,payload=None):
            ttk.Label(table,text=label,style="Note.TLabel").grid(row=i,column=0,sticky="w",padx=(0,12),pady=2)
            if i==2:
                self.path_box = box = tk.Text(table,wrap="char",height=3,width=36,relief="flat",
                    padx=7,pady=4,bg="#edf4f8",fg="#102942",font=("Consolas",10))
                box.insert("1.0",value)
                box.configure(state="disabled")
                box.grid(row=i,column=1,sticky="ew",pady=3)
            else:
                ttk.Label(table,text=value).grid(row=i,column=1,columnspan=1 if action else 2,sticky="w",pady=2)
            if action:
                self.field_buttons[action] = self.copy_button(table,action,payload or value)
                self.field_buttons[action].grid(row=i,column=2,sticky="e",padx=(8,0),pady=2)
        row(0,"名称  Name","team_ftp","复制名称")
        row(1,"类型  Transport","选择本地命令（stdio）")
        row(2,"命令  Command",command,"复制路径")
        hint = "  （单独一项，必填）" if len(args)==1 else "  （分两项添加）"
        row(3,"参数  Args","  ".join(args)+hint,"复制参数"," ".join(args))
        row(4,"环境变量  Env","留空，FTP 账号和密码只在「站点与权限」中填写")
        row(5,"工作目录  CWD","留空。若必填，复制程序所在目录","复制目录",str(Path(command).parent))
        line = ttk.Frame(page,padding=0)
        line.pack(fill="x",pady=(5,0))
        ttk.Label(line,text="如果只有一个命令行输入框，请粘贴完整命令。").pack(side="left")
        full = self.copy_button(line,"复制完整命令",snippet(FORMATS[3]))
        full.pack(side="right",padx=(6,0))
        self.field_buttons["复制完整命令"] = full
        tip = ("双击 EXE 打开设置。Agent 必须添加 --mcp 参数，保存后请重启 Agent。"
               if getattr(sys,"frozen",False) else "若只看到 URL，请先切换到 stdio。这里无需填写 FTP 服务器地址。")
        ttk.Label(page,text=tip,
                  style="Note.TLabel").pack(anchor="w",pady=(3,0))

    def copy_button(self,parent,title,value):
        def copy_value():
            self.root.clipboard_clear()
            self.root.clipboard_append(value)
            if button.timer:
                button.after_cancel(button.timer)
            button.configure(text="已复制")
            def restore():
                button.timer = None
                button.configure(text=title)
            button.timer = button.after(1500,restore)
        button = ttk.Button(parent,text=title,command=copy_value,width=12 if len(title)>4 else 9,
                            style="Save.TButton" if title=="复制路径" else "TButton")
        button.timer = None
        return button

    def build_manual(self,page):
        line = ttk.Frame(page)
        line.pack(fill="x")
        fmt = self.fmt = ttk.Combobox(line,state="readonly",values=FORMATS,width=22)
        fmt.set(DEFAULT_FORMAT)
        fmt.pack(side="left")
        fmt.bind("<<ComboboxSelected>>",self.refresh)
        ttk.Button(line,text="复制配置",style="Save.TButton",command=self.copy).pack(side="right")
        code = ttk.Frame(page,padding=0)
        code.pack(fill="both",expand=True,pady=7)
        self.box = tk.Text(code,wrap="char",height=10,width=52,padx=12,pady=10,bg="#102942",
                           fg="#c8f3e4",relief="flat",font=("Consolas",10))
        scroll = ttk.Scrollbar(code,command=self.box.yview)
        scroll.pack(side="right",fill="y")
        self.box.configure(yscrollcommand=scroll.set)
        self.box.pack(fill="both",expand=True)
        self.tip = tk.StringVar()
        ttk.Label(page,textvariable=self.tip,wraplength=520,justify="left").pack(anchor="w")
        self.refresh()

    def refresh(self,event=None):
        self.box.configure(state="normal")
        self.box.delete("1.0","end")
        self.box.insert("1.0",snippet(self.fmt.get()))
        self.box.configure(state="disabled")
        self.tip.set(["合并到用户目录的 .codex/config.toml。已有 team_ftp 时更新原段落。",
                      "新配置直接粘贴。已有 mcpServers 时只合并 team_ftp，保留其他服务。",
                      "在 VS Code 的 mcp.json 中添加配置。已有 servers 时只合并 team_ftp。",
                      "适用于单个命令行输入框。分栏填写请切换到「在 Agent 中填写」。"][self.fmt.current()])

    def copy(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(snippet(self.fmt.get()))
        self.tip.set("已复制。"+self.tip.get().removeprefix("已复制。"))

    def show_status(self,text,tone="idle"):
        fg,bg = {"idle":("#475e73","#eff4f8"),"checking":("#185e99","#eaf3ff"),
                 "ok":("#056557","#e2f5ec"),"error":("#a33423","#fff0eb")}[tone]
        alias = self.v["name"].get().strip()
        if len(alias)>16:
            alias = alias[:15]+"…"
        self.status.set("●  "+(alias+"   ·   " if alias else "")+text)
        self.banner.configure(bg=bg)
        self.indicator.configure(fg=fg,bg=bg)
        self.recheck.configure(state="disabled" if not alias or tone=="checking" else "normal")

    def changed(self,*_):
        self.revision += 1
        self.test_button.configure(state="normal")
        self.save_button.configure(state="normal")
        self.show_status("未保存   ·   待测试")

    def edit_excludes(self):
        win = tk.Toplevel(self.root)
        win.title("敏感名称过滤")
        win.transient(self.root)
        panel = ttk.Frame(win,padding=14)
        panel.pack(fill="both",expand=True)
        ttk.Label(panel,text="每行一个文件或目录名，可用 * 和 ?，忽略大小写。目录命中时排除整个子树。\n"
                  "影响列举、索引、读取和传输等操作。清空后仍会保护 .env、私钥等内置名称。\n"
                  "修改后请保存站点。新规则使用独立索引，首次查询需要扫描。").pack(anchor="w")
        editor = tk.Text(panel,width=62,height=10)
        editor.pack(fill="both",expand=True,pady=8)
        def show(patterns):
            editor.delete("1.0","end")
            editor.insert("1.0","\n".join(patterns))
        show(self.v["exclude_patterns"].get().split(";"))
        def apply():
            rules = [p.strip() for p in editor.get("1.0","end").splitlines() if p.strip()]
            if len(rules)>40 or any(len(p)>128 or any(c in p for c in "/\\;\t") for p in rules):
                messagebox.showerror("规则无效","最多 40 条，每条最多 128 字，不能包含路径分隔符、制表符或分号。",parent=win)
                return
            self.v["exclude_patterns"].set(";".join(rules))
            win.destroy()
        ttk.Button(panel,text="恢复默认",command=lambda:show(DEFAULT_EXCLUDES)).pack(side="left")
        ttk.Button(panel,text="确定",style="Save.TButton",command=apply).pack(side="right")
        ttk.Button(panel,text="取消",command=win.destroy).pack(side="right",padx=6)
        win.grab_set()

    def saved_login(self):
        site = self.saved_site
        return (site is not None and (site.secret_id or site.password_env)
                and self.pick.get() == self.v["name"].get()
                and all(self.v[k].get()==str(getattr(site,k)) for k in LOGIN_FIELDS))

    def edit_password(self,*_):
        # Clicking an existing credential starts a replacement, never appends to it.
        if self.password_preview.get():
            self.password_preview.set("")
            self.password_entry.configure(textvariable=self.v["pw"],show="*",state="normal")
            self.password_button.configure(text="显示",state="normal")

    def mask_password(self,*_):
        saved = not self.v["pw"].get() and self.saved_login()
        preview = saved and not self.password_entry.instate(["focus"])
        self.password_preview.set("********" if preview else "")
        self.password_entry.configure(
            textvariable=self.password_preview if preview else self.v["pw"],
            show="*", state="readonly" if preview else "normal")
        self.password_button.configure(text="显示",
            state="disabled" if preview and self.saved_site.password_env else "normal")

    def toggle_password(self):
        if not self.password_entry.cget("show"):
            self.mask_password()
            return
        if not self.v["pw"].get() and self.saved_login():
            # Never reveal arbitrary environment variables from a hand-edited config.
            if self.saved_site.password_env:
                return
            try:
                value = password(self.saved_site)
            except Exception:
                self.mask_password()
                messagebox.showerror("无法显示密码","无法读取已保存的密码，请重新输入。",parent=self.root)
                return
            self.password_button.focus_set()
            self.password_preview.set(value)
            self.password_entry.configure(textvariable=self.password_preview,state="readonly")
        self.password_entry.configure(show="")
        self.password_button.configure(text="隐藏")

    def reset(self):
        self.saved_site = None
        self.mask_password()
        self.pick["values"] = list(sites())
        for k,v in self.v.items():
            v.set(False if isinstance(v,tk.BooleanVar) else "")
        for k,v in dict(root="/",protocol="ftps",port=21,encoding="utf-8",local=str(self.default_local),
                        download=True,write=True).items():
            self.v[k].set(v)
        self.v["exclude_patterns"].set(";".join(DEFAULT_EXCLUDES))
        self.show_status("新站点   ·   待测试")

    def select(self):
        name = self.pick.get()
        s = sites()[name]
        self.saved_site = None
        self.v["name"].set(name)
        self.v["pw"].set("")
        for k,value in s.model_dump().items():
            if k in self.v:
                self.v[k].set(";".join(value) if k=="exclude_patterns" else value)
        if not s.local:
            self.v["local"].set(str(self.default_local))
        self.saved_site = s
        self.mask_password()
        last = self.results.get(name)
        if last and last[0]==s:
            self.show_status(last[1],last[2])
        else:
            self.show_status("已保存   ·   待测试")

    def browse(self):
        current = Path(self.v["local"].get().strip())
        start = current if current.is_absolute() and current.is_dir() else self.default_local.parent
        path = filedialog.askdirectory(parent=self.root,initialdir=str(start),mustexist=True)
        if path:
            self.v["local"].set(path)

    def local_folder(self, value, *, create=False):
        path = Path(value)
        if not path.is_absolute():
            raise ValueError("请先选择本地传输目录。")
        if path == self.default_local:
            if path.resolve() != path.parent.resolve() / path.name:
                raise ValueError("默认目录指向其他位置，请重新选择专用传输目录。")
            if not path.exists():
                if not create:
                    return path
                path.mkdir(parents=True, exist_ok=True)
        if not path.is_dir() or path.resolve().parent == path.resolve():
            raise ValueError("请选择已存在的专用文件夹，不能使用磁盘根目录。")
        return path

    def open_local(self):
        try:
            path = self.local_folder(self.v["local"].get().strip(), create=True)
            open_folder(path)
        except (ValueError, OSError, RuntimeError) as exc:
            messagebox.showerror("无法打开目录", str(exc), parent=self.root)

    def edit_terms(self):
        from . import config, terms
        win = tk.Toplevel(self.root)
        win.title("术语映射 · 本机检索")
        win.transient(self.root)
        panel = ttk.Frame(win, padding=20)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text="用代号、全称或别名查找原件", style="Title.TLabel").pack(anchor="w")
        status = tk.StringVar()
        ttk.Label(panel, textvariable=status, wraplength=440).pack(anchor="w", pady=10)
        ttk.Label(panel, text=(
            "导入 Excel 的活动工作表，使用「映射词」「名词1」和可选的「名词2」。"
            "不会保存简介，也不会同步到 RAG。请使用公司认可的版本。\n\n"
            "对当前 Windows 用户的所有站点生效。普通检索会匹配同组写法，"
            "Agent 可以看到实际文件名和路径。精确查找、通配符和文件操作不替换路径。"),
            style="Note.TLabel", wraplength=440, justify="left").pack(anchor="w")
        buttons = ttk.Frame(panel)
        buttons.pack(fill="x", pady=(18, 0))
        target = config.HOME / terms.FILE

        def refresh():
            try:
                current = terms.load()
                status.set("已启用 · " + current.summary if current else "未导入，当前按原词检索")
            except ValueError:
                status.set("映射表不可用，请重新导入或清除。")
            clear.configure(state="normal" if target.exists() else "disabled")

        def choose():
            path = filedialog.askopenfilename(title="选择专有名词映射表", parent=win,
                                              filetypes=[("Excel 工作簿", "*.xlsx")])
            if not path:
                return
            try:
                table = terms.read_excel(path)
                if messagebox.askyesno("确认导入", f"检测到 {table.summary}。\n"
                        "确认将这份对照表保存在本机并替换现有映射？", parent=win):
                    terms.save(table)
                    refresh()
                    self.show_status("已导入术语映射，下次搜索生效。")
            except terms.InvalidMap as exc:
                messagebox.showerror("未导入", str(exc), parent=win)
            except OSError:
                messagebox.showerror("未导入", "无法保存，请检查配置目录权限。", parent=win)

        def remove():
            if messagebox.askyesno("清除映射", "仅清除当前用户的本机映射，保留 Excel 原表、站点和索引。继续？",
                                   parent=win, default="no"):
                try:
                    target.unlink(missing_ok=True)
                    refresh()
                except OSError:
                    messagebox.showerror("无法清除", "请检查配置目录权限。", parent=win)

        ttk.Button(buttons, text="导入 Excel…", command=choose, style="Save.TButton").pack(side="left")
        clear = ttk.Button(buttons, text="清除映射", command=remove)
        clear.pack(side="left", padx=8)
        ttk.Button(buttons, text="关闭", command=win.destroy).pack(side="right")
        refresh()
        win.grab_set()

    def load_xml(self):
        path = filedialog.askopenfilename(title="选择 FileZilla 导出的 XML 或 sitemanager.xml",
            initialdir=str(Path(os.getenv("APPDATA") or Path.home()/".config")/"FileZilla"),
            filetypes=[("FileZilla XML","*.xml")])
        if not path:
            return
        try:
            rows = filezilla(path)
            if not rows:
                raise ValueError("未找到支持的站点")
        except Exception as exc:
            return messagebox.showerror("无法导入",str(exc))
        win = tk.Toplevel(self.root)
        win.title("选择一个站点 · 密码不会导入")
        box = tk.Listbox(win,width=58,height=12)
        box.pack(padx=12,pady=10)
        for name,data in rows:
            box.insert("end",f'{name}    {data["protocol"]}    {data["host"]}')
        box.selection_set(0)
        def use():
            if not box.curselection():
                return
            name,data = rows[box.curselection()[0]]
            self.tabs.select(0)
            self.reset()
            self.v["name"].set(name)
            for k,value in data.items():
                self.v[k].set(value)
            self.show_status("请核对协议、根目录并填写密码")
            win.destroy()
        ttk.Button(win,text="填入连接信息",command=use).pack(pady=8)
        win.grab_set()

    def matches_saved(self,alias,site):
        fields=site.model_dump()
        fields["exclude_patterns"]=";".join(site.exclude_patterns)
        # A suggested folder on an older site is not yet an enabled upload source.
        if not site.local:
            fields["local"] = str(self.default_local)
        return self.v["name"].get()==alias and not self.v["pw"].get() and all(
            str(self.v[k].get())==str(value) for k,value in fields.items() if k in self.v)

    def details(self):
        v = {k:x.get() for k,x in self.v.items()}
        alias, selected, pw = v.pop("name").strip(), v.pop("pick"), v.pop("pw")
        if not alias or len(alias)>80 or not alias.isprintable():
            raise ValueError("请填写站点别名（最多 80 字符）")
        if selected and selected != alias:
            raise ValueError("如需使用其他别名，请新建站点")
        old = sites().get(alias)
        if old and not selected:
            raise ValueError("别名已被使用，请选择原站点或换一个别名")
        v["exclude_patterns"] = tuple(filter(None,v["exclude_patterns"].split(";")))
        s = Site(**v)
        if s.local:
            self.local_folder(s.local)
        if pw and any(c in pw for c in "\r\n\0"):
            raise ValueError("密码包含无效字符")
        if not pw:
            if not old or any(getattr(s,k)!=getattr(old,k) for k in LOGIN_FIELDS):
                raise ValueError("新站点或连接信息变化后请填写密码")
            s.secret_id,s.password_env = old.secret_id,old.password_env
        if s.protocol == "ftp" and not messagebox.askyesno("明文 FTP","账号、密码和文件均会以明文传输。仍要继续吗？"):
            return None
        return alias,s,pw,old

    def test(self):
        self.mask_password()
        try:
            data = self.details()
            if not data:
                return
            alias,s,pw,old = data
        except Exception as e:
            self.tabs.select(0)
            return messagebox.showerror("检查站点",str(e))
        if old and not old.local and s.local == str(self.default_local) and not s.download:
            s.local = ""
        self.probe(alias,s,pw,saved=(not pw and old==s))

    def probe(self,alias,s,pw="",*,saved):
        # Keep only reports for the exact saved configuration. The form revision
        # also invalidates in-flight results if a user changes a field and reverts.
        revision = self.revision
        prefix = "已保存" if saved else "未保存"
        if saved:
            self.results.pop(alias,None)
        q = Queue()
        def worker():
            secret = pw
            try:
                secret = pw or password(s)
                with connect(s,secret) as store:
                    store.list(s.root)
                q.put(None)
            except ssl.SSLCertVerificationError as e:
                if not s.tls_sha256 and s.protocol in ("ftps","ftps-implicit") and e.verify_code in (18,19,20,21,62,64):
                    try:
                        q.put(inspect_certificate(s))
                    except Exception as reason:
                        q.put("无法验证 FTPS 证书。\n"+str(reason))
                else:
                    q.put("FTPS 证书验证失败，请检查证书有效期和系统时间。\n"+e.verify_message)
            except Exception as e:
                msg = str(e) or type(e).__name__
                q.put(msg.replace(secret,"***") if secret else msg)

        def finish(result,tone):
            self.mask_password()
            stamp = datetime.now().strftime("%H:%M:%S")
            text = f"{prefix}   ·   {result}   ·   {stamp}"
            if saved:
                self.results[alias] = (s,text,tone)
            self.show_status(text,tone)

        def check():
            if revision != self.revision:
                return
            if self.in_tray:
                # Never present a credential or certificate dialog over another app.
                self.pending_check = check
                return
            if q.empty():
                self.root.after(150,check)
                return
            err = q.get()
            self.test_button.configure(state="normal")
            self.save_button.configure(state="normal")
            if isinstance(err,tuple):
                digest,expiry = err
                lines = "\n".join(":".join(digest[i:i+2] for i in range(n,n+16,2)) for n in range(0,64,16))
                self.show_status(prefix+"   ·   等待核对 FTPS 证书","checking")
                action = "保存此指纹并重试" if saved else "使用此证书重新测试"
                ok = messagebox.askyesno("请核对 FTPS 服务器证书",
                    f"系统未能验证 {s.host}:{s.port} 的证书。\n"
                    f"证书有效期至 {expiry}（UTC）。\n\nSHA-256 指纹\n{lines}\n\n"
                    "请逐位对照管理员提供的指纹，或 FileZilla 中此前已核实的同一站点证书。\n"
                    f"如无法核实，请选「否」。\n\n指纹完全一致，{action}吗？",
                    default=messagebox.NO,icon=messagebox.WARNING,parent=self.root)
                if revision != self.revision:
                    return
                if not ok:
                    finish("未连接，证书未确认","error")
                    return
                if saved:
                    try:
                        records = sites()
                        if records.get(alias)!=s:
                            raise ValueError("站点已被修改，请重新选择站点")
                        records[alias] = s.model_copy(update={"tls_sha256":digest})
                        save(records)
                    except Exception as exc:
                        self.show_status("指纹保存失败，请重新选择站点","error")
                        messagebox.showerror("指纹保存失败",str(exc))
                        return
                    self.saved_site = records[alias]
                    self.v["tls_sha256"].set(digest)
                    self.probe(alias,records[alias],saved=True)
                else:
                    self.v["tls_sha256"].set(digest)
                    self.test()
                return
            if err:
                finish("连接测试失败","error")
                self.tabs.select(0)
                note = "站点配置已保存。请检查连接信息和根目录权限。\n\n" if saved else ""
                messagebox.showerror("连接测试失败",note+err)
            else:
                finish("连接成功，根目录可访问","ok")
        self.show_status(prefix+"   ·   正在测试连接…","checking")
        self.test_button.configure(state="disabled")
        self.save_button.configure(state="disabled")
        threading.Thread(target=worker,daemon=True).start()
        self.root.after(150,check)

    def forget(self,old):
        if old and old.secret_id:
            try:
                vault().delete_password(VAULT+"."+old.secret_id,old.user)
            except Exception:
                messagebox.showwarning("凭据清理","旧凭据未清理，请在系统凭据库中查找 "+VAULT+"."+old.secret_id)

    def persist(self):
        self.mask_password()
        try:
            data = self.details()
            if not data:
                return
            alias,s,pw,old = data
            if s.local:
                self.local_folder(s.local, create=True)
            all_sites = sites()
            if pw:
                s.secret_id = uuid.uuid4().hex
                vault().set_password(VAULT+"."+s.secret_id,s.user,pw)
            all_sites[alias] = s
            try:
                save(all_sites)
            except Exception:
                if pw:
                    self.forget(s)
                raise
            if pw:
                self.forget(old)
            self.reset()
            self.pick.set(alias)
            self.select()
            self.tabs.select(1)
            self.probe(alias,s,saved=True)
        except Exception as e:
            messagebox.showerror("保存失败",str(e))

    def remove(self):
        alias = self.pick.get()
        if alias and messagebox.askyesno("移除站点",f"移除本机配置和对应凭据？\n{alias}\n远程文件不受影响。"):
            data = sites()
            old = data.pop(alias)
            save(data)
            self.results.pop(alias,None)
            self.forget(old)
            self.reset()


def main():
    root = tk.Tk()
    if "--self-test" in sys.argv:
        root.withdraw()
        app = App(root)
        root.update_idletasks()
        app.reset()
        assert app.password_entry.cget("show") == "*"
        assert [app.v[key].get() for key in ("download","write","delete")] == [True,True,False]
        assert all(box.cget("style")=="Permission.TCheckbutton"
                   for box in (app.index_panel.miss,app.index_panel.auto))
        assert app.path_box.get("1.0","end-1c") == launch_spec()[0]
        if getattr(sys,"frozen",False):
            assert launch_spec()==(sys.executable,["--mcp"])
            config = json.loads(snippet(DEFAULT_FORMAT))["mcpServers"]["team_ftp"]
            assert config=={"command":sys.executable,"args":["--mcp"]}
        app.show_mode(1)
        for i in range(len(FORMATS)):
            app.fmt.current(i)
            app.refresh()
            assert app.box.get("1.0","end-1c") == snippet(FORMATS[i])
        app.show_mode(0)
        if sys.platform == "win32":
            vault()
        root.destroy()
        return
    tray = None
    try:
        app = App(root)
        if sys.platform == "win32":
            from .tray import SettingsTray
            tray = SettingsTray(app)
            if not tray.start():
                root.destroy()
                return
        root.mainloop()
    except Exception as e:
        messagebox.showerror("启动失败",str(e))
        raise
    finally:
        if tray:
            tray.close()


if __name__ == "__main__":
    main()
