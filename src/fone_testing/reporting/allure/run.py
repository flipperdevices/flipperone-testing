"""Run atomic pytest cases and always finish their standalone Allure report."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--suite', default='pytest')
    parser.add_argument('--results', type=Path, default=Path('test-results'))
    parser.add_argument('--no-html', action='store_true',
                        help='Collect native results only; CI renders in the final job step')
    parser.add_argument('--history', type=Path)
    parser.add_argument('--full-profile', action='store_true',
                        help='Run the complete configured profile, ignoring ALLURE_TESTPLAN_PATH')
    parser.add_argument('pytest_args', nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    pytest_args = args.pytest_args
    if pytest_args[:1] == ['--']:
        pytest_args = pytest_args[1:]
    if any(arg.startswith(('--alluredir', '--clean-alluredir')) for arg in pytest_args):
        parser.error('The wrapper owns the fresh Allure results directory')
    results = args.results.resolve()
    native = results / 'allure-results'
    if args.results.is_symlink() or native.is_symlink() or (native.exists() and any(native.iterdir())):
        parser.error('Choose a new results directory; prior Allure results must not be mixed')
    native.mkdir(parents=True, exist_ok=True)
    started = int(time.time() * 1000)
    # FO_SUITE selects the functional Linux/MCU lease contract; reporting must
    # not replace it with a presentation/history scope such as linux-smoke.
    env = {**os.environ, 'FONE_REPORT_SUITE': args.suite}
    if args.full_profile:
        env.pop('ALLURE_TESTPLAN_PATH', None)
    command = [sys.executable, '-m', 'pytest', '-p', 'fone_testing.pytest_plugin.reporting',
               *pytest_args, '--alluredir=' + str(native), '--allure-no-capture']
    code, interrupted = 2, []
    process, handlers = None, {}
    def forward(signum, frame):
        interrupted.append(signum)
        if process is not None and process.poll() is None:
            process.send_signal(signum)
    if threading.current_thread() is threading.main_thread():
        for signum in (signal.SIGTERM, signal.SIGINT):
            handlers[signum] = signal.signal(signum, forward)
    try:
        process = subprocess.Popen(command, env=env, start_new_session=True)
        code = process.wait()
        if interrupted:
            code = 128 + interrupted[0]
    finally:
        for signum, handler in handlers.items():
            signal.signal(signum, handler)
        # Collection/import/interruption failures can occur before session hooks.
        if not (native / 'fone-run.json').exists():
            metadata = {'schema': 1, 'source': 'pytest-wrapper', 'suite': args.suite,
                        'run_id': os.getenv('GITHUB_RUN_ID', 'local'),
                        'started_at': started, 'finished_at': int(time.time() * 1000),
                        'workload_profile': 'default', 'checkpoint': 'default',
                        'pytest_exit_code': code, 'result_ids': [], 'result_count': 0}
            (native / 'fone-run.json').write_text(json.dumps(metadata, indent=2) + '\n')
    if not args.no_html:
        from .finish import finish
        try:
            result = finish(results, results / 'allure-report', suite=args.suite,
                            source_status='success' if code == 0 else 'failure',
                            run_id=os.getenv('GITHUB_RUN_ID', 'local'),
                            run_attempt=os.getenv('GITHUB_RUN_ATTEMPT', '1'), history=args.history)
            print('Allure report: ' + str(result['html']), flush=True)
        except Exception as error:
            print(f'Allure report failed: {type(error).__name__}', file=sys.stderr)
            return code or 1
    return code if code >= 0 else 128 - code


if __name__ == '__main__':
    raise SystemExit(main())
