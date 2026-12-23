#!/usr/bin/env python3
"""Idempotent Linux setup; every independent stage produces a redacted result."""
import argparse
import base64
import gzip
import hashlib
import io
import json
import locale
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import urllib.parse

from common import (SafeError, atomic_write, backup, digest, fetch, file_lock,
                    private_dir, read_json, save_json)

SCRIPTS = Path(__file__).resolve().parent
HOME = Path.home()
CONFIG = HOME / '.config/quick-server'
RUNTIME = HOME / '.local/share/quick-server/scripts'
REPORT = {}
CLAUDE_RELEASES = 'https://downloads.claude.ai/claude-code-releases'
CLAUDE_SIGNING_KEY = 'https://downloads.claude.ai/keys/claude-code.asc'
CLAUDE_FINGERPRINT = '31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE'
CLAUDE_ASSET_LIMIT = 512 * 1024 * 1024
CC_SWITCH_REPO = 'SaladDay/cc-switch-cli'


def run(args, timeout=30, env=None):
    process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, errors='replace', env=env, start_new_session=True)
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        if os.name == 'posix':
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
        process.communicate()
        raise
    return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)


def step(name, function):
    try:
        result = function()
        REPORT[name] = {'ok': True, 'result': result}
        print(name + ': OK')
    except SafeError as exc:
        REPORT[name] = {'ok': False, 'reason': str(exc)}
        print(name + ': ' + str(exc))
    except Exception:
        REPORT[name] = {'ok': False, 'reason': 'operation failed; private details suppressed'}
        print(name + ': FAILED (details suppressed)')
    save_json(CONFIG / 'report.json', REPORT)


