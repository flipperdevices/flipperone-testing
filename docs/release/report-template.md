# Flipper One FlipperOS {{version}} — Test Report

<!-- Copy to docs/release/reports/<release>/report.md and follow
     docs/release/report.md. Replace placeholders and example rows,
     then remove authoring comments. -->

**Report date** — {{Month DD, YYYY}}<br>
**Device** — Flipper One {{hardware revision}}<br>
**Latest build tested** — {{exact version and build number}}<br>
**Report status** — Draft

## 1. Summary

- {{Main verified capabilities and the scenarios checked.}}
- {{Verified fixes, with the scope of retesting.}}
- {{Main unresolved risks.}}
- {{Deferred testing.}}

| Metric | Count |
| --- | ---: |
| Test variants across tested builds | {{total}} |
| Passed | {{passed}} |
| Fixes verified | {{verified fixes in Appendix C}} |
| Test variants with no final result | {{variants without a final result}} |

Appendices A and B list the tested builds and the full results.

## 2. Test Results

Testing covered {{release changes, user scenarios, and configurations}}.

| Feature | Status | Result |
| --- | --- | --- |
| {{Product area}} | {{🟢 Passed / 🟡 Known issues / ⚪ Partially tested}} | {{Scenarios tested and observed result}} |

**Passed** applies only to the scenarios described.

## 3. Main Risks for Users

| Scenario | What users may experience | Known workaround |
| --- | --- | --- |
| {{User action and conditions}} | {{Observable impact}} | {{Confirmed workaround, or None documented}} |

Appendix E lists all known issues and links to the corresponding GitHub reports.

## 4. Test Limitations

### Power and Battery

<!-- Rename this subsection to the area with deferred or incomplete testing.
     Add other areas when needed. -->

{{Checks completed, deferred scope, and reason for deferral.}}

### Coverage

{{Scope covered and remaining gaps. Explain what is known about variants
without a final result and state any uncertainty about their user impact.}}

### Scope of the Findings

{{Tested builds and hardware revisions to which the findings apply.
Explain how changes in the final bundle may affect the conclusions.}}

## Appendices

<details>
<summary>A. Test Environment and Component Versions</summary>

| Parameter | Value |
| --- | --- |
| Device | Flipper One, hardware revision {{revision}} |
| Builds tested | {{Build labels and bundle links}} |
| Methods | {{Testing methods used}} |
| Test run | {{TestOps launch link}} |

### Component Versions

The table describes the latest tested build, {{build label and manifest link}}.

| Component | Version | Source revision |
| --- | --- | --- |
| FlipperOS | {{version and build number}} | {{revision}} |
| MCU firmware | {{version}} | {{revision}} |
| Linux kernel ({{Mainline/BSP}}) | {{version}} | {{revision}} |
| Linux root filesystem | {{build number}} | {{revision}} |
| FlipCTL | {{version}} | {{revision}} |
| Boot menu | {{version}} | {{revision}} |
| Installer | {{version}} | {{revision}} |
| Recovery | {{version}} | {{revision}} |

</details>

<details>
<summary>B. Test Statistics</summary>

| Outcome | TestOps status | Variants |
| --- | --- | ---: |
| Passed | PASSED | {{passed}} |
| Failed | FAILED | {{failed}} |
| Execution error | BROKEN | {{broken}} |
| Skipped | SKIPPED | {{skipped}} |
| No final result | — | {{variants without a final result}} |
| **Total** | | **{{total}}** |

{{State which builds the totals cover and whether they include failures recorded
before fixes or retests. Note relevant limits of the available results.}}

Several failed variants can reflect the same defect. An execution error can
also originate in the test itself. TestOps counts skipped checks separately
from variants with no final result.

</details>

<details>
<summary>C. Release Changes and Verified Fixes</summary>

### Release Changes

| Change | Scope |
| --- | --- |
| {{Release change}} | {{Scenarios checked and result}} |

### Verified Fixes

{{Note whether any retests used separate component builds.}}
Each result applies to the versions in its row.

| Issue | Retest result | Versions tested |
| --- | --- | --- |
| {{Issue and retest evidence links}} | {{Observed result and tested conditions}} | {{Exact bundle or separate component versions}} |

</details>

<details>
<summary>D. Core Functionality Tested</summary>

| Area | Scenarios tested |
| --- | --- |
| {{Product area}} | {{Scenarios tested}} |

</details>

<details>
<summary>E. Known Issues and Limitations</summary>

The entries identify the affected build where recorded. Issues observed on
earlier builds may need confirmation on later builds.

### FlipCTL and Web

| Limitation | Issue |
| --- | --- |
| {{Observed limitation; affected build where recorded}} | {{Issue link}} |

### Video, Audio, and Networking

| Limitation | Issue |
| --- | --- |
| {{Observed limitation; affected build where recorded}} | {{Issue link}} |

### MCU and System Components

| Limitation | Issue |
| --- | --- |
| {{Observed limitation; affected build where recorded}} | {{Issue link}} |

### Power and Battery

| Known issue | Issue |
| --- | --- |
| {{Observed issue; affected build where recorded}} | {{Issue link}} |

### Build Infrastructure

| Limitation | Issue |
| --- | --- |
| {{Observed limitation; affected build where recorded}} | {{Issue link}} |

<!-- Keep the groups relevant to the report; add, rename, or remove groups
     to match the known issues. -->

</details>
