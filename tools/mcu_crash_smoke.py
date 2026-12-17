"""Manual fo-lab check. The first case must fail with McuCrashed."""
import json
import os
import subprocess
import time
from threading import Timer
from uuid import UUID

import pytest

pytestmark = [
    pytest.mark.fone_support,
    pytest.mark.fone_platform('linux'),
    pytest.mark.skipif(os.getenv('LINUX_SUITE') != 'mcu-crash', reason='Requires explicit fault injection'),
]

MCU = {
    'format': 'uf2',
    'sha256': '594622de7f2801d4ac7d36fe025524e387b84d128e64795a34eed01555729cb6',
    'expect': {'rp2350_firmware_commit': 'ed8ef07c', 'rp2350_firmware_commit_dirty': 'false',
               'rp2350_firmware_target': '2'},
    'symbols': {'revision': 'ed8ef07c3eb06e7f140a22be0877e11adde6b409', 'target': '2',
                'sha256': '4115aaeba1ecf4ffa0027490e2a29f19b1864b6aa30bd11e05767b28b3662d5a'},
}


def boot_id(suite, label):
    result = suite.resources.shell.run(['cat', '/proc/sys/kernel/random/boot_id'], label, timeout=15)
    return UUID(result.stdout.decode().splitlines()[-1])


def test_usage_fault_during_ssh(suite):
    ctx = suite.resources
    guard = ctx.crash_guard
    assert guard and guard.dut['place'] == 'fone01'
    assert suite.candidate['mcu']['expect'] == MCU['expect']
    manifest = ctx.output / 'candidate.json'
    manifest.write_text(json.dumps({'schema': 1, 'hardware': 'flipper-one', 'mcu': MCU}))
    suite.lab.prepare(manifest, ctx.output / 'prepared.json')
    suite.lab.refresh_network()
    (ctx.output / 'boot-before.txt').write_text(str(boot_id(suite, 'ssh-before')))
    uart = ['fo', 'uart', guard.dut['name'], 'mcu-cli']
    subprocess.run([*uart, 'crash', '--expect', 'Usage: crash'], check=True, timeout=10, capture_output=True)
    trigger = Timer(2, subprocess.run, args=([*uart, 'crash usage', '--expect', 'crash usage'],),
                    kwargs=dict(timeout=10, capture_output=True, check=True))
    trigger.start()
    try:
        ctx.shell.script('echo SSH_READY; sleep 40', 'blocked-ssh', timeout=60)
    finally:
        trigger.cancel()
        (ctx.output / 'ssh-end.txt').write_text(str(time.time()))
        trigger.join()
    pytest.fail('SSH completed without detecting the MCU crash')


def test_ssh_after_recovery(suite):
    ctx = suite.resources
    assert ctx.crash_guard.recovered
    assert boot_id(suite, 'ssh-after') != UUID((ctx.output / 'boot-before.txt').read_text())
    assert 'SSH_READY' in (ctx.output / 'blocked-ssh.log').read_text().splitlines()[1:]
    fault, = suite.lab.console_evidence()['faults']
    assert 'UsageFault:' in fault['text']
    assert fault['event_id'] == ctx.crash_guard.recovered
    events = ctx.output / 'debug-probe-events' / ctx.crash_guard.dut['place'] / 'events.jsonl'
    rows = [json.loads(line) for line in events.read_text().splitlines()]
    incident = [row for row in rows if row.get('event_id') == fault['event_id']]
    assert [row['event'] for row in incident] == ['fault', 'mcu-crash-captured', 'mcu-crash-recovered']
    assert incident[1]['ok']
    report = ctx.output / 'diagnostics/mcu-crashes/fone01.json'
    capture, = json.loads(report.read_text())['report']['crashes']
    assert capture['symbols_verified_in_memory'] and capture['symbols'] == MCU['symbols']
    assert 'cli_command_crash' in capture['decoded_exception']
