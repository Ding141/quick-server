import base64
import contextlib
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import codex_proxy
import common
import mirrors
import proxyctl

spec = importlib.util.spec_from_file_location('qs_setup', Path(__file__).resolve().parents[1] / 'scripts/setup.py')
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)

SAMPLE = b'''proxies:
  - name: sample
    type: ss
    server: 127.0.0.1
    port: 9
    cipher: aes-128-gcm
    password: test-only
'''
URI = b'ss://' + base64.urlsafe_b64encode(b'aes-128-gcm:test-only').rstrip(b'=') + b'@127.0.0.1:9#sample\n'
LABEL_NAME = '剩余流量：10 GB'
MIXED_NODES = json.dumps({'proxies': [
    {'name': name, 'type': 'ss', 'server': '127.0.0.1', 'port': 9,
     'cipher': 'aes-128-gcm', 'password': 'test-only'}
    for name in (LABEL_NAME, '套餐到期：2030-01-01', '香港01', '日本01')
]}, ensure_ascii=False).encode('utf-8')


class PrivateFiles(unittest.TestCase):
    def test_atomic_write_backup_and_idempotency(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'private.json'
            common.atomic_write(path, 'one', keep_backup=True)
            common.atomic_write(path, 'two', keep_backup=True)
            common.atomic_write(path, 'two', keep_backup=True)
            self.assertEqual(path.read_text(), 'two')
            backups = list(path.parent.glob('*.bak.*'))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_text(), 'one')

    def test_ports_do_not_collide(self):
        with socket.socket() as occupied:
            occupied.bind(('127.0.0.1', 0))
            port = occupied.getsockname()[1]
            a, b = common.free_ports((port, port))
            self.assertNotEqual(a, b)
            self.assertNotIn(port, (a, b))

    def test_terminal_escape(self):
        self.assertNotIn('\x1b', common.safe_name('node\x1b[2J\n'))
        self.assertNotIn('\n', common.safe_name('node\n'))
        self.assertEqual(common.safe_name('香港01 🇭🇰'), '香港01 🇭🇰')
        self.assertEqual(common.safe_name('节点\u202e'), '节点\\u202e')

    def test_plain_http_refused(self):
        with self.assertRaises(common.SafeError):
            common.fetch('http://example.invalid/secret')

    def test_redirect_downgrade_refused(self):
        with self.assertRaises(common.SafeError):
            common.HTTPSRedirect().redirect_request(None, None, 302, '', {}, 'http://example.invalid')

    def test_explicit_proxy_ignores_environment_bypass(self):
        from urllib.request import Request
        request = Request('https://example.invalid')
        with mock.patch.dict(os.environ, {'NO_PROXY': '*'}):
            common.ExplicitProxy({}).proxy_open(request, 'http://127.0.0.1:7890', 'https')
        self.assertEqual(request.host, '127.0.0.1:7890')
        self.assertEqual(request._tunnel_host, 'example.invalid')


