"""Only absent SD media is optional; broken media and transport remain failures."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from fone_testing.platforms.linux.workloads import Workloads


@pytest.mark.parametrize('stage,code,status,telemetry', [
    ('storage-removable', 1, 'missing_removable', {}),
    ('storage-removable', 1, 'error', {}),
    ('storage-removable', 255, 'missing_removable', {}),
    ('storage', 1, 'missing_removable', {}),
    ('storage-removable', 1, 'missing_removable', {'error': 'temperature limit'}),
])
def test_missing_media_status_is_narrow_and_never_masks_other_errors(stage, code, status, telemetry):
    response = SimpleNamespace(returncode=code, stdout=json.dumps(
        {'status': status, 'error': 'No SD card', 'telemetry': telemetry}).encode())
    context = SimpleNamespace(remote='/var/tmp/fone-nightly-test', reporting=None,
                              shell=SimpleNamespace(run=Mock(return_value=response)))
    result = Workloads(context).run(stage)
    assert result['status'] == status and result['exit_code'] == code
    assert result['telemetry'] == telemetry
