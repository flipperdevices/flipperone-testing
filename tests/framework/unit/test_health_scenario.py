"""The health scenario (baseline, final-check): its one telemetry sample, the thermal gate and its request rules.

Both stages run in-process through ``health.main`` on a fake /proc and /sys, loaded the DUT
way, with ``dmesg`` replaced by a stand-in that writes one boot line.
"""
import contextlib
import csv
import io
import json
from pathlib import Path
from unittest import mock

import pytest

from fone_testing.platforms.linux.scenarios import scenario_reply
from tests.framework.fakes import scenario_loader

health = scenario_loader.load('health')
watchdog = scenario_loader.load('_watchdog')

BOOT = 'health-boot'
DMESG = '[    1.000000] boot completed\n'


def device(tmp_path, *, thermal=True):
    """``(proc, sys)`` of a fake DUT with one boot id, one CPU policy and, with ``thermal``, one thermal zone."""
    proc, sysfs = tmp_path / 'proc', tmp_path / 'sys'
    (proc / 'sys/kernel/random').mkdir(parents=True)
    (proc / 'sys/kernel/random/boot_id').write_text(BOOT + '\n')
    for name in ('meminfo', 'cpuinfo', 'mounts', 'cmdline', 'uptime'):
        (proc / name).write_text('test snapshot\n')
    policy = sysfs / 'devices/system/cpu/cpufreq/policy0'
    policy.mkdir(parents=True)
    (policy / 'scaling_cur_freq').write_text('1800000\n')
    if thermal:
        zone = sysfs / 'class/thermal/thermal_zone0'
        zone.mkdir(parents=True)
        (zone / 'temp').write_text('42000\n')
        (zone / 'type').write_text('soc\n')
    return proc, sysfs


def passed_baseline(results):
    """What a passed baseline left in ``results``: the gate document and its kernel log."""
    results.mkdir(parents=True, exist_ok=True)
    watchdog.write_json(results / 'baseline.json', {'stage': 'baseline', 'status': 'pass', 'boot_id': BOOT,
                                                    'network_counters': {}})
    (results / 'baseline-dmesg.log').write_text(DMESG)


def run_health(argv, request, proc, sysfs):
    """``(exit code, reply)`` of ``health.py <argv>`` with ``request`` (a JSON value, or raw text) on stdin."""
    def dmesg(command, timeout, logfile):
        assert command[0] == 'dmesg'
        Path(logfile).write_text(DMESG)

    text = request if isinstance(request, str) else json.dumps(request)
    stdout = io.StringIO()
    with mock.patch.object(watchdog, 'PROC', proc), mock.patch.object(watchdog, 'SYS', sysfs), \
            mock.patch.object(watchdog, 'run_command', side_effect=dmesg), \
            mock.patch('sys.stdin', io.StringIO(text)), contextlib.redirect_stdout(stdout):
        code = health.main(argv)
    return code, scenario_reply(stdout.getvalue().encode(), code, 'dut-stage')


# Accepted values of every option the action takes, so the sample runs under the full request.
ACCEPTED = {'baseline': {'replace': False, 'max_temp_mc': 95000},
            'final-check': {'expected_boot_id': BOOT, 'max_temp_mc': 95000}}


@pytest.mark.parametrize('action', ['baseline', 'final-check'])
def test_health_takes_one_telemetry_sample_under_its_stage_label(tmp_path, action):
    proc, sysfs = device(tmp_path)
    results = tmp_path / 'results'
    if action == 'final-check':
        passed_baseline(results)
    code, reply = run_health([action], {'output': str(results), **ACCEPTED[action]}, proc, sysfs)
    assert code == 0 and reply['value']['status'] == 'pass', reply
    with (results / 'telemetry.csv').open(newline='') as stream:
        rows = list(csv.DictReader(stream))
    # One sample: one row per sensor (the thermal zone and the CPU policy), all under the stage's label.
    assert [(row['stage'], row['kind'], row['sensor']) for row in rows] == [
        (action, 'temperature', 'thermal_zone0:soc'), (action, 'cpu_frequency', 'policy0')]
    document = json.loads((results / (action + '.json')).read_text())
    assert document['temperature_max_mc'] == reply['value']['temperature_max_mc'] == 42000
    # No monitor thread ran: neither the reply nor the stage file carries a telemetry summary.
    assert 'telemetry' not in reply['value'] and 'telemetry' not in document


