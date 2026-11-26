#!/usr/bin/env python3
"""User-owned Mihomo: private file providers, transactional updates and supervision."""
import argparse
import base64
import concurrent.futures
import contextlib
import getpass
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import secrets
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

from common import (SafeError, atomic_write, backup, digest, fetch, file_lock,
                    free_ports, private_dir, read_json, safe_name, save_json)

GROUP = 'QS-PROXY'
AUTO = 'QS-AUTO'
PROVIDER = 'subscription'
TEST_URL = 'https://www.gstatic.com/generate_204'
PRIVATE_NETS = ['127.0.0.0/8', '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16',
                '169.254.0.0/16', '100.64.0.0/10', '::1/128', 'fc00::/7', 'fe80::/10']
MIRROR_HOSTS = ['mirrors.tuna.tsinghua.edu.cn', 'pypi.tuna.tsinghua.edu.cn',
                'mirrors.ustc.edu.cn', 'registry.npmmirror.com']


def clean_subscription(value):
    value = value.strip()
    parts = urllib.parse.urlsplit(value)
    if parts.scheme in ('clash', 'clash-verge', 'clash-verge-rev'):
        value = urllib.parse.parse_qs(parts.query).get('url', [''])[0]
        parts = urllib.parse.urlsplit(value)
    if (parts.scheme != 'https' or not parts.hostname or parts.username or parts.password
            or any(ord(c) < 33 for c in value)):
        raise SafeError('Subscription must be an HTTPS URL (or a Clash install-config link)')
    return value


def config_for(state, provider=None, health=True):
    rules = ['DOMAIN,localhost,DIRECT', 'DOMAIN-SUFFIX,local,DIRECT',
             'DOMAIN-SUFFIX,localhost,DIRECT', 'DOMAIN-SUFFIX,lan,DIRECT']
    hosts = sorted(set(MIRROR_HOSTS + state.get('direct_hosts', [])))
    rules += ['DOMAIN-SUFFIX,' + h + ',DIRECT' for h in hosts]
    rules += [('IP-CIDR6,' if ':' in net else 'IP-CIDR,') + net + ',DIRECT' for net in PRIVATE_NETS]
    rules += ['MATCH,' + GROUP]
    config = {
        'mixed-port': state['port'], 'allow-lan': False, 'bind-address': '127.0.0.1',
        'external-controller': '127.0.0.1:' + str(state['api_port']), 'secret': state['secret'],
        'mode': 'rule', 'log-level': 'silent', 'ipv6': False,
        'tun': {'enable': False}, 'dns': {'enable': False},
        'profile': {'store-selected': True}, 'rules': rules,
        'proxy-groups': [{'name': GROUP, 'type': 'select', 'proxies': ['DIRECT']}],
    }
    if provider is not None:
        config['proxy-providers'] = {PROVIDER: {
            'type': 'file', 'path': str(provider),
            'health-check': {'enable': health, 'url': TEST_URL, 'interval': 300,
                             'timeout': 5000, 'lazy': True},
            'override': {'additional-prefix': 'QS-NODE ', 'skip-cert-verify': False},
        }}
        config['proxy-groups'] = [
            {'name': GROUP, 'type': 'select', 'proxies': [AUTO], 'use': [PROVIDER]},
            {'name': AUTO, 'type': 'url-test', 'use': [PROVIDER], 'url': TEST_URL,
             'interval': 300 if health else 86400, 'lazy': True, 'tolerance': 50},
        ]
    return config


def api(state, path, method='GET', body=None, timeout=8):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request('http://127.0.0.1:%d%s' % (state['api_port'], path),
                                 data=data, method=method,
                                 headers={'Authorization': 'Bearer ' + state['secret'],
                                          'Content-Type': 'application/json'})
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as response:
            raw = response.read(8 * 1024 * 1024)
            return json.loads(raw) if raw else {}
    except Exception:
        raise SafeError('Mihomo localhost API request failed') from None


def terminate(proc, group=False):
    if proc.poll() is None:
        if group and os.name == 'posix':
            os.killpg(proc.pid, signal.SIGTERM)
        else:
            proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            if group and os.name == 'posix':
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
            proc.wait(timeout=5)


