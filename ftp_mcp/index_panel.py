"""Local, per-saved-site index controls. All SQLite and FTP work runs off the Tk thread."""
from datetime import datetime
import ftplib
from queue import Empty,Queue
import sqlite3
import ssl
import threading
import tkinter as tk
from tkinter import messagebox,ttk

from . import config,maintenance,index_db


def friendly(exc):
    if isinstance(exc,ssl.SSLError):
        return "证书验证或 TLS 握手失败，请回到「站点与权限」测试连接。"
    if isinstance(exc,sqlite3.Error):
        return "本地索引不可用，请检查目录权限、磁盘空间或稍后再试。"
    if isinstance(exc,ftplib.Error):
        return "FTP 请求失败（"+str(exc)[:3]+"），请检查账号和目录权限。"
    if isinstance(exc,PermissionError):
        return "无法访问站点根目录或本地索引，请检查权限。"
    return "操作失败（"+type(exc).__name__+"），请检查配置并重新测试连接。"


def local_time(text):
    return datetime.fromisoformat(text).astimezone().strftime("%m-%d %H:%M:%S") if text else "—"


class IndexPanel(ttk.Frame):
    def __init__(self,app):
        super().__init__(app.tabs,padding=10)
        self.app=app
        self.busy=False
        self.stop=threading.Event()
        self.bound=None
        self.ttl=tk.StringVar(value="15")
        self.interval=tk.StringVar(value="60")
        self.schedule=tk.BooleanVar()
        self.on_miss=tk.BooleanVar(value=True)
        self.title=tk.StringVar(value="请选择已保存的站点")
        self.notice=tk.StringVar()
        self.summary=tk.StringVar()
        self.timing=tk.StringVar()
        self.detail=tk.StringVar()
        self.controls=[]
        line=ttk.Frame(self,padding=0)
        line.pack(fill="x")
        ttk.Label(line,textvariable=self.title,style="Title.TLabel").pack(side="left")
        self.reload=ttk.Button(line,text="查看状态",command=self.load)
        self.reload.pack(side="right")
        stats=tk.Frame(self,bg="#edf4f8",padx=9,pady=7)
        stats.pack(fill="x",pady=(5,7))
        for v in (self.summary,self.detail,self.timing):
            tk.Label(stats,textvariable=v,bg="#edf4f8",fg="#183047",anchor="w").pack(fill="x")
        settings=ttk.Frame(self,padding=0)
        settings.pack(fill="x")
        ttk.Label(settings,text="索引有效期").grid(row=0,column=0,sticky="w")
        self.expiry=ttk.Combobox(settings,textvariable=self.ttl,width=6,values=(1,5,10,15,30,60,120,360,720,1440))
        self.expiry.grid(row=0,column=1,padx=6,sticky="w")
        ttk.Label(settings,text="分钟，过期后下次查询更新").grid(row=0,column=2,sticky="w")
        self.save_button=ttk.Button(settings,text="保存策略",style="Save.TButton",command=self.save)
        self.save_button.grid(row=0,column=3,sticky="e")
        settings.columnconfigure(2,weight=1)
        self.miss=ttk.Checkbutton(settings,text=" 搜索无结果时补查一次，同一目录每分钟最多一次",
                                  variable=self.on_miss,style="Permission.TCheckbutton")
        self.miss.grid(row=1,column=0,columnspan=4,sticky="w",pady=4)
        self.auto=ttk.Checkbutton(settings,text=" 定时更新",variable=self.schedule,command=self.enable,
                                  style="Permission.TCheckbutton")
        self.auto.grid(row=2,column=0,sticky="w")
        self.period=ttk.Combobox(settings,textvariable=self.interval,width=6,values=(5,15,30,60,120,360,720,1440))
        self.period.grid(row=2,column=1,padx=6,sticky="w")
        ttk.Label(settings,text="分钟，仅在 MCP 服务运行时生效").grid(row=2,column=2,columnspan=2,sticky="w")
        self.controls.extend([self.expiry,self.save_button,self.miss,self.auto])
        ttk.Label(self,style="Note.TLabel",text="通过本 MCP 改动的目录会在下次查询时更新。索引只保存名称、路径等元数据。").pack(anchor="w",pady=(6,4))
        ttk.Separator(self).pack(fill="x",pady=6)
        actions=ttk.Frame(self,padding=0)
        actions.pack(fill="x")
        for key,text in [("refresh","立即刷新"),("resume","继续扫描"),("rebuild","重建索引"),("clear","清理索引")]:
            button=ttk.Button(actions,text=text,command=lambda k=key:self.start(k))
            button.pack(side="left",padx=(0,5))
            self.controls.append(button)
        self.cancel=ttk.Button(actions,text="停止",command=self.cancel_job)
        self.cancel.pack(side="right")
        ttk.Label(self,textvariable=self.notice,style="Title.TLabel",wraplength=560).pack(anchor="w",pady=6)
        app.tabs.add(self,text="  3   索引管理  ")
        app.tabs.bind("<<NotebookTabChanged>>",self.on_select,add="+")
        self.enable()

    def enable(self):
        active=bool(self.bound) and not self.busy
        for widget in self.controls:
            widget.configure(state="normal" if active else "disabled")
        self.reload.configure(state="disabled" if self.busy else "normal")
        self.period.configure(state="normal" if active and self.schedule.get() else "disabled")
        self.cancel.configure(state="normal" if self.busy and self.action in ("refresh","resume","rebuild") else "disabled")

    def on_select(self,event=None):
        if self.app.tabs.select()==str(self) and not self.busy:
            self.load()

    def load(self):
        if self.busy:
            return
        self.bound=None
        self.title.set("请选择已保存的站点")
        for v in (self.summary,self.detail,self.timing,self.notice):
            v.set("")
        alias=self.app.pick.get()
        try:
            site=config.sites().get(alias)
        except Exception:
            site=None
        if site is None or not self.app.matches_saved(alias,site):
            self.notice.set("请先到「站点与权限」选择站点，保存或撤回未保存的修改。")
            self.enable()
            return
        self.bound=(alias,site)
        self.title.set("当前站点   "+(alias if len(alias)<24 else alias[:23]+"…"))
        self.start("load")

    def display(self,info):
        state={"building":"待更新","missing":"尚未建立","partial":"部分可用","ready":"已就绪"}[info["state"]]
        self.summary.set(f'{state}     文件  {info["files"]:,}      目录  {info["directories"]:,}      待扫  {info["pending"]:,}')
        self.detail.set(f'最近扫描  {local_time(info["last_scan"])}      无法访问  {info["inaccessible"]}      跳过  {info["skipped"]}')
        last={"running":"更新中","building":"续扫中","partial":"部分可用","ready":"完成","failed":"失败"}.get(info["last_scheduled_result"],"—")
        self.timing.set(("下次计划  "+local_time(info["next_scheduled"])+"      定时任务  "+last)
                        if info["schedule_seconds"] else "定时更新已关闭")

    def save(self):
        try:
            ttl=int(self.ttl.get())
            interval=int(self.interval.get()) if self.schedule.get() else 0
            if not 1<=ttl<=1440 or self.schedule.get() and not 5<=interval<=1440:
                raise ValueError
        except ValueError:
            self.notice.set("请填写整数分钟。有效期 1–1440，定时更新间隔 5–1440。")
            return
        self.start("save",(ttl,self.on_miss.get(),interval))

    def cancel_job(self):
        self.stop.set()
        self.notice.set("正在停止，已完成的扫描会保留。")
        self.cancel.configure(state="disabled")

    def start(self,action,options=()):
        if self.busy or not self.bound:
            return
        alias,site=self.bound
        if action in ("clear","rebuild"):
            verb="清除本地索引并关闭定时更新" if action=="clear" else "清空旧索引并重新扫描整个站点"
            if not messagebox.askyesno("确认索引操作",f"{alias}\n{verb}？\n远程文件不受影响。",default=messagebox.NO,parent=self):
                return
        if action in ("refresh","resume","rebuild") or action=="save" and options[2]:
            if site.protocol=="ftp" and not messagebox.askyesno("明文 FTP","该站点会以明文传输账号和密码。继续吗？",
                                                               default=messagebox.NO,parent=self):
                return
        self.action=action
        self.busy=True
        self.stop.clear()
        self.enable()
        self.notice.set({"load":"正在读取本机索引…","save":"正在保存…","clear":"正在清理本机索引…"}.get(action,"正在扫描站点…"))
        q=Queue()
        def worker():
            try:
                if config.sites().get(alias)!=site:
                    q.put(("error","站点已变化，请重新选择。"))
                    return
                if action=="save":
                    index_db.configure(alias,site,*options)
                elif action=="clear":
                    index_db.clear_local(alias,site)
                elif action!="load":
                    maintenance.manual(alias,site,action,self.stop,lambda i:q.put(("step",i)))
                q.put(("done",maintenance.local_status(alias,site)))
            except Exception as exc:
                q.put(("error",friendly(exc)))
        def poll():
            while True:
                try:
                    what,data=q.get_nowait()
                except Empty:
                    self.after(100,poll)
                    return
                if what=="step":
                    self.display(data)
                    continue
                self.busy=False
                if what=="error":
                    self.notice.set(data)
                    if action=="load":
                        self.bound=None
                else:
                    self.display(data)
                    if action in ("load","save","clear"):
                        self.ttl.set(str(data["ttl_seconds"]//60))
                        self.on_miss.set(data["refresh_on_miss"])
                        self.schedule.set(bool(data["schedule_seconds"]))
                        self.interval.set(str(data["schedule_seconds"]//60 or 60))
                    self.notice.set({"load":"立即刷新会检查全站。继续扫描只处理待更新的目录。",
                                     "save":"已保存本机当前站点的策略。","clear":"本机索引已清理，定时更新已关闭。"}.get(
                        action,"已停止，可继续扫描。" if self.stop.is_set() else
                        "扫描结束，部分条目未能读取。" if data["state"]=="partial" else "扫描完成。"))
                self.enable()
                if self.app.pick.get()!=alias and self.app.tabs.select()==str(self):
                    self.load()
                return
        threading.Thread(target=worker,daemon=True,name="index-panel").start()
        self.after(100,poll)
