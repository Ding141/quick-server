#!/usr/bin/env python3
"""Probe direct routes; preserve existing settings and only manage owned changes."""
import concurrent.futures
import configparser
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse

from common import SafeError, atomic_write, digest, file_lock, private_dir, probe, read_json, save_json

PYPI = 'https://pypi.org/simple'
TUNA_PYPI = 'https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple'
USTC_PYPI = 'https://mirrors.ustc.edu.cn/pypi/simple'
ALIYUN_PYPI = 'https://mirrors.aliyun.com/pypi/simple'
NPM = 'https://registry.npmjs.org'
NPM_MIRROR = 'https://registry.npmmirror.com'
HF = 'https://huggingface.co'
HF_PUBLIC_MIRROR = 'https://hf-mirror.com'
PYPI_INDEXES = (PYPI, TUNA_PYPI, USTC_PYPI, ALIYUN_PYPI, 'https://pypi.tuna.tsinghua.edu.cn/simple')
PACKAGE_INDEXES = {'pip': PYPI_INDEXES, 'uv': PYPI_INDEXES, 'npm': (NPM, NPM_MIRROR)}


def capture(command):
    try:
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                text=True, timeout=15)
        return result.stdout.strip() if result.returncode == 0 else ''
    except (OSError, subprocess.TimeoutExpired):
        return ''


def choose(official, mirror, timings):
    a, b = timings.get(official), timings.get(mirror)
    if b is not None and (a is None or (a >= 1 and b < a / 2)):
        return mirror
    return official


def public_https(url):
    """Normalize credential-free HTTP(S) endpoints for TLS probes and policy checks."""
    try:
        parts = urllib.parse.urlsplit(url or '')
        if (parts.scheme not in ('http', 'https') or not parts.hostname or parts.username or parts.password
                or parts.query or parts.fragment or parts.port not in (None, 80 if parts.scheme == 'http' else 443)):
            return None
    except (ValueError, TypeError):
        return None
    host = parts.netloc if parts.port is None else parts.netloc.rsplit(':', 1)[0]
    return parts._replace(scheme='https', netloc=host.lower(),
                          path=parts.path.rstrip('/')).geturl()


def index_probe(name, url):
    endpoint = public_https(url)
    if not endpoint:
        return None
    if name in ('pip', 'uv'):
        return endpoint if endpoint not in PYPI_INDEXES else endpoint + '/pip/'
    if name == 'npm':
        return endpoint if endpoint not in PACKAGE_INDEXES['npm'] else endpoint + '/npm/latest'
    return endpoint + '/openai-community/gpt2/resolve/main/config.json'


def conda_channel_url(channel):
    if isinstance(channel, str):
        return channel
    if not isinstance(channel, dict) or channel.get('auth') or channel.get('token'):
        return None
    scheme, location, name = (channel.get(key) for key in ('scheme', 'location', 'name'))
    if scheme in ('http', 'https') and isinstance(location, str) and isinstance(name, str):
        return scheme + '://' + location.rstrip('/') + '/' + name
    return None


