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
import re
import secrets
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

from codex_proxy import PROXY_KEYS, configure as configure_codex_environment
from common import (HttpDownloadError, SafeError, atomic_write, backup, digest, fetch, file_lock,
                    free_ports, private_dir, read_json, safe_name, save_json)

GROUP = 'QS-PROXY'
AUTO = 'QS-AUTO'
PROVIDER = 'subscription'
NODE_PREFIX = 'QS-NODE '
SUBSCRIPTION_LABEL = (
    r'(?i)^(QS-NODE )?[ \t]*(剩余流量|流量剩余|距离下次重置剩余|下次重置剩余|下次重置|'
    r'流量重置|套餐到期|套餐有效期|订阅到期|到期时间|remaining (data|traffic|quota)|'
    r'traffic remaining|next reset|reset in|expiry|expires( at| on)?)[ \t]*[:：]'
)
LABEL_PATTERN = re.compile(SUBSCRIPTION_LABEL)
TEST_URL = 'https://www.gstatic.com/generate_204'
PRIVATE_NETS = ['127.0.0.0/8', '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16',
                '169.254.0.0/16', '100.64.0.0/10', '::1/128', 'fc00::/7', 'fe80::/10']
MIRROR_HOSTS = ['mirrors.tuna.tsinghua.edu.cn', 'pypi.tuna.tsinghua.edu.cn',
                'mirrors.ustc.edu.cn', 'registry.npmmirror.com']
PROXY_HELP = '''Quick Server 代理命令
导入     bash ~/proxy_import.sh [--file 私有文件 | --stdin]
状态     proxy_status  proxy_sub  proxy_current
选节点   proxy_nodes  proxy_select [编号或节点名]  proxy_auto
验证     proxy_test  proxy_ip
终端开关 proxy_on  proxy_off
临时转发 proxy_on --relay <SSH 转发端口>
后台服务 proxy_start  proxy_stop  proxy_restart
更新订阅 proxy_update
清理订阅 proxy_clear --yes
Codex    proxy_codex [apply|restart]
软件源   quick_server_mirrors [check|apply|official]
公开模型 quick_server_hf_download <repo_id> [files]

输入 proxy_select 时可选编号，0 表示自动选择，回车取消。
proxy_on 只开启当前终端的代理。导入和切换节点后可用 proxy_ip 验证出口。'''


def node_name(name):
    return name[len(NODE_PREFIX):] if name.startswith(NODE_PREFIX) else name


def relay_url(port):
    if not 1 <= port <= 65535:
        raise SafeError('SSH 转发端口应为 1–65535 之间的数字。')
    return f'http://127.0.0.1:{port}'


def show_nodes(nodes):
    for index, node in enumerate(nodes, 1):
        print(f'{index:>3}  {safe_name(node_name(node))}')


def node_by_number(value, nodes):
    if value.isdecimal() and len(value) <= len(str(len(nodes))):
        index = int(value)
        if index == 0:
            return AUTO
        if 1 <= index <= len(nodes):
            return nodes[index - 1]
    raise SafeError('请输入列表中的编号（0 为自动选择）。可运行 proxy_nodes 查看编号，或在 Shell 运行 proxy_test 测速。')


def choose_node(value, nodes):
    if value is not None:
        matches = [name for name in nodes if value in (name, node_name(name))]
        if len(matches) == 1:
            return matches[0]
        if not matches and value.isdecimal():
            return node_by_number(value, nodes)
        raise SafeError('无法匹配节点名。运行 proxy_nodes 查看可用编号和名称。')
    print('  0  自动选择')
    show_nodes(nodes)
    try:
        value = input('输入节点编号，回车取消：').strip()
    except EOFError:
        return None
    return node_by_number(value, nodes) if value else None


