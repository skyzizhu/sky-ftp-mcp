import json
import os
from pathlib import Path
import re
import tempfile
from typing import Literal
from defusedxml import ElementTree
from pydantic import BaseModel, ConfigDict, Field, model_validator

HOME = Path(os.getenv("FTP_MCP_HOME") or Path(os.getenv("LOCALAPPDATA") or Path.home()/".config")/"TeamFTP")
FILE = HOME/"sites.json"
VAULT = "team-ftp-mcp"


def parts(path):
    if not isinstance(path, str) or len(path) > 4096:
        raise ValueError("路径无效")
    result = []
    for name in path.split("/"):
        if not name or name == ".":
            continue
        if (name == ".." or name.strip() != name or name.endswith(".")
                or re.search(r'[\x00-\x1f\x7f\\:*?"<>|]', name)
                or re.fullmatch(r"(?i)(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]|conin\$|conout\$)( *\..*)?", name)):
            raise ValueError("路径包含非法字符、保留名或上级目录")
        result.append(name)
    return result


class Site(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(ge=1, le=65535)
    protocol: Literal["ftps", "sftp", "ftp", "ftps-implicit"]
    user: str = Field(min_length=1)
    root: str = "/"
    local: str = ""
    encoding: Literal["utf-8", "gb18030"] = "utf-8"
    pin: str = Field(default="", pattern=r"^(SHA256:[A-Za-z0-9+/]{43})?$")
    tls_sha256: str = ""
    password_env: str = Field(default="", pattern=r"^([A-Za-z_][A-Za-z_0-9]*)?$")
    secret_id: str = Field(default="", pattern=r"^([0-9a-f]{32})?$")
    download: bool = False
    write: bool = False
    delete: bool = False

    @model_validator(mode="after")
    def check(self):
        self.tls_sha256 = re.sub(r"[\s:]", "", self.tls_sha256).upper()
        if self.tls_sha256:
            if self.protocol not in ("ftps","ftps-implicit") or not re.fullmatch("[0-9A-F]{64}",self.tls_sha256):
                raise ValueError("FTPS 证书指纹应为 64 位十六进制 SHA-256，可带冒号")
        if re.search(r'[\s/@\\\x00]', self.host) or re.search(r'[\r\n\x00]', self.user):
            raise ValueError("请填写主机名和用户名")
        if not self.root.startswith("/"):
            raise ValueError("远程根目录须以 / 开头")
        self.root = "/" + "/".join(parts(self.root))
        if self.local and not Path(self.local).is_absolute():
            raise ValueError("本地目录须为绝对路径")
        if self.download and not self.local:
            raise ValueError("请先设置本地目录")
        return self


def sites():
    if not FILE.is_file():
        return {}
    return {k: Site.model_validate(v) for k, v in json.loads(FILE.read_text("utf-8-sig")).items()}


def save(data):
    HOME.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile("w", encoding="utf8", dir=HOME, delete=False) as f:
        json.dump({k: v.model_dump() for k, v in data.items()}, f, ensure_ascii=False, indent=2)
    os.replace(f.name, FILE)


def vault():
    import sys
    if sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring
        backend = WinVaultKeyring()
        backend.persist = "local machine"
        return backend
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring
        return Keyring()
    from keyring.backends.SecretService import Keyring
    return Keyring()


def password(site):
    if site.password_env:
        value = os.environ.get(site.password_env)
    else:
        value = vault().get_password(VAULT+"."+site.secret_id, site.user) if site.secret_id else None
    if not value or any(c in value for c in "\r\n\0"):
        raise ValueError("缺少有效密码，请重新配置站点")
    return value


def filezilla(path):
    """Only import connection metadata. Never decode Pass or use local paths."""
    if Path(path).stat().st_size > 8_000_000:
        raise ValueError("站点文件过大")
    protocols = {"0":"ftps", "1":"sftp", "3":"ftps-implicit", "4":"ftps", "6":"ftp"}
    result = []
    for node in ElementTree.parse(path, forbid_dtd=True).iter("Server"):
        proto = protocols.get(node.findtext("Protocol"))
        host = node.findtext("Host", "").strip()
        if not proto or not host:
            continue
        name = node.findtext("Name") or host
        result.append((name, dict(host=host, user=node.findtext("User") or "",
                                  protocol=proto, port=node.findtext("Port") or "")))
    return result
