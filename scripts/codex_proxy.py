"""Manage the Codex process environment independently of the login shell."""

import re

from common import SafeError, atomic_write


BEGIN = '# quick-server: Codex proxy'
END = '# quick-server: end Codex proxy'
PROXY_KEYS = ('http_proxy', 'https_proxy', 'all_proxy', 'no_proxy')
LEGACY_KEYS = tuple(variant for key in PROXY_KEYS for variant in (key.upper(), key))
BLOCK = re.compile(r'^' + re.escape(BEGIN) + r'\n.*?^' + re.escape(END) + r'(?:\n|$)', re.M | re.S)
LEGACY = re.compile(r'^# Quick Server local proxy for Codex\n' + ''.join(
    r'(?:' + key + r')=[^\n]+(?:\n|$)' for key in LEGACY_KEYS), re.M)
ASSIGNMENT = re.compile(r'^[ \t]*(?:export[ \t]+)?([A-Za-z_]\w*)[ \t]*=', re.M)


def configure(path, port, bypass=''):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise SafeError('Codex .env 路径不可用，请检查文件类型。')
    original = path.read_text(encoding='utf-8') if path.exists() else ''
    unmanaged = LEGACY.sub('', BLOCK.sub('', original))
    if BEGIN in unmanaged or END in unmanaged:
        raise SafeError('Codex .env 的 quick-server 配置块不完整，请检查后重试。')
    if port is None:
        if original != unmanaged:
            atomic_write(path, unmanaged)
        return 'off'
    if any(name.lower() in PROXY_KEYS for name in ASSIGNMENT.findall(unmanaged)):
        return 'custom'
    if not re.fullmatch(r'[A-Za-z0-9_.*,/:\[\]%-]+', bypass):
        raise SafeError('NO_PROXY 中含有 Codex .env 无法保存的字符。')
    base = '127.0.0.1:' + str(port)
    values = ('http://' + base, 'http://' + base, 'socks5h://' + base, bypass)
    assignments = ''.join(f'{name}={value}\n' for key, value in zip(PROXY_KEYS, values)
                          for name in (key.upper(), key))
    prefix = unmanaged if not unmanaged or unmanaged.endswith('\n') else unmanaged + '\n'
    atomic_write(path, prefix + BEGIN + '\n' + assignments + END + '\n')
    return 'configured'
