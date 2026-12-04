from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from fone_testing.domains.applications.mediabox import HdmiAnalyzer, MediaBoxSmoke, paused_crc
from fone_testing.domains.profiles.media_stock import profile_stock_pack
from fone_testing.runtime.errors import Failure


def test_analyzer_reads_a_fragmented_response_after_an_unsolicited_event():
    port = Mock()
    port.read_until.side_effect = [b'SYNC LOSS 4\r', b'\nCRC Va', b'lue 40023\r']
    analyzer = HdmiAnalyzer(port)
    assert analyzer.crc() == 40023
    assert analyzer.sync_losses == 1
    port.write.assert_called_once_with(b'GET CRC VAL\r\n')


def test_wrong_timing_cannot_be_counted_as_frame_motion():
    analyzer = HdmiAnalyzer(Mock())
    analyzer.timing = Mock(return_value='<1920x1080.p.30Hz.CS0>')
    with pytest.raises(Failure, match='1080p60 HDMI lock was lost'):
        analyzer.sample([])


def test_pause_allows_overlay_transition_but_requires_a_consecutive_plateau():
    assert paused_crc([40023, 40023, 40023, 49038, 49038, 49038]) == 49038
    with pytest.raises(Failure, match='did not settle on pause'):
        paused_crc([40023, 49038, 40023, 49038, 40023])


def test_frozen_picture_fails_playback_and_still_stops_kodi():
    analyzer = Mock()
    analyzer.sample.side_effect = lambda samples: samples.extend([42, 42, 42])
    smoke = MediaBoxSmoke(SimpleNamespace(reporting=None))
    smoke.kodi = Mock()
    with pytest.raises(Failure, match='CRC did not change during play'):
        smoke.exercise(analyzer, {'play': []})
    assert [call.args[0] for call in smoke.kodi.call_args_list] == ['menu', 'play', 'stop']


@pytest.mark.parametrize('profile', ['TV-Media-Box', 'Router'])
def test_stock_download_is_pinned_to_the_running_rootfs_manifest(profile):
    names = ('tests', 'buildscripts', 'linux-mainline', 'linux-bsp', 'btrfs-tools', 'flipctl')
    revisions = {name: str(i) * 40 for i, name in enumerate(names, 1)}
    client = Mock()
    client.json.side_effect = [
        {'builds': [{'builderid': 11, 'buildid': 8590, 'number': 1305, 'complete': True, 'results': 0}]},
        {'properties': [{'got_revision': [revisions, 'Source']}]},
        {'build': {'builder': 'rootfs', 'number': 1305},
         'files': [{'path': f'{profile}_1305_stock_inc_pack.zst', 'sha256': 'a' * 64, 'size': 47}]},
    ]
    pack = profile_stock_pack(profile, '1305', client)
    assert pack['sha256'] == 'a' * 64 and pack['size'] == 47
    assert pack['url'].endswith(f'/{profile}_1305_stock_inc_pack.zst')
    assert client.json.call_args_list[-1].args == (pack['url'].rsplit('/', 1)[0] + '/manifest.json',)


def test_existing_mediabox_lifecycle_does_not_require_a_smoke_clip(tmp_path):
    from fone_testing.domains.profiles.lifecycle import ProfileScenario

    scenario = ProfileScenario(SimpleNamespace(reporting=None, known_hosts=tmp_path / 'hosts'), 'TV-Media-Box')
    scenario._probe = Mock(return_value={'subvolume': {'UUID': 'clone'}})
    assert scenario.create()['subvolume']['UUID'] == 'clone'
    assert 'media_smoke' not in scenario.request and 'media_clip' not in scenario.request


def test_hdmi_scenario_requires_its_clip_before_mutating_profiles(tmp_path):
    from fone_testing.domains.profiles.lifecycle import ProfileScenario

    context = SimpleNamespace(reporting=None, known_hosts=tmp_path / 'hosts')
    scenario = ProfileScenario(context, 'TV-Media-Box', media_smoke=True)
    with pytest.raises(ValueError, match='local smoke clip'):
        scenario.create()
    assert not scenario.mutated
    with pytest.raises(ValueError, match='requires TV-Media-Box'):
        ProfileScenario(context, 'Desktop', media_smoke=True)