@pytest.mark.parametrize('action', ['baseline', 'final-check'])
def test_health_without_thermal_sensors_is_missing_dependency(tmp_path, action):
    proc, sysfs = device(tmp_path, thermal=False)
    results = tmp_path / 'results'
    if action == 'final-check':
        passed_baseline(results)
    code, reply = run_health([action], {'output': str(results)}, proc, sysfs)
    assert code == 1, reply
    assert reply['value']['status'] == 'missing_dependency' and 'No thermal sensors' in reply['error'], reply
    assert json.loads((results / (action + '.json')).read_text())['status'] == 'missing_dependency'


def listing(directory):
    """Every path under ``directory`` with the bytes of each file."""
    return {path.relative_to(directory).as_posix(): path.read_bytes() if path.is_file() else None
            for path in sorted(directory.rglob('*'))}


# (argv, request) pairs the scenario refuses; the request is built from the results path.
REFUSED = {
    'baseline-unknown-key': (['baseline'], lambda out: {'output': out, 'colour': 'red'}),
    'baseline-replace-int': (['baseline'], lambda out: {'output': out, 'replace': 1}),
    'baseline-replace-text': (['baseline'], lambda out: {'output': out, 'replace': 'yes'}),
    'baseline-replace-null': (['baseline'], lambda out: {'output': out, 'replace': None}),
    'baseline-expected-boot-id': (['baseline'], lambda out: {'output': out, 'expected_boot_id': BOOT}),
    'final-check-replace': (['final-check'], lambda out: {'output': out, 'replace': False}),
    'final-check-unknown-key': (['final-check'], lambda out: {'output': out, 'stage': 'baseline'}),
    'boot-id-empty': (['final-check'], lambda out: {'output': out, 'expected_boot_id': ''}),
    'boot-id-nul': (['final-check'], lambda out: {'output': out, 'expected_boot_id': 'boot\x00id'}),
    'boot-id-too-long': (['final-check'], lambda out: {'output': out, 'expected_boot_id': 'b' * 129}),
    'boot-id-number': (['final-check'], lambda out: {'output': out, 'expected_boot_id': 7}),
    'max-temp-bool': (['baseline'], lambda out: {'output': out, 'max_temp_mc': True}),
    'max-temp-zero': (['final-check'], lambda out: {'output': out, 'max_temp_mc': 0}),
    'max-temp-negative': (['baseline'], lambda out: {'output': out, 'max_temp_mc': -1}),
    'max-temp-float': (['final-check'], lambda out: {'output': out, 'max_temp_mc': 95000.5}),
    'max-temp-text': (['baseline'], lambda out: {'output': out, 'max_temp_mc': '95000'}),
    'output-missing': (['baseline'], lambda out: {}),
    'output-relative': (['final-check'], lambda out: {'output': 'results'}),
    'output-not-normalised': (['baseline'], lambda out: {'output': out + '/../results'}),
    'not-json': (['baseline'], lambda out: '{"output": '),
    'not-an-object': (['final-check'], lambda out: [out]),
    'oversized': (['baseline'], lambda out: {'output': out, 'pad': 'x' * health.MAX_REQUEST_BYTES}),
    'extra-argv-word': (['baseline', 'final-check'], lambda out: {'output': out}),
    'no-action': ([], lambda out: {'output': out}),
    'unknown-action': (['collect'], lambda out: {'output': out}),
}


@pytest.mark.parametrize('case', REFUSED)
def test_health_requests_are_refused_without_writing(tmp_path, case):
    argv, build = REFUSED[case]
    proc, sysfs = device(tmp_path)
    results = tmp_path / 'results'
    # A root where either stage would write: a passed baseline (a re-baseline would copy it to
    # history/) and an earlier final-check (a run would rotate it).
    passed_baseline(results)
    watchdog.write_json(results / 'final-check.json', {'stage': 'final-check', 'status': 'pass'})
    before = listing(results)
    code, reply = run_health(argv, build(str(results)), proc, sysfs)
    assert code == 2, reply
    assert reply['value']['status'] == 'refused', reply
    assert listing(results) == before
