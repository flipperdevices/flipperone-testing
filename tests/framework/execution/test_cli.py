"""Launch qualification through the native reporting wrapper from a source checkout."""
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

    def test_cli_forwards_private_peer_topology(self):
        with mock.patch('fone_testing.reporting.allure.run.main', return_value=0) as main:
            nightly_main(['--candidate-dir', '/tmp/candidate',
                          '--network-links-config', '/tmp/private/peers.json'])
        options = main.call_args.args[0]
        self.assertEqual(options[options.index('--network-links-config') + 1], str(Path('/tmp/private/peers.json').resolve()))


def test_nightly_script_entrypoint_does_not_require_pythonpath():
    import os
    import subprocess
    import sys
    env = dict(os.environ)
    env.pop('PYTHONPATH', None)
    root = Path(__file__).resolve().parents[3]
    result = subprocess.run([sys.executable, 'tools/run_nightly.py', '--help'],
                            cwd=root, env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert '--candidate-dir' in result.stdout
