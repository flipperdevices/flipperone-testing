# Pytest and Allure Metadata

[Cases and results in TestOps](testops.md) defines case content and views.
This page defines declarations in code and their export mappings.

Engineering View groups cases by `Component → Suite → Test Level`. Declare these
fields with `pytest.mark.fone_metadata`. The marker describes a test; it does not
create a case or a suite. A Suite is a stable category such as Hardware or
Connectivity. Smoke selects a small execution set; Nightly names the scheduled
workflow that runs candidate qualification.

## Declaration

The Wi-Fi tests in `tests/linux/networking/wifi/test_connectivity.py` declare
defaults on their class:

```python
@allure.epic('Networking')
@allure.feature('Wi-Fi connectivity')
@pytest.mark.fone_metadata(
    component='Wi-Fi', suite='Connectivity', level='Integration', test_type='Functional',
    intent='Technical', primary_system='Network', systems=('CPU Linux', 'Network'),
    interfaces=('CLI', 'Network'), release_lanes=('Nightly', 'Regression'),
    criticality='High',
)
class TestWifiConnectivity:
    @allure.title('Wi-Fi connection: {security}, {band}')
    @pytest.mark.parametrize('band', ['2ghz', '5ghz'])
    @pytest.mark.parametrize('security', ['open', 'wpa2', 'wpa3'])
    def test_wifi_connection(self, wifi_ap, dut, band, security, reporting):
        ...
```

Plain pytest cases work without extra labels. For Engineering View, declare
`fone_metadata` with `component`, `suite` and `level`; add `test_type` to use the
functional/nonfunctional filters. `allure.title` supplies a readable report name.
The adapter adds `Execution=Automated`.

## Allure decorators and steps

| Declaration | Purpose |
| --- | --- |
| `allure.epic`, `allure.feature` | Product or technical area and its capability |
| `allure.story` | Association with an existing requirement |
| `allure.title` | Case name, with parameter placeholders where needed |
| `allure.description`, link decorators | Case description and references |
| `fone_metadata` | Engineering classification |
| `fone_identity` | Stable HTML history key and optional existing TestOps case ID |
| `reporting.step`, operation-level `@step` | Operations performed inside a case |

Epic, Feature and Story use native decorators. Add Story only when the check
verifies the corresponding requirement. Use the `Platform` Epic for CPU, RAM,
storage, kernel and MCU checks without a product requirement association.

