"""Run a selected qualification profile with native Allure reporting."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

from fone_testing.runtime.paths import PROJECT_ROOT
from fone_testing.execution.profiles import (
    MCU_PROFILES, MCU_QUALIFICATION_SECONDS, QUALIFICATION_SECONDS, REPORT_SUITES, WORKLOAD_PARAMETERS,
)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', choices=tuple(REPORT_SUITES), default='qualification')
    parser.add_argument('--report-suite', choices=('pr-mcu-smoke',),
                        help='Separate external MCU PR report/history from nightly results')
    parser.add_argument('--candidate-dir', required=True)
    parser.add_argument('--prepared-dir', help='Units only: reuse verified preparation from this same lease')
    parser.add_argument('--tools-dir', default='workload-tools')
    parser.add_argument('--output', default='test-results')
    parser.add_argument('--started-at', type=float)
    parser.add_argument('--timeout-seconds', type=int)
    parser.add_argument('--network-links-config', help='Private JSON topology for reserved USB/AP peers')
    parser.add_argument('--no-html', action='store_true',
                        help='CI: render the report in the workflow final reporting step')
    args = parser.parse_args(argv)
    # Native pytest is the only qualification execution path.
    root = PROJECT_ROOT
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from fone_testing.reporting.allure.run import main as pytest_main
    mcu = args.profile in MCU_PROFILES
    if args.prepared_dir and args.profile != 'qualification-mcu-units':
        parser.error('--prepared-dir requires --profile qualification-mcu-units')
    if args.report_suite and not mcu:
        parser.error('--report-suite requires an MCU qualification profile')
    default_timeout = MCU_QUALIFICATION_SECONDS if mcu else QUALIFICATION_SECONDS
    timeout = default_timeout if args.timeout_seconds is None else args.timeout_seconds
    options = ['--suite', args.report_suite or REPORT_SUITES[args.profile],
               '--results', str(Path(args.output).resolve()), '--full-profile']
    if args.no_html:
        options += ['--no-html']
    options += ['--',
               '-c', str(root / 'pyproject.toml'), str(root), '--fone-profile', args.profile, '-v',
               '--nightly-candidate-dir', str(Path(args.candidate_dir).resolve()),
               '--nightly-tools-dir', str(Path(args.tools_dir).resolve()),
               '--nightly-output', str(Path(args.output).resolve()),
               '--nightly-timeout-seconds', str(timeout)]
    if not mcu:
        parameters = json.dumps(WORKLOAD_PARAMETERS, sort_keys=True, separators=(',', ':'))
        profile = 'cpu120-' + hashlib.sha256(parameters.encode()).hexdigest()[:12]
        options += ['--fone-workload-profile', profile]
    if args.started_at is not None:
        options += ['--nightly-started-at', str(args.started_at)]
    if args.prepared_dir:
        options += ['--nightly-prepared-dir', str(Path(args.prepared_dir).resolve())]
    if args.network_links_config:
        options += ['--network-links-config', str(Path(args.network_links_config).resolve())]
    return pytest_main(options)

if __name__ == "__main__":
    raise SystemExit(main())
