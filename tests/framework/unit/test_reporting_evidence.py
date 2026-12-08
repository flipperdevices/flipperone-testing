"""Evidence must be complete, downloadable and scrubbed before HTML rendering."""
import hashlib
import io
import json
import tarfile
import zipfile

import pytest

from fone_testing.reporting.evidence.archive import package, transcripts
from fone_testing.reporting.evidence.files import SanitizationError
from fone_testing.reporting.evidence.sanitize import Sanitizer


def test_latest_console_capture_replaces_the_canonical_snapshot_and_failed_capture_invalidates_it(tmp_path, monkeypatch):
    from fone_testing.sdk import DeviceResources, Lab
    from unittest.mock import patch
    resources = DeviceResources(output=tmp_path, timeout_seconds=30)
    monkeypatch.setenv('FO_LOG_DIR', str(tmp_path / 'probe'))
    final = tmp_path / 'diagnostics/console-final'
    final.mkdir(parents=True)
    with patch('fone_testing.infrastructure.lab.client.read_lease', return_value={'duts': []}), \
            patch('fone_testing.reporting.evidence.probe.export_probe_events', return_value={'faults': []}) as export, \
            patch('fone_testing.reporting.evidence.archive.transcripts', return_value={'files': []}):
        lab = Lab(resources)
        lab.console_evidence()
        export.return_value = {'faults': [{'text': 'Late console fault'}]}
        lab.console_evidence(directory=final)
        canonical = json.loads((tmp_path / 'probe-evidence.json').read_text())
        assert canonical['faults'] == [{'text': 'Late console fault'}]
        assert canonical['source_directory'] == 'diagnostics/console-final'
        export.side_effect = ValueError('Final capture failed')
        with pytest.raises(ValueError, match='Final capture failed'):
            lab.console_evidence(directory=final)
        assert not (tmp_path / 'probe-evidence.json').exists()


def test_bundle_contains_all_dut_logs_history_metadata_and_native_evidence(tmp_path):
    root = tmp_path / 'results'
    root.mkdir()
    (root / 'prepared.json').write_text('{"password":"synthetic-pass","ok":true}')
    (root / 'prepare.log').write_text('Password: synthetic-pass\nwrite verified')
    (root / 'partial.json').write_text('{"password":"synthetic-pass",')
    (root / 'workflow-status.json').write_text('{"status":"failure"}')
    (root / 'iperf.json').write_text('{"password":"synthetic-pass","bits_per_second":NaN}')
    final = root / 'diagnostics/console-final/diagnostic-transcripts/dut0'
    final.mkdir(parents=True)
    (final / 'cpu-console-received.txt').write_text('Late console fault; password: synthetic-pass')
    dut = {'results/storage-findmnt.log': b'UFS mount details',
           'results/selftest-attempts/one.json': b'{"attempt":2}',
           'results/history/final-check-123/new-dmesg.log': b'kernel delta'}
    with tarfile.open(root / 'dut-evidence.tar.gz', 'w:gz') as archive:
        for name, body in dut.items():
            entry = tarfile.TarInfo(name); entry.size = len(body)
            archive.addfile(entry, io.BytesIO(body))
    native = tmp_path / 'native'; native.mkdir()
    (native / 'one-result.json').write_text('{"uuid":"one","status":"failed"}')
    output = tmp_path / 'evidence'
    result = package(root, native, output, Sanitizer())
    with zipfile.ZipFile(output / 'run-evidence.zip') as archive:
        for name, expected in dut.items():
            actual = archive.read('dut/' + name)
            assert (json.loads(actual) == json.loads(expected)) if name.endswith('.json') else actual == expected
        assert b'synthetic-pass' not in b''.join(archive.read(n) for n in archive.namelist())
        index = json.loads(archive.read('evidence-index.json'))
        for record in index['files']:
            body = archive.read(record['path'])
            assert record['sha256'] == hashlib.sha256(body).hexdigest()
        assert 'native/one-result.json' in archive.namelist()
        assert 'runner/partial.json.txt' in archive.namelist()
        # A measurement the strict boundary cannot represent is kept as text, not fatal.
        assert b'NaN' in archive.read('runner/iperf.json.txt')
        assert 'runner/workflow-status.json' in archive.namelist()
        late = archive.read('runner/diagnostics/console-final/diagnostic-transcripts/dut0/cpu-console-received.txt')
        assert b'Late console fault' in late and b'synthetic-pass' not in late
    assert result['files'] == 10
    # Full diagnostics are downloads, outside the page's attachment budget.
    assert sorted(path.name for path in output.iterdir()) == ['evidence-index.json', 'run-evidence.zip']
    assert result['global_attachments'] == 0 and result['delivery'] == 'external'


def test_transcript_scrubs_secrets_across_rotations_and_preserves_failed_reads(tmp_path):
    source = tmp_path / 'source'; place = source / 'fone01'; place.mkdir(parents=True)
    (place / 'session.json').write_text(json.dumps({'lease':'one','place':'fone01',
        'phase':'job','started':'2026-10-16T10:00:00Z'}))
    (place / 'mcu-log.rx.bin.1').write_bytes(b'\x1b[31mFailed to get charge enable status!\nlong-')
    (place / 'mcu-log.rx.bin').write_bytes(b'password\nBAT.level: 165%\n')
    (place / 'cpu-console.tx.bin').write_bytes(b'long-password\n')
    lease = {'lease':'one','duts':[{'name':'dut0','kind':'probe','place':'fone01'}]}
    output = tmp_path / 'out'
    result = transcripts(source, output, Sanitizer(['long-password']), lease=lease)
    text = (output / 'fone01/mcu-log-received.txt').read_text()
    assert 'Failed to get charge enable status!' in text and '165%' in text
    assert 'long-password' not in text and '\x1b' not in text
    assert (output / 'fone01/cpu-console-sent.txt').read_text() == '[redacted]\n'
    assert result['raw_binary_exported'] is False
    lease['lease'] = 'another'
    with pytest.raises(SanitizationError, match='session'):
        transcripts(source, tmp_path / 'other', Sanitizer(), lease=lease)


def test_bundle_rejects_links_entities_and_scrubs_xml_secret_elements(tmp_path):
    root = tmp_path / 'results'; root.mkdir()
    native = tmp_path / 'native'; native.mkdir()
    (root / 'checks.xml').write_text('<testsuite><password>xml-secret</password></testsuite>')
    (root / 'command.log').write_text('xml-secret')
    package(root, native, tmp_path / 'good', Sanitizer())
    with zipfile.ZipFile(tmp_path / 'good/run-evidence.zip') as archive:
        assert archive.read('runner/command.log') == b'[redacted]'
        assert b'xml-secret' not in archive.read('runner/checks.xml')
    (root / 'checks.xml').write_text('<!DOCTYPE x><testsuite/>')
    with pytest.raises(SanitizationError, match='entities'):
        package(root, native, tmp_path / 'bad', Sanitizer())
    (root / 'checks.xml').unlink()
    (root / 'link.log').symlink_to(root / 'command.log')
    with pytest.raises(SanitizationError, match='Symlink'):
        package(root, native, tmp_path / 'linked', Sanitizer())