class ProxyConfiguration(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.manager = proxyctl.Manager(self.temp.name)
        self.manager.initialize('/fake/mihomo')

    def test_local_only_random_secret(self):
        config = json.loads(self.manager.config.read_text())
        self.assertEqual(config['bind-address'], '127.0.0.1')
        self.assertFalse(config['allow-lan'])
        self.assertFalse(config['tun']['enable'])
        self.assertFalse(config['dns']['enable'])
        self.assertGreaterEqual(len(config['secret']), 40)
        self.assertNotIn('external-ui', config)

    def test_rerun_preserves_config_and_secret(self):
        before = self.manager.config.read_bytes()
        self.manager.initialize('/fake/mihomo')
        self.assertEqual(self.manager.config.read_bytes(), before)

    def test_existing_foreign_config_preserved(self):
        foreign = self.manager.root / 'config.yaml'
        foreign.write_text('external-controller: private-existing\n')
        self.manager.initialize('/fake/mihomo')
        self.assertIn('private-existing', foreign.read_text())

    def test_edited_managed_config_refused(self):
        self.manager.config.write_text('changed by user')
        with self.assertRaises(common.SafeError):
            self.manager.initialize('/fake/mihomo')
        self.assertEqual(self.manager.config.read_text(), 'changed by user')

    def test_provider_cannot_replace_main_config(self):
        config = proxyctl.config_for(self.manager.state, Path('/private/nodes'))
        self.assertEqual(config['proxy-providers']['subscription']['type'], 'file')
        self.assertFalse(config['proxy-providers']['subscription']['override']['skip-cert-verify'])
        self.assertNotIn('url', config['proxy-providers']['subscription'])
        self.assertNotIn('DIRECT', config['proxy-groups'][0]['proxies'])

    def test_clash_link_import(self):
        value = proxyctl.clean_subscription('clash://install-config?url=https%3A%2F%2Fexample.invalid%2Fsub%3Ftoken%3Dprivate')
        self.assertEqual(value, 'https://example.invalid/sub?token=private')

    def test_bad_subscription_urls(self):
        for value in ('http://example.invalid', 'file:///etc/passwd', 'https://user:secret@example.invalid',
                      'https://example.invalid/\nsecret'):
            with self.subTest(value=value):
                with self.assertRaises(common.SafeError):
                    proxyctl.clean_subscription(value)

    def test_redacted_subscription_output(self):
        common.save_json(self.manager.subscription, {'url': 'https://example.invalid/secretpath?token=secretvalue', 'updated': 0})
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.manager.sub_info()
        self.assertIn('example.invalid', output.getvalue())
        self.assertNotIn('secretpath', output.getvalue())
        self.assertNotIn('secretvalue', output.getvalue())

    def test_display_names_and_selection_use_the_same_filtered_order(self):
        nodes = [proxyctl.NODE_PREFIX + n for n in (LABEL_NAME, '香港01', '日本01')]
        output = io.StringIO()
        with mock.patch.object(self.manager, 'provider_names', return_value=nodes):
            choices = self.manager.nodes()
            with contextlib.redirect_stdout(output), mock.patch('builtins.input', return_value='2'):
                self.assertEqual(proxyctl.choose_node(None, choices), nodes[2])
        self.assertIn('  1  香港01', output.getvalue())
        self.assertNotIn(LABEL_NAME, output.getvalue())
        self.assertNotIn(proxyctl.NODE_PREFIX, output.getvalue())
        self.assertEqual(proxyctl.choose_node('香港01', choices), nodes[1])
        self.assertEqual(proxyctl.choose_node(nodes[1], choices), nodes[1])
        self.assertEqual(proxyctl.choose_node('2', choices), nodes[2])
        self.assertEqual(proxyctl.choose_node('0', choices), proxyctl.AUTO)
        with contextlib.redirect_stdout(io.StringIO()), mock.patch('builtins.input', return_value=''):
            self.assertIsNone(proxyctl.choose_node(None, choices))
        with contextlib.redirect_stdout(io.StringIO()), mock.patch('builtins.input', return_value='proxy_test'):
            with self.assertRaisesRegex(common.SafeError, 'proxy_test'):
                proxyctl.choose_node(None, choices)

    def test_subscription_labels_are_displayed_apart_from_the_current_node(self):
        common.save_json(self.manager.subscription, {'url': 'https://example.invalid/sub', 'updated': 0})
        label, node = [proxyctl.NODE_PREFIX + n for n in (LABEL_NAME, '香港01')]
        groups = {'proxies': {proxyctl.GROUP: {'now': proxyctl.AUTO}, proxyctl.AUTO: {'now': node}}}
        output = io.StringIO()
        with contextlib.redirect_stdout(output), mock.patch('proxyctl.api', return_value=groups), \
             mock.patch.object(self.manager, 'provider_names', return_value=[label, node]):
            self.manager.sub_info(live=True)
            self.manager.current()
        self.assertIn('订阅信息  ' + LABEL_NAME, output.getvalue())
        self.assertIn('当前节点  香港01（自动选择）', output.getvalue())

    def test_no_proxy_merges_case_variants(self):
        output = io.StringIO()
        # Windows environment keys are case-insensitive; emulate the Linux mapping.
        with mock.patch.object(os, 'environ', {'NO_PROXY': 'upper.local', 'no_proxy': 'lower.local'}):
            with contextlib.redirect_stdout(output):
                self.manager.bypass()
        self.assertIn('upper.local', output.getvalue())
        self.assertIn('lower.local', output.getvalue())
        self.assertIn('10.0.0.0/8', output.getvalue())
        self.assertIn('mirrors.tuna.tsinghua.edu.cn', output.getvalue())

    def test_failed_reload_restores_all_transaction_files(self):
        common.atomic_write(self.manager.provider, SAMPLE)
        self.manager.write_config()
        common.save_json(self.manager.subscription, {'url': 'https://old.invalid/sub', 'updated': 1})
        before = {k: p.read_bytes() for k, p in self.manager.transaction_files().items()}
        with mock.patch('proxyctl.isolated_core', return_value=contextlib.nullcontext()), \
             mock.patch.object(self.manager, 'live', return_value=True), \
             mock.patch('proxyctl.api', return_value={'now': proxyctl.AUTO}), \
             mock.patch.object(self.manager, 'reload', side_effect=[common.SafeError('failure'), None]):
            with self.assertRaises(common.SafeError):
                self.manager.install_subscription('https://new.invalid/sub', SAMPLE.replace(b'sample', b'new'))
        after = {k: p.read_bytes() for k, p in self.manager.transaction_files().items()}
        self.assertEqual(before, after)
        self.assertFalse(self.manager.journal.exists())

    def test_update_accepts_subscription_specific_user_agents(self):
        url = 'https://example.invalid/sub'
        for accepted_agent in ('mihomo', 'clash-verge/mihomo'):
            with self.subTest(accepted_agent=accepted_agent):
                def fetch_for_agent(url, *, proxy, timeout, headers):
                    if headers['User-Agent'] != accepted_agent:
                        raise common.HttpDownloadError(403)
                    return SAMPLE

                with mock.patch.object(self.manager, 'live', return_value=False), \
                     mock.patch.object(self.manager, 'install_subscription') as install, \
                     mock.patch('proxyctl.fetch', side_effect=fetch_for_agent) as fetch, \
                     contextlib.redirect_stdout(io.StringIO()):
                    self.manager.update(url)

                install.assert_called_once_with(url, SAMPLE)
                agents = [call.kwargs['headers']['User-Agent'] for call in fetch.call_args_list]
                self.assertEqual(agents, ['mihomo'] if accepted_agent == 'mihomo' else ['mihomo', accepted_agent])

    def test_import_reads_one_link_from_markdown(self):
        path = Path(self.temp.name) / 'sub.md'
        url = 'https://example.invalid/sub?token=fixture'
        path.write_text('\ufeff# Subscription\n\n[订阅](' + url + ')\n', encoding='utf-8')
        self.assertEqual(proxyctl.subscription_from_file(path), url)
        path.write_text(url + '\nhttps://other.invalid/sub\n', encoding='utf-8')
        with self.assertRaises(common.SafeError):
            proxyctl.subscription_from_file(path)

    def test_codex_environment_is_updated_and_cleared(self):
        path = self.manager.codex_env
        common.atomic_write(path, 'UNRELATED=original\n')
        common.atomic_write(self.manager.provider, SAMPLE)
        self.assertEqual(self.manager.codex_proxy(), 'configured')
        self.manager.state['port'] += 1
        self.manager.codex_proxy()
        text = path.read_text()
        self.assertEqual(text.count(codex_proxy.BEGIN), 1)
        self.assertIn(f'HTTPS_PROXY=http://127.0.0.1:{self.manager.state["port"]}', text)
        self.manager.provider.unlink()
        self.assertEqual(self.manager.codex_proxy(), 'off')
        self.assertEqual(path.read_text(), 'UNRELATED=original\n')

    def test_codex_existing_custom_proxy_stays_in_place(self):
        custom = 'export HTTPS_PROXY=http://127.0.0.1:9443\n'
        common.atomic_write(self.manager.codex_env, custom)
        common.atomic_write(self.manager.provider, SAMPLE)
        self.assertEqual(self.manager.codex_proxy(), 'custom')
        self.assertEqual(self.manager.codex_env.read_text(), custom)

    def test_interrupted_transaction_recovers(self):
        before = self.manager.config.read_bytes()
        journal = {k: base64.b64encode(p.read_bytes()).decode() if p.exists() else None
                   for k, p in self.manager.transaction_files().items()}
        common.save_json(self.manager.journal, journal)
        self.manager.config.write_bytes(b'interrupted write')
        with mock.patch.object(self.manager, 'live', return_value=False):
            self.manager.recover()
        self.assertEqual(self.manager.config.read_bytes(), before)

    def test_ip_requires_subscription(self):
        with self.assertRaises(common.SafeError):
            self.manager.ip()

    def test_ip_uses_the_selected_provider_node_when_absent_from_global_proxies(self):
        common.atomic_write(self.manager.provider, MIXED_NODES)
        node = proxyctl.NODE_PREFIX + '香港01'
        groups = {'proxies': {proxyctl.GROUP: {'now': proxyctl.AUTO}, proxyctl.AUTO: {'now': node}}}
        output = io.StringIO()
        with mock.patch('proxyctl.api', return_value=groups), \
             mock.patch.object(self.manager, 'provider_names', return_value=[node]), \
             mock.patch('proxyctl.fetch', return_value=b'192.0.2.10') as fetch, \
             contextlib.redirect_stdout(output):
            self.manager.ip()
        self.assertIn('192.0.2.10', output.getvalue())
        self.assertEqual(fetch.call_args[1]['proxy'], 'http://127.0.0.1:' + str(self.manager.state['port']))

    def test_ip_can_verify_an_explicit_relay_without_using_the_subscription(self):
        with mock.patch('proxyctl.api') as api, mock.patch('proxyctl.fetch', return_value=b'192.0.2.15') as fetch:
            with contextlib.redirect_stdout(io.StringIO()):
                self.manager.ip(relay=17890)
        api.assert_not_called()
        self.assertEqual(fetch.call_args[1]['proxy'], 'http://127.0.0.1:17890')
        with self.assertRaises(common.SafeError):
            self.manager.ip(relay=65536)

    def test_pid_reuse_is_not_our_process(self):
        common.save_json(self.manager.pid_file, {'pid': 123, 'identity': 'old'})
        with mock.patch('proxyctl.process_identity', return_value='new'):
            self.assertIsNone(self.manager.supervisor_pid())


class MirrorSelection(unittest.TestCase):
    def test_overseas_fast_official_retained(self):
        self.assertEqual(mirrors.choose('official', 'mirror', {'official': .2, 'mirror': 1}), 'official')

    def test_offline_official_mirror_selected(self):
        self.assertEqual(mirrors.choose('official', 'mirror', {'official': None, 'mirror': .2}), 'mirror')

    def test_both_offline_no_forced_change(self):
        self.assertEqual(mirrors.choose('official', 'mirror', {}), 'official')

    def test_deb822_multiline_and_disabled_sources(self):
        value = 'Types: deb\nURIs: https://archive.ubuntu.com/ubuntu\nSuites: noble\n noble-updates\nSigned-By: /usr/share/keyrings/key.gpg\n\nEnabled: no\nURIs: https://example.invalid\nSuites: old\n'
        self.assertEqual(mirrors.apt_entries(value, '.sources'), [
            ('https://archive.ubuntu.com/ubuntu', 'noble'),
            ('https://archive.ubuntu.com/ubuntu', 'noble-updates')])

    def test_old_apt_format_preserves_signed_by(self):
        self.assertEqual(mirrors.apt_entries('deb [arch=amd64 signed-by=/key.gpg] https://deb.debian.org/debian bookworm main\n# deb http://ignored invalid main', '.list'),
                         [('https://deb.debian.org/debian', 'bookworm')])

    def test_apt_does_not_replace_cuda_or_third_party_sources(self):
        self.assertIsNone(mirrors.apt_mirror('https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2204/x86_64'))
        self.assertIsNone(mirrors.apt_mirror('https://custom.invalid/debian'))
        self.assertIsNone(mirrors.apt_mirror('https://user:password@deb.debian.org/debian'))
        self.assertEqual(mirrors.apt_mirror('http://ports.ubuntu.com/ubuntu-ports'), 'https://mirrors.ustc.edu.cn/ubuntu-ports')

    def test_existing_file_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = mirrors.Mirrors(temp)
            path = Path(temp) / '.npmrc'
            path.write_text('registry=https://custom.invalid\n')
            self.assertFalse(manager.create(path, 'other'))
            self.assertIn('custom.invalid', path.read_text())

    def test_official_restores_only_unmodified_owned_files(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = mirrors.Mirrors(temp)
            one, two = Path(temp) / 'one', Path(temp) / 'two'
            manager.create(one, 'managed')
            manager.create(two, 'managed')
            two.write_text('user edited')
            with contextlib.redirect_stdout(io.StringIO()):
                manager.official()
            self.assertFalse(one.exists())
            self.assertEqual(two.read_text(), 'user edited')

    def test_unreachable_public_pip_default_gets_a_verified_user_override(self):
        timings = {mirrors.PYPI + '/pip/': 2.0, mirrors.USTC_PYPI + '/pip/': 0.3,
                   mirrors.NPM + '/npm/latest': 0.2, mirrors.HF_PUBLIC_MIRROR +
                   '/openai-community/gpt2/resolve/main/config.json': 0.2}
        with tempfile.TemporaryDirectory() as temp, mock.patch.dict(os.environ, {}, clear=True):
            manager = mirrors.Mirrors(temp)
            legacy = Path(temp) / '.pip/pip.conf'
            common.atomic_write(legacy, '[global]\nindex-url = ' + mirrors.ALIYUN_PYPI + '\n')
            with mock.patch.object(manager, 'pip_site_paths', return_value=[]), \
                 mock.patch.object(manager, 'conda'), mock.patch.object(manager, 'apt'), \
                 mock.patch.object(mirrors, 'probe', side_effect=timings.get), \
                 contextlib.redirect_stdout(io.StringIO()):
                manager.apply()
                self.assertEqual(manager.existing_pip()[0], mirrors.USTC_PYPI)
                self.assertTrue(manager.results['pip']['ok'])
                manager.read_only = True
                manager.apply()
            self.assertIn(mirrors.ALIYUN_PYPI, legacy.read_text())
            self.assertEqual(manager.results['pip']['host'], 'mirrors.ustc.edu.cn')
            self.assertEqual(manager.results['huggingface_public']['host'], 'hf-mirror.com')

    def test_conda_24_channel_objects_are_probed_with_noarch(self):
        channel = {'scheme': 'https', 'location': 'repo.anaconda.com', 'name': 'pkgs/main',
                   'auth': None, 'token': None, 'platform': None, 'package_filename': None}
        conf = {'channels': ['defaults'], 'default_channels': [channel]}
        with tempfile.TemporaryDirectory() as temp, mock.patch.dict(os.environ, {}, clear=True):
            manager = mirrors.Mirrors(temp)
            with mock.patch.object(mirrors.shutil, 'which', return_value='/fake/conda'), \
                 mock.patch.object(mirrors, 'capture', side_effect=[
                     json.dumps({'/user/.condarc': {'channels': ['defaults']}}),
                     json.dumps(conf), '{"subdir":"linux-64"}',
                 ]), mock.patch.object(mirrors, 'probe', return_value=0.1) as probe:
                manager.conda()
            self.assertTrue(manager.results['conda']['ok'])
            self.assertCountEqual([item.args[0] for item in probe.call_args_list], [
                'https://repo.anaconda.com/pkgs/main/linux-64/repodata.json',
                'https://repo.anaconda.com/pkgs/main/noarch/repodata.json',
            ])
            self.assertFalse((Path(temp) / '.condarc').exists())

    def test_public_hf_download_does_not_inherit_credentials(self):
        with tempfile.TemporaryDirectory() as temp, mock.patch.dict(os.environ, {
                'HF_TOKEN': 'fixture', 'HF_TOKEN_PATH': '/some/private/token', 'HF_ENDPOINT': mirrors.HF}):
            manager = mirrors.Mirrors(temp)
            manager.state['results']['huggingface_public'] = {'host': 'hf-mirror.com', 'ok': True}
            with mock.patch.object(mirrors.shutil, 'which', return_value='/test/hf'), \
                 mock.patch.object(os, 'execve') as launch:
                with self.assertRaises(common.SafeError):
                    manager.hf_download(['org/model', '--token=fixture'])
                launch.assert_not_called()
                manager.hf_download(['org/model', 'config.json'])
            env = launch.call_args.args[2]
            self.assertEqual(env['HF_ENDPOINT'], mirrors.HF_PUBLIC_MIRROR)
            self.assertEqual(env['HF_HUB_DISABLE_IMPLICIT_TOKEN'], '1')
            self.assertEqual(env['HF_TOKEN_PATH'], os.devnull)
            self.assertNotIn('HF_TOKEN', env)


class InstallHelpers(unittest.TestCase):
    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux CLI installer')
    def test_agy_installs_without_login_and_reuses_existing_version(self):
        installer = b"""#!/bin/bash
set -eu
test "$1" = --dir
test "$2" = "$HOME"
cat > "$2/agy" <<'EOF'
#!/bin/sh
test "$1" = --version || exit 1
echo 1.2.3
EOF
chmod +x "$2/agy"
"""
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            dest = home / '.local/bin'
            dest.mkdir(parents=True)
            for name in ('bash', 'cat', 'chmod'):
                (home / name).symlink_to(shutil.which(name))
            with mock.patch.object(setup, 'HOME', home), \
                 mock.patch.dict(os.environ, PATH=str(dest) + ':' + str(home)), \
                 mock.patch.object(setup.platform, 'machine', return_value='x86_64'), \
                 mock.patch.object(setup, 'routes', return_value=[None]), \
                 mock.patch.object(setup, 'download', return_value=installer) as download:
                result = setup.install_cli('agy')
                self.assertEqual(result, {'path': str(dest / 'agy'), 'version': '1.2.3', 'action': 'installed'})
                self.assertEqual(setup.install_cli('agy')['action'], 'preserved')
                download.assert_called_once_with(['https://antigravity.google/cli/install.sh'], limit=2 * 1024 * 1024)
            self.assertEqual(list(dest.iterdir()), [dest / 'agy'])

    def test_agy_rejects_incomplete_install_and_preserves_existing_file(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            target = home / '.local/bin/agy'
            target.parent.mkdir(parents=True)

            def incomplete(args, **kwargs):
                (Path(args[-1]) / 'agy').write_bytes(b'incomplete')
                if not kwargs['env'].get('https_proxy'):
                    raise subprocess.TimeoutExpired(args, kwargs['timeout'])
                return subprocess.CompletedProcess(args, 0)

            with mock.patch.object(setup, 'HOME', home), \
                 mock.patch.object(setup, 'routes', return_value=[None, 'http://127.0.0.1:7890']), \
                 mock.patch.object(setup, 'run', side_effect=incomplete) as run, \
                 mock.patch.object(setup, 'version', return_value=None):
                with self.assertRaises(common.SafeError):
                    setup.install_agy(b'#!/bin/bash')
                self.assertEqual(list(target.parent.iterdir()), [])
                target.write_bytes(b'previous')
                with self.assertRaisesRegex(common.SafeError, 'preserved'):
                    setup.install_agy(b'#!/bin/bash')
                self.assertEqual(target.read_bytes(), b'previous')
                self.assertEqual(run.call_count, 2)

    def test_cc_switch_checks_release_digest_before_publishing(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            blob = io.BytesIO()
            payload = b'test binary'
            with tarfile.open(fileobj=blob, mode='w:gz') as tar:
                item = tarfile.TarInfo('cc-switch')
                item.size = len(payload)
                tar.addfile(item, io.BytesIO(payload))
            packed = blob.getvalue()
            name = 'cc-switch-cli-linux-x64-musl.tar.gz'
            meta = json.dumps({'tag_name': 'v5.11.4', 'assets': [
                {'name': name, 'digest': 'sha256:' + common.digest(packed)}]}).encode()
            target = home / '.local/bin/cc-switch'
            with mock.patch.object(setup, 'HOME', home), mock.patch.object(setup, 'CONFIG', home), \
                 mock.patch.object(setup.platform, 'machine', return_value='x86_64'), \
                 mock.patch.object(setup.shutil, 'which', return_value=None), \
                 mock.patch.object(setup, 'version', return_value='cc-switch 5.11.4'), \
                 mock.patch.object(setup, 'download', side_effect=[meta, packed + b'tampered', meta, packed]) as download:
                with self.assertRaisesRegex(common.SafeError, 'checksum mismatch'):
                    setup.install_cc_switch()
                self.assertFalse(target.exists())
                self.assertEqual(setup.install_cc_switch()['action'], 'installed')
            self.assertEqual(target.read_bytes(), payload)
            self.assertTrue(download.call_args.args[0][0].endswith('/v5.11.4/' + name))

    def test_user_modified_shell_helper_is_preserved(self):
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch.object(setup, 'CONFIG', Path(temp)):
                path = Path(temp) / 'proxy.sh'
                setup.owned_write(path, 'original')
                path.write_text('user changed')
                with self.assertRaises(common.SafeError):
                    setup.owned_write(path, 'new version')
                self.assertEqual(path.read_text(), 'user changed')

    def test_old_cpu_uses_compatible_asset(self):
        assets = [{'name': x} for x in ['mihomo-linux-amd64-v3-v1.2.3.gz',
                                       'mihomo-linux-amd64-compatible-v1.2.3.gz']]
        self.assertIn('compatible', setup.select_asset(assets, 'x86_64')['name'])

    def test_arm64_and_v1_naming(self):
        assets = [{'name': x} for x in ['mihomo-linux-arm64-v1.2.3.gz', 'mihomo-linux-amd64-v1-v1.2.3.gz']]
        self.assertIn('arm64', setup.select_asset(assets, 'aarch64')['name'])
        self.assertIn('amd64-v1', setup.select_asset(assets, 'amd64')['name'])

    def test_incompatible_cpu_build_is_not_guessed(self):
        with self.assertRaises(common.SafeError):
            setup.select_asset([{'name': 'mihomo-linux-amd64-v3-v1.2.3.gz'}], 'x86_64')

    def test_shell_source_is_idempotent_and_backed_up(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / '.bashrc'
            path.write_text('# existing conda init\n')
            setup.append_source(path, '. /example/env.sh')
            setup.append_source(path, '. /example/env.sh')
            self.assertEqual(path.read_text().count('. /example/env.sh'), 1)
            self.assertIn('# existing conda init', path.read_text())
            self.assertEqual(len(list(path.parent.glob('.bashrc.bak.*'))), 1)

    def test_npm_fallback_extracts_only_the_integrity_checked_binary(self):
        asset = b'example native binary'
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode='w:gz') as archive:
            member = tarfile.TarInfo('package/claude')
            member.size = len(asset)
            archive.addfile(member, io.BytesIO(asset))
        tar = buffer.getvalue()
        metadata = {'name': '@anthropic-ai/claude-code-linux-x64', 'version': '2.1.0', 'dist': {
            'tarball': 'https://registry.npmjs.org/@anthropic-ai/claude-code-linux-x64/-/claude-code-linux-x64-2.1.0.tgz',
            'integrity': 'sha512-' + base64.b64encode(hashlib.sha512(tar).digest()).decode('ascii'),
        }}
        with tempfile.TemporaryDirectory() as temp:
            binary = Path(temp) / 'claude'
            with mock.patch.object(setup, 'download', side_effect=[json.dumps(metadata).encode(), tar + b'altered']):
                with self.assertRaises(common.SafeError):
                    setup.extract_claude_npm('2.1.0', 'linux-x64', binary)
            self.assertFalse(binary.exists())
            with mock.patch.object(setup, 'download', side_effect=[json.dumps(metadata).encode(), tar]):
                setup.extract_claude_npm('2.1.0', 'linux-x64', binary)
            self.assertEqual(binary.read_bytes(), asset)

            # The server can still retrieve both files when the primary registry is unreachable.
            binary.unlink()
            primary = metadata['dist']['tarball']
            mirror = primary.replace(mirrors.NPM, mirrors.NPM_MIRROR)
            metadata['dist']['tarball'] = mirror
            with mock.patch.object(setup, 'routes', return_value=[None]), \
                 mock.patch.object(setup, 'fetch', side_effect=[
                     common.SafeError('unreachable'), json.dumps(metadata).encode(),
                     common.SafeError('timeout'), tar]) as fetch:
                setup.extract_claude_npm('2.1.0', 'linux-x64', binary)
            self.assertEqual(binary.read_bytes(), asset)
            path = '/@anthropic-ai%2Fclaude-code-linux-x64/2.1.0'
            self.assertEqual([call.args[0] for call in fetch.call_args_list],
                             [mirrors.NPM + path, mirrors.NPM_MIRROR + path, primary, mirror])

    def test_local_claude_bundle_reaches_the_signed_binary_installer_without_network(self):
        with tempfile.TemporaryDirectory() as temp:
            bundle = Path(temp) / 'bundle'
            bundle.mkdir()
            raw = b'example native binary'
            manifest = {'version': '2.1.0', 'manifestSignatureEnforcement': True, 'platforms': {
                'linux-x64': {'binary': 'claude', 'checksum': common.digest(raw)}
            }}
            (bundle / 'version.txt').write_text('2.1.0\n')
            (bundle / 'manifest.json').write_bytes(json.dumps(manifest).encode())
            (bundle / 'manifest.json.sig').write_bytes(b'signature fixture')
            (bundle / 'claude-code.asc').write_bytes(b'key fixture')
            (bundle / 'claude').write_bytes(raw)
            with mock.patch.object(setup, 'CONFIG', Path(temp)), \
                 mock.patch.object(setup.platform, 'machine', return_value='x86_64'), \
                 mock.patch.object(setup.shutil, 'which', return_value='gpg'), \
                 mock.patch.object(setup, 'verify_claude_manifest') as verify, \
                 mock.patch.object(setup, 'download') as download, \
                 mock.patch.object(setup, 'publish_claude_binary', return_value=('claude', '2.1.0 (Claude Code)')) as publish:
                result = setup.install_claude_release(bundle)
            verify.assert_called_once()
            download.assert_not_called()
            self.assertEqual(publish.call_args[0][1:], ('2.1.0', common.digest(raw)))
            self.assertEqual(result['version'], '2.1.0 (Claude Code)')


@unittest.skipUnless(sys.platform.startswith('linux'), 'Requires a Linux shell and controlling TTY')
class ShellEntryPoints(unittest.TestCase):
    def test_bootstrap_reuses_miniconda_missing_from_path(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            home, tools, source = root / 'home', root / 'bin', root / 'scripts'
            for directory in (tools, source):
                directory.mkdir()
            runtime = home / 'miniconda3/bin/python3'
            runtime.parent.mkdir(parents=True)
            runtime.symlink_to(sys.executable)
            for name in ('uname', 'dirname', 'id'):
                (tools / name).symlink_to(shutil.which(name))
            for name in ('curl', 'wget', 'git', 'jq', 'unzip', 'tar', 'gzip', 'locale', 'gpg'):
                (tools / name).symlink_to(shutil.which('true'))
            shutil.copy2(setup.SCRIPTS / 'bootstrap.sh', source)
            (source / 'setup.py').write_text('import sys\nprint(sys.executable)\n')
            result = subprocess.run(
                [shutil.which('bash'), str(source / 'bootstrap.sh')], capture_output=True, text=True,
                env={'HOME': str(home), 'PATH': str(tools)}, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(str(runtime), result.stdout)
            self.assertNotIn('Missing base tools', result.stdout)

    def test_import_prompt_reads_from_controlling_tty_without_echo(self):
        import errno
        import pty
        import select
        import time

        with tempfile.TemporaryDirectory() as home:
            args = [sys.executable, '-B', str(setup.SCRIPTS / 'proxyctl.py'), 'import']
            env = dict(os.environ, HOME=home, PYTHONIOENCODING='utf-8')
            noninteractive = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                                            env=env, start_new_session=True, timeout=5)
            self.assertEqual(noninteractive.returncode, 2)
            self.assertIn(b'--stdin', noninteractive.stderr)

            pid, tty = pty.fork()
            if pid == 0:
                os.execve(args[0], args, env)
            data = bytearray()
            dummy = b'not-a-subscription-tty-fixture'
            prompt = '输入隐藏'.encode()
            sent = False
            try:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    ready, _, _ = select.select([tty], [], [], max(0, deadline - time.monotonic()))
                    if not ready:
                        break
                    try:
                        chunk = os.read(tty, 4096)
                    except OSError as exc:
                        if exc.errno == errno.EIO:
                            break
                        raise
                    if not chunk:
                        break
                    data.extend(chunk)
                    if not sent and prompt in data:
                        os.write(tty, dummy + b'\n')
                        sent = True
                self.assertTrue(sent, data.decode(errors='replace'))
                self.assertNotIn(dummy, data)
                self.assertIn('请输入 HTTPS'.encode(), data)
            finally:
                os.close(tty)
                os.waitpid(pid, 0)


@unittest.skipUnless(os.environ.get('MIHOMO_TEST_BINARY'), 'Set MIHOMO_TEST_BINARY for official-core integration tests')
class RealMihomo(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.binary = os.environ['MIHOMO_TEST_BINARY']

    def test_yaml_uri_and_base64_providers(self):
        for raw in (SAMPLE, URI, base64.b64encode(URI)):
            with self.subTest(format=raw[:10]):
                with proxyctl.isolated_core(self.binary, raw, self.temp.name) as (state, nodes):
                    self.assertEqual(len(nodes), 1)
                    self.assertTrue(nodes[0]['name'].startswith('QS-NODE '))
                    conf = proxyctl.api(state, '/configs')
                    self.assertEqual(conf['bind-address'], '127.0.0.1')
                    self.assertFalse(conf['allow-lan'])

    def test_full_subscription_cannot_override_main(self):
        raw = b'allow-lan: true\nmixed-port: 6666\ntun:\n  enable: true\n' + SAMPLE
        with proxyctl.isolated_core(self.binary, raw, self.temp.name) as (state, nodes):
            conf = proxyctl.api(state, '/configs')
            self.assertFalse(conf['allow-lan'])
            self.assertNotEqual(conf['mixed-port'], 6666)
            self.assertFalse(conf['tun']['enable'])

    def test_metadata_is_available_to_status_but_excluded_from_both_groups(self):
        with proxyctl.isolated_core(self.binary, MIXED_NODES, self.temp.name) as (state, nodes):
            names = {proxyctl.NODE_PREFIX + name for name in ('香港01', '日本01')}
            self.assertEqual({node['name'] for node in nodes}, names)
            for group in (proxyctl.GROUP, proxyctl.AUTO):
                members = set(proxyctl.api(state, '/proxies/' + group)['all'])
                self.assertEqual(members - {proxyctl.AUTO}, names)
            provider = proxyctl.api(state, '/providers/proxies/' + proxyctl.PROVIDER)
            self.assertIn(proxyctl.NODE_PREFIX + LABEL_NAME, [p['name'] for p in provider['proxies']])

    def test_legacy_config_is_migrated_without_downloading_subscription(self):
        manager = proxyctl.Manager(Path(self.temp.name) / 'home')
        manager.initialize(self.binary)
        manager.install_subscription('https://example.invalid/sub', MIXED_NODES)
        config = common.read_json(manager.config)
        for group in config['proxy-groups']:
            group.pop('exclude-filter')
        common.save_json(manager.config, config)
        manager.state['config_sha256'] = common.digest(manager.config.read_bytes())
        common.save_json(manager.state_path, manager.state)
        private_before = (manager.provider.read_bytes(), manager.subscription.read_bytes(), manager.state['secret'])
        proc = proxyctl.core_process([self.binary, '-d', str(manager.root), '-f', str(manager.config)])
        try:
            manager.wait_ready()
            excluded = proxyctl.NODE_PREFIX + LABEL_NAME
            proxyctl.api(manager.state, '/proxies/' + proxyctl.GROUP, 'PUT', {'name': excluded})
            with mock.patch('proxyctl.fetch', side_effect=AssertionError('upgrade downloaded the subscription')):
                manager.initialize(self.binary)
            self.assertEqual(proxyctl.api(manager.state, '/proxies/' + proxyctl.GROUP)['now'], proxyctl.AUTO)
            self.assertNotIn(excluded, proxyctl.api(manager.state, '/proxies/' + proxyctl.AUTO)['all'])
            self.assertEqual((manager.provider.read_bytes(), manager.subscription.read_bytes(), manager.state['secret']),
                             private_before)
        finally:
            proxyctl.terminate(proc)

    def test_invalid_payload_preserves_good_subscription(self):
        manager = proxyctl.Manager(Path(self.temp.name) / 'home')
        manager.initialize(self.binary)
        manager.install_subscription('https://old.invalid/sub', SAMPLE)
        before = {k: p.read_bytes() for k, p in manager.transaction_files().items()}
        with self.assertRaises(common.SafeError):
            manager.install_subscription('https://bad.invalid/sub', b'<html>not a subscription</html>')
        self.assertEqual(before, {k: p.read_bytes() for k, p in manager.transaction_files().items()})

    def test_latency_reports_reachable_provider_node(self):
        class ProbeHandler(BaseHTTPRequestHandler):
            def do_HEAD(self):
                time.sleep(0.02)
                self.send_response(204)
                self.end_headers()

            do_GET = do_HEAD

            def log_message(self, *args):
                pass

        manager = proxyctl.Manager(Path(self.temp.name) / 'home')
        manager.initialize(self.binary)
        provider = json.dumps({'proxies': [{'name': '本地节点', 'type': 'direct'}]}, ensure_ascii=False)
        manager.install_subscription('https://example.invalid/sub', provider.encode('utf-8'))
        with ThreadingHTTPServer(('127.0.0.1', 0), ProbeHandler) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                url = f'http://127.0.0.1:{server.server_port}/generate_204'
                output = io.StringIO()
                with mock.patch('proxyctl.TEST_URL', url), contextlib.redirect_stdout(output):
                    manager.test()
                self.assertRegex(output.getvalue(), r'\d+ ms  本地节点')
            finally:
                server.shutdown()
                worker.join()

    def test_clear_removes_subscription_backups_and_reloads_live_core(self):
        manager = proxyctl.Manager(Path(self.temp.name) / 'home')
        manager.initialize(self.binary)
        manager.install_subscription('https://old.invalid/sub', SAMPLE)
        manager.install_subscription('https://new.invalid/sub', MIXED_NODES)
        manager.codex_proxy()
        foreign = manager.root / 'config.yaml'
        common.atomic_write(foreign, '# user configuration\n')
        proc = proxyctl.core_process([self.binary, '-d', str(manager.root), '-f', str(manager.config)])
        try:
            manager.wait_ready()
            manager.clear_subscription()
            manager.codex_proxy()
            self.assertFalse(manager.provider.exists())
            self.assertFalse(manager.subscription.exists())
            self.assertFalse(list(manager.data.rglob('subscription*.bak.*')))
            self.assertFalse(any(proxyctl.PROVIDER in (common.read_json(p).get('proxy-providers') or {})
                                 for p in manager.root.glob('quick-server.yaml.bak.*')))
            self.assertEqual(proxyctl.api(manager.state, '/proxies/' + proxyctl.GROUP)['now'], 'DIRECT')
            self.assertEqual(manager.codex_env.read_text(), '')
            self.assertEqual(foreign.read_text(), '# user configuration\n')
        finally:
            proxyctl.terminate(proc)

    def test_live_update_and_latency_test_preserve_manual_selection(self):
        manager = proxyctl.Manager(Path(self.temp.name) / 'home')
        manager.initialize(self.binary)
        manager.install_subscription('https://example.invalid/sub', SAMPLE)
        proc = proxyctl.core_process([self.binary, '-d', str(manager.root), '-f', str(manager.config)])
        try:
            manager.wait_ready()
            name = manager.nodes()[0]
            proxyctl.api(manager.state, '/proxies/' + proxyctl.GROUP, 'PUT', {'name': name})
            manager.install_subscription('https://example.invalid/sub', SAMPLE + b'\n# updated\n')
            self.assertEqual(proxyctl.api(manager.state, '/proxies/' + proxyctl.GROUP)['now'], name)
            with contextlib.redirect_stdout(io.StringIO()):
                manager.test()
            self.assertEqual(proxyctl.api(manager.state, '/proxies/' + proxyctl.GROUP)['now'], name)
        finally:
            proxyctl.terminate(proc)


if __name__ == '__main__':
    unittest.main()