class Mirrors:
    def __init__(self, home=None):
        self.home = Path(home) if home else Path.home()
        self.root = private_dir(self.home / '.config/quick-server')
        self.path = self.root / 'mirrors.json'
        self.state = read_json(self.path, {'owned': {}, 'results': {}})
        self.results = {}
        self.read_only = False
        self.xdg = Path(os.environ.get('XDG_CONFIG_HOME', str(self.home / '.config')))

    def backup_safe_write(self, path, text):
        """Change a generated user config, or create a new one over a public system default."""
        path = Path(path)
        if not path.exists():
            return self.create(path, text)
        entry = self.state['owned'].get(str(path), {})
        if path.is_symlink() or entry.get('restore') or not entry.get('sha256'):
            return False
        if digest(path.read_bytes()) != entry['sha256']:
            return False
        atomic_write(path, text, keep_backup=True)
        entry['sha256'] = digest(path.read_bytes())
        return True

    def create(self, path, text):
        path = Path(path)
        if path.exists() or path.is_symlink():
            return False
        atomic_write(path, text)
        self.state['owned'][str(path)] = {'sha256': digest(path.read_bytes()), 'restore': None}
        return True

    def record(self, name, url=None, outcome='preserved', ok=None):
        # Do not persist credential-bearing URLs from existing configuration.
        try:
            host = urllib.parse.urlsplit(url).hostname if url else None
        except (ValueError, TypeError):
            host = None
        self.results[name] = {'outcome': outcome, 'ok': ok,
                              'host': host}

    def pip_site_paths(self):
        paths = [Path(sys.prefix) / 'pip.conf']
        if os.environ.get('VIRTUAL_ENV'):
            paths.append(Path(os.environ['VIRTUAL_ENV']) / 'pip.conf')
        return paths

    def existing_pip(self):
        if os.environ.get('PIP_NO_INDEX'):
            return None, True
        if os.environ.get('PIP_INDEX_URL'):
            return os.environ['PIP_INDEX_URL'], True
        globals_ = os.environ.get('XDG_CONFIG_DIRS', '/etc/xdg').split(os.pathsep)
        paths = [Path(p) / 'pip/pip.conf' for p in globals_ if p]
        paths += [Path('/etc/pip.conf'), self.home / '.pip/pip.conf', self.xdg / 'pip/pip.conf']
        paths += self.pip_site_paths()
        if os.environ.get('PIP_CONFIG_FILE'):
            paths.append(Path(os.environ['PIP_CONFIG_FILE']))
        config = configparser.RawConfigParser()
        try:
            found = config.read([str(p) for p in paths])
            if config.get('install', 'no-index', fallback=config.get('global', 'no-index', fallback='')).lower() in (
                    '1', 'yes', 'true', 'on'):
                return None, True
            url = config.get('install', 'index-url', fallback=config.get('global', 'index-url', fallback=PYPI))
            return url, bool(found or os.environ.get('PIP_CONFIG_FILE') or os.environ.get('PIP_EXTRA_INDEX_URL'))
        except configparser.Error:
            return None, True

    def existing_uv(self):
        for key in ('UV_DEFAULT_INDEX', 'UV_INDEX_URL'):
            if os.environ.get(key):
                return os.environ[key], True
        paths = [Path('/etc/uv/uv.toml'), self.xdg / 'uv/uv.toml']
        if os.environ.get('UV_CONFIG_FILE'):
            paths.append(Path(os.environ['UV_CONFIG_FILE']))
        for path in reversed(paths):
            if path.exists():
                # For unknown TOML shapes preserve rather than guessing or rewriting.
                try:
                    import tomllib
                    value = tomllib.loads(path.read_text())
                    for index in value.get('index', []):
                        if index.get('default'):
                            return index.get('url'), True
                    return value.get('index-url', PYPI), True
                except (ImportError, ValueError):
                    return None, True
        return PYPI, bool(os.environ.get('UV_INDEX') or os.environ.get('UV_EXTRA_INDEX_URL'))

    def existing_npm(self):
        url = os.environ.get('npm_config_registry') or os.environ.get('NPM_CONFIG_REGISTRY')
        if url:
            return url, True
        user_path = Path(os.environ.get('NPM_CONFIG_USERCONFIG', str(self.home / '.npmrc')))
        global_path = capture(['npm', 'config', 'get', 'globalconfig'])
        present = any(p.exists() for p in [user_path, Path('/etc/npmrc')])
        present = present or bool(global_path and Path(global_path).exists())
        # Reading from HOME avoids accidentally using a repository's .npmrc.
        url = capture(['npm', '--prefix', str(self.home), 'config', 'get', 'registry']) or NPM
        if user_path.exists():
            for line in user_path.read_text().splitlines():
                if re.match(r'^\s*registry\s*=', line):
                    url = line.split('=', 1)[1].strip()
        return url, present

    def write_index(self, name, selected):
        env = os.environ
        if name == 'pip':
            if any(env.get(k) for k in ('PIP_INDEX_URL', 'PIP_EXTRA_INDEX_URL', 'PIP_CONFIG_FILE', 'PIP_NO_INDEX')):
                return False
            if any(path.exists() for path in self.pip_site_paths()):
                return False
            path = self.xdg / 'pip/pip.conf'
            text = f'[global]\nindex-url = {selected}\n\n[install]\nindex-url = {selected}\n'
        elif name == 'uv':
            if any(env.get(k) for k in ('UV_INDEX_URL', 'UV_DEFAULT_INDEX', 'UV_INDEX', 'UV_EXTRA_INDEX_URL', 'UV_CONFIG_FILE')):
                return False
            path = self.xdg / 'uv/uv.toml'
            text = f'[[index]]\nurl = "{selected}"\ndefault = true\n'
        else:
            if any(env.get(k) for k in ('NPM_CONFIG_REGISTRY', 'npm_config_registry', 'NPM_CONFIG_USERCONFIG',
                                        'npm_config_userconfig')):
                return False
            path = self.home / '.npmrc'
            text = 'registry=' + selected + '\n'
        return self.backup_safe_write(path, text)

    def apply(self):
        current = {'pip': self.existing_pip(), 'uv': self.existing_uv(), 'npm': self.existing_npm(),
                   'huggingface': (os.environ.get('HF_ENDPOINT', HF), True)}
        probes = {(name, url): index_probe(name, url)
                  for name, options in PACKAGE_INDEXES.items() for url in options}
        probes.update({(name, url): index_probe(name, url) for name, (url, _) in current.items()})
        for endpoint in (HF, HF_PUBLIC_MIRROR):
            probes[('huggingface', endpoint)] = index_probe('huggingface', endpoint)
        urls = sorted({url for url in probes.values() if url})
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            timings = dict(zip(urls, pool.map(probe, urls)))
        for name, (url, exists) in current.items():
            endpoint = probes[name, url]
            reachable = timings.get(endpoint) is not None if endpoint else None
            options = PACKAGE_INDEXES.get(name, ())
            known = public_https(url) in options
            if self.read_only or not options or (exists and (reachable or not known)):
                self.record(name, url, 'current endpoint', reachable)
                continue
            options_timings = {candidate: timings.get(probes[name, candidate]) for candidate in options}
            available = [candidate for candidate in options if options_timings[candidate] is not None]
            if not available:
                self.record(name, url, 'no verified package source', reachable)
                continue
            fastest = min(available, key=options_timings.get)
            selected = choose(options[0], fastest, options_timings)
            if public_https(url) == selected:
                self.record(name, url, 'current endpoint', reachable)
            elif self.write_index(name, selected):
                self.record(name, selected, 'verified user index configured', True)
            else:
                self.record(name, url, 'explicit or modified configuration retained', reachable)
        hf_public = next((endpoint for endpoint in (HF, HF_PUBLIC_MIRROR)
                          if timings.get(probes['huggingface', endpoint]) is not None), None)
        self.record('huggingface_public', hf_public, 'public downloads only', bool(hf_public))
        self.conda()
        self.apt()
        self.state['results'] = self.results
        save_json(self.path, self.state, keep_backup=True)
        self.show()

    def conda(self):
        executable = shutil.which('conda')
        if not executable:
            for path in (Path(sys.executable).parent / 'conda', self.home / 'miniconda3/bin/conda', Path('/opt/conda/bin/conda')):
                if path.is_file() and os.access(path, os.X_OK):
                    executable = str(path)
                    break
        if not executable:
            self.record('conda', outcome='not installed; left unchanged')
            return
        try:
            sources = json.loads(capture([executable, 'config', '--show-sources', '--json']) or 'null')
            conf = json.loads(capture([executable, 'config', '--show', 'default_channels', 'channels',
                                       'channel_alias', 'custom_channels', '--json']) or '{}')
        except ValueError:
            self.record('conda', outcome='unrecognized config preserved')
            return
        urls = [conda_channel_url(channel) for channel in conf.get('default_channels', [])]
        # Existing explicit channels/CONDARC may be essential to CUDA; never reorder them.
        explicit = sources is None or any(source != 'envvars' for source in (sources or {})) or any(
            k.startswith('CONDA_CHANNEL') or k == 'CONDARC' for k in os.environ)
        if any(url is None for url in urls) or (not urls and not conf.get('channels')):
            self.record('conda', outcome='unknown channels preserved; endpoint check pending')
            return
        subdir = capture([executable, 'info', '--json'])
        try:
            info = json.loads(subdir)
            subdir = info.get('subdir') or info.get('platform')
        except ValueError:
            self.record('conda', outcome='could not detect platform; preserved')
            return
        if not isinstance(subdir, str) or not re.fullmatch(r'[a-z0-9-]+', subdir):
            self.record('conda', outcome='could not detect platform; preserved')
            return
        platforms = tuple(dict.fromkeys((subdir, 'noarch')))
        if explicit:
            endpoints = []
            for channel in conf.get('channels', []):
                if not isinstance(channel, str):
                    url = conda_channel_url(channel)
                    if url:
                        endpoints.append(url)
                    continue
                if channel == 'defaults':
                    endpoints.extend(urls)
                elif channel.startswith(('https://', 'http://')):
                    endpoints.append(channel)
                elif channel != 'nodefaults':
                    base = conf.get('custom_channels', {}).get(channel, conf.get('channel_alias', 'https://conda.anaconda.org'))
                    if isinstance(base, dict):
                        url = conda_channel_url(base)
                        if url:
                            endpoints.append(url if base.get('name') else url.rstrip('/') + '/' + channel)
                    elif isinstance(base, str):
                        endpoints.append(base.rstrip('/') + '/' + channel)
            bases = [public_https(url) for url in endpoints]
            checks = list(dict.fromkeys(base + '/' + platform + '/repodata.json'
                                        for base in bases if base for platform in platforms))
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                reachable = list(pool.map(probe, checks))
            failed = any(t is None for t in reachable)
            ok = False if failed else True if reachable and all(bases) else None
            self.record('conda', outcome='existing channels; verified %d/%d indexes' %
                        (sum(t is not None for t in reachable), len(checks)), ok=ok)
            return
        if not urls:
            self.record('conda', outcome='no default channel endpoints')
            return
        if urls and all(probe(url.rstrip('/') + '/' + platform + '/repodata.json') is not None
                        for url in urls for platform in platforms):
            self.record('conda', outcome='official channels reachable; preserved', ok=True)
            return
        if self.read_only:
            self.record('conda', outcome='current endpoints unavailable; preserved', ok=False)
            return
        replacements = []
        for url in urls:
            if not url.startswith('https://repo.anaconda.com/pkgs/'):
                self.record('conda', outcome='unknown channel preserved')
                return
            candidate = url.replace('https://repo.anaconda.com', 'https://mirrors.tuna.tsinghua.edu.cn/anaconda', 1)
            if any(probe(candidate.rstrip('/') + '/' + platform + '/repodata.json') is None for platform in platforms):
                self.record('conda', outcome='mirror unavailable for required platform; preserved', ok=False)
                return
            replacements.append(candidate)
        changed = self.create(self.home / '.condarc', json.dumps({'default_channels': replacements}, indent=2) + '\n')
        self.record('conda', outcome='default channel endpoints mirrored; order preserved' if changed else 'preserved', ok=changed)

    def apt(self):
        if not shutil.which('apt-get'):
            self.record('apt', outcome='not an apt system')
            return
        paths = [Path('/etc/apt/sources.list')] + sorted(Path('/etc/apt/sources.list.d').glob('*.list')) + sorted(Path('/etc/apt/sources.list.d').glob('*.sources'))
        checked, failures = 0, 0
        for path in paths:
            if not path.exists():
                continue
            original = path.read_text()
            entries = apt_entries(original, path.suffix)
            replacements = {}
            for uri, suite in entries:
                if '$' in suite or suite.endswith('/'):
                    continue
                official = uri.replace('http://', 'https://', 1)
                if probe(official.rstrip('/') + '/dists/' + suite + '/InRelease') is not None:
                    checked += 1
                    continue
                if self.read_only:
                    failures += 1
                    continue
                target = apt_mirror(uri)
                if not target or probe(target.rstrip('/') + '/dists/' + suite + '/InRelease') is None:
                    failures += 1
                    continue
                replacements[uri] = target
            if not replacements:
                continue
            # Every suite using a changed base must exist before modifying the base.
            if any(probe(replacements[u].rstrip('/') + '/dists/' + s + '/InRelease') is None
                   for u, s in entries if u in replacements):
                failures += 1
                continue
            updated = original
            for old, new in replacements.items():
                updated = re.sub(re.escape(old) + r'(?=\s|$)', lambda _: new, updated)
            if self.apt_write(path, original, updated):
                checked += 1
            else:
                failures += 1
        self.record('apt', outcome='verified/preserved sources=%d; unresolved=%d' % (checked, failures), ok=failures == 0 and checked > 0)

    def apt_write(self, path, original, updated):
        # Only replace standard distro hosts, after apt itself verifies repository signatures.
        priv = [] if os.geteuid() == 0 else ['sudo', '-n']
        with tempfile.TemporaryDirectory(prefix='apt-', dir=str(self.root)) as temp:
            stage = Path(temp) / ('candidate' + path.suffix)
            atomic_write(stage, updated)
            lists = Path(temp) / 'lists'
            (lists / 'partial').mkdir(parents=True)
            command = priv + ['apt-get', '-o', 'Dir::Etc::sourcelist=' + str(stage), '-o',
                             'Dir::Etc::sourceparts=-', '-o', 'Dir::State::lists=' + str(lists),
                             '-o', 'APT::Update::Error-Mode=any', '-o', 'Acquire::Retries=0',
                             '-o', 'Acquire::http::Timeout=15', '-o', 'Acquire::https::Timeout=15', 'update']
            try:
                if subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120).returncode:
                    return False
                backup_path = self.root / ('apt-original-' + digest(str(path).encode())[:16])
                if not backup_path.exists():
                    atomic_write(backup_path, original)
                if not self.privileged_copy(stage, path, priv):
                    return False
                self.state['owned'][str(path)] = {'sha256': digest(updated.encode()), 'restore': str(backup_path)}
                return True
            except (OSError, subprocess.TimeoutExpired):
                return False

    @staticmethod
    def privileged_copy(source, dest, priv):
        # Root helper restricts the destination and atomically replaces only regular apt files.
        helper = r'''
import os, pathlib, shutil, stat, sys, tempfile, time
src, dst = map(pathlib.Path, sys.argv[1:])
root = pathlib.Path('/etc/apt').resolve()
assert root in dst.resolve().parents and not dst.is_symlink() and dst.is_file()
prior = dst.stat()
backup = dst.with_name(dst.name + '.bak.' + str(time.time_ns()))
shutil.copyfile(dst, backup); backup.chmod(0o600)
fd, tmp = tempfile.mkstemp(dir=dst.parent)
try:
    with os.fdopen(fd, 'wb') as f:
        f.write(src.read_bytes()); f.flush(); os.fsync(f.fileno())
    os.chmod(tmp, stat.S_IMODE(prior.st_mode))
    if os.geteuid() == 0: os.chown(tmp, prior.st_uid, prior.st_gid)
    os.replace(tmp, dst)
finally:
    if os.path.exists(tmp): os.unlink(tmp)
'''
        # When already root, reuse the selected runtime. sudo runs only the system interpreter.
        python = '/usr/bin/python3' if priv else sys.executable
        if not Path(python).exists():
            return False
        return subprocess.run(priv + [python, '-c', helper, str(source), str(dest)],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15).returncode == 0

    def official(self):
        for name, info in list(self.state['owned'].items()):
            path = Path(name)
            if not path.exists():
                del self.state['owned'][name]
                continue
            if path.is_symlink() or digest(path.read_bytes()) != info['sha256']:
                print('Preserved user-modified file: ' + str(path))
                continue
            if info.get('restore'):
                source = Path(info['restore'])
                if not self.privileged_copy(source, path, [] if os.geteuid() == 0 else ['sudo', '-n']):
                    print('Could not restore apt source: ' + str(path))
                    continue
            else:
                # Keep a private backup before removing this Skill's new mirror config.
                from common import backup
                backup(path)
                path.unlink()
            del self.state['owned'][name]
        save_json(self.path, self.state, keep_backup=True)
        print('Restored managed defaults; pre-existing and user-modified settings were preserved.')

    def show(self):
        for name, result in self.results.items():
            print('%s: %s; host=%s; reachable=%s' % (name, result['outcome'], result['host'] or '-', result['ok']))

    def hf_download(self, args):
        if not args or any(arg == '--token' or arg.startswith('--token=') for arg in args):
            raise SafeError('Use quick_server_hf_download <repo_id> [files] for anonymous public downloads.')
        result = self.state['results'].get('huggingface_public', {})
        endpoints = {urllib.parse.urlsplit(url).hostname: url for url in (HF, HF_PUBLIC_MIRROR)}
        endpoint = endpoints.get(result.get('host'))
        if not result.get('ok') or not endpoint:
            raise SafeError('Run quick_server_mirrors apply to verify a public Hugging Face endpoint.')
        executable = shutil.which('hf') or shutil.which('huggingface-cli')
        if not executable:
            raise SafeError('Install huggingface_hub in the intended environment to use the hf download command.')
        env = {k: v for k, v in os.environ.items() if k not in (
            'HF_TOKEN', 'HUGGING_FACE_HUB_TOKEN', 'HUGGINGFACEHUB_API_TOKEN')}
        env.update(HF_ENDPOINT=endpoint, HF_TOKEN_PATH=os.devnull, HF_HUB_DISABLE_IMPLICIT_TOKEN='1')
        os.execve(executable, [executable, 'download', *args], env)