@pytest.mark.parametrize('fault', ['digest', 'parent', 'name'])
def test_stock_receive_rejects_corruption_or_an_unrelated_increment(tmp_path, monkeypatch, fault):
    import hashlib
    from fone_testing.agents.linux import profiles

    parent = '11111111-2222-3333-4444-555555555555'
    source = tmp_path / '@stock-snapshots/@TV-Media-Box_1305_stock'
    body = b'published-stock-pack'
    pack = {'url': 'https://dl-linux-images.flipp.dev/rootfs/tests=' + 'a' * 40
                   + '/TV-Media-Box_1305_stock_inc_pack.zst',
            'sha256': '0' * 64 if fault == 'digest' else hashlib.sha256(body).hexdigest(),
            'size': len(body)}
    temporary = profiles.tempfile.TemporaryDirectory
    monkeypatch.setattr(profiles.tempfile, 'TemporaryDirectory',
                        lambda **kwargs: temporary(dir=tmp_path))
    monkeypatch.setattr(profiles, 'output', lambda argv: 'UUID: ' + parent)
    calls = []

    def run(argv, **kwargs):
        calls.append(argv[0])
        if argv[0] == 'curl':
            from pathlib import Path
            Path(argv[argv.index('-o') + 1]).write_bytes(body)
        if argv[0] == 'bash':
            name = '@Wrong_stock' if fault == 'name' else source.name
            uuid = 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee' if fault == 'parent' else parent
            return {'stdout': f'snapshot ./{name} parent_uuid={uuid}\n'}
        return {'stdout': ''}

    monkeypatch.setattr(profiles, 'run_command', run)
    with pytest.raises(RuntimeError, match='SHA-256|parent UUID'):
        profiles.receive_media_stock(tmp_path, source, '1305', pack)
    assert 'receive-snapshot' not in calls


@pytest.mark.parametrize('uart', [None, {'path': '/dev/ttyUSB0', 'baud': 57600},
                                 {'path': '/dev/fo/fone01/hdmi-rx', 'baud': 115200}])
def test_missing_or_mismatched_leased_analyzer_fails_before_opening_a_port(monkeypatch, tmp_path, uart):
    import sys
    from fone_testing.domains.applications import mediabox

    port = Mock()
    monkeypatch.setitem(sys.modules, 'serial', SimpleNamespace(Serial=port))
    uarts = {name: {} for name in ('cpu-console', 'mcu-cli', 'mcu-log', 'probe-cli')}
    if uart is not None:
        uarts['hdmi-rx'] = uart
    lease = {'duts': [{'name': 'dut0', 'place': 'fone01', 'kind': 'probe', 'state': 'linux',
                       'uarts': uarts, 'usb': {'dut': {}},
                       'network': {'address': '192.0.2.1', 'username': 'user'}}]}
    monkeypatch.setattr(mediabox, 'read_lease', lambda: lease)
    with pytest.raises(Failure, match='requires the leased hdmi-rx UART'):
        MediaBoxSmoke(SimpleNamespace(reporting=None)).run(tmp_path / 'clip.mp4')
    port.assert_not_called()


@pytest.mark.parametrize('pending', [b'', b'partial-command'])
def test_serial_attach_discards_an_incomplete_analyzer_command_without_retrying_queries(pending):
    class AnalyzerPort:
        def __init__(self):
            self.pending = pending
            self.replies = bytearray()
            self.writes = []

        def write(self, value):
            self.writes.append(value)
            self.pending += value
            while b'\r\n' in self.pending:
                command, self.pending = self.pending.split(b'\r\n', 1)
                self.replies.extend(b'ADDR 00\r\n' if command == b'GET ADDR' else b'CMD ERR\r\n')

        def read_until(self, terminator, size):
            end = self.replies.find(terminator)
            length = len(self.replies) if end < 0 else end + len(terminator)
            value = bytes(self.replies[:length])
            del self.replies[:length]
            return value

        def reset_input_buffer(self):
            self.replies.clear()

    port = AnalyzerPort()
    analyzer = HdmiAnalyzer(port)
    analyzer.synchronize()
    assert analyzer.ask('GET ADDR', r'ADDR (\d{2})')[1] == '00'
    assert port.writes == [b'\r\n', b'GET ADDR\r\n']
