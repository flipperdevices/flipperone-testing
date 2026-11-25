"""The storage request keeps every rule of the runner's command line: a breach is refused whole.

The request reaches a root process that writes and deletes files, so a refusal is exit 2,
the reply ``refused`` and nothing written: no stage file, no rotation, no pending reference.
"""
import contextlib
import io
import json
from unittest import mock

import pytest

from fone_testing.platforms.linux.scenarios import scenario_reply
from tests.framework.fakes import scenario_loader

storage = scenario_loader.load('storage')

REFERENCE = '.storage-reference.bin'
UFS = {'size_mib': 128, 'timeout': 60, 'retain_reference': True, 'reference_name': REFERENCE}
AFTER_REBOOT = {'expected_boot_id': 'boot-after', 'expected_uuid': '11111111-1111-1111-1111-111111111111',
                'expected_fsroot': '/@linux', 'expected_sha256': 'a' * 64, 'expected_inode': 42, 'size_mib': 128,
                'reference_name': REFERENCE}
EXPECTED_KEYS = ('expected_boot_id', 'expected_uuid', 'expected_fsroot', 'expected_sha256', 'expected_inode')

# (id, argv, request without output): each one otherwise valid request breaking one rule.
REFUSED = [
    ('size-129', ['ufs'], {**UFS, 'size_mib': 129}),
    ('timeout-61', ['ufs'], {**UFS, 'timeout': 61}),
    ('size-0', ['ufs'], {**UFS, 'size_mib': 0}),
    ('size-bool', ['ufs'], {**UFS, 'size_mib': True}),
    ('timeout-bool', ['ufs'], {**UFS, 'timeout': True}),
    ('size-text', ['ufs'], {**UFS, 'size_mib': '128'}),
    ('retain-with-storage-root', ['ufs'], {**UFS, 'storage_root': '/mnt/test-sd'}),
    ('retain-not-bool', ['ufs'], {**UFS, 'retain_reference': 1}),
    ('retain-without-reference-name', ['ufs'], {'retain_reference': True}),
    ('relative-storage-root', ['ufs'], {'storage_root': 'mnt/test-sd'}),
    ('storage-root-with-nul', ['removable'], {'storage_root': '/mnt/test\x00sd'}),
    ('storage-root-not-text', ['removable'], {'storage_root': 7}),
    ('unknown-key', ['ufs'], {**UFS, 'size': 1}),
    ('removable-size', ['removable'], {'size_mib': 1}),
    ('removable-retain', ['removable'], {'retain_reference': True}),
    ('max-temp-zero', ['ufs'], {**UFS, 'max_temp_mc': 0}),
    ('max-temp-bool', ['removable'], {'max_temp_mc': True}),
    ('sha256-63-digits', ['after-reboot'], {**AFTER_REBOOT, 'expected_sha256': 'a' * 63}),
    ('sha256-uppercase', ['after-reboot'], {**AFTER_REBOOT, 'expected_sha256': 'A' * 64}),
    ('sha256-not-text', ['after-reboot'], {**AFTER_REBOOT, 'expected_sha256': 1}),
    ('inode-0', ['after-reboot'], {**AFTER_REBOOT, 'expected_inode': 0}),
    ('inode-bool', ['after-reboot'], {**AFTER_REBOOT, 'expected_inode': True}),
    ('inode-text', ['after-reboot'], {**AFTER_REBOOT, 'expected_inode': '42'}),
    ('after-reboot-size-129', ['after-reboot'], {**AFTER_REBOOT, 'size_mib': 129}),
    ('after-reboot-timeout-61', ['after-reboot'], {**AFTER_REBOOT, 'timeout': 61}),
    ('after-reboot-empty-boot-id', ['after-reboot'], {**AFTER_REBOOT, 'expected_boot_id': ''}),
    ('after-reboot-storage-root', ['after-reboot'], {**AFTER_REBOOT, 'storage_root': '/mnt/test-sd'}),
    ('after-reboot-without-reference-name',
     ['after-reboot'], {key: value for key, value in AFTER_REBOOT.items() if key != 'reference_name'}),
    *((f'after-reboot-without-{key}', ['after-reboot'],
       {name: value for name, value in AFTER_REBOOT.items() if name != key}) for key in EXPECTED_KEYS),
    ('extra-argv-word', ['ufs', 'again'], UFS),
    ('unknown-action', ['storage'], UFS),
    ('no-action', [], UFS),
]


def listing(root):
    return sorted((path.relative_to(root).as_posix(), path.read_bytes() if path.is_file() else None)
                  for path in root.rglob('*'))


def started(output, argv, request):
    """``storage.main(argv)`` with ``request`` plus ``output`` on stdin; its exit code and reply."""
    stdout = io.StringIO()
    with mock.patch('sys.stdin', io.StringIO(json.dumps({**request, 'output': str(output)}))), \
            contextlib.redirect_stdout(stdout):
        code = storage.main(argv)
    return code, scenario_reply(stdout.getvalue().encode(), code, 'dut-stage')


@pytest.fixture
def output(tmp_path):
    # A results/ that already holds a baseline and a storage attempt: a refusal rotates nothing.
    results = tmp_path / 'results'
    results.mkdir()
    (results / 'baseline.json').write_text(json.dumps({'status': 'pass', 'boot_id': 'boot-before'}))
    (results / 'storage.json').write_text('{"status": "pass"}')
    return results


@pytest.mark.parametrize(('argv', 'body'), [case[1:] for case in REFUSED], ids=[case[0] for case in REFUSED])
def test_storage_requests_keep_the_old_command_line_bounds(output, argv, body):
    before = listing(output.parent)
    with mock.patch.object(storage, 'workload') as workload, \
            mock.patch.object(storage, 'storage_after_reboot') as after_reboot:
        code, reply = started(output, argv, body)
    assert code == 2
    assert reply['value']['status'] == 'refused', reply
    workload.assert_not_called()
    after_reboot.assert_not_called()
    assert listing(output.parent) == before


@pytest.mark.parametrize('action', ['ufs', 'removable', 'after-reboot'])
def test_the_valid_requests_of_the_refused_cases_are_accepted(output, action):
    # Every refused case above breaks one rule of one of these requests.
    request = {'ufs': UFS, 'removable': {'storage_root': '/mnt/test-sd'}, 'after-reboot': AFTER_REBOOT}[action]
    args = storage.parse_request(action, {**request, 'output': str(output)})
    assert args.stage == {'ufs': 'storage', 'removable': 'storage-removable',
                          'after-reboot': 'storage-after-reboot'}[action]
    assert args.output == output.resolve()


@pytest.mark.parametrize('action', ['ufs', 'after-reboot'])
@pytest.mark.parametrize('name', ['../x.bin', '.a/b.bin', 'x.bin', '.UP.bin', '/tmp/.x.bin', '.x.bin/', 7])
def test_reference_name_is_one_dot_name(output, action, name):
    request = {**(UFS if action == 'ufs' else AFTER_REBOOT), 'reference_name': name}
    before = listing(output.parent)
    code, reply = started(output, [action], request)
    assert (code, reply['value']['status']) == (2, 'refused'), reply
    assert listing(output.parent) == before
    # The host's name is accepted, and the DUT joins it directly under results/.
    args = storage.parse_request(action, {**request, 'reference_name': REFERENCE, 'output': str(output)})
    assert (args.output / args.reference_name).parent == output.resolve()
