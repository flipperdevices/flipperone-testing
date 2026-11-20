from pathlib import Path
import unittest
from unittest import mock
from fone_testing.execution.nightly import main as nightly_main
ROOT = Path(__file__).resolve().parents[3]


class NativeNightly(unittest.TestCase):
    def test_cli_uses_native_wrapper_and_html_is_default(self):
        for ci in (False, True):
            with self.subTest(ci=ci), mock.patch('fone_testing.reporting.allure.run.main', return_value=7) as main:
                argv = ['--candidate-dir', '/tmp/candidate', '--output', '/tmp/results']
                if ci:
                    argv += ['--no-html']
                self.assertEqual(nightly_main(argv), 7)
                passed = main.call_args.args[0]
                self.assertEqual('--no-html' in passed, ci)
                self.assertIn('--full-profile', passed)
                self.assertIn('--fone-profile', passed)
                self.assertIn('qualification', passed)
                self.assertIn(str(ROOT / 'pyproject.toml'), passed)
                self.assertIn('cpu120-c56f23067d78', passed)

    def test_cli_forwards_private_peer_topology_and_full_qualification_budget(self):
        with mock.patch('fone_testing.reporting.allure.run.main', return_value=0) as main:
            nightly_main(['--candidate-dir', '/tmp/candidate',
                          '--network-links-config', '/tmp/private/peers.json'])
        options = main.call_args.args[0]
        self.assertEqual(options[options.index('--network-links-config') + 1], str(Path('/tmp/private/peers.json').resolve()))
        self.assertEqual(options[options.index('--nightly-timeout-seconds') + 1], '12600')
