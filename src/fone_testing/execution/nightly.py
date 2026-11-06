"""CLI composition for the existing combined qualification profile."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

from fone_testing.runtime.paths import PROJECT_ROOT
from fone_testing.execution.profiles import WORKLOAD_PARAMETERS, QUALIFICATION_SECONDS


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate-dir', required=True)
    parser.add_argument('--tools-dir', default='workload-tools')
    parser.add_argument('--output', default='test-results')
    parser.add_argument('--started-at', type=float)
    parser.add_argument('--timeout-seconds', type=int, default=QUALIFICATION_SECONDS)
    parser.add_argument('--network-links-config', help='Private JSON topology for reserved USB/AP peers')
    parser.add_argument('--no-html', action='store_true',
                        help='CI: render the report in the workflow final reporting step')
    args = parser.parse_args(argv)
    # Native pytest is the only qualification execution path.
    root = PROJECT_ROOT
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from fone_testing.reporting.allure.run import main as pytest_main
    parameters = json.dumps(WORKLOAD_PARAMETERS, sort_keys=True, separators=(',', ':'))
    profile = 'cpu120-' + hashlib.sha256(parameters.encode()).hexdigest()[:12]
    options = ['--suite', 'nightly-linux', '--results', str(Path(args.output).resolve()), '--full-profile']
    if args.no_html:
        options += ['--no-html']
    options += ['--',
               '-c', str(root / 'pyproject.toml'), str(root), '--fone-profile', 'qualification', '-v',
               '--nightly-candidate-dir', str(Path(args.candidate_dir).resolve()),
               '--nightly-tools-dir', str(Path(args.tools_dir).resolve()),
               '--nightly-output', str(Path(args.output).resolve()),
               '--nightly-timeout-seconds', str(args.timeout_seconds),
               '--fone-workload-profile', profile]
    if args.started_at is not None:
        options += ['--nightly-started-at', str(args.started_at)]
    if args.network_links_config:
        options += ['--network-links-config', str(Path(args.network_links_config).resolve())]
    return pytest_main(options)

if __name__ == "__main__":
    raise SystemExit(main())
