---
phase: 02-pr47-recovery-hardening
verified: 2026-11-19
status: human_needed
score: 24/24 technical requirements verified; external review gate pending
behavior_unverified: 0
covered_files: [".github/workflows/test-features.yml", ".planning/phases/02-pr47-recovery-hardening/02-01-PLAN.md", ".planning/phases/02-pr47-recovery-hardening/02-01-SUMMARY.md", "docs/automation/linux-profile-tests.md", "docs/reference/architecture.md", "src/fone_testing/agents/linux/profiles.py", "src/fone_testing/agents/linux/user_update.py", "src/fone_testing/agents/linux/user_update_control.py", "src/fone_testing/domains/profiles/lifecycle.py", "src/fone_testing/domains/profiles/operations.py", "src/fone_testing/domains/profiles/user_update.py", "src/fone_testing/infrastructure/lab/client.py", "src/fone_testing/infrastructure/transports/commands.py", "src/fone_testing/pytest_plugin/fixtures/runtime.py", "src/fone_testing/pytest_plugin/options.py", "src/fone_testing/pytest_plugin/reporting.py", "src/fone_testing/runtime/context.py", "src/fone_testing/runtime/errors.py", "src/fone_testing/runtime/local.py", "tests/framework/integration/test_product_metadata.py", "tests/framework/integration/test_reporting_adapter.py", "tests/framework/unit/test_console_recovery.py", "tests/framework/unit/test_user_update.py", "tests/product/profiles/test_user_update.py"]
covered_digest: "v4:sha256:9bd463d81d94127b1a27176a00060c840e789183a88121c2b14345efa0fb05b6"
---

# Проверка фазы 2

Проверяемый runtime: `01b4de2118b37146e062ceffabc0353b02f7448d`.
GSD verifier выполнен inline; независимый агент не заявляется.
Сводка ниже основана на исходниках и fault-регрессиях, а не на заявлении SUMMARY.

## Требования и исполняемые доказательства

| Требование | Проверяемое поведение | Исправление и regression evidence |
| --- | --- | --- |
| REV-11 | Validate passwd home | `b5f1839`; Mismatched passwd home rejected before fixture writes |
| REV-12 | Restore desktop despite deletion failures | `67537bc`; Shared home restored despite deletion failure; both errors retained |
| REV-13 | Drain remote writers before recovery | `59aa5cf`; Tracked cgroup drain and launch fence before restore |
| REV-14 | Retry trusted direct recovery | `228bd15`; Bounded strict-key recovery and original UUID guard |
| REV-15 | Keep bootstrap sentinel | `988f1c1`; Sentinel retained across release requery and clone creation |
| REV-16 | Verify release parent UUID | `026d1cd`; Same BUILD_ID with wrong Parent UUID rejected |
| REV-17 | Budget recorded cleanup work | `0f8b8d4`; Recorded cleanup work budgets every deletion |
| REV-18 | Pin clone host keys before handover | `757b77e`; Pin public host keys through trusted root before first SSH |
| REV-19 | Recover managed lease address safely | `978aaf6`; Refresh current lease transport without state/reset |
| REV-20 | Fence pending boot timers | `0051b77`; Fence timer and service before recovery/reset |
| REV-21 | Observe orphan boot entries | `e5e5356`; Observe orphan BLS entries outside the catalog |
| REV-22 | Bound manifest lookup | `57ac33e`; Bound parallel catalog lookup and reserve rejection time |
| REV-23 | Select independent missing rejection build | `35575e4`; Independent missing build and increment-package fixture |
| REV-24 | Validate complete cleanup boot catalog | `ba594fd`; Exact complete boot entry names/hashes required for cleanup |
| REV-25 | Mark mutation only before writer enqueue | `500dda7`; Mark mutation immediately before writer enqueue |
| REV-26 | Wait for baseline Wi-Fi reconnection | `2aa189b`; Bounded wait for baseline active Wi-Fi UUIDs |
| REV-27 | Drain named units despite stale boot receipt | `8e84ebf`; Stale boot receipt still fences/drains current unit |
| REV-28 | Unwind SIGTERM into bounded cleanup | `1e1c7e7`; Real SIGTERM during body/cleanup restores before exit |
| REV-29 | Quarantine controller after unconfirmed writer shutdown | `5b73476`; Shared quarantine blocks new cases and readiness/reset |
| REV-30 | Validate exact seeded configuration before baseline | `f2ba86f`; Exact token-specific config required after snapshot |
| REV-31 | Restore shared home independently of planning | `ba5f0d3`; Home restoration precedes workload planning and survives inventory failure |
| REV-32 | Pin original host keys independently of address | `93a727f`; Original public keys pinned before handover; already fixed |
| REV-33 | Drain managed units without stale SSH addresses | `caa68a2`; Non-reset UART shutdown before DHCP/readiness; framed/secret-safe adapter tests |
| REV-34 | Retain pinned keys through final probe removal | `aba8b36`; Original pinned keys selected until final SSH, caller settings restored afterward |

Дополнительные hardware-derived regressions проверяют Bash prompt, MAC при
смене имени интерфейса, bounded DHCP readiness и сокрытие аргументов с паролем
в pytest terminal/JUnit/Allure. Сравнение одного и того же файла `/home` по SHA-256
является частью обоих native cases, а не отдельным синтетическим файлом после boot.

