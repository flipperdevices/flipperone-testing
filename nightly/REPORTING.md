# Linux qualification reporting

These are reporting conventions for this repository, checked against the implementation on 2026-10-15.
JUnit XML and TAP/KTAP are established interchange formats; LAVA and KernelCI are platform choices and useful design references.
No LAVA, KernelCI service, or new reporting platform is deployed by this document.

For additional Linux coverage, use selected upstream kselftests and [Linux Test Project](https://linux-test-project.readthedocs.io/en/latest/) cases with explicit hardware requirements and time budgets.
These supply test content; stress-ng, fio and iperf supply workloads and measurements.
[Allure](https://allurereport.org/docs/how-it-works/) is an optional report generator with steps, attachments, metadata and history support.
The [Allure 3 pilot](ALLURE.md) evaluates it on archived runs, with native numeric
metrics and history separated by workload profile. The primary nightly report
and qualification gates remain unchanged.
For this small suite, the existing standalone HTML plus JUnit/JSON/CSV is sufficient; adopting Allure or a lab scheduler would be a separate integration decision.

**Recommended result contract**

- Give each case a stable ID, independent of timestamps and run IDs. Record `PASS`, `FAIL`, `SKIP`, `ERROR`, or `INCOMPLETE`, a reason, duration, and evidence references.
  `FAIL` means an observed criterion violation; `ERROR` means execution could not be completed reliably; timeout remains an explicit reason.
  `SKIP` needs an intentional reason. A required case that never ran is `NOT RUN` and makes qualification `INCOMPLETE`, never `PASS`.
- Declare expected phases and cases before execution. Keep missing results visible after deploy, boot, or harness failures.
  [LAVA's expected-case lists](https://docs.lavasoftware.org/lava/technical-references/job-definition/actions/test.html#expected) report missing cases even after earlier job errors.
- Preserve native kernel results. [kselftest](https://www.kernel.org/doc./html/latest/dev-tools/kselftest.html) uses TAP-compatible output;
  [KTAP](https://cdn.kernel.org/doc/html/latest/dev-tools/ktap.html) defines plans, nested cases, and `SKIP`, `TIMEOUT`, and `ERROR` directives.
  Validate the plan and terminal results where available; an exit code alone is insufficient evidence of complete case coverage.
- Export cases as [JUnit XML](https://docs.pytest.org/en/stable/how-to/output.html#creating-junitxml-format-files), structured measurements as JSON with units, and time series as CSV with timestamps and units.
  Generate HTML from those records for readers; do not make HTML the only evidence or the source of the test verdict.
- Keep DUT checks, deployment/harness errors, report publication, and restoration as separate outcomes.
  A failed upload must not rewrite passing DUT results; a passing workload must not claim the stand has been restored.

**Identity and reproducibility**

Save source revisions, bundle URL/SHA-256/size, rootfs build ID, kernel release/configuration, MCU identity, board revision, tool versions,
runner/test revision, parameters, UTC boundaries, and run/attempt/lease IDs alongside the results.
Use immutable build identifiers rather than a moving branch name alone, following [LAVA's job metadata model](https://docs.lavasoftware.org/lava/technical-references/job-metadata.html).
Compare equivalent configurations: [KernelCI's result comparison](https://docs.kernelci.org/components/kci-dev/results/) includes platform, architecture, compiler, configuration, and test path in identity and distinguishes missing/incomplete results from regressions.
These are recommendations for the complete record, not a claim that every field is already collected here.

**Current implementation**

- [run.py](run.py) writes `summary.json` with named phases, workload parameters and budgets, plus `nightly.xml` for phases actually attempted.
  It requires all ten phases to pass. The phase XML currently maps all phase failures to `<failure>`; it does not emit the full proposed status taxonomy or unattempted cases.
- Device initialization uses pytest JUnit XML before load, after load, and after reboot: 21 required cases per checkpoint, with failures/skips rejected.
  [dut_runner.py](dut_runner.py) saves stage JSON, native logs, fio/iperf JSON and temperature/frequency CSV. Four selected kernel selftests retain TAP diagnostics and case counts.
  Parsing currently rejects failing and all-skipped TAP results; it is not a complete KTAP plan/nesting validator.
- [resolve.py](resolve.py) records candidate/provenance metadata and verifies the bundle hash; the controller also verifies the prepared tool manifest/checksums and kernel revision.
  [evidence.py](evidence.py) requires lease-matched probe sessions/events and fails qualification on console faults or unavailable required evidence.
- The current `peak-smoke` profile uses 120 s CPU load; a 60 s RAM budget containing 45 s VM stress and a complete 16 MiB memtester pass;
  one 128 MiB UFS file write/read with CRC32C verification within 60 s; and 60 s TCP traffic in each direction.
  UFS completion requires all requested bytes to be written and verified. This is a bounded integrity check, not a full-device endurance test.
- [report.py](report.py) renders a standalone HTML view, including missing stages, diagnostics, parameters and limitations.
  [The workflow](../.github/workflows/nightly-linux.yml) attempts rendering and artifact collection after ordinary step failures.
  [publish_report.py](publish_report.py) records publication separately and exposes a URL only after public GET/SHA-256 verification; upload failure still permits the workflow artifact step.
  Hard job timeout or runner loss can prevent these final steps. Live publication was verified in
  [run 38746796447](reports/2026-10-15-cpu120.md): the public HTML exactly matched the artifact,
  its URL matched the archived workflow-summary Markdown, and GitHub reported no summary-upload errors.
- Raw UART RX/TX captures stay on the host. Exported probe events and report inputs are sanitized; publication credentials are scoped to the publisher step and are not installed on the DUT.

**Baseline and restoration**

Use a separately pinned, known-good baseline for stand health, rather than treating the candidate as its own reference.
[LAVA health checks](https://lava.readthedocs.io/en/latest/technical-references/configuration/health-check.html) recommend a golden image and remove unhealthy devices from scheduling until reviewed.
For this suite, restoration occurs after the test job. [check_restore.py](check_restore.py) independently checks archived status snapshots:
free stand, no work queued/leased, successful provision, later health check, and matching baseline identity.
Its correlation is temporal: the service report does not identify the completed lease. Keep that limitation visible and retain both qualification and restore evidence.
Recommendation: a failed restoration/health check should block further allocations until recovery is confirmed; a passing test report must not bypass that policy.

**Performance interpretation**

The current profile has correctness, completion and fault checks, but no strict performance regression threshold.
Short-duration throughput, bogo-op and temperature observations are diagnostics; their values alone do not prove a performance regression or sustained thermal stability.
Before adding a regression gate, define repetitions, warm-up, baseline dispersion, and a practical effect threshold; record and control cooling, starting temperature, governor/frequency policy, background load, and network peer conditions.
[Google Benchmark's guidance](https://github.com/google/benchmark/blob/main/docs/user_guide.md) illustrates reporting repeated measurements with mean, median, standard deviation and coefficient of variation.
This is a methodology reference; Google Benchmark is not a dependency of this suite.
