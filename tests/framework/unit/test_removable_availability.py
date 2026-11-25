"""Only absent SD media is optional; broken media and transport remain failures."""
from types import SimpleNamespace

import pytest

from fone_testing.platforms.linux.scenarios import Scenarios
from fone_testing.platforms.linux.workloads import Workloads
from fone_testing.runtime.errors import Failure, LoadMonitoringFailed, RemovableStorageUnavailable
from tests.framework.unit.test_tools import printed


@pytest.mark.parametrize('stage,code,status,telemetry,exception', [
    ('storage-removable', 1, 'missing_removable', {}, RemovableStorageUnavailable),
    ('storage-removable', 1, 'error', {}, Failure),
    ('storage-removable', 255, 'missing_removable', {}, Failure),
    ('storage', 1, 'missing_removable', {}, Failure),
    ('storage-removable', 1, 'missing_removable', {'error': 'temperature limit'}, LoadMonitoringFailed),
])
def test_missing_media_status_is_narrow_and_never_masks_other_errors(stage, code, status, telemetry, exception):
    reply = {'status': status, 'error': 'No SD card', 'telemetry': telemetry}
    context = SimpleNamespace(remote='/var/tmp/fone-nightly-test', reporting=None)

    def run(*_args, label, attach, failure, errors, **_options):
        # The storage stages reply through the storage scenario: its envelope, judged by the real parser.
        return Scenarios(context).reply(printed(reply), code, label, attach=attach, failure=failure, errors=errors)

    context.dut = SimpleNamespace(scenarios=SimpleNamespace(run=run))
    with pytest.raises(exception) as error:
        Workloads(context)._stage(stage)
    assert type(error.value) is exception