## Проверки на финальном runtime

- Focused architecture/update/console/reporting selection: **128 passed**.
- Полный framework: **885 passed, 189 subtests passed**, 306.74 s;
  `test-results/pr47-gsd-review/framework-01b4de2.log`.
- actionlint `.github/workflows/test-features.yml`: passed.
- GSD plan structure: valid, zero errors/warnings; artifacts **4/4**, key links **1/1**.
- Финальный HIL [44438442097](https://github.com/flipperdevices/flipperone-system-testing/actions/runs/44438442097):
  **2 passed, 0 failures/errors/skips**, JUnit 644.582 s, exact runtime SHA above.
- [Allure report](https://bsb-qa-runners-crash-reports.s3.eu-central-1.amazonaws.com/runner-logs/flipperone-system-tests/allure/user-update/44438442097/1/index.html): published.
- Positive: 1371 → 1386, updater rc=0; новый boot ID, kernel `7.4.0-rc1-g87e983e46915`
  совпадает с независимым target stock; исходный Parent UUID подтверждён.
- Rejection: updater rc=1, checksum diagnostic, corrupt digest отличается от
  неизменённого manifest; полный catalog и boot entries совпадают до/после.
- В обоих cases сохранены exact config, SingleClick=true, real saved connection UUID
  и keyfile hashes, active Wi-Fi UUID set; после fresh boot проверяется тот же `/home` файл.
- Positive home SHA-256 до/после: `1d3bc462741de5bb673ba1e151171e0f2cb03a07aaa3334a3b7d738b29b5168d`.
- Rejection home SHA-256 до/после: `3d3c910577d72907befef889c724d7fd6ca428973ff7a3f50cd8bb5d9ece48fa`.
- Оба cleanup: original build 1305, desktop_restored=true, home_fixture_removed=true,
  protected catalog/boot entries восстановлены. Summary receipt:
  `test-results/pr47-gsd-review/hardware-01b4de2-summary.json`.
- Post-job baseline **READY/free**, report `2026-11-19T01:59:50.027+00:00`, 0 jobs/leases:
  Desktop 1305, kernel `7.4.0-rc1-gfd99e8d75f13`, MCU `93d73772`, target 2.
  Receipt: `test-results/pr47-gsd-review/final-baseline-restored.json`.
- GSD disposition reconciliation: **0/24 open**, native ledger generated;
  spent iteration scratch removed after reconciliation, all source comments retained in INITIAL/FIX.

## Границы доказательств и предшествующие сбои

- 44424766539/fe0f02d и 44432731824/330ffaf прошли оба native cases;
  эти промежуточные результаты не заменяют финальный runtime.
- 44428370686: positive passed; rejection нашёл stale HTTP 404 manifest.
  4f0e1f6 пропускает только явный 404; 403/transport/parse ошибки сохраняются.
- В том же запуске отдельные real-DUT /run-only probes доказали, что setsid writer
  и delayed timer переживают разрыв всего локального SSH process group, затем
  recovery их останавливает/фенсит. Dummy timer не выполнял настоящий reboot.
- 44435096348: default `-bash-5.2$` prompt не был принят; 564c48e исправил regex.
- 44436633733: ip -4 скрыл MAC; 11f41f1 убрал фильтр и проверяет rename regression.
- 44437640531: getty появился до DHCP; 01b4de2 добавил bounded on-DUT polling.
  Failed-run JUnit подтвердил отсутствие plaintext password после 44b6d21.
- 44430012374: отмена пересеклась с получением lease; тесты уже начались.
  Успех не заявляется; READY/free был подтверждён 2026-11-19T00:48:34.424Z.
- 44429285856 отменён до получения DUT lease.

## Внешнее ревью и merge

Все 34 fully paginated комментария имеют исправления и resolved threads после
регрессий и финального hardware evidence. Финальное inline REVIEW.md — clean.
Copilot attempt 5967650581 на 330ffaf не выполнился из-за недостаточной квоты;
чистое независимое ревью последних исправлений не заявляется.
GitHub main требует **1 approving review**, включая approval после последнего
push, и resolved conversations. Admin bypass/self-approval не выполняются.
Обычная попытка `gh pr merge --squash --match-head-commit` выполнена после
проверок и READY/free. GitHub отклонил merge: base branch policy prohibits the
merge; reviewDecision=REVIEW_REQUIRED, mergeable=MERGEABLE. Отсутствие
обязательного approving review остаётся внешним gate, а не пройденной проверкой.

## Scope

Покрыты штатные update-profile/boot-profile CLI, source 1371 → target 1386,
отдельное checksum rejection и восстановление. FlipCTL кнопки и boot-media
selection остаются отдельной частью issue #34; issue автоматически не закрывается.
Standalone Nyquist VALIDATION.md и SECURITY.md audits не выполнялись;
дополнительная audit coverage не заявляется.

## Provenance после HIL

Последующие commits изменяют только GSD artifacts и документацию. Runtime,
framework/product tests и workflow byte-identical проверенному HIL SHA.
`status: human_needed` означает только обязательный внешний approving review;
непроверенного технического поведения в scoped requirements не осталось.
Фаза не объявляется завершённой в обход этого gate.