def apt_mirror(uri):
    parts = urllib.parse.urlsplit(uri)
    mapping = {'archive.ubuntu.com': '/ubuntu', 'security.ubuntu.com': '/ubuntu',
               'ports.ubuntu.com': '/ubuntu-ports', 'deb.debian.org': parts.path.rstrip('/'),
               'security.debian.org': '/debian-security'}
    path = mapping.get(parts.hostname)
    if not path or path not in ('/ubuntu', '/ubuntu-ports', '/debian', '/debian-security'):
        return None
    if parts.username or parts.password or parts.query:
        return None
    return 'https://mirrors.ustc.edu.cn' + path


def apt_entries(text, suffix):
    entries = []
    if suffix == '.sources':
        for block in re.split(r'\n\s*\n', text):
            fields = {}
            key = None
            for line in block.splitlines():
                if line.lstrip().startswith('#'):
                    continue
                if line[:1].isspace() and key:
                    fields[key] += ' ' + line.strip()
                elif ':' in line:
                    key, value = line.split(':', 1)
                    key = key.strip().lower()
                    fields[key] = value.strip()
            if fields.get('enabled', 'yes').lower() == 'no':
                continue
            entries.extend((u, s) for u in fields.get('uris', '').split() for s in fields.get('suites', '').split())
    else:
        for line in text.splitlines():
            match = re.match(r'^\s*deb(?:-src)?\s+(?:\[[^]]+\]\s+)?(https?://\S+)\s+(\S+)', line)
            if match:
                entries.append(match.groups())
    return entries


if __name__ == '__main__':
    try:
        action = sys.argv[1] if len(sys.argv) > 1 else 'check'
        manager = Mirrors()
        if action == 'hf-download':
            manager.hf_download(sys.argv[2:])
        elif action in ('official', 'apply', 'check'):
            with file_lock(manager.root / 'mirrors.lock'):
                manager = Mirrors()
                if action == 'official':
                    manager.official()
                else:
                    manager.read_only = action == 'check'
                    manager.apply()
        else:
            raise SafeError('Use apply, check or official')
    except SafeError as exc:
        print('quick-server: ' + str(exc), file=sys.stderr)
        sys.exit(2)
    except Exception:
        print('quick-server: mirror operation failed; existing config preserved', file=sys.stderr)
        sys.exit(2)
