import importlib.util
import ipaddress
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'deploy/open-webui' / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fetch = load('b1_web_fetch')
patcher = load('patch_managed_fetch')


class ManagedFetchTests(unittest.TestCase):
    def test_only_exact_managed_engine_and_endpoint_select_proxy_path(self):
        current = {'web.loader.engine': 'firecrawl', 'web.loader.firecrawl_api_url': 'http://tool-firecrawl:3002'}
        self.assertTrue(fetch.uses_managed_firecrawl(current))
        self.assertFalse(fetch.uses_managed_firecrawl({**current, 'web.loader.engine': 'safe_web'}))
        self.assertFalse(fetch.uses_managed_firecrawl({**current, 'web.loader.firecrawl_api_url': 'http://example.org'}))
        self.assertTrue(fetch.uses_managed_firecrawl({'web_loader_engine': 'firecrawl', 'firecrawl_api_url': 'http://tool-firecrawl:3002/'}))
        self.assertTrue(fetch.uses_managed_firecrawl({}, 'firecrawl', 'http://tool-firecrawl:3002'))
        for engine, endpoint in [('safe_web', 'http://tool-firecrawl:3002'),
                                 ('firecrawl', 'https://api.firecrawl.dev'),
                                 ('firecrawl', 'http://tool-firecrawl:3002.evil.test'),
                                 ('firecrawl', 'http://tool-firecrawl:3002@evil.test'),
                                 ('firecrawl', 'http://untrusted:3002')]:
            self.assertFalse(fetch.uses_managed_firecrawl({'web_loader_engine': engine, 'firecrawl_api_url': endpoint}))

    def urls(self, urls, syntax=lambda _: True, allowed=lambda _: True):
        return fetch.managed_public_urls(urls, syntax, lambda ip: ipaddress.ip_address(ip).is_global, allowed)

    def test_public_urls_need_no_local_dns(self):
        urls = ['https://example.com/page', 'https://www.python.org/', 'https://1.1.1.1/']
        self.assertEqual(self.urls(urls), urls)

    def test_private_unsafe_and_confusing_urls_are_rejected(self):
        for url in ['http://127.0.0.1', 'http://192.168.2.103', 'http://169.254.169.254',
                    'http://[::1]', 'http://[::ffff:127.0.0.1]', 'http://localhost',
                    'http://ai.b1.germering', 'http://host.local', 'http://control-plane',
                    'file:///etc/passwd', 'ftp://example.com', 'https://user:pass@example.com',
                    'http://127.0.0.1\\@example.com', 'https://example.com/\npath',
                    'https://example.com:8080', 'https://example.com:bad', 'http://[fe80::1%25eth0]',
                    'https://example.com/ path', 'http://%31%32%37.0.0.1']:
            with self.subTest(url=url):
                self.assertEqual(self.urls([url]), [])

    def test_upstream_syntax_and_filter_list_remain_enforced(self):
        self.assertEqual(self.urls(['https://example.com'], syntax=lambda _: False), [])
        self.assertEqual(self.urls(['https://blocked.test'], allowed=lambda _: False), [])

    def test_embedded_ip_guard_is_called(self):
        seen = []
        def reject(ip):
            seen.append(ip)
            return False
        self.assertEqual(fetch.managed_public_urls(['http://[64:ff9b::7f00:1]'], lambda _: True, reject, lambda _: True), [])
        self.assertEqual(seen, ['64:ff9b::7f00:1'])

    def test_patch_is_idempotent_and_preserves_non_managed_path(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'web').mkdir()
            paths = [(root / 'web/utils.py', patcher.LOADER_OLD), (root / 'utils.py', patcher.CONTENT_OLD)]
            for path, anchor in paths:
                path.write_text('def example():\n' + anchor + '\n')
            patcher.patch_managed_fetch(root)
            first = [p.read_bytes() for p, _ in paths]
            patcher.patch_managed_fetch(root)
            self.assertEqual(first, [p.read_bytes() for p, _ in paths])
            self.assertIn('safe_validate_urls(candidate_urls)', paths[0][0].read_text())
            self.assertIn('validate_url(url)', paths[1][0].read_text())

    def test_drift_aborts_without_partial_write(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'web').mkdir()
            path = root / 'web/utils.py'
            path.write_text('def example():\n' + patcher.LOADER_OLD + '\n')
            (root / 'utils.py').write_text('changed = True\n')
            before = path.read_bytes()
            with self.assertRaisesRegex(RuntimeError, 'anchor changed'):
                patcher.patch_managed_fetch(root)
            self.assertEqual(before, path.read_bytes())


if __name__ == '__main__':
    unittest.main()
