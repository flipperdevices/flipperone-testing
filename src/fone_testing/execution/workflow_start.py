#!/usr/bin/env python3
"""Budget qualification after preparation from the current workflow attempt."""
from datetime import datetime
import json
import os
import re
from pathlib import Path
import time
from urllib.request import Request, urlopen


def qualification_budget(dispatched, now, *, window_seconds, minimum_seconds, cutoff_seconds):
    elapsed = now - dispatched
    if elapsed < -60:
        raise ValueError('Workflow dispatch time is in the future')
    # Preparation and queueing consume the overall budget, not the entire
    # qualification window. Leave time after this cutoff for reports and restore.
    seconds = min(window_seconds, int(dispatched + cutoff_seconds - now))
    if seconds < minimum_seconds:
        raise ValueError(f'Less than {minimum_seconds // 60} minutes remain for full qualification; start a new workflow attempt')
    return seconds


def main(*, window_seconds, minimum_seconds, cutoff_seconds):
    attempt = os.environ['GITHUB_RUN_ATTEMPT']
    if not re.fullmatch(r'[1-9][0-9]*', attempt):
        raise ValueError('Invalid GITHUB_RUN_ATTEMPT')
    url = (os.environ['GITHUB_API_URL'] + '/repos/' + os.environ['GITHUB_REPOSITORY']
           + '/actions/runs/' + os.environ['GITHUB_RUN_ID'] + '/attempts/' + attempt)
    request = Request(url, headers={'Authorization': 'Bearer ' + os.environ['API_TOKEN'],
                                   'Accept': 'application/vnd.github+json'})
    with urlopen(request, timeout=30) as response:
        run = json.load(response)
    if (str(run['id']) != os.environ['GITHUB_RUN_ID']
            or str(run['run_attempt']) != attempt):
        raise ValueError('GitHub response belongs to another workflow attempt')
    # The attempt endpoint returns that attempt's creation time, including its
    # queue/preparation time. The general run endpoint retains the first run's.
    started = datetime.fromisoformat(run['created_at'].replace('Z', '+00:00')).timestamp()
    now = time.time()
    elapsed = now - started
    output = Path('test-results')
    output.mkdir(exist_ok=True)
    (output / 'run-origin.json').write_text(json.dumps({
        'run_id': run['id'], 'attempt': int(attempt),
        'created_at': run['created_at'], 'url': run['html_url'],
        'qualification_started_at': now, 'qualification_cutoff': started + cutoff_seconds,
        'seconds_before_qualification': round(elapsed, 3)}, indent=2) + '\n')
    try:
        budget = qualification_budget(started, now, window_seconds=window_seconds,
                                      minimum_seconds=minimum_seconds, cutoff_seconds=cutoff_seconds)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    temporary = Path(os.environ['RUNNER_TEMP'])
    (temporary / 'nightly-started').write_text(str(now))
    (temporary / 'nightly-timeout').write_text(str(budget))