def parent_death_signal(parent):
    # Linux-only helpers run this before exec, before any worker pool is created.
    # A killed validator/watchdog must not leave a detached core holding its ports.
    import ctypes
    if ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGTERM, 0, 0, 0) != 0:
        os._exit(126)
    if os.getppid() != parent:
        os._exit(126)


def core_process(args):
    from functools import partial
    kwargs = {'preexec_fn': partial(parent_death_signal, os.getpid())} if sys.platform.startswith('linux') else {}
    return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, **kwargs)


@contextlib.contextmanager
def isolated_core(binary, raw, parent):
    """Validate with real provider parser; never load a subscription as a main config."""
    with tempfile.TemporaryDirectory(prefix='validate-', dir=str(parent)) as temp:
        stage = private_dir(temp)
        provider = stage / 'nodes.yaml'
        atomic_write(provider, raw)
        port, api_port = free_ports((0, 0))
        state = {'port': port, 'api_port': api_port, 'secret': secrets.token_urlsafe(32)}
        config = stage / 'config.yaml'
        save_json(config, config_for(state, provider, health=False))
        args = [binary, '-d', str(stage), '-f', str(config)]
        try:
            checked = subprocess.run(args + ['-t'], stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, timeout=30)
            if checked.returncode:
                raise SafeError('Candidate configuration rejected by Mihomo')
            proc = core_process(args)
        except (OSError, subprocess.TimeoutExpired):
            raise SafeError('Could not execute candidate Mihomo core') from None
        try:
            deadline = time.monotonic() + 15
            found = None
            while time.monotonic() < deadline and proc.poll() is None:
                try:
                    nodes = api(state, '/providers/proxies/' + PROVIDER, timeout=1).get('proxies', [])
                    if nodes and all(n['name'].startswith('QS-NODE ') for n in nodes):
                        found = nodes
                        break
                except SafeError:
                    pass
                time.sleep(0.2)
            if not found:
                raise SafeError('Subscription has no usable nodes or the candidate core could not start')
            yield state, found
        finally:
            terminate(proc)


def process_identity(pid):
    try:
        # comm may contain spaces and parentheses; fields after its last ')' are stable.
        text = Path('/proc/%d/stat' % pid).read_text()
        return text[text.rfind(')') + 2:].split()[19]
    except (OSError, IndexError):
        return None


