import json
import os
from pathlib import Path
import sys
import tomllib
import tkinter as tk
from unittest.mock import patch

import pytest
from ftp_mcp import setup


def test_form_and_config_use_the_same_executable(tmp_path, monkeypatch):
    folder = tmp_path / "安装 Team FTP"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(folder/"CC Team FTP.exe"))
    expected = str(folder/"ftp-mcp.exe")
    assert setup.launch_spec() == (expected, [])
    cmd = setup.snippet(setup.FORMATS[3])
    if os.name == "nt":
        assert cmd == f'"{expected}"'
    else:
        import shlex
        assert shlex.split(cmd) == [expected]
    codex, generic, vscode = [setup.snippet(fmt) for fmt in setup.FORMATS[:3]]
    for config in (tomllib.loads(codex)["mcp_servers"], json.loads(generic)["mcpServers"],
                   json.loads(vscode)["servers"]):
        assert config["team_ftp"]["command"] == expected
        assert config["team_ftp"]["args"] == []


def test_python_launch_spec(monkeypatch):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert setup.launch_spec() == (sys.executable, ["-m", "ftp_mcp.server"])


@pytest.mark.skipif(not os.environ.get("TEST_SETUP_GUI"),reason="requires Tk desktop")
@pytest.mark.parametrize("frozen",[True, False])
def test_setup_gui(tmp_path,monkeypatch,frozen):
    root = tk.Tk()
    root.withdraw()
    try:
        monkeypatch.setattr(sys, "frozen", frozen, raising=False)
        if frozen:
            folder = tmp_path / "包含空格的路径 Team FTP" / "TeamFTP"
            monkeypatch.setattr(sys, "executable", str(folder/"CC Team FTP.exe"))
        with patch.object(setup,"sites",return_value={}),patch.object(root,"clipboard_clear"),patch.object(root,"clipboard_append") as copied:
            app = setup.App(root)
            app.tabs.select(1)
            root.update_idletasks()
            print("requested size",root.winfo_reqwidth(),root.winfo_reqheight())
            command, args = setup.launch_spec()
            assert app.panels[0].winfo_manager()=="grid" and not app.panels[1].winfo_manager()
            assert app.path_box.get("1.0","end-1c")==command
            fields = {"复制名称":"team_ftp","复制路径":command,"复制目录":str(Path(command).parent),
                      "复制完整命令":setup.snippet(setup.FORMATS[3])}
            if args:
                fields["复制参数"]=" ".join(args)
            assert set(app.field_buttons)==set(fields)
            for title,value in fields.items():
                app.field_buttons[title].invoke()
                copied.assert_called_with(value)
            app.modes[1].invoke()
            root.update_idletasks()
            assert not app.panels[0].winfo_manager() and app.panels[1].winfo_manager()=="grid"
            assert app.fmt.get() == "通用 · JSON"
            assert "mcpServers" in app.tip.get()
            initial = app.box.get("1.0","end-1c")
            assert json.loads(initial)["mcpServers"]["team_ftp"] == {"command": command, "args": args}
            app.copy()
            copied.assert_called_with(initial)
            for i,fmt in enumerate(setup.FORMATS):
                app.fmt.current(i)
                app.refresh()
                app.copy()
                copied.assert_called_with(setup.snippet(fmt))
                assert app.box.get("1.0","end-1c")==setup.snippet(fmt)
            app.modes[0].invoke()
            assert app.panels[0].winfo_manager()=="grid"
    finally:
        root.destroy()