def clean_subscription(value):
    value = value.lstrip('\ufeff').strip()
    try:
        parts = urllib.parse.urlsplit(value)
        if parts.scheme in ('clash', 'clash-verge', 'clash-verge-rev'):
            value = urllib.parse.parse_qs(parts.query).get('url', [''])[0]
            parts = urllib.parse.urlsplit(value)
        if (parts.scheme == 'https' and parts.hostname and not parts.username and not parts.password
                and not any(ord(c) < 33 for c in value)):
            return value
    except ValueError:
        pass
    raise SafeError('请输入 HTTPS 订阅链接或 Clash 导入链接。')


def subscription_from_file(path):
    if not path.is_file():
        raise SafeError('订阅输入需要一个普通文件。')
    try:
        with path.open(encoding='utf-8-sig') as stream:
            document = stream.read(16385)
    except (OSError, UnicodeError):
        raise SafeError('无法读取订阅文件，请使用 UTF-8。') from None
    if len(document) > 16384:
        raise SafeError('订阅文件过长，请保留单条链接。')
    urls = set()
    for line in document.splitlines():
        line = line.strip()
        link = re.fullmatch(r'\[[^\]]+\]\((\S+)\)', line)
        candidate = (link[1] if link else line).strip('<>\x60')
        try:
            urls.add(clean_subscription(candidate))
        except SafeError:
            pass
    if len(urls) != 1:
        raise SafeError('订阅文件需包含一条可识别的 HTTPS 或 Clash 导入链接。')
    return urls.pop()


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
            'override': {'additional-prefix': NODE_PREFIX, 'skip-cert-verify': False},
        }}
        config['proxy-groups'] = [
            {'name': GROUP, 'type': 'select', 'proxies': [AUTO], 'use': [PROVIDER],
             'exclude-filter': SUBSCRIPTION_LABEL},
            {'name': AUTO, 'type': 'url-test', 'use': [PROVIDER], 'url': TEST_URL,
             'interval': 300 if health else 86400, 'lazy': True, 'tolerance': 50,
             'exclude-filter': SUBSCRIPTION_LABEL},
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
        raise SafeError('无法连接本机 Mihomo。可运行 proxy_start 启动服务。') from None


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
                    if nodes and all(n['name'].startswith(NODE_PREFIX) for n in nodes):
                        found = [n for n in nodes if not LABEL_PATTERN.match(n['name'])]
                        break
                except SafeError:
                    pass
                time.sleep(0.2)
            if not found:
                raise SafeError('订阅没有可选节点，或 Mihomo 未能加载订阅。请检查订阅后重试。')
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
        self.codex_env = (Path(os.environ.get('CODEX_HOME') or self.home / '.codex').expanduser()
                          if home is None else self.home / '.codex') / '.env'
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

    def write_config(self, keep_backup=True):
        value = config_for(self.state, self.provider if self.provider.exists() else None)
        save_json(self.config, value, keep_backup=keep_backup)
        self.state['config_sha256'] = digest(self.config.read_bytes())
        save_json(self.state_path, self.state)

    def initialize(self, binary):
        if self.state:
            self.refresh_config(binary=binary)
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

    def refresh_config(self, **changes):
        self.assert_owned()
        proposed = dict(self.state, **changes)
        provider = self.provider if self.provider.exists() else None
        if proposed == self.state and read_json(self.config) == config_for(proposed, provider):
            return
        was_live = self.live()
        selected = api(self.state, '/proxies/' + GROUP).get('now') if was_live and provider else None
        self.begin_transaction()
        try:
            self.state = proposed
            self.write_config()
            if was_live:
                self.reload()
                if provider is not None:
                    self.restore_selection(selected)
        except Exception:
            self.recover()
            raise SafeError('代理配置重载失败，已恢复原有配置。') from None
        self.journal.unlink()

    def set_direct_hosts(self, hosts):
        values = sorted(set(hosts))
        if values == self.state.get('direct_hosts', []):
            self.assert_owned()
            return
        self.refresh_config(direct_hosts=values)

    def restore_selection(self, selected):
        nodes = set(self.nodes())
        if not nodes:
            raise SafeError('Mihomo 未能加载可选节点。')
        for group in (GROUP, AUTO):
            members = api(self.state, '/proxies/' + group).get('all', [])
            if nodes.isdisjoint(members) or any(LABEL_PATTERN.match(name) for name in members):
                raise SafeError('Mihomo 未应用订阅信息过滤。')
        api(self.state, '/proxies/' + GROUP, 'PUT', {'name': selected if selected in nodes else AUTO})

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
                self.restore_selection(selected)
        except Exception:
            self.recover()
            raise SafeError('订阅更新失败，已恢复原有配置。') from None
        self.journal.unlink()

    def update(self, url=None):
        self.assert_owned()
        previous = read_json(self.subscription, {})
        url = clean_subscription(url or previous.get('url', ''))
        routes = [None]
        if self.live() and self.provider.exists():
            routes.append('http://127.0.0.1:' + str(self.state['port']))
        rejected = set()
        invalid_provider = False
        for route in routes:
            for agent in ('mihomo', 'clash-verge/mihomo'):
                try:
                    raw = fetch(url, proxy=route, timeout=20, headers={'User-Agent': agent})
                except HttpDownloadError as exc:
                    rejected.add(exc.status)
                    continue
                except SafeError:
                    break
                try:
                    self.install_subscription(url, raw)
                except SafeError:
                    invalid_provider = True
                    continue
                save_json(self.data / 'update-result.json', {'ok': True, 'time': int(time.time())})
                print('订阅已通过校验并更新。运行 proxy_nodes 查看节点。')
                return
        reason = ('已下载订阅，但 Mihomo 校验或应用失败' if invalid_provider
                  else '订阅站返回 HTTP ' + '/'.join(str(code) for code in sorted(rejected)) if rejected
                  else '订阅下载失败，请检查服务器到订阅站的连接和证书')
        save_json(self.data / 'update-result.json', {'ok': False, 'time': int(time.time()), 'reason': reason})
        state = '已保留现有订阅' if self.provider.exists() else '当前尚无订阅'
        raise SafeError(f'{reason}。{state}。')

    def codex_proxy(self):
        port = self.state['port'] if self.provider.exists() else None
        return configure_codex_environment(self.codex_env, port, self.bypass_value())

    def sync_codex_proxy(self):
        try:
            if self.codex_proxy() == 'custom':
                print('Codex 已有自定义代理，配置保持原样。')
        except (SafeError, OSError, UnicodeError):
            print('Codex 代理配置未同步。运行 proxy_codex 查看原因。', file=sys.stderr)

    def clear_subscription(self):
        self.assert_owned()
        snapshots = []
        for path in (self.subscription, self.provider, self.config):
            prefix = path.name + '.bak.'
            for copy in path.parent.glob(prefix + '*'):
                if copy.is_symlink() or not copy.is_file() or not copy.name[len(prefix):].isdecimal():
                    continue
                if path != self.config or PROVIDER in (read_json(copy).get('proxy-providers') or {}):
                    snapshots.append(copy)
        for path in (self.subscription, self.provider):
            if path.is_symlink() or (path.exists() and not path.is_file()):
                raise SafeError('订阅文件路径不是普通文件。')
        was_live = self.live()
        self.begin_transaction()
        try:
            self.subscription.unlink(missing_ok=True)
            self.provider.unlink(missing_ok=True)
            self.write_config(keep_backup=False)
            if was_live:
                self.reload()
                api(self.state, '/proxies/' + GROUP, 'PUT', {'name': 'DIRECT'})
        except Exception:
            self.recover()
            raise SafeError('清理订阅失败，已恢复原有配置。') from None
        self.journal.unlink()
        for path in [*snapshots, self.data / 'update-result.json']:
            path.unlink(missing_ok=True)

    def provider_names(self):
        if not self.provider.exists():
            return []
        for _ in range(20):
            nodes = api(self.state, '/providers/proxies/' + PROVIDER).get('proxies', [])
            if nodes:
                return [n['name'] for n in nodes]
            time.sleep(0.1)
        return []

    def nodes(self):
        return [name for name in self.provider_names() if not LABEL_PATTERN.match(name)]

    def current(self):
        proxies = api(self.state, '/proxies').get('proxies', {})
        chain, current = [], GROUP
        while current and current not in chain and len(chain) < 20:
            chain.append(current)
            current = proxies.get(current, {}).get('now')
        final = chain[-1]
        if final in (GROUP, AUTO) or LABEL_PATTERN.match(final):
            label = '等待可用节点'
        else:
            label = {'DIRECT': '直连', 'REJECT': '拒绝'}.get(final, safe_name(node_name(final)))
        mode = '（自动选择）' if AUTO in chain else '（手动选择）' if final.startswith(NODE_PREFIX) else ''
        print('当前节点  ' + label + mode)

    def sub_info(self, live=False):
        value = read_json(self.subscription)
        if not value:
            print('订阅  未导入。运行 bash ~/proxy_import.sh 导入后验证代理联网。')
            return
        url = value['url']
        print('订阅来源  %s（指纹 %s）\n订阅更新  %s' % (
            safe_name(urllib.parse.urlsplit(url).hostname), hashlib.sha256(url.encode()).hexdigest()[:12],
            time.strftime('%Y-%m-%d %H:%M:%S %z', time.localtime(value['updated']))))
        if live:
            # The provider keeps these display entries while both routing groups exclude them.
            labels = [safe_name(node_name(name)) for name in self.provider_names() if LABEL_PATTERN.match(name)]
            if labels:
                print('订阅信息  ' + '  |  '.join(labels))

    def status(self):
        live = self.live()
        backend = self.state.get('backend') or '未配置'
        print('代理服务  %s（%s）' % ('运行中' if live else '已停止或未就绪', backend))
        if self.state:
            print('本机端口  代理 %s  管理 API %s' % (self.state['port'], self.state['api_port']))
        values = [os.environ.get(k, '') for k in ('http_proxy', 'https_proxy', 'HTTP_PROXY',
                                                 'HTTPS_PROXY', 'all_proxy', 'ALL_PROXY')]
        expected = '127.0.0.1:' + str(self.state.get('port'))
        relay_port = os.environ.get('QUICK_SERVER_RELAY_PORT', '')
        via_relay = relay_port.isdecimal() and any(v == 'http://127.0.0.1:' + relay_port for v in values)
        status = '关闭' if not any(values) else ('开启（quick-server）' if any(expected in v for v in values) else '开启（其他代理）')
        if via_relay:
            status = '开启（SSH 转发到本机代理）'
        print('当前终端代理  ' + status)
        self.sub_info(live)
        result = read_json(self.data / 'update-result.json')
        if result:
            print('上次更新  ' + ('成功' if result['ok'] else '失败，已保留原订阅'))
        if live and not via_relay:
            self.current()

    def test(self):
        if not self.provider.exists():
            raise SafeError('请先运行 bash ~/proxy_import.sh 导入订阅，再测速。')
        # Do not alter the production core's history, including URLTest selection.
        with isolated_core(self.state['binary'], self.provider.read_bytes(), self.data) as (state, nodes):
            print(f'正在测试 {len(nodes)} 个节点，结果按延迟排序。', flush=True)
            def measure(node):
                name = node['name']
                encoded_name = urllib.parse.quote(name, safe='')
                query = urllib.parse.urlencode({'url': TEST_URL, 'timeout': 5000})
                path = f'/providers/proxies/{PROVIDER}/{encoded_name}/healthcheck?{query}'
                try:
                    value = api(state, path, timeout=7)
                    delay = value.get('delay')
                    return name, delay if isinstance(delay, (int, float)) and delay > 0 else None
                except SafeError:
                    return name, None
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(measure, nodes))
        results.sort(key=lambda row: (row[1] is None, row[1] or 0, row[0]))
        for name, delay in results:
            latency = f'{delay:>6.0f} ms' if delay is not None else '超时或不可用'
            print(latency + '  ' + safe_name(node_name(name)))

    def bypass_value(self):
        values = [os.environ.get('NO_PROXY', ''), os.environ.get('no_proxy', ''),
                  'localhost,127.0.0.1,::1,.localhost,.local,.lan'] + PRIVATE_NETS
        hosts = set(MIRROR_HOSTS + self.state.get('direct_hosts', []))
        values += sorted(hosts) + ['.' + host for host in sorted(hosts)]
        entries = dict.fromkeys(item.strip() for v in values for item in v.split(',') if item.strip())
        return ','.join(entries)

    def bypass(self):
        print(self.bypass_value())

    def ip(self, relay=None):
        if relay is not None:
            proxy = relay_url(relay)
        else:
            if not self.provider.exists():
                raise SafeError('请先运行 bash ~/proxy_import.sh 导入订阅，再检查出口。')
            proxies = api(self.state, '/proxies').get('proxies', {})
            node, visited = GROUP, set()
            while node in proxies and proxies[node].get('now') and node not in visited:
                visited.add(node)
                node = proxies[node]['now']
            # The global /proxies map can omit nodes supplied by a file provider.
            if node not in self.nodes():
                raise SafeError('当前没有可用的代理节点。运行 proxy_select 选择节点，或用 proxy_test 测速。')
            proxy = 'http://127.0.0.1:' + str(self.state['port'])
        for url in ('https://api.ipify.org', 'https://checkip.amazonaws.com'):
            try:
                value = fetch(url, proxy=proxy, limit=256, timeout=10).decode().strip()
                print('代理出口 IP  ' + str(ipaddress.ip_address(value)))
                return
            except (SafeError, ValueError):
                continue
        if relay is not None:
            raise SafeError('无法验证转发代理出口。请检查本机代理和 SSH 隧道。')
        raise SafeError('无法验证代理出口。可运行 proxy_test，或更换节点后重试。')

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
    parser.add_argument('command', choices=['help', 'init', 'start', 'stop', 'restart', 'status', 'sub',
                        'import', 'update', 'clear', 'codex', 'nodes', 'current', 'select', 'auto', 'test', 'ip',
                        'port', 'bypass', 'ready', '_supervise', '_rebind'])
    parser.add_argument('node', nargs='?')
    parser.add_argument('--binary')
    input_source = parser.add_mutually_exclusive_group()
    input_source.add_argument('--stdin', action='store_true', help='Read secret subscription from stdin, never argv')
    input_source.add_argument('--file', type=Path, help='Read one subscription from a private text or Markdown file')
    parser.add_argument('--yes', action='store_true', help='Confirm removing the managed subscription and backups')
    parser.add_argument('--relay', type=int, help='An explicit loopback HTTP port forwarded over SSH')
    args = parser.parse_args()
    os.umask(0o077)
    command = args.command
    if (args.file or args.stdin) and command != 'import':
        parser.error('--file and --stdin are only supported for import')
    if args.yes and command != 'clear':
        parser.error('--yes is only supported for clear')
    if command == 'clear' and not args.yes:
        raise SafeError('运行 proxy_clear --yes 可删除订阅及其备份。')
    if args.relay is not None and command not in ('ready', 'ip'):
        parser.error('--relay is only supported for ready and ip')
    if command == 'help':
        print(PROXY_HELP)
        return
    manager = Manager()
    if command == '_supervise':
        manager.supervise()
        return
    if command in ('init', 'start', 'stop', 'restart', 'import', 'update', 'clear', '_rebind'):
        url = None
        if command == 'import':
            if args.file:
                url = subscription_from_file(args.file)
            elif args.stdin:
                url = sys.stdin.readline(16385)
                if len(url) > 16384:
                    raise SafeError('订阅链接过长。')
            else:
                # getpass must never fall back to echoing a secret to a captured stream.
                try:
                    import warnings
                    # A controlling TTY is not seekable. Let getpass open it for unbuffered I/O.
                    with open('/dev/tty', 'rb', buffering=0), warnings.catch_warnings():
                        warnings.simplefilter('error', getpass.GetPassWarning)
                        url = getpass.getpass('粘贴 HTTPS 订阅链接并回车（输入隐藏）：')
                except EOFError:
                    raise SafeError('已取消订阅导入。') from None
                except (OSError, getpass.GetPassWarning):
                    raise SafeError('当前会话没有可用的交互终端。请用 ssh -tt，或用 --stdin 从私有文件导入。') from None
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
            elif command == 'clear':
                manager.clear_subscription()
                print('订阅、节点文件和备份已清理。可重新导入。')
            elif command == '_rebind':
                manager.rebind()
            else:
                if command in ('stop', 'restart'):
                    manager.stop()
                if command in ('start', 'restart'):
                    manager.start()
            if command in ('import', 'update', 'clear', 'start', 'restart', '_rebind'):
                manager.sync_codex_proxy()
        if command in ('start', 'restart'):
            manager.wait_ready()
            manager.status()
        elif command == 'stop':
            print('代理服务已停止。')
        return
    if command == 'status':
        manager.status()
    elif command == 'codex':
        action = args.node or 'apply'
        if action not in ('apply', 'restart'):
            raise SafeError('用法：proxy_codex [apply|restart]')
        with file_lock(manager.data / 'operation.lock'):
            manager.recover()
            manager.assert_owned()
            result = manager.codex_proxy()
        messages = {'configured': 'Codex 已配置本机 Mihomo 代理。', 'off': '当前没有订阅，已撤销 quick-server 的 Codex 代理。',
                    'custom': 'Codex 使用自定义代理配置。'}
        print(messages[result])
        if action == 'restart':
            if result == 'custom':
                raise SafeError('请检查 Codex .env 的自定义代理后重启。')
            try:
                env = {key: value for key, value in os.environ.items() if key.lower() not in PROXY_KEYS}
                process = subprocess.run(['codex', 'app-server', 'daemon', 'restart'], timeout=45, env=env,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (OSError, subprocess.TimeoutExpired):
                raise SafeError('Codex 共享后台重启失败，请查看本机 Codex 版本与进程状态。') from None
            if process.returncode:
                raise SafeError('Codex 共享后台重启失败，请查看本机 Codex 版本与进程状态。')
            print('Codex 共享后台已重启。')
    elif command == 'sub':
        manager.sub_info(manager.live())
    elif command == 'port':
        print(manager.state['port'])
    elif command == 'bypass':
        manager.bypass()
    elif command == 'ready':
        if args.relay is not None:
            relay_url(args.relay)
            try:
                with socket.create_connection(('127.0.0.1', args.relay), timeout=2):
                    pass
            except OSError:
                raise SafeError('SSH 转发端口不可达。请先在本机启动 SSH 隧道。') from None
        elif not manager.live() or not manager.provider.exists():
            raise SafeError('请先运行 proxy_start 启动服务，并用 bash ~/proxy_import.sh 导入订阅。')
    elif command == 'nodes':
        nodes = manager.nodes()
        if nodes:
            print(f'可选节点（{len(nodes)} 个），可用 proxy_select <编号或节点名> 切换。')
            show_nodes(nodes)
        else:
            print('暂无可选节点。运行 bash ~/proxy_import.sh 导入订阅。')
    elif command == 'current':
        manager.current()
    elif command in ('select', 'auto'):
        nodes = manager.nodes()
        if not nodes:
            raise SafeError('暂无可选节点。运行 bash ~/proxy_import.sh 导入订阅。')
        name = AUTO if command == 'auto' else choose_node(args.node, nodes)
        if name is None:
            print('已取消节点选择。')
            return
        api(manager.state, '/proxies/' + GROUP, 'PUT', {'name': name})
        manager.current()
    elif command == 'test':
        manager.test()
    elif command == 'ip':
        manager.ip(args.relay)


if __name__ == '__main__':
    try:
        main()
    except SafeError as exc:
        print('quick-server: ' + str(exc), file=sys.stderr)
        sys.exit(2)
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception:
        print('quick-server: 操作失败。可运行 proxy_status 检查服务。', file=sys.stderr)
        sys.exit(2)
