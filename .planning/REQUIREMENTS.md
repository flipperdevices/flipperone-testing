# Requirements: PR #47 review fixes

- [x] **REV-01**: Preserve every pre-existing stock through bootstrap, update and rejection calls.
- [x] **REV-02**: Reject unsupported Windows password/PuTTY transport before DUT mutation.
- [x] **REV-03**: Start remote writers only with their full agent, shutdown and SSH allowances.
- [x] **REV-04**: Seed a real saved NetworkManager connection and verify it after the boot.
- [x] **REV-05**: Resolve pinned artifact channels beyond recency cutoffs and independently of mtime order.
- [x] **REV-06**: Journal the actual rejection build before invoking the updater and clean its additions after exceptions.
- [x] **REV-07**: Keep cleanup time available until uploaded probes are removed.
- [x] **REV-08**: Seed non-default SingleClick=true and restore original shared KDE configuration bytes and metadata.
- [x] **REV-09**: Request a non-pivot kernel boot before requiring a changed boot ID.
- [x] **REV-10**: Validate the booted kernel against the independently identified read-only target stock.
- [x] **REV-11**: Validate passwd home.
- [x] **REV-12**: Restore desktop despite deletion failures.
- [x] **REV-13**: Drain remote writers before recovery.
- [x] **REV-14**: Retry trusted direct recovery.
- [x] **REV-15**: Keep bootstrap sentinel.
- [x] **REV-16**: Verify release parent UUID.
- [x] **REV-17**: Budget recorded cleanup work.
- [x] **REV-18**: Pin clone host keys before handover.
- [x] **REV-19**: Recover managed lease address safely.
- [x] **REV-20**: Fence pending boot timers.
- [x] **REV-21**: Observe orphan boot entries.
- [x] **REV-22**: Bound manifest lookup.
- [x] **REV-23**: Select independent missing rejection build.
- [x] **REV-24**: Validate complete cleanup boot catalog.
- [x] **REV-25**: Mark mutation only before writer enqueue.
- [x] **REV-26**: Wait for baseline Wi-Fi reconnection.
- [x] **REV-27**: Drain named units despite stale boot receipt.
- [x] **REV-28**: Unwind SIGTERM into bounded cleanup.
- [x] **REV-29**: Quarantine controller after unconfirmed writer shutdown.
- [x] **REV-30**: Validate exact seeded configuration before baseline.
- [x] **REV-31**: Restore shared home independently of planning.
- [x] **REV-32**: Pin original host keys independently of address.
- [x] **REV-33**: Drain managed units without stale SSH addresses.
- [x] **REV-34**: Retain pinned keys through final probe removal.

## Traceability

| Requirement | Phase | Technical verification |
| --- | --- | --- |
| REV-01 | 1 | Verified |
| REV-02 | 1 | Verified |
| REV-03 | 1 | Verified |
| REV-04 | 1 | Verified |
| REV-05 | 1 | Verified |
| REV-06 | 1 | Verified |
| REV-07 | 1 | Verified |
| REV-08 | 1 | Verified |
| REV-09 | 1 | Verified |
| REV-10 | 1 | Verified |
| REV-11 | 2 | Verified |
| REV-12 | 2 | Verified |
| REV-13 | 2 | Verified |
| REV-14 | 2 | Verified |
| REV-15 | 2 | Verified |
| REV-16 | 2 | Verified |
| REV-17 | 2 | Verified |
| REV-18 | 2 | Verified |
| REV-19 | 2 | Verified |
| REV-20 | 2 | Verified |
| REV-21 | 2 | Verified |
| REV-22 | 2 | Verified |
| REV-23 | 2 | Verified |
| REV-24 | 2 | Verified |
| REV-25 | 2 | Verified |
| REV-26 | 2 | Verified |
| REV-27 | 2 | Verified |
| REV-28 | 2 | Verified |
| REV-29 | 2 | Verified |
| REV-30 | 2 | Verified |
| REV-31 | 2 | Verified |
| REV-32 | 2 | Verified |
| REV-33 | 2 | Verified |
| REV-34 | 2 | Verified |

All 34 requirements verified. Phase 2 remains awaiting the required external
approving review for merge; technical verification does not replace that gate.
