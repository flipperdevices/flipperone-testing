#!/usr/bin/env python3
"""Budget qualification after preparation, with a cutoff measured from dispatch."""
from datetime import datetime
import json
import os
from pathlib import Path
import time
from urllib.request import Request, urlopen


def qualification_budget(dispatched, now):
    elapsed = now - dispatched
    if elapsed < -60:
        raise ValueError('Workflow dispatch time is in the future')
    # Preparation and queueing consume the overall budget, not the entire
    # qualification window. Leave time after this cutoff for reports and restore.
    seconds = min(45 * 60, int(dispatched + 80 * 60 - now))
    if seconds < 30 * 60:
        raise ValueError('Less than 30 minutes remain for qualification; dispatch a new run')
    return seconds


def main():
    url = (os.environ['GITHUB_API_URL'] + '/repos/' + os.environ['GITHUB_REPOSITORY']
           + '/actions/runs/' + os.environ['GITHUB_RUN_ID'])
    request = Request(url, headers={'Authorization': 'Bearer ' + os.environ['API_TOKEN'],
                                   'Accept': 'application/vnd.github+json'})
    with urlopen(request, timeout=30) as response:
        run = json.load(response)
    started = datetime.fromisoformat(run['created_at'].replace('Z', '+00:00')).timestamp()
    now = time.time()
    elapsed = now - started
    output = Path('test-results')
    output.mkdir(exist_ok=True)
    (output / 'run-origin.json').write_text(json.dumps({
        'run_id': run['id'], 'created_at': run['created_at'], 'url': run['html_url'],
        'qualification_started_at': now, 'qualification_cutoff': started + 80 * 60,
        'seconds_before_checkout_finished': round(elapsed, 3)}, indent=2) + '\n')
    try:
        budget = qualification_budget(started, now)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    temporary = Path(os.environ['RUNNER_TEMP'])
    (temporary / 'nightly-started').write_text(str(now))
    (temporary / 'nightly-timeout').write_text(str(budget))


if __name__ == '__main__':
    main()
