"""Render native pytest Allure results after success, failure or interruption."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
from fone_testing.runtime.paths import ALLURE_ASSETS
import re
import shutil
import subprocess
import tempfile
import time
import uuid

from fone_testing.reporting.evidence.files import MAX_FILES, parse_json, read_file, read_json, safe_attachment_path, write_json
from fone_testing.reporting.evidence.sanitize import Sanitizer
from .config import https_url

MAX_BYTES = 96 * 1024 * 1024
IDENTITY = re.compile(r'^[A-Za-z0-9_-]{1,100}$')
CONTEXT_BYTES = 64 * 1024
# Exit status of generate.mjs when the standalone page exceeds its size limit.
OVERSIZED_REPORT = 3
OUTCOMES = {'success', 'passed', 'failure', 'failed', 'cancelled', 'skipped', 'timed_out', 'not-run'}


def empty_passed_container(record):
    """Omit only fixture bookkeeping with an explicit successful outcome.

    Unknown fields/statuses stay visible, including interrupted finalizers from
    older adapters. Never remove test results or fixtures carrying evidence.
    """
    if set(record) - {'uuid', 'children', 'befores', 'afters', 'start', 'stop'}:
        return False
    fixtures = []
    for phase in ('befores', 'afters'):
        values = record.get(phase, [])
        if not isinstance(values, list):
            return False
        fixtures.extend(values)
    return bool(fixtures) and all(
        isinstance(fixture, dict) and fixture.get('status') == 'passed'
        and not (set(fixture) - {'name', 'status', 'start', 'stop', 'steps', 'attachments'})
        and fixture.get('steps', []) == [] and fixture.get('attachments', []) == []
        for fixture in fixtures)


def coalesce_bookkeeping_containers(directory, result_ids):
    """Keep unfinished finalizers, grouping only evidence-free fixture scopes.

    Some adapters emit one status-less finalizer per fixture. These cannot be
    omitted as successful. Containers with identical children can instead share
    a file without changing any fixture, result or attachment.
    """
    groups = {}
    for path in sorted(directory.glob('*-container.json')):
        record = read_json(path)
        children = record.get('children', [])
        if (set(record) - {'uuid', 'children', 'befores', 'afters', 'start', 'stop'}
                or not isinstance(record.get('uuid'), str)
                or not isinstance(children, list)
                or not all(isinstance(child, str) for child in children)
                or len(set(children)) != len(children) or not set(children) <= result_ids):
            continue
        fixtures = [record.get(phase, []) for phase in ('befores', 'afters')]
        if not all(isinstance(values, list) for values in fixtures):
            continue
        if not all(isinstance(fixture, dict)
                   and not set(fixture) - {'name', 'status', 'start', 'stop', 'steps', 'attachments'}
                   and fixture.get('status') in (None, 'passed')
                   and fixture.get('steps', []) == [] and fixture.get('attachments', []) == []
                   and isinstance(fixture.get('start'), (int, float))
                   and not isinstance(fixture['start'], bool) and math.isfinite(fixture['start'])
                   for values in fixtures for fixture in values):
            continue
        if not all(isinstance(record.get(key), (int, float))
                   and not isinstance(record[key], bool) and math.isfinite(record[key])
                   for key in ('start', 'stop')):
            continue
        groups.setdefault(tuple(sorted(children)), []).append((path, record))
    merged = []
    for children, members in groups.items():
        if len(members) < 2:
            continue
        path, first = members[0]
        combined = {'uuid': first['uuid'], 'children': list(children),
                    'start': min(record['start'] for _, record in members),
                    'stop': max(record['stop'] for _, record in members)}
        for phase in ('befores', 'afters'):
            combined[phase] = sorted(
                [fixture for _, record in members for fixture in record.get(phase, [])],
                key=lambda fixture: fixture['start'])
        write_json(path, combined)
        for redundant, _ in members[1:]:
            redundant.unlink()
        merged.append({'output_uuid': first['uuid'],
                       'sources': [{key: record[key] for key in ('uuid', 'start', 'stop')}
                                   for _, record in members]})
    return {'files_removed': sum(len(group['sources']) - 1 for group in merged), 'groups': merged}


def single_out_shared_fixtures(directory, records):
    """Show a fixture shared by several tests once, beside the test it ran next to.

    The renderer copies a container's fixtures into every child, so a session fixture
    was repeated in each test record. Its setup ran before the earliest child and its
    teardown after the latest one; they are kept on exactly those two tests. A phase
    with a fixture that did not pass stays on every child: it explains all of them.
    """
    order = {record['uuid']: (record.get('start', 0), record.get('stop', 0))
             for record in records if isinstance(record.get('uuid'), str)}
    moved = []
    for path in sorted(directory.glob('*-container.json')):
        record = read_json(path)
        children = record.get('children', [])
        if (not isinstance(record.get('uuid'), str) or not isinstance(children, list) or len(children) < 2
                or not all(isinstance(child, str) and child in order for child in children)):
            continue
        phases = {phase: record.get(phase, []) for phase in ('befores', 'afters')}
        if not all(isinstance(values, list) and all(
                isinstance(fixture, dict) and fixture.get('status') in (None, 'passed') for fixture in values)
                for values in phases.values()):
            continue
        first = min(children, key=lambda child: order[child][0])
        last = max(children, key=lambda child: order[child][1])
        rest = {key: value for key, value in record.items() if key not in ('uuid', 'children', 'befores', 'afters')}
        path.unlink()
        for phase, child in (('befores', first), ('afters', last)):
            if phases[phase]:
                uuid = hashlib.sha256((record['uuid'] + ':' + phase).encode()).hexdigest()[:32]
                write_json(directory / (uuid + '-container.json'),
                           {**rest, 'uuid': uuid, 'children': [child], phase: phases[phase]})
        moved.append({'uuid': record['uuid'], 'children': len(children),
                      'setup_shown_with': first if phases['befores'] else None,
                      'teardown_shown_with': last if phases['afters'] else None})
    return {'containers': len(moved), 'moved': moved}


def run_diagnostics(results, output, sanitizer):
    """Select compact final run observations; complete tables stay in the ZIP."""
    from .workload_metrics import RUN_DIAGNOSTICS
    source = Path(results) / RUN_DIAGNOSTICS
    if not source.exists():
        return [], []
    paths = sorted(source.iterdir())
    if source.is_symlink() or len(paths) > 16:
        raise ValueError('Invalid run diagnostics directory')
    output.mkdir()
    selected, omitted, total = [], [], 0
    for path in paths:
        if not re.fullmatch(r'[a-z0-9-]+\.(?:json|svg|csv|txt)', path.name):
            raise ValueError('Invalid run diagnostic filename')
        body = read_file(path, root=source)
        if path.suffix not in ('.json', '.svg'):
            omitted.append({'name': path.name, 'reason': 'Complete table is available in the evidence ZIP'})
            continue
        if path.suffix == '.json':
            value = parse_json(body)
            sanitizer.discover(value)
            body = json.dumps(sanitizer.clean_json(value), ensure_ascii=False, allow_nan=False, indent=2).encode()
        else:
            body = sanitizer.clean_svg(body.decode('utf-8')).encode()
        # Consumers such as TestOps can read the sanitized file even when it
        # exceeds the separate budget for embedding in the HTML.
        (output / path.name).write_bytes(body)
        if len(body) > 256 * 1024 or total + len(body) > 512 * 1024:
            omitted.append({'name': path.name, 'reason': 'HTML diagnostic size budget; complete data is in the evidence ZIP'})
            continue
        total += len(body)
        selected.append({'name': path.name, 'bytes': len(body)})
    return selected, omitted


def native_directories(root):
    """Only native result folders are inputs; source artifacts may contain logs."""
    if root.is_symlink() or not root.is_dir():
        raise ValueError('Results must be a regular directory')
    found = []
    if root.name == 'allure-results':
        return [root]
    visited = 0
    for current, dirs, _ in os.walk(root, followlinks=False):
        visited += 1
        if visited > 512:
            raise ValueError('Too many result directories')
        for name in list(dirs):
            child = Path(current) / name
            if child.is_symlink():
                raise ValueError('Result directory links are not supported')
            if name == 'allure-results':
                found.append(child)
                dirs.remove(name)
            elif name in ('node_modules', '.git', 'allure-report'):
                dirs.remove(name)
    return sorted(found)


def infrastructure_result(suite, reason, started, stopped, run_url):
    identity = 'flipperone.infrastructure.' + suite
    record = {'uuid': str(uuid.uuid4()), 'name': 'Test execution completed',
              'fullName': identity, 'historyId': hashlib.sha256(identity.encode()).hexdigest(),
              'testCaseId': hashlib.sha256(identity.encode()).hexdigest(),
              'status': 'broken', 'stage': 'finished', 'start': started, 'stop': stopped,
              'statusDetails': {'message': reason},
              'description': 'Execution evidence is incomplete. This is an infrastructure outcome, not an extra passing test.',
              'labels': [{'name': 'parentSuite', 'value': 'Flipper One'},
                         {'name': 'suite', 'value': suite}, {'name': 'subSuite', 'value': 'Infrastructure'}]}
    if run_url:
        record['links'] = [{'name': 'Workflow run', 'url': run_url, 'type': 'link'}]
    return record


def failure_context(results, sanitizer):
    """Only bounded, locally authored status metadata may explain early failures."""
    context, errors = {}, []
    for name in ('workflow-status.json', 'run-origin.json'):
        path = results / name
        if not path.exists() and not path.is_symlink():
            continue
        try:
            value = parse_json(read_file(path, root=results, limit=CONTEXT_BYTES))
            if not isinstance(value, dict):
                raise ValueError('Status must be an object')
            sanitizer.discover(value)
            context[name] = sanitizer.clean_json(value)
        except (OSError, ValueError):
            errors.append(f'{name} could not be read as bounded safe status metadata.')
    workflow = context.get('workflow-status.json', {})
    outcomes = []
    if isinstance(workflow.get('status'), str) and workflow['status'] in OUTCOMES:
        outcomes.append('source=' + workflow['status'])
    steps = workflow.get('steps', {})
    if isinstance(steps, dict):
        outcomes.extend(f'{name}={value}' for name, value in sorted(steps.items())
                        if re.fullmatch(r'[A-Za-z0-9_.-]{1,80}', name) and isinstance(value, str) and value in OUTCOMES)
    upstream = workflow.get('upstream_preparation', workflow.get('preparation'))
    if isinstance(upstream, dict):
        upstream = upstream.get('result', upstream.get('status'))
    if isinstance(upstream, str) and upstream in OUTCOMES:
        outcomes.append('upstream preparation=' + upstream)
    if outcomes:
        errors.append('Workflow outcomes: ' + '; '.join(outcomes) + '.')
    return context, errors


def context_boundaries(context, now):
    def timestamp(value):
        try:
            if isinstance(value, str):
                parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
                if parsed.tzinfo is None or parsed.utcoffset() is None:
                    return None
                value = parsed.timestamp() * 1000
            elif isinstance(value, (int, float)) and not isinstance(value, bool):
                value = value * 1000 if value < 100_000_000_000 else value
            else:
                return None
            return int(value) if math.isfinite(value) and 0 < value <= now + 60_000 else None
        except (ValueError, OverflowError, OSError):
            return None
    origin, workflow = context.get('run-origin.json', {}), context.get('workflow-status.json', {})
    upstream = workflow.get('upstream_preparation', {})
    upstream = upstream if isinstance(upstream, dict) else {}
    starts = [timestamp(v) for v in (origin.get('created_at'), origin.get('qualification_started_at'),
                                    workflow.get('started_at'), upstream.get('started_at'))]
    stops = [timestamp(v) for v in (workflow.get('finished_at'), upstream.get('finished_at'))]
    starts, stops = [v for v in starts if v is not None], [v for v in stops if v is not None]
    started = min(starts) if starts else now
    stopped = max(stops) if stops and max(stops) >= started else now
    return started, max(started, stopped), bool(starts)


def finish(results, output, *, suite, source_status='success', run_id='local',
           run_url=None, history=None, report_url=None, source_jobs=None, run_attempt='1'):
    if not IDENTITY.fullmatch(suite):
        raise ValueError('Invalid suite identity')
    run_id = str(run_id)
    if not IDENTITY.fullmatch(run_id):
        raise ValueError('Invalid run identity')
    run_attempt = str(run_attempt)
    if not re.fullmatch(r'[1-9][0-9]*', run_attempt):
        raise ValueError('Invalid run attempt')
    run_url, report_url = https_url(run_url), https_url(report_url)
    original_results, original_output = Path(results), Path(output)
    if original_results.is_symlink() or original_output.is_symlink():
        raise ValueError('Input and output roots cannot be links')
    results, output = original_results.resolve(), original_output.resolve()
    if output == results or output in results.parents:
        raise ValueError('Output must not replace its input tree')
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise ValueError('Output must be absent or empty')
    sources = native_directories(results)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix='.allure-finish-', dir=output.parent)).resolve()
    native = temporary / 'allure-results'
    native.mkdir()
    sanitizer = Sanitizer.from_environment()
    metadata, records, metrics, profiles, copied, total = [], [], [], set(), 0, 0
    omitted_containers = {'files': 0, 'bytes': 0}
    reasons = []
    now = int(time.time() * 1000)
    try:
        for index, source in enumerate(sources):
            staging = temporary / f'input-{index}'
            staging.mkdir()
            for path in sorted(source.iterdir()):
                if path.is_dir() or path.is_symlink():
                    raise ValueError('Native Allure inputs must be flat regular files')
                path = safe_attachment_path(path)
                copied += 1
                total += path.stat().st_size
                if copied > MAX_FILES or total > MAX_BYTES:
                    raise ValueError('Native Allure input exceeds limits')
                shutil.copyfile(path, staging / path.name)
            sanitizer.sanitize_results(staging)
            info = read_json(staging / 'fone-run.json') if (staging / 'fone-run.json').exists() else None
            if info:
                metadata.append(info)
                profile = info.get('workload_profile', 'default')
                if not isinstance(profile, str) or not IDENTITY.fullmatch(profile):
                    raise ValueError('Invalid workload profile')
                profiles.add(profile)
            session_records = [read_json(path) for path in sorted(staging.glob('*-result.json'))]
            if info and info.get('pytest_exit_code') == 1 and not any(
                    row.get('status') in ('failed', 'broken') for row in session_records):
                reasons.append('A failed pytest session has no corresponding failed/broken native result.')
            emitted = info.get('result_ids') if info else None
            observed = [row.get('uuid') for row in session_records]
            if (not isinstance(emitted, list) or not all(isinstance(value, str) for value in emitted)
                    or len(set(emitted)) != len(emitted)
                    or info.get('result_count') != len(emitted)
                    or sorted(emitted) != sorted(value for value in observed if isinstance(value, str))
                    or len(observed) != len(emitted)):
                reasons.append('A pytest session has missing or inconsistent native result inventory.')
            for path in sorted(staging.iterdir()):
                if path.name.startswith('fone-'):
                    continue
                if path.name.endswith('-container.json') and empty_passed_container(read_json(path)):
                    omitted_containers['files'] += 1
                    omitted_containers['bytes'] += path.stat().st_size
                    continue
                if path.name.endswith('-result.json'):
                    records.append(read_json(path))
                if path.name.endswith('-perf.json') or path.name == 'performance.json':
                    values = read_json(path)
                    if not isinstance(values, list):
                        raise ValueError('Performance samples must be a list')
                    metrics.extend(values)
                    # Metrics are merged into one file, avoiding name collisions.
                    continue
                target = native / path.name
                if target.exists():
                    raise ValueError('Duplicate native filename across pytest sessions')
                shutil.copyfile(path, target)
            shutil.rmtree(staging)
        if not profiles:
            profiles.add('default')
        stamps = [value for info in metadata for value in
                  (info.get('started_at'), info.get('finished_at'))
                  if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)]
        started, stopped = (int(min(stamps)), int(max(stamps))) if stamps else (now, now)
        if not records:
            reasons.append('No native pytest test results were collected.')
        if len(metadata) != len(sources):
            reasons.append('At least one pytest session did not produce its completion metadata.')
        for info in metadata:
            code = info.get('pytest_exit_code')
            if code not in (0, 1):
                reasons.append(f"Pytest session {info.get('suite', suite)} stopped with exit code {code}.")
            elif code == 1 and not any(r.get('status') in ('failed', 'broken') for r in records):
                reasons.append('Pytest failed without a corresponding failed/broken result.')
        if source_status not in ('success', 'passed') and not any(r.get('status') in ('failed', 'broken') for r in records):
            reasons.append('The source job did not succeed; inspect its preparation and execution steps.')
        # Allure groups equal history identities as retries. Until an explicit
        # retry policy exists, never hide a failing observation behind a pass.
        identities = {}
        for record in records:
            identity = record.get('historyId')
            if identity:
                identities.setdefault(identity, set()).add(record.get('status'))
        if any('passed' in statuses and statuses.intersection({'failed', 'broken'})
               for statuses in identities.values()):
            reasons.append('Conflicting native outcomes share a history identity; inspect every observation.')
        context = {}
        timing_source = 'pytest-session' if stamps else 'report-generation-fallback'
        if reasons:
            context, context_reasons = failure_context(results, sanitizer)
            reasons.extend(context_reasons)
            if not stamps:
                started, stopped, has_origin = context_boundaries(context, now)
                if has_origin:
                    timing_source = 'workflow-status-metadata'
            record = infrastructure_result(suite, '\n'.join(reasons), started, stopped, run_url)
            if context:
                source = str(uuid.uuid4()) + '-attachment.json'
                write_json(native / source, context)
                record['attachments'] = [{'name': 'Workflow execution context', 'source': source,
                                          'type': 'application/json'}]
            write_json(native / (record['uuid'] + '-result.json'), record)
            records.append(record)
        # Native metric scopes must be declared by the producing pytest session.
        for metric in metrics:
            if not isinstance(metric, dict) or not any(str(metric.get('key', '')).startswith(profile + '.') for profile in profiles):
                raise ValueError('A metric does not belong to a recorded workload profile')
        write_json(native / 'native-metrics-perf.json', metrics)
        coalesced = coalesce_bookkeeping_containers(
            native, {record['uuid'] for record in records if isinstance(record.get('uuid'), str)})
        shared = single_out_shared_fixtures(native, records)
        diagnostics, omitted_diagnostics = run_diagnostics(results, temporary / 'run-diagnostics', sanitizer)
        audit = {'schema': 1, 'source': 'native-pytest', 'suite': suite,
                 'profile_id': next(iter(profiles)) if len(profiles) == 1 else 'multiple',
                 'profile_ids': sorted(profiles), 'report_name': f'Flipper One · {suite} · run {run_id}',
                 'run': {'id': run_id, 'attempt': run_attempt, 'url': run_url,
                         'started_at': started, 'finished_at': stopped,
                         'timing_source': timing_source},
                 'source_status': source_status, 'source_jobs': source_jobs,
                 'expected_results': len(records),
                 'omitted_empty_passed_fixture_containers': omitted_containers,
                 'coalesced_bookkeeping_containers': coalesced,
                 'shared_fixture_containers': shared,
                 'diagnostic_attachments': diagnostics, 'diagnostics_omitted_from_html': omitted_diagnostics,
                 'sessions': metadata, 'counts': dict(Counter(r.get('status', 'unknown') for r in records)),
                 'infrastructure_findings': reasons, 'metrics': metrics,
                 'test_results_source': 'Native allure-pytest results; no JUnit reconstruction or phase duplication.'}
        audit = sanitizer.clean_json(audit)
        from .mcu_crashes import crash_summaries, write_stacks
        audit['mcu_crashes'], traces = crash_summaries(results, sources, sanitizer, native, records)
        write_json(native / 'export-audit.json', audit)
        if suite in ('nightly-linux', 'nightly-mcu') or audit['mcu_crashes']:
            from fone_testing.reporting.evidence.archive import package
            audit['evidence'] = package(results, native, temporary / 'evidence', sanitizer,
                                        session_sources=sources)
            if traces:
                audit['evidence']['stacks'] = write_stacks(temporary / 'evidence', traces, sanitizer)
            write_json(native / 'export-audit.json', audit)
        write_json(temporary / 'audit.json', audit)
        history_output = temporary / 'history/history.jsonl'
        history_output.parent.mkdir()
        if history is not None and Path(history).exists():
            shutil.copyfile(safe_attachment_path(Path(history), limit=16 * 1024 * 1024), history_output)
        else:
            history_output.write_text('')
        generator = ALLURE_ASSETS / 'generate.mjs'
        command = ['node', str(generator), '--results', str(native), '--output', str(temporary / 'report'),
                   '--history', str(history_output)]
        if diagnostics:
            command.extend(['--diagnostics', str(temporary / 'run-diagnostics')])
        if report_url:
            command.extend(['--report-url', report_url])
        # Every earlier launch adds to the standalone page. When the page outgrows its
        # limit, the oldest half of the history is left out and the report is built again.
        while True:
            rendered = subprocess.run(command, check=False)
            earlier = history_output.read_text().splitlines(keepends=True)
            if rendered.returncode != OVERSIZED_REPORT or not earlier:
                break
            kept = earlier[(len(earlier) + 1) // 2:]
            audit['history_launches_omitted_for_size'] = (
                audit.get('history_launches_omitted_for_size', 0) + len(earlier) - len(kept))
            history_output.write_text(''.join(kept))
            write_json(temporary / 'audit.json', audit)
        if rendered.returncode:
            raise subprocess.CalledProcessError(rendered.returncode, command[:2])
        if audit.get('evidence'):
            shutil.move(temporary / 'evidence', temporary / 'report/evidence')
        if output.exists():
            output.rmdir()
        temporary.rename(output)
        return {'html': output / 'report/index.html', 'audit': audit}
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--results', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--suite', required=True)
    parser.add_argument('--source-status', default='success')
    parser.add_argument('--run-id', default=os.getenv('GITHUB_RUN_ID', 'local'))
    parser.add_argument('--run-attempt', default=os.getenv('GITHUB_RUN_ATTEMPT', '1'))
    parser.add_argument('--run-url')
    parser.add_argument('--history', type=Path)
    parser.add_argument('--report-url')
    parser.add_argument('--source-jobs', help='JSON source job outcomes, for audit only')
    args = parser.parse_args(argv)
    kwargs = vars(args)
    if args.source_jobs:
        kwargs['source_jobs'] = json.loads(args.source_jobs)
    result = finish(**kwargs)
    print('Allure report: ' + str(result['html']))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
