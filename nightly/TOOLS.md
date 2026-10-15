# Tools prepared before the DUT lease

Run the builder on the Linux VM with Docker, outside the measurement window:

```sh
python3 nightly/build_tools.py \
  --kernel-revision d66a9f4f3efa5f14df5db733ef77f8abe68c371a \
  --kernel-archive kernel.tar \
  --output /path/to/new-tools-directory
```

`kernel.tar` must be a plain `git archive --format=tar COMMIT`; its embedded
commit ID is checked. Alternatively use `--kernel-source` with a Git repository,
or omit both source arguments to fetch the exact commit. Working-tree files are
never used. Extraction and compilation happen on the container's Linux filesystem.

The default builder is `python:3.13-slim-trixie`, resolved to an immutable digest,
with Debian packages from snapshot `20261001T000000Z`. The manifest records both
identities, all package versions/hashes, the compiler, source archive hash and
builder script hash. Pass the recorded digest as `--builder-image` and the same
`--debian-snapshot` to replay. The Docker phase has a 30-minute timeout and is
limited to four CPUs, 6 GiB RAM and 512 processes; it never executes a DUT test.

Output layout:

- `selftests/pidfd/pidfd_open_test`
- `selftests/membarrier/membarrier_test_single_thread`
- `selftests/membarrier/membarrier_test_multi_thread`
- `selftests/rseq/basic_test`
- `bin/{stress-ng,memtester,fio,iperf3}`: relocatable entrypoints
- `libexec/` and `lib/`: tool executables and their bundled AArch64 loader/libraries
- `packages/`: original arm64/all Debian packages; maintainer scripts are not run
- `manifest.json`, `SHA256SUMS`, `builder-packages.tsv`, `build.log`, `licenses/`

The four selftests are statically linked from the selected kernel, including
its exported UAPI headers. For `rseq/basic_test`, unmodified `basic_test.c` and
`rseq.c` are linked together instead of using the upstream shared-library rule.
All four are checked for AArch64 ELF and absence of dynamic linkage.

The current `peak-smoke` profile uses the same tools: CPU verification for 120 s;
VM verification for 45 s with two workers sharing 512 MiB, followed by a full
16 MiB memtester pass within the same 60 s budget; one complete 128 MiB fio CRC32C
write/read cycle capped at 60 s; and iperf3 for 60 s in each direction. A smaller
memory allocation is deliberate coverage, not a claim to test all RAM. A partial
memtester pass or fio verification never passes. Rebuild the kernel-matched tools
for each new kernel revision; this refresh is still a manual operator step.

Copy the complete bundle to an executable filesystem on the DUT. Verify it there
with `sha256sum -c SHA256SUMS`, and invoke runtime tools through `bin/`, preserving
the sibling `lib/` and `libexec/` directories. The wrappers use their own loader
and libraries; no package installation or target libc replacement is required.
The build validates direct/transitive ELF dependencies, but does not qualify
runtime behavior, optional `dlopen` modules, kernel support, or target permissions.
Check required tool versions and the selected workloads during setup before the
measurement timer; a build success is not a DUT test result. Use numeric DUT IPs
for iperf3 so this staged runtime does not depend on target NSS configuration.

Selftests report their own exit status/TAP; preserve it. In particular, a kselftest
SKIP is not a pass for an obligatory case. The runner, not this builder, supplies
per-process timeouts and invokes tools with the permissions each workload needs.
