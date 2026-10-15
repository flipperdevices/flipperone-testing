#!/usr/bin/env python3
"""Anchor the suite deadline to dispatch time, including the hardware queue."""
from datetime import datetime
import json
import os
from pathlib import Path
import time
from urllib.request import Request, urlopen


def main():
    url = (os.environ['GITHUB_API_URL'] + '/repos/' + os.environ['GITHUB_REPOSITORY']
           + '/actions/runs/' + os.environ['GITHUB_RUN_ID'])
    request = Request(url, headers={'Authorization': 'Bearer ' + os.environ['API_TOKEN'],
                                   'Accept': 'application/vnd.github+json'})
    with urlopen(request, timeout=30) as response:
        run = json.load(response)
    started = datetime.fromisoformat(run['created_at'].replace('Z', '+00:00')).timestamp()
    elapsed = time.time() - started
    output = Path('test-results')
    output.mkdir(exist_ok=True)
    (output / 'run-origin.json').write_text(json.dumps({
        'run_id': run['id'], 'created_at': run['created_at'], 'url': run['html_url'],
        'seconds_before_checkout_finished': round(elapsed, 3)}, indent=2) + '\n')
    (Path(os.environ['RUNNER_TEMP']) / 'nightly-started').write_text(str(started))
    if elapsed < -60 or elapsed > 1200:
        raise SystemExit('Queue/setup exceeded its 20-minute budget; dispatch a new run')


if __name__ == '__main__':
    main()
