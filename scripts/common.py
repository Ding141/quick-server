"""Private files and bounded, verified HTTP; no third-party Python dependencies."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request


class SafeError(RuntimeError):
    """Only fixed, non-sensitive messages may cross the CLI boundary."""


class HttpDownloadError(SafeError):
    def __init__(self, status):
        self.status = status
        super().__init__('HTTPS request returned HTTP ' + str(status))


def private_dir(path):
    path = Path(path)
    if path.is_symlink():
        raise SafeError("Refusing a symlink in managed storage")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)
    return path


def backup(path):
    path = Path(path)
    if path.is_symlink():
        raise SafeError("Refusing to overwrite a symlink")
    if path.exists():
        target = path.with_name(path.name + '.bak.' + str(time.time_ns()))
        shutil.copyfile(str(path), str(target))
        target.chmod(0o600)
        return target


def atomic_write(path, data, mode=0o600, keep_backup=False):
    path = Path(path)
    if path.is_symlink():
        raise SafeError("Refusing to overwrite a symlink")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if isinstance(data, str):
        data = data.encode('utf-8')
    if path.exists() and path.read_bytes() == data:
        path.chmod(mode)
        return
    if keep_backup:
        backup(path)
    fd, name = tempfile.mkstemp(prefix='.' + path.name, dir=str(path.parent))
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(name, mode)
        os.replace(name, str(path))
    finally:
        if os.path.exists(name):
            os.unlink(name)


def save_json(path, value, **kwargs):
    atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2) + '\n', **kwargs)


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return default


def digest(data):
    return hashlib.sha256(data).hexdigest()


class HTTPSRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme != 'https':
            raise SafeError("HTTPS redirect downgrade refused")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class ExplicitProxy(urllib.request.ProxyHandler):
    """An explicit proxy test must not be silently bypassed by inherited NO_PROXY."""
    def proxy_open(self, req, proxy, type):
        parts = urllib.parse.urlsplit(proxy)
        if parts.scheme != 'http' or parts.hostname not in ('localhost', '127.0.0.1'):
            raise SafeError('Only an explicit localhost HTTP proxy is supported')
        if parts.username:
            import base64
            token = '%s:%s' % (urllib.parse.unquote(parts.username), urllib.parse.unquote(parts.password or ''))
            req.add_header('Proxy-Authorization', 'Basic ' + base64.b64encode(token.encode()).decode())
        original_type = req.type
        req.set_proxy(parts.hostname + ':' + str(parts.port or 80), 'http')
        if original_type == type or original_type == 'https':
            return None
        return self.parent.open(req, timeout=req.timeout)


def fetch(url, proxy=None, limit=32 * 1024 * 1024, timeout=20, headers=None):
    """Never expose URLs/exceptions; explicit direct or loopback proxy only."""
    if urllib.parse.urlsplit(url).scheme != 'https':
        raise SafeError("HTTPS is required")
    proxies = {'http': proxy, 'https': proxy} if proxy else {}
    opener = urllib.request.build_opener(ExplicitProxy(proxies), HTTPSRedirect())
    request = urllib.request.Request(url, headers=headers or {'User-Agent': 'quick-server/1'})
    start = time.monotonic()
    try:
        with opener.open(request, timeout=timeout) as response:
            data = bytearray()
            while True:
                chunk = response.read(min(65536, limit + 1 - len(data)))
                if not chunk:
                    return bytes(data)
                data.extend(chunk)
                if len(data) > limit:
                    raise SafeError("Download exceeds size limit")
                if time.monotonic() - start > timeout * 3:
                    raise SafeError("Download exceeded time budget")
    except urllib.error.HTTPError as exc:
        exc.close()
        raise HttpDownloadError(exc.code) from None
    except SafeError:
        raise
    except Exception:
        raise SafeError("HTTPS download failed (network, TLS or HTTP)") from None


def probe(url, timeout=6):
    """GET just the first bytes, checking TLS/status without a full package download."""
    start = time.monotonic()
    try:
        if urllib.parse.urlsplit(url).scheme != 'https':
            return None
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), HTTPSRedirect())
        req = urllib.request.Request(url, headers={'User-Agent': 'quick-server/1'})
        with opener.open(req, timeout=timeout) as response:
            response.read(256)
        return round(time.monotonic() - start, 3)
    except Exception:
        return None


def free_ports(starts=(7890, 9090)):
    sockets, result = [], []
    try:
        for start in starts:
            for port in range(start, min(start + 1000, 65536)):
                sock = socket.socket()
                try:
                    sock.bind(('127.0.0.1', port))
                except OSError:
                    sock.close()
                    continue
                sockets.append(sock)
                result.append(sock.getsockname()[1])
                break
            else:
                raise SafeError("No free localhost ports")
        return result
    finally:
        for sock in sockets:
            sock.close()


@contextlib.contextmanager
def file_lock(path, seconds=120):
    # Linux runtime only; imports stay local so pure-function tests work on Windows.
    import fcntl
    path = Path(path)
    if path.is_symlink():
        raise SafeError("Refusing symlink lock")
    with path.open('a') as stream:
        os.chmod(str(path), 0o600)
        deadline = time.monotonic() + seconds
        while True:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise SafeError("Another quick-server operation is still running")
                time.sleep(0.2)
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


def safe_name(value):
    # Preserve printable Unicode and make control characters visible on one line.
    return ''.join(ch if ch.isprintable() else ch.encode('unicode_escape').decode('ascii')
                   for ch in str(value))
