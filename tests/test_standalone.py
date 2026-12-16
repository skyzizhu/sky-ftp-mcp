"""Check the shipped one-file executable with redirected Windows pipes."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Timer

import pytest


@pytest.mark.skipif(not os.getenv("TEST_EXE"),reason="requires packaged application")
def test_standalone_pipes(tmp_path,request):
    exe = Path(os.environ["TEST_EXE"]).resolve(strict=True)
    # Use a short temp root, as the pytest case name can push extracted
    # jsonschema resource paths past the Windows path limit.
    extraction = tempfile.TemporaryDirectory(prefix="ft")
    request.addfinalizer(extraction.cleanup)
    env = dict(os.environ,FTP_MCP_HOME=str(tmp_path/"settings"),TEMP=extraction.name,TMP=extraction.name)
    flags = subprocess.CREATE_NO_WINDOW if os.name=="nt" else 0

    def run(option):
        result = subprocess.run([str(exe),option],cwd=tmp_path,env=env,creationflags=flags,
                                input=b"",capture_output=True,timeout=60)
        assert result.returncode==0 and b"Traceback" not in result.stderr, result.stderr
        return result.stdout.decode("utf8")

    assert "--mcp" in run("--guide")
    assert "Third-party packages" in run("--notices")
    messages = [
        {"jsonrpc":"2.0","id":1,"method":"initialize","params":{
            "protocolVersion":"2025-06-18","capabilities":{},
            "clientInfo":{"name":"pipe-test","version":"1"}}},
        {"jsonrpc":"2.0","method":"notifications/initialized"},
        {"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}},
    ]
    # Real clients wait for each reply before closing stdin. Sending EOF
    # immediately after tools/list can cancel a still-running request.
    replies = {}
    with subprocess.Popen([str(exe),"--mcp"],cwd=tmp_path,env=env,creationflags=flags,
                          stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as proc:
        timeout = Timer(60,proc.kill)
        timeout.start()
        try:
            for msg in messages:
                proc.stdin.write((json.dumps(msg)+"\n").encode("utf8"))
                proc.stdin.flush()
                if "id" in msg:
                    reply = json.loads(proc.stdout.readline())
                    replies[reply["id"]] = reply["result"]
            proc.stdin.close()
            assert proc.wait(timeout=30)==0
            errors = proc.stderr.read()
            assert b"Traceback" not in errors,errors
        finally:
            timeout.cancel()
    assert replies[1]["serverInfo"]["name"]=="CC Team FTP"
    assert len(replies[2]["tools"])==22
    assert not list(Path(extraction.name).glob("_MEI*"))
