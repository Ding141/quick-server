import base64
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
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


class InstallHelpers(unittest.TestCase):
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

    def test_invalid_payload_preserves_good_subscription(self):
        manager = proxyctl.Manager(Path(self.temp.name) / 'home')
        manager.initialize(self.binary)
        manager.install_subscription('https://old.invalid/sub', SAMPLE)
        before = {k: p.read_bytes() for k, p in manager.transaction_files().items()}
        with self.assertRaises(common.SafeError):
            manager.install_subscription('https://bad.invalid/sub', b'<html>not a subscription</html>')
        self.assertEqual(before, {k: p.read_bytes() for k, p in manager.transaction_files().items()})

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
