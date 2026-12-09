# Adding tests

Choose the object being checked:

- `tests/mcu`: MCU commands, resources, power, haptics and firmware readback.
- `tests/linux`: Linux drivers, services, compute, storage, network and profile operations.
- `tests/flipctl`: Flipctl IPC, remote display and application manager.
- `tests/e2e`: cross-component workflows such as Linux/MCU interconnect, profile boot,
  user update, and MediaBox playback on a physical display.

A readiness dependency does not make a component check E2E: choose the folder by
its assertions. Put a helper beside the scenario that owns it. Shared fixtures live in `tests/fixtures`, preparation checks and receipts in
`tests/preparation`, and CI selections in `tests/profiles`. Component assertions
stay beside their tests. The shared reply assertion and known-issue annotations
are in `tests/assertions.py` and `tests/known_issues.py`.

## Write the observable steps

Use `Dut`, `Lab` and `DeviceResources` from `fone_testing.sdk`. Clients perform IO
and cleanup; tests own actions, expected values and assertions. Keep observations
and assertions explicit. Use a fixture only for a resource or an observation needed
by the case, not to hide its main action.

```python
import allure
import pytest
from fone_testing.sdk import Dut

@pytest.mark.fone_platform('mcu')
@allure.title('MCU reports valid heap accounting')
def test_heap_accounting(dut: Dut, reporting):
    heap = dut.mcu.heap()
    with reporting.step('Verify free heap is within the reported total'):
        assert 0 < heap['Free heap size'] <= heap['Total heap size'], heap
```

Plain pytest cases work without extra registrations. Use `allure.title` and
`fone_metadata` when they improve report names, labels and filtering. If supplied,
metadata must follow the [metadata schema](../reference/pytest-metadata.md).
`fone_platform` declares the runtime the case needs; it does not select a suite.
To keep history through future source moves, add an optional
[`fone_identity`](../reference/pytest-metadata.md#stable-case-identity) marker to
the function. Existing case keys and TestOps IDs move with their test.

A test that changes the device owns restoration even after an assertion or timeout.
Use the SDK's bounded cleanup operations and retain the original failure if cleanup
also fails. Never replace a missing pre-action baseline with a later observation.
Standalone device programs belong beside their scenarios and receive explicit input.

## Select and check a suite

Run or collect a component directly:

```sh
python3 -m pytest tests/mcu --collect-only -q
python3 -m pytest tests/linux --collect-only -q
python3 -m pytest tests/flipctl --collect-only -q
python3 -m pytest tests/e2e --collect-only -q
```

A new case is available through pytest discovery immediately. Add it to a profile
in `tests/profiles` only when that CI run should include it. A profile describes its
own selected checks, ordering, checkpoints and runtime needs; it does not have to
cover every test in the repository. Missing or failed mandatory checks still fail
that selected run.

Adding or changing a product case does not require a matching fake, a framework
test, or a hand-maintained inventory. `tests/framework` groups shared transport,
execution, reporting, artifact and resource-lifetime checks by mechanism. Run the relevant
checks when changing those shared mechanisms. Hardware coverage comes from running
the product suite on its documented device and lab resources.
