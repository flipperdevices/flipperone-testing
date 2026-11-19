---
phase: 02-pr47-recovery-hardening
plan: 01
subsystem: testing
tags: [flipper-one, update, recovery, copilot, systemd, uart]
requires: [01-pr47-copilot-fixes]
provides:
  - Twenty-four follow-up corrections with per-finding regression evidence
  - Independent writer and boot-timer fencing, bounded UART recovery and shared quarantine
  - Credential-safe pytest traceback before terminal, JUnit and Allure
  - Exact-runtime native update and invalid-package recovery evidence
affects: [user-update, release-acceptance]
tech-stack:
  added: []
  patterns: [tracked systemd cgroups, durable launch fences, leased UART recovery]
key-files:
  created: [.planning/phases/02-pr47-recovery-hardening/02-REVIEW-FIX.md, .planning/phases/02-pr47-recovery-hardening/02-VERIFICATION.md]
  modified: [src/fone_testing/agents/linux/user_update.py, src/fone_testing/agents/linux/user_update_control.py, src/fone_testing/domains/profiles/user_update.py, src/fone_testing/infrastructure/lab/client.py, src/fone_testing/pytest_plugin/reporting.py, tests/framework/unit/test_user_update.py, tests/framework/unit/test_console_recovery.py, tests/framework/integration/test_reporting_adapter.py]
key-decisions:
  - Prove unit/cgroup shutdown independently of lost SSH before any reset or cleanup
  - Pin original and clone public SSH keys before handover; retain through final cleanup SSH
  - Restore shared home before cleanup inventory planning and retain durable receipts until exact state equality
  - Honor branch protection and report the required last-push approval as an external gate
requirements-completed: [REV-11, REV-12, REV-13, REV-14, REV-15, REV-16, REV-17, REV-18, REV-19, REV-20, REV-21, REV-22, REV-23, REV-24, REV-25, REV-26, REV-27, REV-28, REV-29, REV-30, REV-31, REV-32, REV-33, REV-34]
coverage:
  - id: review-regressions
    description: All twenty-four follow-up findings have semantic regression evidence
    verification:
      - kind: unit
        ref: tests/framework/unit/test_user_update.py
        status: pass
    human_judgment: false
  - id: native-hardware
    description: Shipped update and independent invalid-package recovery preserve settings and data
    verification:
      - kind: e2e
        ref: https://github.com/flipperdevices/flipperone-system-testing/actions/runs/44438442097
        status: pass
    human_judgment: false
status: awaiting_external_review
---

# Сводка фазы 2

Все 24 follow-up замечания подтверждены и исправлены; исходные 10 остаются
в проверенной фазе 1. Полный paginated inventory PR содержит 34 комментария.
Индивидуальные commits, источники и fault-регрессии сведены в INITIAL/FIX.

## Результат изменений

- Mutating probes и delayed boot timers учитываются до SSH enqueue, имеют
  bounded systemd budget, persistent launch fence и обязательный cgroup drain.
- SIGTERM разворачивается через finalizer; repeated TERM не прерывает cleanup.
  Quarantine общего controller блокирует следующий case и прежние profile API.
- Original/clone public host keys закреплены до первого handover. Managed recovery
  использует leased UART без reset и старого DHCP IP, затем проверяет UUID/root.
- Shared home восстанавливается до fallible inventory/delete-plan, а sentinel и
  journal удаляются только после полного protected-state/BLS equality.
- Source Parent UUID, exact token-specific config, non-default KDE, real NM UUID,
  тот же home-file checksum, новый boot ID и независимый stock kernel обязательны.
- Bounded parallel artifact discovery пропускает только explicit stale HTTP 404;
  rejection выбирает реальный missing same-channel build независимо от target ceiling.
- Полный pytest traceback скрывает registered credentials до terminal/JUnit;
  subprocess-регрессия также проверяет Allure serialization boundary.

## Проверки

- Runtime: `01b4de2118b37146e062ceffabc0353b02f7448d`.
- Focused architecture/update/console/reporting: **128 passed**.
- Full framework: **885 passed, 189 subtests passed**, 306.74 s.
- GSD plan: zero errors/warnings; artifact links **4/4**, key links **1/1**.
- actionlint: passed.
- HIL 44438442097: **2 passed**, 0 failures/errors/skips, JUnit 644.582 s.
  Positive 1371 → 1386 и отдельный checksum rejection сохраняют настройки и
  SHA-256 того же home-файла после fresh boot; оба возвращают original 1305
  с desktop_restored=true и home_fixture_removed=true.
- Allure published; post-job **READY/free** verified `2026-11-19T01:59:50.027+00:00`:
  Desktop 1305, kernel gfd99e8d75f13, MCU 93d73772 target 2; 0 jobs/leases.

## Отклонения и внешние gates

GSD роли выполнены inline; независимые субагенты не запускались.
Полная REST пагинация обнаружила ещё четыре комментария того же третьего review;
они включены в эту фазу, не выданы за новое независимое ревью.
Copilot attempt 5967650581 на 330ffaf не выполнился из-за недостаточной квоты;
чистое независимое ревью последних исправлений не заявляется.
Branch main требует approving review после последнего push. Admin bypass и
self-approval не используются; merge выполняется только обычным путём.

Промежуточные HIL обнаружили Bash prompt, отсутствие MAC при ip -4 и DHCP lag
после getty; каждое наблюдение получило отдельное исправление и regression case.
Результаты промежуточных запусков не подменяют финальную проверку runtime.
Standalone Nyquist/SECURITY audits не выполнялись; лишняя audit coverage не заявляется.
FlipCTL UI и boot-media selection остаются отдельным acceptance scope issue #34.
