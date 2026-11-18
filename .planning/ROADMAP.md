# Roadmap: PR #47 review fixes

## Phases
- [x] **Phase 1: PR47 Copilot fixes** — preserve DUT state and make update/recovery assertions conclusive. (completed 2026-11-18)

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
