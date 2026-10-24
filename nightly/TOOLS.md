# Tools prepared by the job

Job environments belong to [fo-lab](https://github.com/flipperdevices/flipperone-github-runner/blob/dev/docs/job-images.md).
`fo-test:runtime` provides Python, labgrid, the lease client, SSH and fo-lab's
standalone offline tools. `fo-test:builder` adds a general AArch64 toolchain
and the prepared ARM64 workload runtime with all shared libraries.
This repository has no job Dockerfiles. Tests, Python dependencies, Allure and
this preparation script come from the checked-out test revision.

The combined nightly uses one builder job and one real FO lease for selection,
preparation, download, qualification and final Allure publication. Scheduling
remains disabled. The job selects one successful coherent Linux + MCU bundle,
then builds its selected kselftests without root, Docker, dependency downloads
or system package installation:

```sh
python3 nightly/build_tools.py --in-job --kernel-revision KERNEL_SHA \
  --output "$RUNNER_TEMP/nightly-tools" --timeout 1500
```

Preparation validates `/opt/fo-lab/toolchain.json` against the selected Debian
snapshot, compiler and installed package-list SHA-256. It also checks the exact
workload manifest/checksum-list hashes recorded by the image and every runtime
file hash. Missing or incompatible image dependencies fail before source download;
there is no fallback package download or installation.

Only the selected kernel sources are fetched during this step. All four selftests
are rebuilt in CI with that commit's UAPI headers. The ready workload runtime in
`/opt/fo-lab/workloads` is copied from the image into the verified job bundle.
Its stress-ng, memtester, fio, iperf3, ARM64 libraries and loader are prepared once
when fo-lab builds the common builder image, from signed Debian snapshot packages.
No selected kernel sources, compiled kselftests or test script is baked into the image.

The complete tools bundle records the source archive, compiler, generic toolchain
metadata, preparation script, Debian snapshot, package versions and package/file
hashes. It is verified before atomic publication into the job's output directory.
The selected firmware is downloaded from saved selection metadata, and its kernel
identity must match the new selftests before installation. A preparation failure
stops qualification and is still reported by the final Allure action.

For local preparation on a Linux Docker host, provision the same shared builder
through fo-lab, then run as an unprivileged user:

```sh
python3 nightly/build_tools.py --kernel-revision KERNEL_SHA \
  --kernel-archive kernel.tar --output /path/to/new-tools-directory
```

The host command resolves the installed builder to its immutable image ID and
runs the checked-out script with the caller's UID, bounded CPU/memory/PID limits
and no hardware resources. `kernel.tar` must be a plain
`git archive --format=tar COMMIT`; its embedded commit ID is checked. Alternatively
use `--kernel-source` with a Git repository, or omit both source arguments to
fetch the exact commit. Working-tree files are never used.

`--runtime-bundle PATH` can explicitly select the same verified image workload
runtime. Its manifest and checksum-list hashes must still match the toolchain
metadata. The compact `--pack-prepared` / `--assemble-prepared` commands transfer
only compiled selftests and provenance; assembly requires the identical runtime.

Output layout:

- `selftests/pidfd/pidfd_open_test`
- `selftests/membarrier/membarrier_test_single_thread`
- `selftests/membarrier/membarrier_test_multi_thread`
- `selftests/rseq/basic_test`
- `bin/{stress-ng,memtester,fio,iperf3}`: relocatable entrypoints
- `libexec/` and `lib/`: tool executables and bundled AArch64 loader/libraries
- `packages/`: original arm64/all Debian packages
- `manifest.json`, `SHA256SUMS`, `builder-packages.tsv`, `toolchain-provenance.json`, `licenses/`

Selftests are statically linked. For `rseq/basic_test`, unmodified `basic_test.c`
and `rseq.c` are linked together instead of using the upstream shared-library
rule. All four are checked for AArch64 ELF and absence of dynamic linkage.
Workload wrappers use the staged loader/libraries rather than replacing target
libc. The build checks ELF architecture, direct/transitive library dependencies
and executable modes; runtime behavior is qualified on the DUT.

The workload budgets remain CPU verification for 120 seconds, VM verification
for 45 seconds with two workers sharing 512 MiB followed by a full 16 MiB
memtester pass within a total 60-second budget, one complete 128 MiB fio CRC32C
write/read cycle capped at 60 seconds, and iperf3 for 60 seconds per direction.
Partial memtester/fio runs and mandatory kselftest SKIPs cannot pass.

The MCU converter remains owned by fo-lab. Its offline archive is included in the
shared runtime as `/opt/fo-lab-tools.pyz`; `FO_LAB_TOOLS` can point to a separately
packaged reviewed archive for local offline checks. Selection records the archive
SHA-256 and conversion policy, and conversion requires the same archive.