class Manager:
    def __init__(self, home=None):
        self.home = Path(home) if home else Path.home()
        self.root = self.home / '.config/mihomo'
        self.data = private_dir(self.root / 'quick-server')
        self.config = self.root / 'quick-server.yaml'
        self.state_path = self.data / 'state.json'
        self.provider = self.data / 'providers/subscription.yaml'
        self.subscription = self.data / 'subscription.json'
        self.journal = self.data / 'transaction.json'
        self.pid_file = self.data / 'supervisor.json'
        self.script = Path(__file__).resolve()
        self.state = read_json(self.state_path, {})

    def assert_owned(self):
        if not self.state or self.state.get('owner') != 'quick-server-v1':
            raise SafeError('Mihomo is not initialized by quick-server')
        if not self.config.exists() or digest(self.config.read_bytes()) != self.state.get('config_sha256'):
            raise SafeError('Managed main config was changed; preserve it and review before rerunning')

    def write_config(self):
        value = config_for(self.state, self.provider if self.provider.exists() else None)
        save_json(self.config, value, keep_backup=True)
        self.state['config_sha256'] = digest(self.config.read_bytes())
        save_json(self.state_path, self.state)

    def initialize(self, binary):
        if self.state:
            self.assert_owned()
            if self.state['binary'] != binary:
                self.state['binary'] = binary
                save_json(self.state_path, self.state, keep_backup=True)
            return
        if self.config.exists():
            raise SafeError('Existing unmanaged quick-server.yaml preserved')
        port, api_port = free_ports()
        self.state = {'owner': 'quick-server-v1', 'binary': binary,
                      'port': port, 'api_port': api_port,
                      'secret': secrets.token_urlsafe(36), 'backend': 'supervisor'}
        self.write_config()

    def live(self):
        try:
            return bool(api(self.state, '/version', timeout=1).get('version'))
        except (SafeError, KeyError):
            return False

    def supervisor_pid(self):
        info = read_json(self.pid_file, {})
        pid = info.get('pid', 0)
        if pid < 2 or process_identity(pid) != info.get('identity'):
            return None
        try:
            argv = Path('/proc/%d/cmdline' % pid).read_bytes().split(b'\0')
            if os.fsencode(str(self.script)) in argv and b'_supervise' in argv:
                return pid
        except OSError:
            pass
        return None

    def setup_systemd(self):
        # A running systemd PID 1 is insufficient: a user manager must be reachable.
        try:
            result = subprocess.run(['systemctl', '--user', 'show-environment'],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8)
            if result.returncode:
                return False
        except (OSError, subprocess.TimeoutExpired):
            return False
        unit = self.home / '.config/systemd/user/quick-server-proxy.service'
        if unit.exists() and '# quick-server managed' not in unit.read_text():
            raise SafeError('Unmanaged systemd unit preserved')
        def quote(value):
            return '"' + str(value).replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%') + '"'
        content = ('# quick-server managed\n[Unit]\nDescription=Quick Server localhost proxy\n'
                   'StartLimitIntervalSec=300\nStartLimitBurst=3\n'
                   '[Service]\nType=simple\nUMask=0077\nRestart=on-failure\nRestartSec=5\n'
                   'KillMode=control-group\nTimeoutStopSec=20\nStandardOutput=null\nStandardError=null\n'
                   'ExecStart=' + quote(sys.executable) + ' ' + quote(self.script) + ' _supervise\n'
                   '[Install]\nWantedBy=default.target\n')
        if unit.exists() and unit.read_text() != content and digest(unit.read_bytes()) != self.state.get('unit_sha256'):
            raise SafeError('User-modified systemd unit preserved')
        atomic_write(unit, content, keep_backup=True)
        for command in (['daemon-reload'], ['enable', 'quick-server-proxy.service']):
            result = subprocess.run(['systemctl', '--user'] + command, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=15)
            if result.returncode:
                raise SafeError('systemd user service setup failed')
        self.state['backend'] = 'systemd-user'
        self.state['unit_sha256'] = digest(unit.read_bytes())
        save_json(self.state_path, self.state)
        return True

    def rebind(self):
        self.assert_owned()
        if self.live():
            return
        ports = free_ports((self.state['port'], self.state['api_port']))
        if ports != [self.state['port'], self.state['api_port']]:
            self.state['port'], self.state['api_port'] = ports
            self.write_config()

    def start(self):
        self.assert_owned()
        if self.supervisor_pid():
            return
        self.rebind()
        if self.state['backend'] == 'systemd-user':
            result = subprocess.run(['systemctl', '--user', 'start', 'quick-server-proxy.service'],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=25)
            if result.returncode:
                raise SafeError('Cannot start systemd user service')
        else:
            subprocess.Popen([sys.executable, str(self.script), '_supervise'],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)

    def stop(self):
        if self.state.get('backend') == 'systemd-user':
            result = subprocess.run(['systemctl', '--user', 'stop', 'quick-server-proxy.service'],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
            if result.returncode:
                raise SafeError('Cannot stop systemd user service')
        else:
            pid = self.supervisor_pid()
            if pid:
                os.kill(pid, signal.SIGTERM)
                for _ in range(120):
                    if self.supervisor_pid() != pid:
                        return
                    time.sleep(0.1)
                raise SafeError('Supervisor did not stop within 12 seconds')

    def wait_ready(self):
        for _ in range(100):
            self.state = read_json(self.state_path, self.state)
            if self.live():
                return
            time.sleep(0.2)
        raise SafeError('Proxy did not become healthy; inspect private service status')

    def reload(self):
        api(self.state, '/configs?force=true', 'PUT', {'path': str(self.config)})

    def recover(self):
        journal = read_json(self.journal)
        if journal is None:
            return
        # Fixed keys only: a modified journal cannot write arbitrary paths.
        for key, path in self.transaction_files().items():
            encoded = journal[key]
            if encoded is None:
                if path.is_symlink():
                    raise SafeError('Refusing transaction restore over symlink')
                if path.exists():
                    path.unlink()
            else:
                atomic_write(path, base64.b64decode(encoded))
        self.state = read_json(self.state_path, {})
        if self.live():
            self.reload()
        self.journal.unlink()

    def transaction_files(self):
        return {'config': self.config, 'state': self.state_path,
                'provider': self.provider, 'subscription': self.subscription}

    def begin_transaction(self):
        journal = {key: base64.b64encode(path.read_bytes()).decode() if path.exists() else None
                   for key, path in self.transaction_files().items()}
        save_json(self.journal, journal)

    def set_direct_hosts(self, hosts):
        self.assert_owned()
        if sorted(set(hosts)) == self.state.get('direct_hosts', []):
            return
        was_live = self.live()
        self.begin_transaction()
        try:
            self.state['direct_hosts'] = sorted(set(hosts))
            self.write_config()
            if was_live:
                self.reload()
        except Exception:
            self.recover()
            raise SafeError('Direct mirror rules failed; previous configuration restored') from None
        self.journal.unlink()

    def install_subscription(self, url, raw):
        self.assert_owned()
        with isolated_core(self.state['binary'], raw, self.data):
            pass
        was_live = self.live()
        selected = None
        if was_live:
            selected = api(self.state, '/proxies/' + GROUP).get('now')
        self.begin_transaction()
        try:
            atomic_write(self.provider, raw, keep_backup=True)
            self.write_config()
            save_json(self.subscription, {'url': url, 'updated': int(time.time())}, keep_backup=True)
            if was_live:
                self.reload()
                nodes = self.nodes()
                if not nodes:
                    raise SafeError('New provider did not load')
                if selected == AUTO or selected in nodes:
                    api(self.state, '/proxies/' + GROUP, 'PUT', {'name': selected})
        except Exception:
            self.recover()
            raise SafeError('Subscription update failed; previous configuration restored') from None
        self.journal.unlink()

    def update(self, url=None):
        self.assert_owned()
        previous = read_json(self.subscription, {})
        url = clean_subscription(url or previous.get('url', ''))
        routes = [None]
        if self.live() and self.provider.exists():
            routes.append('http://127.0.0.1:' + str(self.state['port']))
        for route in routes:
            try:
                raw = fetch(url, proxy=route, timeout=20, headers={'User-Agent': 'clash-verge/mihomo'})
                self.install_subscription(url, raw)
                save_json(self.data / 'update-result.json', {'ok': True, 'time': int(time.time())})
                print('Subscription validated and updated.')
                return
            except SafeError:
                continue
        save_json(self.data / 'update-result.json', {'ok': False, 'time': int(time.time()),
                                                    'reason': 'download-or-validation'})
        raise SafeError('Subscription download/validation failed; previous subscription preserved')

    def nodes(self):
        for _ in range(20):
            nodes = api(self.state, '/providers/proxies/' + PROVIDER).get('proxies', [])
            if nodes:
                return [n['name'] for n in nodes]
            time.sleep(0.1)
        return []

    def current(self):
        proxies = api(self.state, '/proxies').get('proxies', {})
        chain, current = [], GROUP
        while current and current not in chain and len(chain) < 20:
            chain.append(current)
            current = proxies.get(current, {}).get('now')
        print(' -> '.join(safe_name(n) for n in chain))

    def sub_info(self):
        value = read_json(self.subscription)
        if not value:
            print('Subscription: absent; proxy network verification is pending.')
            return
        url = value['url']
        print('Subscription: host=%s fingerprint=%s updated=%s' % (
            safe_name(urllib.parse.urlsplit(url).hostname), hashlib.sha256(url.encode()).hexdigest()[:12],
            time.strftime('%Y-%m-%d %H:%M:%S %z', time.localtime(value['updated']))))

    def status(self):
        live = self.live()
        print('Service: %s; backend=%s' % ('running' if live else 'stopped/unhealthy', self.state.get('backend')))
        print('Localhost ports: proxy=%s API=%s' % (self.state.get('port'), self.state.get('api_port')))
        values = [os.environ.get(k, '') for k in ('http_proxy', 'https_proxy', 'HTTP_PROXY',
                                                 'HTTPS_PROXY', 'all_proxy', 'ALL_PROXY')]
        expected = '127.0.0.1:' + str(self.state.get('port'))
        status = 'off' if not any(values) else ('on (quick-server)' if any(expected in v for v in values) else 'on (other)')
        print('Current shell proxy: ' + status)
        self.sub_info()
        result = read_json(self.data / 'update-result.json')
        if result:
            print('Last update: ' + ('OK' if result['ok'] else 'FAILED; previous configuration retained'))
        if live:
            self.current()

    def test(self):
        if not self.provider.exists():
            raise SafeError('No subscription; proxy network verification is pending')
        # Do not alter the production core's history, including URLTest selection.
        with isolated_core(self.state['binary'], self.provider.read_bytes(), self.data) as (state, nodes):
            def measure(node):
                name = node['name']
                query = urllib.parse.urlencode({'url': TEST_URL, 'timeout': 5000})
                try:
                    value = api(state, '/proxies/' + urllib.parse.quote(name, safe='') + '/delay?' + query, timeout=7)
                    delay = value.get('delay')
                    return name, delay if isinstance(delay, (int, float)) and delay > 0 else None
                except SafeError:
                    return name, None
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(measure, nodes))
        results.sort(key=lambda row: (row[1] is None, row[1] or 0, row[0]))
        for name, delay in results:
            print(('%6d ms' % delay if delay is not None else ' timeout ') + '  ' + safe_name(name))

    def bypass(self):
        values = [os.environ.get('NO_PROXY', ''), os.environ.get('no_proxy', ''),
                  'localhost,127.0.0.1,::1,.localhost,.local,.lan'] + PRIVATE_NETS
        hosts = set(MIRROR_HOSTS + self.state.get('direct_hosts', []))
        values += sorted(hosts) + ['.' + host for host in sorted(hosts)]
        entries = dict.fromkeys(item.strip() for v in values for item in v.split(',') if item.strip())
        print(','.join(entries))

    def ip(self):
        if not self.provider.exists():
            raise SafeError('No subscription; proxy network verification is pending')
        proxies = api(self.state, '/proxies').get('proxies', {})
        node, visited = GROUP, set()
        while node in proxies and proxies[node].get('now') and node not in visited:
            visited.add(node)
            node = proxies[node]['now']
        if node not in proxies or proxies[node].get('type', '').lower() in ('direct', 'reject', 'compatible'):
            raise SafeError('No proxy node is selected')
        proxy = 'http://127.0.0.1:' + str(self.state['port'])
        for url in ('https://api.ipify.org', 'https://checkip.amazonaws.com'):
            try:
                value = fetch(url, proxy=proxy, limit=256, timeout=10).decode().strip()
                print('Proxy exit IP: ' + str(ipaddress.ip_address(value)))
                return
            except (SafeError, ValueError):
                continue
        raise SafeError('Proxy exit IP verification failed')

    def supervise(self):
        """One session-independent watchdog; its own lock survives a manager exit."""
        with file_lock(self.data / 'supervisor.lock', seconds=1):
            save_json(self.pid_file, {'pid': os.getpid(), 'identity': process_identity(os.getpid())})
            stopping = []
            def stop_signal(signum, frame):
                stopping.append(True)
            signal.signal(signal.SIGTERM, stop_signal)
            signal.signal(signal.SIGINT, stop_signal)
            failures, next_update, updater, proc = 0, time.monotonic() + 60, None, None
            try:
                with file_lock(self.data / 'operation.lock'):
                    self.recover()
                while not stopping:
                    self.state = read_json(self.state_path)
                    self.assert_owned()
                    proc = core_process([self.state['binary'], '-d', str(self.root), '-f', str(self.config)])
                    started = time.monotonic()
                    while proc.poll() is None and not stopping:
                        if updater and updater.poll() is None and time.monotonic() - update_started > 240:
                            terminate(updater, group=True)
                        if time.monotonic() >= next_update:
                            sub = read_json(self.subscription, {})
                            if (sub and time.time() - sub.get('updated', 0) >= 21600
                                    and (updater is None or updater.poll() is not None)):
                                updater = subprocess.Popen([sys.executable, str(self.script), 'update'],
                                                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                                           stderr=subprocess.DEVNULL, start_new_session=True)
                                update_started = time.monotonic()
                            next_update = time.monotonic() + 21600
                        time.sleep(0.5)
                    terminate(proc)
                    if stopping:
                        break
                    failures = failures + 1 if time.monotonic() - started < 30 else 1
                    if failures > 5:
                        raise SafeError('Core repeatedly failed to start')
                    # Another process may have taken a port between bind check and launch.
                    rebound = subprocess.Popen([sys.executable, str(self.script), '_rebind'],
                                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    deadline = time.monotonic() + 150
                    try:
                        while rebound.poll() is None and not stopping and time.monotonic() < deadline:
                            time.sleep(0.2)
                    finally:
                        terminate(rebound)
                    for _ in range(failures * 4):
                        if stopping:
                            break
                        time.sleep(0.5)
            finally:
                if updater:
                    terminate(updater, group=True)
                if proc:
                    terminate(proc)
                if self.pid_file.exists():
                    self.pid_file.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['init', 'start', 'stop', 'restart', 'status', 'sub',
                        'import', 'update', 'nodes', 'current', 'select', 'auto', 'test', 'ip',
                        'port', 'bypass', 'ready', '_supervise', '_rebind'])
    parser.add_argument('node', nargs='?')
    parser.add_argument('--binary')
    parser.add_argument('--stdin', action='store_true', help='Read secret subscription from stdin, never argv')
    args = parser.parse_args()
    os.umask(0o077)
    manager = Manager()
    command = args.command
    if command == '_supervise':
        manager.supervise()
        return
    if command in ('init', 'start', 'stop', 'restart', 'import', 'update', '_rebind'):
        url = None
        if command == 'import':
            if args.stdin:
                url = sys.stdin.readline(16384)
            else:
                # getpass must never fall back to echoing a secret to a captured stream.
                try:
                    import warnings
                    with open('/dev/tty', 'r+') as tty:
                        with warnings.catch_warnings():
                            warnings.simplefilter('error', getpass.GetPassWarning)
                            url = getpass.getpass('Paste HTTPS subscription (hidden): ', stream=tty)
                except (OSError, getpass.GetPassWarning):
                    raise SafeError('Interactive TTY required; use --stdin with a private input file')
            url = clean_subscription(url)
        with file_lock(manager.data / 'operation.lock'):
            manager.recover()
            if command == 'init':
                if not args.binary:
                    raise SafeError('init requires --binary')
                manager.initialize(str(Path(args.binary).resolve()))
                if not manager.supervisor_pid():
                    manager.setup_systemd()
            elif command in ('import', 'update'):
                manager.update(url)
            elif command == '_rebind':
                manager.rebind()
            else:
                if command in ('stop', 'restart'):
                    manager.stop()
                if command in ('start', 'restart'):
                    manager.start()
        if command in ('start', 'restart'):
            manager.wait_ready()
            manager.status()
        return
    if command == 'status':
        manager.status()
    elif command == 'sub':
        manager.sub_info()
    elif command == 'port':
        print(manager.state['port'])
    elif command == 'bypass':
        manager.bypass()
    elif command == 'ready':
        if not manager.live() or not manager.provider.exists():
            raise SafeError('Start the service and import a subscription before enabling shell proxy')
    elif command == 'nodes':
        for name in manager.nodes():
            print(safe_name(name))
    elif command == 'current':
        manager.current()
    elif command in ('select', 'auto'):
        nodes = manager.nodes()
        name = AUTO if command == 'auto' else args.node
        if not name:
            for index, node in enumerate(nodes, 1):
                print('%d: %s' % (index, safe_name(node)))
            try:
                index = int(input('Node number: '))
                if index < 1:
                    raise ValueError()
                name = nodes[index - 1]
            except (ValueError, IndexError, EOFError):
                raise SafeError('Invalid node number')
        if name != AUTO and name not in nodes:
            raise SafeError('Unknown node name')
        api(manager.state, '/proxies/' + GROUP, 'PUT', {'name': name})
        manager.current()
    elif command == 'test':
        manager.test()
    elif command == 'ip':
        manager.ip()


if __name__ == '__main__':
    try:
        main()
    except SafeError as exc:
        print('quick-server: ' + str(exc), file=sys.stderr)
        sys.exit(2)
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception:
        print('quick-server: operation failed; private state preserved (details suppressed)', file=sys.stderr)
        sys.exit(2)