Name `test_*` functions with `allure.title`; do not wrap the entire test in
`@step`. Shared operations and assertion helpers may use `@step`: their calls
appear as steps within the executing case. Each test reports at least one step
from its own body and keeps every assertion inside a step. See
[DUT API and fixtures](dut-api.md#report-steps).

## Stable case identity

Put an optional identity marker on the test function to keep its HTML history
when moving or renaming it:

```python
@pytest.mark.fone_identity('wifi.client.reconnect')
def test_reconnect_after_disconnect(dut, reporting):
    ...
```

The key becomes the native `testCaseId`; `fullName` continues to show the actual
module, class and function. Keep the key with the same checked contract, including
when changing its title or source path. Checkpoints, report suites, workload
profiles and parameter values still distinguish executions.

For migrated tests, the key is the recorded `testCaseId` from the previous report.
Keep that literal value; do not recalculate it from the new path. Also record
`legacy_full_name='old.module.Class#test_method'` on the same marker, using the
exact published `fullName`, including any redaction. This preserves the old
`historyId` calculation for TestOps reruns. Keep both values when moving the test again.
The `testops_id=...` value names the existing numeric case in the FlipperOne TestOps project.
It supplies the native Allure ID label, including during test-plan selection.
HTML history and TestOps binding use these two different identifiers.

New tests need no central registration. Choose a stable descriptive key if their
history should survive source moves. Omit `testops_id` until a corresponding
TestOps case exists, then use its real ID. Use a new key and case for a different
contract; do not reuse another test's identity. Plain pytest cases without the
marker retain the native path-derived identity.

## Validation and inheritance

The adapter validates declarations during collection, before DUT preparation.

- `fone_metadata` accepts named fields only.
- Values are nonempty strings without surrounding whitespace.
- `systems`, `interfaces` and `release_lanes` are nonempty lists or tuples with
  no duplicate values.
- `primary_system` must also appear in `systems`.
- Module and class markers provide defaults. A nearer declaration replaces each
  named field; multi-value fields are replaced as a whole.
- Put shared Epic, Feature, Story and `fone_metadata` on the domain class.
  Methods declare titles, parameters and classification fields that differ.
- Execution profiles select the original domain tests. Classification belongs to
  the tested behavior and does not change with the profile or checkpoint.

| Field | Accepted values |
| --- | --- |
| `test_type` | `Functional`, `Non-functional` |
| `level` | `Component`, `Integration`, `E2E` |
| `intent` | `Business`, `Technical`, `Hybrid` |
| `release_lanes` | `Smoke`, `RC`, `Regression`, `Nightly`, `Soak` |
| `criticality` | `Core`, `High`, `Medium`, `Low` |

Component, Suite, system and interface names are readable strings. Use the
project's TestOps values and the mappings below.
Matching labels group results; they do not merge cases or bind automation
to an existing manual case. See [case links and maintenance](testops.md#links-and-maintenance).

## Functional and non-functional checks

`Functional` verifies an observable behavior or readiness contract: initialization,
profile switching, application lifecycle, updates, sensor readings and selftests.
`Non-functional` verifies resource headroom, sustained load, data integrity and
continuity after workloads or reboot. Storage CRC workloads and their persistence
check share this classification. Test Type is independent of Test Intent; a
technical check can be functional.

The adapter exports the `test_type` label and groups the Allure Suites tree as
`Test Type → Suite → Component`. It derives `functional` and `nonfunctional`
pytest markers before marker selection. Use `-m functional` or `-m nonfunctional`
for focused checks; preparation requirements still apply. Filtering qualification
omits mandatory checks and cannot produce a successful qualification result.
The default execution profiles, test IDs, parameters and history remain unchanged.

## TestOps field mappings

| Marker field | Allure label | TestOps field |
| --- | --- | --- |
| `component` | `component` | Component |
| `suite` | `suite` | Suite |
| `level` | `test_level` | Test Level |
| `intent` | `test_intent` | Test Intent |
| `primary_system` | `primary_system` | Primary System |
| `systems` | `systems_involved` | Systems Involved |
| `interfaces` | `interface` | Interface |
| `release_lanes` | `release_lane` | Release Lane |
| `criticality` | `release_criticality` | Release Criticality |
| automatic | `execution` | Execution |
| native decorators | `epic`, `feature`, `story` | Epic, Feature, Story |

Choose Test Level by the behavior verified: a component contract, interaction
between components, or a complete user scenario. The execution profile does not
change the test level.

| Checks | Component | Suite | Test Level |
| --- | --- | --- | --- |
| Device/driver initialization | Owning hardware domain | Hardware | Integration |
| Wi-Fi association, switching and reconnect | Wi-Fi | Connectivity | Integration |
| CPU calculation | CPU | Stability | Component |
| RAM/UFS data integrity | RAM, Storage | Integrity | Component |
| Kernel and embedded firmware selftests | Kernel, MCU | Selftests | Component |
| MCU runtime diagnostics | MCU | Runtime | Component |
| Reboot and continuity across systems | Boot, Kernel, MCU, USB | Recovery, Stability | Integration |

## Preparation, framework tests and run context

Mark qualification preparation items with `fone_support` instead of product
metadata. They remain mandatory completion checks. Framework self-tests use
neither product metadata nor `fone_support`.

The adapter emits `test_scope=product`, `support` or `framework`. The HTML report
retains all outcomes; the TestOps exporter selects product results and their
referenced fixtures and attachments.

`fone_platform('linux')` or `fone_platform('mcu')` selects smoke preparation independently
of Component. `run_profile` records the execution profile. The Allure parameter
named `suite` scopes test history; the label named `suite` groups Engineering View.
The same domain test keeps its Allure `fullName` and `testCaseId` in smoke and
qualification. Checkpoint and report suite distinguish its execution history.
Versions, DUT identity, lab equipment and measurements are run context and
evidence. See [result contract](result-contract.md#identity-and-history).
