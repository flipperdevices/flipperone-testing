---
phase: 02-pr47-recovery-hardening
fixed_at: 2026-11-19
review_path: .planning/phases/02-pr47-recovery-hardening/02-REVIEW-INITIAL.md
iteration: 3
findings_in_scope: 24
fixed: 24
skipped: 0
status: all_fixed
---

# Исправления фазы 2

Все 24 замечания трёх follow-up проходов подтверждены и исправлены.
GSD reviewer/fixer/verifier выполняются inline; независимое ревью агентом
не заявляется. Ни одно замечание не пропущено.

## Fixed Issues

### CR-01: REV-11 — Validate passwd home

Commit `b5f1839`. Mismatched passwd home rejected before fixture writes.

### CR-02: REV-12 — Restore desktop despite deletion failures

Commit `67537bc`. Shared home restored despite deletion failure; both errors retained.

### CR-03: REV-13 — Drain remote writers before recovery

Commit `59aa5cf`. Tracked cgroup drain and launch fence before restore.

### CR-04: REV-14 — Retry trusted direct recovery

Commit `228bd15`. Bounded strict-key recovery and original UUID guard.

### WR-05: REV-15 — Keep bootstrap sentinel

Commit `988f1c1`. Sentinel retained across release requery and clone creation.

### WR-06: REV-16 — Verify release parent UUID

Commit `026d1cd`. Same BUILD_ID with wrong Parent UUID rejected.

### WR-07: REV-17 — Budget recorded cleanup work

Commit `0f8b8d4`. Recorded cleanup work budgets every deletion.

### CR-08: REV-18 — Pin clone host keys before handover

Commit `757b77e`. Pin public host keys through trusted root before first SSH.

### CR-09: REV-19 — Recover managed lease address safely

Commit `978aaf6`. Refresh current lease transport without state/reset.

### CR-10: REV-20 — Fence pending boot timers

Commit `0051b77`. Fence timer and service before recovery/reset.

### WR-11: REV-21 — Observe orphan boot entries

Commit `e5e5356`. Observe orphan BLS entries outside the catalog.

### WR-12: REV-22 — Bound manifest lookup

Commit `57ac33e`. Bound parallel catalog lookup and reserve rejection time.

### WR-13: REV-23 — Select independent missing rejection build

Commit `35575e4`. Independent missing build and increment-package fixture.

### WR-14: REV-24 — Validate complete cleanup boot catalog

Commit `ba594fd`. Exact complete boot entry names/hashes required for cleanup.

### WR-15: REV-25 — Mark mutation only before writer enqueue

Commit `500dda7`. Mark mutation immediately before writer enqueue.

### WR-16: REV-26 — Wait for baseline Wi-Fi reconnection

Commit `2aa189b`. Bounded wait for baseline active Wi-Fi UUIDs.

### CR-17: REV-27 — Drain named units despite stale boot receipt

Commit `8e84ebf`. Stale boot receipt still fences/drains current unit.

### CR-18: REV-28 — Unwind SIGTERM into bounded cleanup

Commit `1e1c7e7`. Real SIGTERM during body/cleanup restores before exit.

### CR-19: REV-29 — Quarantine controller after unconfirmed writer shutdown

Commit `5b73476`. Shared quarantine blocks new cases and readiness/reset.

### WR-20: REV-30 — Validate exact seeded configuration before baseline

Commit `f2ba86f`. Exact token-specific config required after snapshot.

### WR-21: REV-31 — Restore shared home independently of planning

Commit `ba5f0d3`. Home restoration precedes workload planning and survives inventory failure.

### CR-22: REV-32 — Pin original host keys independently of address

Commit `93a727f`. Original public keys pinned before handover; already fixed.

### CR-23: REV-33 — Drain managed units without stale SSH addresses

Commit `caa68a2`. Non-reset UART shutdown before DHCP/readiness; framed/secret-safe adapter tests.

### WR-24: REV-34 — Retain pinned keys through final probe removal

Commit `aba8b36`. Original pinned keys selected until final SSH, caller settings restored afterward.

## Дополнительные исправления по проверкам

- fe0f02d: shutdown cleanup writer, сохранение journal/sentinel до проверки protected state.
- c62ff97: drain boot до managed readiness, ограничение Wi-Fi polling общим deadline.
- 93a727f: original public keys до первого handover, аннотация reporting-step.
- 4f0e1f6: пропуск только явных stale HTTP 404; HTTP 403 и остальные ошибки сохраняются.
- 330ffaf: preexisting generic ProfileScenario.boot соблюдает общий quarantine.
- ba5f0d3: независимый restore_home до cleanup_plan, в том числе до несовпадения плана в агенте.
- aba8b36: original pinned keys до последнего SSH удаления probe-файлов.
- caa68a2/db966e7: leased UART drain без reset/DHCP-зависимости, запрет перекрывающихся writer retries.
- 564c48e/835cfd6/11f41f1: поддержка default Bash prompt, non-reset UART IP discovery,
  сохранение MAC без ip -4 при смене имени сетевого интерфейса между сборками.
- 44b6d21: сокрытие зарегистрированных credentials в pytest traceback до JUnit/terminal;
  subprocess-регрессия проверяет terminal, JUnit и Allure.

- 01b4de2: bounded 60-second DHCP wait на DUT после getty, без reset или
  выбора другого сетевого интерфейса; регрессии delayed-address и deadline exhaustion.

## Проверки

128 focused checks, 885 full framework tests и 189 subtests passed на runtime
01b4de2. HIL 44438442097: 2 passed, 0 failures/errors/skips, JUnit 644.582 s.
Все 34 review threads resolved; окончательная baseline readiness и внешний merge
gate фиксируются в 02-VERIFICATION.md.
Последняя попытка Copilot 5967650581 на 330ffaf завершилась сообщением о
недостаточной квоте, поэтому чистое внешнее ревью новых исправлений не заявляется.
