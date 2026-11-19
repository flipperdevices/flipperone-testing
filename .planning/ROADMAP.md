# Roadmap: PR #47 review fixes

## Phases
- [x] **Phase 1: PR47 Copilot fixes** — preserve DUT state and make update/recovery assertions conclusive. (completed 2026-11-18)
- [ ] **Phase 2: PR47 recovery hardening**

## Phase Details
### Phase 1: PR47 Copilot fixes
**Goal**: Correct all ten verified findings and validate the exact updated PR head.
**Depends on**: Nothing
**Requirements**: [REV-01, REV-02, REV-03, REV-04, REV-05, REV-06, REV-07, REV-08, REV-09, REV-10]
**Success Criteria**:
1. Pre-existing stocks and shared KDE configuration survive all supported paths, including probe failures.
2. Runtime settings, real saved connection, target-stock kernel and fresh kernel boot are required for passing.
3. Focused regressions and the full framework pass; the two cases pass on fone-lab.
4. PR records new-head results and fo-lab returns the DUT to verified READY/free baseline.
**Plans**: 1/1 plans complete

Plans:
- [x] 01-01: Correct the verified transaction and acceptance findings, then verify locally and on hardware.

## Progress
| Phase | Plans Complete | Status | Completed |
| --- | --- | --- | --- |
| 1. PR47 Copilot fixes | 1/1 | Complete    | 2026-11-18 |

### Phase 2: PR47 recovery hardening

**Goal:** Correct sixteen follow-up findings, prove safe recovery and update PR #47 for a conditional normal merge.
**Requirements**: [REV-11, REV-12, REV-13, REV-14, REV-15, REV-16, REV-17, REV-18, REV-19, REV-20, REV-21, REV-22, REV-23, REV-24, REV-25, REV-26]
**Depends on:** Phase 1
**Success Criteria:**
1. Shared home is restored despite deletion failures; sentinel/journal and exact complete boot catalog survive failure paths.
2. Writers and delayed boot timers are fenced/drained before recovery, and every handover uses previously authenticated public host keys.
3. Source ancestry, bounded catalog lookup, independent rejection builds and bounded Wi-Fi reconnection have semantic regressions.
4. Full framework and both hardware cases pass on the final runtime; fo-lab returns READY/free. Fresh external review has no actionable remarks; normal merge gates are honored.
**Plans:** 1 plan

Plans:
- [ ] 02-01: Harden recovery across both review iterations, verify, and merge conditionally.
