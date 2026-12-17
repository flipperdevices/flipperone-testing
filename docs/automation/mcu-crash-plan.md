# MCU crash handling in managed tests

Design proposal against `main` at `98a6978`. The host contract is described
in `flipperone-github-runner/docs/mcu-crash-plan.md` for
[runner #9](https://github.com/flipperdevices/flipperone-github-runner/pull/9).
The case guard also owns post-capture recovery for managed tests.

**Goal.** When the MCU crashes while a test waits for SSH, fail that case
promptly, preserve its evidence and keep teardown available. Use the existing
lease files and pytest lifecycle. No monitor thread, cancellation token,
callback registry, second UART reader or new notification API.

## 1. One check for leased cases

Add a single fault reader in `src/fone_testing/infrastructure/lab`. Resolve
the place from the managed lease and validate the session against
`$FO_LOG_DIR/<place>/session.json`. Enable this only for managed probe DUTs.
Local SSH, offline tools and fake devices keep their existing behavior.

- The fast check reads the atomically replaced `crash_detected.flag`. Match
  job phase, lease, session and `channel=mcu-log`. A kernel panic or probe
  watchdog must retain its own classification. A missing flag is normal.
  Invalid or unreadable required evidence is an infrastructure error.
- Latch the first unexpected MCU fault on the current case.
  The event stays visible through teardown even if test code catches an
  exception. Reading it never clears it. Use `event_id` for correlation.
  For older hosts use session, channel, timestamp and text as a best-effort
  identity. Never change files on the read-only mount.
- Check at setup before requesting device readiness. An existing MCU fault
  blocks the case and carries the phase `before case`. When a flag exists
  for another channel or after a recovery, read the session's `events.jsonl`
  incrementally, including during SSH waits and smoke tests. Ignore only
  IDs acknowledged by `mcu-crash-recovered` in this journal or by the
  session's `recovered_mcu_event`. Keep the final console check for the
  whole lease, including recovered incidents.
- On rotation, resume at the previous inode and byte offset, then read
  newer segments in order through `events.jsonl.1` and the active file.
  A fresh reader requires `session-start` in rotated history. A lost
  cursor, a missing segment or an incomplete archived record fails the
  check. Only an unfinished active line can wait for the next poll.
  Each poll accepts at most 32 segments, 32 MiB, 100,000 records and
  256 KiB per line. Exceeding a limit is an infrastructure failure.

## 2. Bound the wait inside the existing command transport

In [commands.py](../../src/fone_testing/infrastructure/transports/commands.py)
select the check only for foreground SSH operations and transfers on the
managed DUT. Preserve explicit cleanup and diagnostic access, including
`cleanup_active`. Keep programmer, restore and evidence commands outside
this cancellation path.

In [processes.py](../../src/fone_testing/infrastructure/transports/processes.py)
use the existing owner of the subprocess. Check before launch, between
`communicate()` waits of at most one second, and once on completion before
classifying an exit as a connection failure. Keep one monotonic deadline,
send stdin once, and retain sanitized partial output. A wait slice expiring
does not exhaust the command's timeout. The low-level wait has no knowledge
of lab paths or UART formats.

Raise a distinct `McuCrashed` carrying the fault ID. Bypass connection retries.
Reuse bounded process-group shutdown and reap the child in the owning thread.
A local SSH exit cannot establish that a remote writer stopped. Its owner
must still clean up. Background processes keep their existing context-manager
cleanup. This first change does not interrupt arbitrary Python or native calls.

## 3. Verdict and evidence

Use an explicit managed-case fixture with the existing
[after_teardown hook](../../src/fone_testing/pytest_plugin/fixtures/runtime.py).
Check again after finalizers, even when SSH returned normally. Preserve any
earlier assertion, record a single incident per ID and attach the UART line,
DUT, phase and ID to the case. Classify it as a product failure in pytest
and Allure. A crash during preparation fails preparation.

Keep [console evidence](../../src/fone_testing/infrastructure/lab/client.py)
and the [final console test](../../tests/e2e/test_console.py) for the whole
lease. Match reports by `fault.event_id` when available. Preserve verified
stacks in Allure and distinguish missing CLI, missing ELF and failed capture.
The fault alone must fail qualification. No raw RAM or ELF in job artifacts.

After finalizers, attach the matching scrubbed capture, including UART, registers,
thread stacks and verified addresses, to the failing case. Request
`fo mcu-crash-reboot dut0 EVENT_ID` once. The host owns reset and firmware
verification. A watchdog or panic that supersedes the MCU fault prevents
the host from authorizing that reset. The original crash still fails the
case and the missing recovery blocks subsequent tests and preparation reuse.
After a successful reset, refresh the lease and prove SSH access on Linux. Attach the
recovery result to the original case. A successful recovery admits the next
independent test. The original case stays failed and the overall run stays red.
A missing acknowledgement, a failed recovery, an interrupted or quarantined DUT,
or a failed mandatory preparation still stops the run. Never reflash the baseline
between cases. Final baseline restoration belongs to fo-lab after lease release.

## Rollout order

First replay the host's example flag and journal in framework tests. Then
ship the event contract and compatible host/CLI together, enable the case
guard, and finally qualify optional SWD capture. Test both a legacy flag
and a UUID flag. Legacy flag support alone does not fix a host that rejects
`mcu.symbols` during preparation. Keep the existing compatibility branch
separate and confirm manifest acceptance before running a candidate.

## Acceptance checks

- Simulate a 300-second SSH wait and publish a fault. Begin cancellation on
  the next one-second check, keep partial output and verify child cleanup
  with both ssh and sshpass. Exercise transfers, large stdin, a real timeout
  and a fault racing exit 255. No duplicate writes or reset timeout budget.
- Exercise stale flags, faults before setup, between tests and in teardown,
  two incidents in one session, a later non-MCU flag, and a missing report
  command. Verify fail, skip and cleanup behavior without assigning an old
  event to a new case.
- Run the framework tests and profile collection. Check Linux and MCU
  qualification, including split MCU steps on one lease. Later validate
  Nightly and RC on a designated DUT, including the final GitHub verdict,
  Allure attribution and confirmed host restore.
