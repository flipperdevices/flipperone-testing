# Native Allure framework validation — 15 October 2026

The native framework passed its final [manual fake-only run](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38767271251)
at commit `ee19b66`. Computation ran on our local `fone-lab` runner
`fo-slot-2-8d6c63ba`, using `fo-test:nightly` and `FO_TAGS=fake`.
The real Linux and nightly jobs were skipped. No schedule was enabled.

- **165 unit tests and 140 subtests passed**, then both leased fake-console tests passed.
- The [published Allure report](https://bsb-qa-runners-crash-reports.s3.eu-central-1.amazonaws.com/runner-logs/fo-lab-sandbox/allure/framework-check/38767271251/1/index.html)
  displays **167 separate passing cases and zero retries**. Its native records contain 167 distinct history IDs.
- The synthetic nightly collection executes **82 atomic cases**. Nine fake scenarios exercise success,
  installation failure, missing devices, console faults, unexpected reboot, interruption,
  maxfail, filtered coverage and insufficient remaining budget. Cleanup is checked in each scenario.
- A separate deliberate assertion failure still generated HTML and retained exit code 1.
  Interrupted native cases become broken; missing result files cannot leave a green report.
- All workflow files pass `actionlint`. Every executable job uses `[fone-lab]`.

## Publication and history

Allure generation and publication ran as the final action in the same job.
Node 24.22.0 rendered the pinned Allure Report 3.20.1 runtime; pytest used
`allure-pytest==2.16.2`. The [report artifact](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38767271251/artifacts/11989552644)
contains HTML, sanitized native records, generation/publication audits and history.

Anonymous HTTPS retrieval returned **200**, `text/html; charset=utf-8`, and inline
content disposition. All **5,762,938 bytes** matched the artifact. SHA-256:

```text
5334a7ef25a4587efc1d1af245cdc8908e1636521d903d990373e2103de73a30
```

The archived workflow-summary Markdown contains the same public URL, and the
report/artifact/summary steps succeeded. The private GitHub summary UI was not
visually inspected. The existing bucket lifecycle expires HTML after 30 days.

History restored the preceding [run 38766490125](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38766490125),
which had restored [run 38766178458](https://github.com/flipperdevices/fo-lab-sandbox/actions/runs/38766178458).
The final history contains three launches. Browser inspection of `test_probe_cli_answers`
shows both earlier launches under **History**, with links to their reports.
The first two validation runs exposed two byte-parameter cases being merged as a
retry; the final commit fixes this with stable pytest case IDs and a regression test.

## Stand state and limits

After the final run, all three places were free, both runner slots were idle,
and jobs, leases and queue were empty. The real stand's provisioning report and
baseline identity were unchanged; its health check passed at **16:15:37 UTC**.

This validates framework execution, fake leasing, reporting, publication and history.
It does not establish that the rewritten 82-case nightly has passed on a physical DUT.
At the time of this fake-only validation, the last physical qualification was the
[earlier CPU120 run](2026-10-15-cpu120.md), which predates this integration.
The subsequent [complete nightly validation](2026-10-15-nightly-workflow.md)
records the rewritten suite's physical run. Fake results contain no measured DUT performance values.
Hard runner loss or job timeout can prevent final reporting steps.

[Machine-readable evidence](2026-10-15-native-allure.json) · [Framework guide](../ALLURE.md)
