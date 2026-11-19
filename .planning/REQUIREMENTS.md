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

## Traceability

| Requirement | Phase | Status |
| --- | --- | --- |
| REV-01 | 1 | Complete |
| REV-02 | 1 | Complete |
| REV-03 | 1 | Complete |
| REV-04 | 1 | Complete |
| REV-05 | 1 | Complete |
| REV-06 | 1 | Complete |
| REV-07 | 1 | Complete |
| REV-08 | 1 | Complete |
| REV-09 | 1 | Complete |
| REV-10 | 1 | Complete |

## Follow-up review

- [ ] **REV-11**: Validate passwd home.
- [ ] **REV-12**: Restore desktop despite deletion failures.
- [ ] **REV-13**: Drain remote writers before recovery.
- [ ] **REV-14**: Retry trusted direct recovery.
- [ ] **REV-15**: Keep bootstrap sentinel.
- [ ] **REV-16**: Verify release parent UUID.
- [ ] **REV-17**: Budget recorded cleanup work.

| REV-11 | 2 | Pending |
| REV-12 | 2 | Pending |
| REV-13 | 2 | Pending |
| REV-14 | 2 | Pending |
| REV-15 | 2 | Pending |
| REV-16 | 2 | Pending |
| REV-17 | 2 | Pending |

## Iteration 2

- [ ] **REV-18**: Pin clone host keys before handover.
- [ ] **REV-19**: Recover managed lease address safely.
- [ ] **REV-20**: Fence pending boot timers.
- [ ] **REV-21**: Observe orphan boot entries.
- [ ] **REV-22**: Bound manifest lookup.
- [ ] **REV-23**: Select independent missing rejection build.
- [ ] **REV-24**: Validate complete cleanup boot catalog.
- [ ] **REV-25**: Mark mutation only before writer enqueue.
- [ ] **REV-26**: Wait for baseline Wi-Fi reconnection.
