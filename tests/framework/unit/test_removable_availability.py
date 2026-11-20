"""Only absent SD media is optional; broken media and transport remain failures."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from fone_testing.platforms.linux.workloads import Workloads
from fone_testing.runtime.errors import Failure, LoadMonitoringFailed, RemovableStorageUnavailable


@pytest.mark.parametrize('stage,code,status,telemetry,exception', [
    ('storage-removable', 1, 'missing_removable', {}, RemovableStorageUnavailable),
    ('storage-removable', 1, 'error', {}, Failure),
    ('storage-removable', 255, 'missing_removable', {}, Failure),
    ('storage', 1, 'missing_removable', {}, Failure),
    ('storage-removable', 1, 'missing_removable', {'error': 'temperature limit'}, LoadMonitoringFailed),
])
def test_missing_media_status_is_narrow_and_never_masks_other_errors(stage, code, status, telemetry, exception):
    response = SimpleNamespace(returncode=code, stdout=json.dumps(
        {'status': status, 'error': 'No SD card', 'telemetry': telemetry}).encode())
    context = SimpleNamespace(remote='/var/tmp/fone-nightly-test', reporting=None,
                              shell=SimpleNamespace(run=Mock(return_value=response)))
    with pytest.raises(exception) as error:
        Workloads(context)._stage(stage)
    assert type(error.value) is exception
