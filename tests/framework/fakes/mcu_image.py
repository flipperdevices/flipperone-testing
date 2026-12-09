"""Synthetic UF2 pages and a local converter fixture."""
import hashlib
from pathlib import Path
import struct
import pytest
import fone_testing.infrastructure.builds.mcu as mcu


def uf2_block(payload, number=0, count=1):
    # Test input only: one absolute UF2 page, not an image converter.
    return (struct.pack('<8I', 0x0A324655, 0x9E5D5157, 0x2000, 0x10000000+number*256,
                        256, number, count, 0xe48bff59) + payload + bytes(220)
            + struct.pack('<I', 0x0AB16F30))


@pytest.fixture
def conversion(monkeypatch):
    firmware = uf2_block(b'\0aaaaaaa\0' + bytes(247))
    table = b'qualified table'
    policy = {'schema': 1, 'layout': 'qualified-f1-f2-ab', 'flash_end': '0x10f02000',
              'partition_table_sha256': hashlib.sha256(table).hexdigest()}
    tool = {'sha256': 'e'*64, 'policy': policy}
    monkeypatch.setattr(mcu.lab_tools, 'tool_sha256', lambda: tool['sha256'])
    receipt = {**policy, 'sha256': hashlib.sha256(firmware).hexdigest(),
               'bytes': len(firmware), 'firmware_sha256': hashlib.sha256(firmware).hexdigest()}
    calls = []
    def convert(*args):
        calls.append(args)
        if args == ('--describe',):
            return policy.copy()
        assert Path(args[1]).read_bytes() == firmware
        assert Path(args[3]).read_bytes() == table
        Path(args[5]).write_bytes(firmware)
        return receipt.copy()
    monkeypatch.setattr(mcu.lab_tools, 'mcu_image', convert)
    value = {'revision': 'a'*40, 'converter': tool,
             'firmware': {'url': 'firmware', 'sha256': hashlib.sha256(firmware).hexdigest(), 'size_bytes': len(firmware)},
             'partition_table': {'url': 'table', 'sha256': hashlib.sha256(table).hexdigest(), 'size_bytes': len(table)}}
    return value, {'firmware': firmware, 'table': table}, receipt, calls
