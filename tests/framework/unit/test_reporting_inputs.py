"""Native diagnostic readers reject unsafe or incomplete inputs."""
import io
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from fone_testing.reporting.allure import inputs


class DiagnosticInputs(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def archive(self, files=(), special=()):
        with tarfile.open(self.root / 'dut-evidence.tar.gz', 'w:gz') as target:
            for name, value in files:
                data = value if isinstance(value, bytes) else value.encode()
                member = tarfile.TarInfo(name)
                member.size = len(data)
                target.addfile(member, io.BytesIO(data))
            for member in special:
                target.addfile(member)

    def test_unsafe_archive_members_are_rejected_without_extraction(self):
        for name in ('../escape', '/absolute', 'results/../../escape', 'results\\escape'):
            with self.subTest(name=name):
                self.archive([(name, 'private')])
                with self.assertRaises(inputs.EvidenceError):
                    inputs.measurement_inputs(inputs.Evidence(self.root))
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE):
            with self.subTest(kind=kind):
                member = tarfile.TarInfo('results/link')
                member.type, member.linkname = kind, '../../outside'
                self.archive(special=[member])
                with self.assertRaises(inputs.EvidenceError):
                    inputs.measurement_inputs(inputs.Evidence(self.root))
        self.assertFalse((self.root / 'results').exists())
        self.assertFalse((self.root / 'escape').exists())

    def test_archives_have_size_count_and_duplicate_limits(self):
        self.archive([('results/cpu.log', 'X' * 100)])
        with patch.object(inputs, 'MAX_FILE', 50), self.assertRaises(inputs.EvidenceError):
            inputs.measurement_inputs(inputs.Evidence(self.root))
        self.archive([('results/cpu.log', 'one'), ('./results/cpu.log', 'two')])
        with self.assertRaises(inputs.EvidenceError):
            inputs.measurement_inputs(inputs.Evidence(self.root))
        self.archive([('a', '1'), ('b', '2')])
        with patch.object(inputs, 'MAX_MEMBERS', 1), self.assertRaises(inputs.EvidenceError):
            inputs.measurement_inputs(inputs.Evidence(self.root))
        self.archive([('ignored', b'\0' * 6000)])
        with patch.object(inputs, 'MAX_ARCHIVE', 2000), self.assertRaises(inputs.EvidenceError):
            inputs.measurement_inputs(inputs.Evidence(self.root))

    def test_symlink_inputs_and_invalid_documents_fail_closed(self):
        outside = self.root / 'outside.json'
        outside.write_text('{}')
        (self.root / 'summary.json').symlink_to(outside)
        with self.assertRaises(inputs.EvidenceError):
            inputs.measurement_inputs(inputs.Evidence(self.root))
        (self.root / 'summary.json').unlink()
        for invalid in ('{"status":"passed","status":"failed"}', '{"x": NaN}', '{"x": 1e999}', '{'):
            with self.subTest(invalid=invalid):
                (self.root / 'summary.json').write_text(invalid)
                with self.assertRaises(inputs.EvidenceError):
                    inputs.measurement_inputs(inputs.Evidence(self.root))