def detect():
    if platform.system() != 'Linux':
        raise SafeError('Run this helper on the target Linux server')
    tools = {}
    for name in ('curl', 'wget', 'git', 'jq', 'unzip', 'python3', 'python', 'conda', 'uv', 'npm',
                 'node', 'nvidia-smi', 'nvcc', 'codex', 'claude', 'cc-switch', 'agy', 'mihomo', 'bash', 'zsh'):
        tools[name] = shutil.which(name)
    container = Path('/.dockerenv').exists() or Path('/run/.containerenv').exists()
    if Path('/proc/1/cgroup').exists():
        container = container or any(x in Path('/proc/1/cgroup').read_text() for x in ('docker', 'kubepods', 'containerd', 'lxc'))
    release = {}
    if Path('/etc/os-release').exists():
        for line in Path('/etc/os-release').read_text().splitlines():
            if '=' in line and not line.startswith('#'):
                key, value = line.split('=', 1)
                if key in ('ID', 'VERSION_ID', 'VERSION_CODENAME', 'PRETTY_NAME'):
                    release[key] = value.strip('"')
    return {'system': release, 'architecture': platform.machine(), 'kernel': platform.release(),
            'uid': os.getuid(), 'shell': os.environ.get('SHELL', ''), 'container': container,
            'python_runtime': sys.executable, 'tools': tools,
            'free_mib': shutil.disk_usage(str(HOME)).free // 1048576}


def install_runtime():
    private_dir(RUNTIME)
    if SCRIPTS != RUNTIME:
        for path in SCRIPTS.iterdir():
            if path.suffix in ('.py', '.sh'):
                atomic_write(RUNTIME / path.name, path.read_bytes(), mode=0o700, keep_backup=True)
    return str(RUNTIME)


def append_source(path, line):
    path = Path(path)
    original = path.read_text() if path.exists() else ''
    if line in original.splitlines():
        return
    mode = (path.stat().st_mode & 0o777) if path.exists() else 0o600
    atomic_write(path, original.rstrip('\n') + '\n\n# quick-server\n' + line + '\n',
                 mode=mode, keep_backup=True)


def owned_write(path, content, mode=0o600):
    """Keep user edits to previously generated shell files, not just a backup."""
    registry = CONFIG / 'managed-files.json'
    state = read_json(registry, {})
    key = str(path)
    if path.exists():
        expected = state.get(key)
        if expected != digest(path.read_bytes()):
            raise SafeError('Existing or edited shell helper preserved: ' + str(path))
    atomic_write(path, content, mode=mode, keep_backup=True)
    state[key] = digest(path.read_bytes())
    save_json(registry, state)


def configure_shell():
    candidates = []
    current = os.environ.get('LC_ALL') or os.environ.get('LANG', '')
    if current:
        candidates.append(current)
    candidates += ['C.UTF-8', 'C.utf8', 'en_US.UTF-8']
    try:
        candidates += run(['locale', '-a']).stdout.splitlines()
    except OSError:
        pass
    selected = None
    for candidate in candidates:
        if 'utf' not in candidate.lower():
            continue
        env = dict(os.environ, LANG=candidate, LC_ALL=candidate)
        try:
            result = run(['locale', 'charmap'], env=env)
            if result.returncode == 0 and not result.stderr.strip() and result.stdout.strip().replace('-', '').lower() == 'utf8':
                selected = candidate
                break
        except OSError:
            # Python can still validate musl's built-in C.UTF-8 without a locale utility.
            try:
                old = locale.setlocale(locale.LC_CTYPE)
                locale.setlocale(locale.LC_CTYPE, candidate)
                if locale.nl_langinfo(locale.CODESET).replace('-', '').lower() == 'utf8':
                    selected = candidate
                locale.setlocale(locale.LC_CTYPE, old)
                if selected:
                    break
            except (locale.Error, AttributeError):
                pass
    proxy = CONFIG / 'proxy.sh'
    owned_write(proxy, (RUNTIME / 'proxy.sh').read_bytes())
    env_path = CONFIG / 'env.sh'
    content = ('# quick-server managed\n'
               'case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) export PATH="$HOME/.local/bin:$PATH" ;; esac\n'
               + ('export LANG=' + shlex.quote(selected) + '\nexport LC_ALL=' + shlex.quote(selected) + '\n' if selected else '') +
               'export QUICK_SERVER_PYTHON=' + shlex.quote(sys.executable) + '\n'
               '[ ! -f "$HOME/.config/quick-server/proxy.sh" ] || . "$HOME/.config/quick-server/proxy.sh"\n')
    owned_write(env_path, content)
    line = '[ ! -f "$HOME/.config/quick-server/env.sh" ] || . "$HOME/.config/quick-server/env.sh"'
    append_source(HOME / '.bashrc', line)
    append_source(HOME / '.profile', line)
    # Bash reads only the first existing login file; respect its precedence.
    for name in ('.bash_profile', '.bash_login'):
        if (HOME / name).exists():
            append_source(HOME / name, line)
            break
    shell = Path(os.environ.get('SHELL', '/bin/bash')).name
    if shell == 'zsh' or (HOME / '.zshrc').exists():
        zdot = Path(os.environ.get('ZDOTDIR', str(HOME)))
        append_source(zdot / '.zshrc', line)
        append_source(zdot / '.zprofile', line)
    wrapper = HOME / 'proxy_import.sh'
    if wrapper.exists() and '# quick-server managed' not in wrapper.read_text():
        raise SafeError('Existing ~/proxy_import.sh preserved; invoke proxyctl.py import directly')
    owned_write(wrapper, '#!/usr/bin/env bash\n# quick-server managed\nset +x\numask 077\nexec ' +
                 shlex.quote(sys.executable) + ' ' + shlex.quote(str(RUNTIME / 'proxyctl.py')) + ' import "$@"\n',
                 mode=0o700)
    if selected:
        os.environ['LANG'] = selected
        os.environ['LC_ALL'] = selected
    else:
        raise SafeError('PATH and proxy functions configured; no usable UTF-8 locale, install distro locale data')
    if shell not in ('bash', 'zsh', 'sh', 'dash'):
        raise SafeError('Bash configured; default shell requires a native adapter: ' + shell)
    return {'locale': selected, 'shell': shell, 'new_shell_proxy': 'off'}


def version(command, flag='--version'):
    try:
        result = run([command, flag], timeout=20)
        if result.returncode == 0 and result.stdout.strip():
            # Only version-shaped lines: never persist arbitrary diagnostic output.
            line = result.stdout.strip().splitlines()[0]
            if re.search(r'\d+\.\d+', line):
                return line[:200]
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def routes():
    result = [None]
    try:
        from proxyctl import Manager
        manager = Manager()
        if manager.live() and manager.provider.exists():
            result.append('http://127.0.0.1:' + str(manager.state['port']))
    except Exception:
        pass
    # An explicitly configured existing local proxy is also valid before setup.
    for key in ('HTTPS_PROXY', 'https_proxy', 'HTTP_PROXY', 'http_proxy'):
        url = os.environ.get(key, '')
        parts = urllib.parse.urlsplit(url)
        if parts.scheme == 'http' and parts.hostname in ('localhost', '127.0.0.1') and url not in result:
            result.append(url)
    return result


def download(urls, limit=32 * 1024 * 1024):
    for url in urls:
        for route in routes():
            try:
                return fetch(url, proxy=route, limit=limit, timeout=30)
            except SafeError:
                continue
    raise SafeError('Official download endpoints unavailable; other setup tasks continue')


def install_cli(name, release_dir=None):
    existing = shutil.which(name)
    existing_version = version(existing) if existing else None
    if existing_version:
        return {'path': existing, 'version': existing_version, 'action': 'preserved'}
    if name == 'claude' and release_dir is not None:
        return install_claude_release(release_dir)
    try:
        return install_cli_script(name)
    except SafeError:
        if name != 'claude':
            raise
        return install_claude_release()


def install_cc_switch():
    existing = shutil.which('cc-switch')
    current = version(existing) if existing else None
    if current:
        return {'path': existing, 'version': current, 'action': 'preserved'}
    target = HOME / '.local/bin/cc-switch'
    if target.exists() or target.is_symlink():
        raise SafeError('Existing cc-switch binary could not be verified')
    arch = {'x86_64': 'x64', 'amd64': 'x64', 'aarch64': 'arm64', 'arm64': 'arm64'}.get(platform.machine().lower())
    if not arch:
        raise SafeError('CC Switch CLI publishes Linux musl binaries for x64 and arm64')
    name = f'cc-switch-cli-linux-{arch}-musl.tar.gz'
    release = json.loads(download([f'https://api.github.com/repos/{CC_SWITCH_REPO}/releases/latest'],
                                  limit=4 * 1024 * 1024))
    tag = release.get('tag_name', '')
    if release.get('prerelease') or release.get('draft') or not re.fullmatch(r'v\d+\.\d+\.\d+', tag):
        raise SafeError('Could not identify a stable CC Switch CLI release')
    assets = {asset['name']: asset for asset in release['assets']}
    if name not in assets:
        raise SafeError('Official CC Switch CLI package missing for this CPU')
    prefix = f'https://github.com/{CC_SWITCH_REPO}/releases/download/{tag}/'
    expected = (assets[name].get('digest') or '').lower()
    if not re.fullmatch(r'sha256:[a-f0-9]{64}', expected):
        checksums = download([prefix + 'checksums.txt'], limit=256 * 1024).decode()
        match = re.search(r'^([a-fA-F0-9]{64})\s+\*?' + re.escape(name) + r'\s*$', checksums, re.M)
        if not match:
            raise SafeError('Official CC Switch CLI checksum missing')
        expected = 'sha256:' + match[1].lower()
    raw = download([prefix + name], limit=32 * 1024 * 1024)
    if 'sha256:' + digest(raw) != expected:
        raise SafeError('CC Switch CLI release checksum mismatch')
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:gz') as archive:
        binaries = [item for item in archive.getmembers() if Path(item.name).name == 'cc-switch' and item.isfile()]
        if len(binaries) != 1 or not 0 < binaries[0].size <= 128 * 1024 * 1024:
            raise SafeError('Unexpected binary in official CC Switch CLI package')
        with archive.extractfile(binaries[0]) as source:
            binary = source.read()
    with tempfile.TemporaryDirectory(prefix='cc-switch-', dir=str(CONFIG)) as temp:
        candidate = Path(temp) / target.name
        atomic_write(candidate, binary, mode=0o755)
        installed_version = version(str(candidate))
        if not installed_version or tag[1:] not in installed_version.split():
            raise SafeError('CC Switch CLI release failed the version check')
        atomic_write(target, binary, mode=0o755)
    return {'path': str(target), 'version': installed_version, 'action': 'installed'}


def installer_env(route):
    env = os.environ.copy()
    for key in ('http_proxy', 'https_proxy', 'all_proxy', 'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
        env.pop(key, None)
    if route:
        env.update(http_proxy=route, https_proxy=route, HTTP_PROXY=route, HTTPS_PROXY=route)
    return env


def install_agy(script):
    target = HOME / '.local/bin/agy'
    if target.exists() or target.is_symlink():
        raise SafeError('Existing agy could not be verified; preserved')
    for route in routes():
        # Isolate the official installer's cache and shell edits on each attempt.
        with tempfile.TemporaryDirectory(prefix='.agy-', dir=str(target.parent)) as temp:
            path = Path(temp) / 'install.sh'
            atomic_write(path, script, mode=0o700)
            env = installer_env(route)
            env['HOME'] = temp
            try:
                result = run(['bash', str(path), '--dir', temp], timeout=180, env=env)
            except subprocess.TimeoutExpired:
                continue
            candidate = Path(temp) / 'agy'
            if result.returncode or candidate.is_symlink() or not candidate.is_file():
                continue
            actual = version(str(candidate))
            if actual:
                # Publish only a working binary, without replacing a concurrent install.
                os.link(candidate, target)
                return {'path': str(target), 'version': actual, 'action': 'installed'}
    raise SafeError('Google Antigravity CLI installation failed; see references/upstream.md')


def install_cli_script(name):
    if platform.machine().lower() not in ('x86_64', 'amd64', 'aarch64', 'arm64'):
        raise SafeError('Official native CLI does not support this CPU architecture')
    if name == 'codex':
        urls = ['https://chatgpt.com/codex/install.sh',
                'https://raw.githubusercontent.com/openai/codex/main/scripts/install/install.sh']
    elif name == 'claude':
        urls = ['https://claude.ai/install.sh']
    elif name == 'agy':
        urls = ['https://antigravity.google/cli/install.sh']
    else:
        raise SafeError('Unknown CLI installer')
    script = download(urls, limit=2 * 1024 * 1024)
    if not script.lstrip().startswith(b'#!'):
        raise SafeError('Official installer did not return a shell script')
    if name == 'agy':
        return install_agy(script)
    # Upstream scripts can modify startup files: back them up first.
    for path in (HOME / '.bashrc', HOME / '.profile', HOME / '.bash_profile', HOME / '.zshrc'):
        backup(path)
    with tempfile.TemporaryDirectory(prefix='installer-', dir=str(CONFIG)) as temp:
        path = Path(temp) / 'install.sh'
        atomic_write(path, script, mode=0o700)
        for route in routes():
            env = installer_env(route)
            env.update(CODEX_NON_INTERACTIVE='true', CODEX_INSTALL_DIR=str(HOME / '.local/bin'))
            args = ['sh', str(path)] if name == 'codex' else ['bash', str(path), 'stable']
            # Codex's official installer retries its official GitHub release channel itself.
            try:
                result = run(args, timeout=480, env=env)
                command = shutil.which(name)
                actual = version(command) if result.returncode == 0 and command else None
                if actual:
                    return {'path': command, 'version': actual, 'action': 'installed'}
            except subprocess.TimeoutExpired:
                continue
    raise SafeError('Official native installer failed; no login or permission settings changed')


def verify_claude_manifest(stage, key, manifest, signature):
    atomic_write(stage / 'key.asc', key)
    atomic_write(stage / 'manifest.json', manifest)
    atomic_write(stage / 'manifest.json.sig', signature)
    # Dearmor into an isolated public keyring without importing through gpg-agent.
    gpg = ['gpg', '--batch', '--no-autostart', '--homedir', str(private_dir(stage / 'keyring'))]
    keyring = str(stage / 'anthropic.gpg')
    converted = run(gpg + ['--dearmor', '--output', keyring, str(stage / 'key.asc')])
    verified = run(gpg + ['--no-default-keyring', '--keyring', keyring, '--status-fd', '1', '--verify',
                          str(stage / 'manifest.json.sig'), str(stage / 'manifest.json')])
    if converted.returncode or verified.returncode or not any(
            line.startswith('[GNUPG:] VALIDSIG ') and CLAUDE_FINGERPRINT in line.split()
            for line in verified.stdout.splitlines()):
        raise SafeError('Claude release signature verification failed; check current official signing key')


def extract_claude_npm(release, target_platform, binary):
    from mirrors import NPM, NPM_MIRROR

    name = 'claude-code-' + target_platform
    package = '@anthropic-ai/' + name
    # Try each file on the server. The extracted binary must still match Anthropic's signed manifest.
    registries = (NPM, NPM_MIRROR)
    urls = [f'{registry}/@anthropic-ai%2F{name}/{release}' for registry in registries]
    metadata = json.loads(download(urls, limit=2 * 1024 * 1024))
    tarballs = [f'{registry}/{package}/-/{name}-{release}.tgz' for registry in registries]
    dist = metadata.get('dist', {})
    if metadata.get('name') != package or metadata.get('version') != release or dist.get('tarball') not in tarballs:
        raise SafeError('Unexpected official Claude npm platform package metadata')
    integrity = dist.get('integrity', '')
    if not isinstance(integrity, str) or not any(item.startswith('sha512-') for item in integrity.split()):
        raise SafeError('Official Claude npm platform package is missing SHA-512 integrity')
    data = download(tarballs, limit=CLAUDE_ASSET_LIMIT)
    actual = 'sha512-' + base64.b64encode(hashlib.sha512(data).digest()).decode('ascii')
    if actual not in integrity.split():
        raise SafeError('Claude npm platform package integrity check failed')
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as archive:
            member = archive.getmember('package/claude')
            if not member.isfile() or not 0 < member.size <= CLAUDE_ASSET_LIMIT:
                raise SafeError('Unexpected Claude executable in official npm platform package')
            with archive.extractfile(member) as source, binary.open('wb') as target:
                shutil.copyfileobj(source, target)
    except (KeyError, tarfile.TarError):
        raise SafeError('Claude executable could not be read from the official npm platform package') from None


def sha256_file(path):
    sha = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            sha.update(chunk)
    return sha.hexdigest()


def publish_claude_binary(binary, release, checksum):
    if sha256_file(binary) != checksum:
        raise SafeError('Claude binary checksum mismatch')
    binary.chmod(0o700)
    actual = version(str(binary))
    if not actual or actual.split()[0] != release:
        raise SafeError('Verified Claude binary did not report the expected version on this Linux runtime')

    versions = HOME / '.local/share/claude/versions'
    launcher = HOME / '.local/bin/claude'
    versions.mkdir(parents=True, exist_ok=True)
    launcher.parent.mkdir(parents=True, exist_ok=True)
    if (launcher.is_symlink() and launcher.resolve().parent != versions.resolve()) or (
            not launcher.is_symlink() and launcher.exists()):
        raise SafeError('Existing Claude launcher preserved; resolve the conflict before rerunning')

    installed = versions / release
    if not installed.exists() and not installed.is_symlink():
        with tempfile.TemporaryDirectory(prefix='.claude-version-', dir=str(versions)) as temp:
            staged = Path(temp) / 'claude'
            shutil.copy2(binary, staged)
            try:
                os.link(staged, installed)
            except FileExistsError:
                pass  # The native updater may have published the same release.
    if installed.is_symlink() or not installed.is_file() or sha256_file(installed) != checksum:
        raise SafeError('Existing Claude version does not match the verified release; preserved')
    installed.chmod(0o700)
    if launcher.is_symlink():
        if launcher.resolve().parent != versions.resolve():
            raise SafeError('Existing Claude launcher preserved; resolve the conflict before rerunning')
        with tempfile.TemporaryDirectory(prefix='.claude-link-', dir=str(launcher.parent)) as temp:
            staged = Path(temp) / 'claude'
            staged.symlink_to(installed)
            os.replace(staged, launcher)
    else:
        try:
            launcher.symlink_to(installed)
        except FileExistsError:
            raise SafeError('Existing Claude launcher preserved; resolve the conflict before rerunning') from None
    return str(launcher), actual


def install_claude_release(release_dir=None):
    """Use the official stable release, optionally with metadata fetched on the client."""
    arch = {'x86_64': 'x64', 'amd64': 'x64', 'aarch64': 'arm64', 'arm64': 'arm64'}.get(platform.machine().lower())
    if not arch:
        raise SafeError('Claude native release does not support this CPU')
    target_platform = 'linux-' + arch
    if Path('/etc/alpine-release').exists() or any(Path('/lib').glob('ld-musl-*.so.1')):
        target_platform += '-musl'
    def metadata(name, url, limit):
        if release_dir is None:
            return download([url], limit=limit)
        try:
            with (release_dir / name).open('rb') as stream:
                data = stream.read(limit + 1)
        except OSError:
            raise SafeError('Claude release directory is missing required metadata') from None
        if len(data) > limit:
            raise SafeError('Claude release metadata exceeds the size limit')
        return data

    release = metadata('version.txt', CLAUDE_RELEASES + '/stable', 4096).decode('ascii').strip()
    if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', release):
        raise SafeError('Unrecognized official Claude stable version')
    release_url = CLAUDE_RELEASES + '/' + release
    raw_manifest = metadata('manifest.json', release_url + '/manifest.json', 2 * 1024 * 1024)
    manifest = json.loads(raw_manifest)
    if manifest.get('version', release) != release:
        raise SafeError('Claude manifest version does not match the requested stable release')
    entry = manifest.get('platforms', {}).get(target_platform, {})
    expected = entry.get('checksum', '')
    if not re.fullmatch(r'[a-fA-F0-9]{64}', expected) or entry.get('binary') != 'claude':
        raise SafeError('Missing platform checksum in official Claude manifest')
    with tempfile.TemporaryDirectory(prefix='claude-release-', dir=str(CONFIG)) as temp:
        stage = private_dir(temp)
        signed = bool(shutil.which('gpg'))
        if signed:
            key = metadata('claude-code.asc', CLAUDE_SIGNING_KEY, 65536)
            signature = metadata('manifest.json.sig', release_url + '/manifest.json.sig', 65536)
            verify_claude_manifest(stage, key, raw_manifest, signature)
        elif release_dir is not None or manifest.get('manifestSignatureEnforcement'):
            raise SafeError('Official Claude release requires signature verification; install distro gnupg and rerun')
        binary = stage / 'claude'
        bundled = release_dir / 'claude' if release_dir is not None else None
        if bundled is not None and bundled.is_file():
            if bundled.stat().st_size > CLAUDE_ASSET_LIMIT:
                raise SafeError('Claude release binary exceeds the size limit')
            shutil.copyfile(bundled, binary)
            source = 'local release bundle'
        else:
            try:
                raw = download([f'{release_url}/{target_platform}/claude'], limit=CLAUDE_ASSET_LIMIT)
            except SafeError:
                if not signed:
                    raise SafeError('Claude npm fallback requires GPG to verify the official release manifest') from None
                extract_claude_npm(release, target_platform, binary)
                source = 'official npm platform package'
            else:
                atomic_write(binary, raw)
                source = 'official CDN'
        path, actual = publish_claude_binary(binary, release, expected.lower())
        return {'path': path, 'version': actual, 'action': 'installed via ' + source}


def select_asset(assets, machine):
    mappings = {'aarch64': 'arm64', 'arm64': 'arm64', 'armv7l': 'armv7', 'armv6l': 'armv6',
                'i386': '386', 'i686': '386', 'ppc64le': 'ppc64le', 's390x': 's390x', 'riscv64': 'riscv64'}
    if machine in ('x86_64', 'amd64'):
        patterns = [r'^mihomo-linux-amd64-v1-v[\d.]+\.gz$', r'^mihomo-linux-amd64-compatible-v[\d.]+\.gz$']
    elif machine in mappings:
        arch = mappings[machine]
        patterns = [r'^mihomo-linux-' + arch + r'-v[\d.]+\.gz$']
        if arch.startswith('armv'):
            patterns.append(r'^mihomo-linux-arm32v' + arch[-1] + r'-v[\d.]+\.gz$')
    else:
        raise SafeError('No supported official Mihomo CPU architecture')
    for pattern in patterns:
        for asset in assets:
            if re.match(pattern, asset['name']):
                return asset
    raise SafeError('No compatible stable Mihomo asset found; check official release naming')


def mihomo_release():
    try:
        value = json.loads(download(['https://api.github.com/repos/MetaCubeX/mihomo/releases/latest'], limit=4 * 1024 * 1024))
        if value.get('prerelease') or value.get('draft') or not value.get('assets'):
            raise SafeError('No stable release metadata')
        return value['assets']
    except (SafeError, ValueError):
        # Official GitHub HTML is a fallback for unauthenticated API rate limiting.
        html = download(['https://github.com/MetaCubeX/mihomo/releases/latest'], limit=4 * 1024 * 1024).decode()
        match = re.search(r'/MetaCubeX/mihomo/releases/expanded_assets/(v[0-9.]+)', html)
        if not match:
            raise SafeError('Could not resolve official stable Mihomo release')
        tag = match.group(1)
        html = download(['https://github.com/MetaCubeX/mihomo/releases/expanded_assets/' + tag], limit=4 * 1024 * 1024).decode()
        paths = re.findall(r'href="(/MetaCubeX/mihomo/releases/download/[^"?]+)"', html)
        return [{'name': p.rsplit('/', 1)[-1], 'browser_download_url': 'https://github.com' + p} for p in paths]


def install_mihomo():
    from proxyctl import Manager
    manager = Manager()
    existing = manager.state.get('binary') or shutil.which('mihomo')
    target = HOME / '.local/bin/quick-server-mihomo'
    if not existing and target.exists():
        existing = str(target)
    if existing and version(existing, '-v'):
        return str(Path(existing).resolve())
    assets = mihomo_release()
    asset = select_asset(assets, platform.machine().lower())
    url = asset['browser_download_url']
    if not url.startswith('https://github.com/MetaCubeX/mihomo/releases/download/'):
        raise SafeError('Unexpected Mihomo release download host')
    raw = download([url], limit=128 * 1024 * 1024)
    expected = asset.get('digest')
    if expected and expected.startswith('sha256:'):
        if digest(raw) != expected.split(':', 1)[1]:
            raise SafeError('Mihomo release checksum mismatch')
    else:
        # Older GitHub releases may omit digests; use an official checksum asset when present.
        checksums = [a for a in assets if 'sha256' in a['name'].lower() or 'checksums' in a['name'].lower()]
        if checksums:
            text = download([checksums[0]['browser_download_url']], limit=2 * 1024 * 1024).decode()
            match = re.search(r'([0-9a-fA-F]{64})\s+\*?' + re.escape(asset['name']) + r'(?:\s|$)', text)
            if not match or match.group(1).lower() != digest(raw):
                raise SafeError('Mihomo official checksum missing or mismatched')
    with tempfile.TemporaryDirectory(prefix='mihomo-', dir=str(CONFIG)) as temp:
        candidate = Path(temp) / 'mihomo'
        atomic_write(candidate, gzip.decompress(raw), mode=0o700)
        if not version(str(candidate), '-v'):
            raise SafeError('Downloaded Mihomo cannot run on this kernel/CPU')
        atomic_write(target, candidate.read_bytes(), mode=0o700, keep_backup=True)
    return str(target)


def configure_proxy():
    binary = install_mihomo()
    command = [sys.executable, str(RUNTIME / 'proxyctl.py')]
    result = run(command + ['init', '--binary', binary], timeout=60)
    if result.returncode:
        raise SafeError('Mihomo configuration initialization failed; existing config preserved')
    result = run(command + ['start'], timeout=60)
    if result.returncode:
        raise SafeError('Mihomo installed but service failed to start')
    from proxyctl import Manager
    manager = Manager()
    return {'binary': binary, 'version': version(binary, '-v'), 'backend': manager.state['backend'],
            'port': manager.state['port'], 'api_port': manager.state['api_port'],
            'subscription_present': manager.subscription.exists(),
            'network_test': 'pending; import subscription and run proxy_ip',
            'persistence': 'user service; logout survival depends on linger' if manager.state['backend'] == 'systemd-user'
                           else 'independent supervisor; run proxy_start after container/host restart'}


def configure_mirrors():
    from mirrors import Mirrors
    manager = Mirrors()
    with file_lock(manager.root / 'mirrors.lock'):
        manager = Mirrors()
        manager.apply()
    # Direct-bypass existing selected custom mirrors only when their direct probe worked.
    hosts = [v['host'] for k, v in manager.results.items()
             if v.get('host') and v.get('ok') and k in ('pip', 'uv', 'npm')]
    from proxyctl import Manager
    proxy = Manager()
    if proxy.state:
        with file_lock(proxy.data / 'operation.lock'):
            proxy.recover()
            proxy.set_direct_hosts(hosts)
            if proxy.provider.exists():
                proxy.sync_codex_proxy()
    remaining = [name for name, value in manager.results.items() if value.get('ok') is False
                 and not (name == 'huggingface' and manager.results['huggingface_public']['ok'])]
    if remaining:
        raise SafeError('Could not verify software sources: ' + ', '.join(remaining) + '. See mirrors.json.')
    return manager.results


def verify():
    failures = []
    checks = """
test "$(locale charmap 2>/dev/null | tr '[:lower:]' '[:upper:]' | tr -d '-')" = UTF8 || exit 11
command -v codex >/dev/null && codex --version >/dev/null 2>&1 || exit 12
command -v claude >/dev/null && claude --version >/dev/null 2>&1 || exit 13
command -v cc-switch >/dev/null && cc-switch --version >/dev/null 2>&1 || exit 16
command -v agy >/dev/null && agy --version >/dev/null 2>&1 || exit 17
for c in proxy_on proxy_off proxy_help proxy_start proxy_stop proxy_restart proxy_status proxy_sub proxy_update proxy_clear proxy_codex proxy_nodes proxy_current proxy_select proxy_auto proxy_test proxy_ip quick_server_mirrors quick_server_hf_download; do
    command -v "$c" >/dev/null || exit 14
done
test -z "${http_proxy-}${https_proxy-}${HTTP_PROXY-}${HTTPS_PROXY-}${all_proxy-}${ALL_PROXY-}" || exit 15
"""
    for label, command in (('bash-login', ['bash', '-lc']), ('bash-interactive', ['bash', '-ic'])):
        try:
            result = run(command + [checks], timeout=45)
            if result.returncode:
                failures.append(label + ' failed check ' + str(result.returncode))
        except (OSError, subprocess.TimeoutExpired):
            failures.append(label + ' could not complete')
    if Path(os.environ.get('SHELL', '')).name == 'zsh':
        result = run(['zsh', '-lic', checks], timeout=45)
        if result.returncode:
            failures.append('zsh login failed check ' + str(result.returncode))
    missing = [c for c in ('curl', 'wget', 'git', 'jq', 'unzip') if not shutil.which(c)]
    if missing:
        failures.append('missing base tools: ' + ', '.join(missing))
    if failures:
        raise SafeError('; '.join(failures))
    return 'UTF-8, PATH, CLI versions, proxy functions and shell proxy checked in new shells'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--claude-release-dir', type=Path,
                        help='Private directory containing verified Claude release input files')
    args = parser.parse_args()
    if platform.system() != 'Linux':
        raise SafeError('Run bootstrap.sh on a Linux target')
    os.umask(0o077)
    private_dir(CONFIG)
    (HOME / '.local/bin').mkdir(parents=True, exist_ok=True)
    os.environ['PATH'] = str(HOME / '.local/bin') + os.pathsep + os.environ.get('PATH', '')
    with file_lock(CONFIG / 'setup.lock', seconds=1):
        step('detection', detect)
        step('runtime', install_runtime)
        step('shell', configure_shell)
        step('mihomo', configure_proxy)
        step('mirrors', configure_mirrors)
        step('codex', lambda: install_cli('codex'))
        step('claude', lambda: install_cli('claude', args.claude_release_dir))
        step('cc-switch', install_cc_switch)
        step('agy', lambda: install_cli('agy'))
        step('verification', verify)
    print('Private report: ' + str(CONFIG / 'report.json'))
    print('Import subscription: ~/proxy_import.sh')
    print('New shell proxy is OFF. An imported subscription also configures the Codex startup environment.')
    return 0 if all(value['ok'] for value in REPORT.values()) else 2


if __name__ == '__main__':
    try:
        sys.exit(main())
    except SafeError as exc:
        print('quick-server: ' + str(exc), file=sys.stderr)
        sys.exit(2)
    except Exception:
        print('quick-server: unexpected setup failure; private details suppressed', file=sys.stderr)
        sys.exit(2)
