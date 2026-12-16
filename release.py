"""Run in the source folder with python release.py OUTPUT after PyInstaller."""
from pathlib import Path
from importlib import metadata
import sys
import hashlib
import zipfile

def notices():
    lines=["CC Team FTP MCP | Third-party packages and build dependencies",
           "Build environment inventory. Not every package listed is bundled."]
    for d in sorted(metadata.distributions(),key=lambda d:d.name.lower()):
        lines.extend(["\n"+"="*70, d.name+" "+d.version,
                      d.metadata.get("Home-page") or "https://pypi.org/project/"+d.name+"/"+d.version+"/"])
        for f in d.files or []:
            if ".dist-info/" in str(f) and f.name.lower().startswith(("license","copying","notice","authors")):
                lines.append(f.locate().read_text("utf-8",errors="replace"))
    py=Path(sys.base_prefix)
    for f in (py/"LICENSE.txt",py/"tcl"/"tcl8.6"/"license.terms",py/"tcl"/"tk8.6"/"license.terms"):
        if f.is_file():
            lines.extend([str(f.relative_to(py)),f.read_text("utf-8",errors="replace")])
    return "\n".join(lines)


def build(output):
    output.mkdir(exist_ok=True)
    dist=Path("dist/CC Team FTP")
    assert (dist/"CC Team FTP.exe").exists() and (dist/"ftp-mcp.exe").exists()
    quick=Path("快速上手.txt").read_text("utf-8-sig").replace("\n","\r\n").encode("utf-8-sig")
    (output/"快速上手.txt").write_bytes(quick)
    import tomllib
    version=tomllib.loads(Path("pyproject.toml").read_text("utf-8"))["project"]["version"]
    binary=output/f"CCTeamFTP-{version}-Windows-x64.zip"
    source=output/f"CCTeamFTP-{version}-Source.zip"
    with zipfile.ZipFile(binary,"w",zipfile.ZIP_DEFLATED) as z:
        for f in sorted(dist.rglob("*")):
            if f.is_file():
                z.write(f,"CC Team FTP/"+f.relative_to(dist).as_posix())
        z.writestr("CC Team FTP/快速上手.txt",quick)
        z.write("README.md","CC Team FTP/README.md")
        z.writestr("CC Team FTP/ThirdPartyNotices.txt",notices())
    with zipfile.ZipFile(source,"w",zipfile.ZIP_DEFLATED) as z:
        for name in ["pyproject.toml","launcher.py","team.spec","release.py","requirements-windows.lock",
                     "sites.example.json","README.md","快速上手.txt"]:
            z.write(name,"CC Team FTP-source/"+name)
        for folder in ["ftp_mcp","tests"]:
            for f in sorted(Path(folder).glob("*.py")):
                z.write(f,"CC Team FTP-source/"+f.as_posix())
    hashes=[]
    for f in [binary,source]:
        with zipfile.ZipFile(f) as z:
            assert z.testzip() is None
            assert not any(Path(x).name in ("sites.json","sitemanager.xml",".env","audit.log","key.pem") for x in z.namelist())
            print(f.name,f.stat().st_size,len(z.namelist()))
        hashes.append(hashlib.sha256(f.read_bytes()).hexdigest()+"  "+f.name)
    (output/"SHA256SUMS.txt").write_text("\n".join(hashes)+"\n","ascii")


if __name__ == "__main__":
    build(Path(sys.argv[1]))
