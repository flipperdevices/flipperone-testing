# Pull request review

Review changes to Flipper One system tests, the Python test framework, tools,
CI and documentation. Read surrounding code and callers before reporting a bug.
Focus on actionable regressions introduced by the PR. Explain the triggering
condition, impact and a concrete correction; attach findings to the relevant
lines. Avoid speculative findings, style-only comments and unrelated refactors.

## Repository context

- `tests/mcu`, `tests/linux`, `tests/flipctl` and `tests/e2e` owns product scenarios, acceptance assertions and case metadata.
- `src/fone_testing` owns reusable device operations, execution and reporting.
  Clients return observations and exit codes and own resource cleanup. Product
  sequences, expected values, verdicts and atomic test helpers live under
  `tests/mcu`, `tests/linux`, `tests/flipctl` and `tests/e2e`; transport framing and resource-safety guards stay in adapters.
  `platforms/linux/remote` contains standalone device IO modules executed on ONE;
  adjacent Linux clients run on the test host.
- `tests/framework` checks shared mechanisms with protocol fixtures and local processes,
  grouped into transport, execution, reporting, artifacts and resource lifetimes.
- `tests/profiles` selects product checks, phases, checkpoints and runtime readiness;
  `tests/preparation` contains preparation checks; `tests/fixtures` owns shared fixtures.
- `tools` contains CLI entry points and standalone checks; `docs` describes their
  intended behavior and external contracts.

Use `README.md`, `docs/reference/architecture.md`,
`docs/reference/pytest-metadata.md` and `docs/reference/result-contract.md`
as the references. Read the affected automation or product documentation when
reviewing a profile, device operation or acceptance criterion.

## Test correctness

- Check that assertions verify observable behavior and fail for the intended
  defect. Flag weakened assertions, swallowed errors and unjustified skips or
  retries that can hide a regression. Use documented acceptance criteria; do not
  invent performance thresholds for recorded measurements.
- Check collection and profile selection: new tests must be reachable, parameters
  must cover the claimed cases, and prerequisites and checkpoint order must match
  the device state expected by the test.
- Check fixture scope, isolation and cleanup on success, failure and cancellation.
  Temporary files, processes, network settings and access points must not affect
  later cases. Managed runs consume an existing fo-lab lease; fo-lab owns final
  baseline restoration.
- Device commands, polling, transfers and workloads need bounded timeouts and
  meaningful failure diagnostics. Arbitrary sleeps must not replace readiness
  checks. Consider reconnects and stale observations across reboot/checkpoints.
- Use focused framework checks when shared transport, execution or reporting
  behavior changes. Adding a product case does not require a matching fake,
  catalog assertion or framework test.

## Results and CI

- Product cases may use `allure.title` and `fone_metadata` for report labels.
  When metadata is supplied, use valid `component`, `suite` and `level` values. Preserve case identity and meaningful parameter/checkpoint
  history; preparation and framework outcomes must not become product coverage.
- Failed, broken, skipped, interrupted or missing mandatory checks must not become
  a successful qualification. Report rendering/upload cannot hide test failure.
- Evidence must remain bounded and sanitized. Flag credentials, lease data or raw
  UART captures exposed through logs, reports or attachments.
- Review workflow permissions, secret handling and fork guards. A workflow using
  `pull_request_target` must not check out or execute PR code with secrets.
- Distinguish framework validation from hardware coverage. Default `python3 -m
  pytest` runs the focused `tests/framework` checks; `python3 -m pytest --collect-only tests/mcu tests/linux tests/flipctl tests/e2e`
  checks collection without running device checks. Do not assume the review
  environment has a DUT, lease or lab credentials. State only checks actually run;
  never treat successful collection as a passing product test.
