import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import ftplib
import hashlib
import hmac
from cryptography import x509
from pathlib import Path
import re
import ssl
import stat

from .config import password

TIMEOUT = 25


def certificate_info(der):
    cert = x509.load_der_x509_certificate(der)
    if not cert.not_valid_before_utc <= datetime.now(timezone.utc) <= cert.not_valid_after_utc:
        raise ValueError("FTPS 证书已过期或尚未生效，请核对系统时间并联系管理员更新证书")
    return hashlib.sha256(der).hexdigest().upper(), cert.not_valid_after_utc.date().isoformat()


class PinnedTLS(ssl.SSLContext):
    """Verify the exact out-of-band leaf certificate on every FTP socket."""
    def wrap_socket(self, *args, **kwargs):
        channel = super().wrap_socket(*args, **kwargs)
        try:
            actual, _ = certificate_info(channel.getpeercert(binary_form=True))
            if not hmac.compare_digest(actual, self.expected):
                raise ValueError("FTPS 服务器证书与保存的指纹不符，已阻止连接。请联系管理员核实证书变更。")
            return channel
        except Exception:
            channel.close()
            raise


def tls_context(site):
    if not site.tls_sha256:
        return ssl.create_default_context()
    ctx = PinnedTLS(ssl.PROTOCOL_TLS_CLIENT)
    ctx.expected = site.tls_sha256
    # Exact certificate and validity are enforced inside wrap_socket before
    # returning either a control or data channel to ftplib.
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def inspect_certificate(site):
    """Read only the peer's public certificate. Never send USER/PASS."""
    if site.protocol not in ("ftps","ftps-implicit"):
        raise ValueError("仅支持 FTPS")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    cls = SecureFTP if site.protocol == "ftps" else ImplicitFTP
    ftp = cls(context=context, timeout=TIMEOUT, encoding=site.encoding)
    try:
        ftp.connect(site.host,site.port)
        if site.protocol == "ftps":
            ftp.auth()
        return certificate_info(ftp.sock.getpeercert(binary_form=True))
    finally:
        ftp.close()


class SecureFTP(ftplib.FTP_TLS):
    # Some servers require a resumed TLS session on the data socket.
    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            conn = self.context.wrap_socket(conn, server_hostname=self.host, session=self.sock.session)
        return conn, size


class ImplicitFTP(SecureFTP):
    @property
    def sock(self):
        return getattr(self, "_socket", None)

    @sock.setter
    def sock(self, sock):
        if sock is not None and not isinstance(sock, ssl.SSLSocket):
            sock = self.context.wrap_socket(sock, server_hostname=self.host)
        self._socket = sock


def entry(name, kind, size=None, modified=None):
    length = None
    if kind=="file" and size is not None:
        try:
            length = int(size)
        except (TypeError,ValueError):
            pass
        if length is not None and not 0<=length<2**63:
            length = None
    return dict(name=name,type=kind,size=length,modified=modified)


def parse_listing(line):
    match = re.match(r"^([dl-])\S+\s+\d+\s+\S+\s+\S+\s+(\d+)\s+\S+\s+\d+\s+\S+ (.+)$", line)
    if match:
        mode, size, name = match.groups()
        return entry(name.split(" -> ")[0] if mode == "l" else name,
                     {"-":"file", "d":"dir", "l":"other"}[mode], size)
    match = re.match(r"^\d\d-\d\d-\d{2,4}\s+\d+:\d+(?:AM|PM)\s+(<DIR>|\d+)\s+(.+)$", line, re.I)
    if match:
        size, name = match.groups()
        return entry(name, "file" if size.isdigit() else "dir", size)
    raise ValueError("无法识别 FTP LIST 格式，请启用 MLSD")


class FTPStore:
    def __init__(self, s, pw):
        cls = {"ftps": SecureFTP, "ftps-implicit": ImplicitFTP, "ftp": ftplib.FTP}[s.protocol]
        opts = {} if cls == ftplib.FTP else {"context": tls_context(s)}
        self.c = c = cls(timeout=TIMEOUT, encoding=s.encoding, **opts)
        try:
            c.connect(s.host, s.port)
            c.login(s.user, pw)
            if s.protocol != "ftp":
                c.prot_p()
        except Exception:
            c.close()
            raise

    def list(self, path):
        try:
            rows = []
            for name, meta in self.c.mlsd(path):
                kind = meta.get("type", "").lower()
                if kind in ("cdir", "pdir"):
                    continue
                rows.append(entry(name, kind if kind in ("file","dir") else "other",
                                  meta.get("size"), meta.get("modify")))
            return rows
        except ftplib.error_perm as e:
            if str(e)[:3] not in ("500","501","502","504"):
                raise
        lines = []
        self.c.retrlines("LIST "+path, lines.append)
        return [parse_listing(x) for x in lines if not re.fullmatch(r"total \d+", x)]

    def get(self, path, sink):
        self.c.retrbinary("RETR "+path, sink, 65536)

    def put(self, path, stream):
        self.c.storbinary("STOR "+path, stream, 65536)

    def mkdir(self, path):
        self.c.mkd(path)

    def remove(self, path, kind):
        (self.c.rmd if kind == "dir" else self.c.delete)(path)

    def rename(self, src, dst):
        self.c.rename(src, dst)

    def close(self):
        self.c.close()


class SSHStore:
    def __init__(self, s, pw):
        import paramiko
        class Verify(paramiko.MissingHostKeyPolicy):
            def missing_host_key(self, client, hostname, key):
                actual = "SHA256:" + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")
                if not s.pin or actual != s.pin:
                    raise ValueError("SFTP 主机指纹未验证，请向管理员核对后配置。实际指纹 "+actual)
        self.client = client = paramiko.SSHClient()
        if not s.pin:
            known = Path.home()/".ssh"/"known_hosts"
            if known.is_file():
                client.load_host_keys(str(known))
        client.set_missing_host_key_policy(Verify())
        try:
            client.connect(s.host, s.port, s.user, password=pw, look_for_keys=False, allow_agent=False,
                           timeout=TIMEOUT, banner_timeout=TIMEOUT, auth_timeout=TIMEOUT, channel_timeout=TIMEOUT)
            self.c = client.open_sftp()
            self.c.get_channel().settimeout(TIMEOUT)
            if self.c.normalize(s.root).rstrip("/") != s.root.rstrip("/"):
                raise ValueError("请使用 SFTP 真实根路径，不能设置符号链接")
        except Exception:
            client.close()
            raise

    def list(self, path):
        rows = []
        for a in self.c.listdir_attr(path):
            kind = "dir" if stat.S_ISDIR(a.st_mode) else "file" if stat.S_ISREG(a.st_mode) else "other"
            modified = datetime.fromtimestamp(a.st_mtime, timezone.utc).isoformat() if a.st_mtime is not None else None
            rows.append(entry(a.filename, kind, a.st_size, modified))
        return rows

    def get(self, path, sink):
        with self.c.open(path, "rb") as f:
            while chunk := f.read(65536):
                sink(chunk)

    def put(self, path, stream):
        with self.c.open(path, "wx") as f:
            while chunk := stream.read(65536):
                f.write(chunk)

    def mkdir(self, path):
        self.c.mkdir(path)

    def remove(self, path, kind):
        (self.c.rmdir if kind == "dir" else self.c.remove)(path)

    def rename(self, src, dst):
        self.c.rename(src, dst)

    def close(self):
        self.client.close()


@contextmanager
def connect(site, pw=None):
    pw = password(site) if pw is None else pw
    store = (SSHStore if site.protocol == "sftp" else FTPStore)(site, pw)
    try:
        yield store
    finally:
        store.close()
