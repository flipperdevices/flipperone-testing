# Workload Tool Preparation

Job images belong to
[fo-lab](https://github.com/flipperdevices/flipperone-github-runner/blob/dev/docs/job-images.md).
`fo-test:runtime` provides Python, labgrid, the lease client, SSH and fo-lab's
offline tools. `fo-test:builder` adds an AArch64 toolchain and an ARM64 workload
runtime with its shared libraries. Tests, Python dependencies, Allure and the
preparation code come from this repository's checked-out revision.

## CI build

Qualification selects a successful Linux + MCU bundle, builds tools for its
kernel revision, then downloads the saved selection. These steps run in one
builder job and share its lease.

```sh
python3 tools/build_workloads.py --in-job --kernel-revision KERNEL_SHA \
  --output "$RUNNER_TEMP/nightly-tools" --timeout 1500
```

Preparation validates `/opt/fo-lab/toolchain.json`: Debian snapshot, compiler,
installed package-list SHA-256, workload manifest/checksum-list hashes and every
runtime file hash. Missing or incompatible dependencies stop preparation before
source download. Package installation belongs to the image build.
The snapshot defaults to the one pinned in that image's metadata. An explicit
`--debian-snapshot` must match both the toolchain and its workload runtime.

The step fetches only the selected kernel sources and rebuilds the selftests
selected by the [builder](../../src/fone_testing/infrastructure/builds/workloads.py)
with that commit's UAPI headers. It copies stress-ng, memtester, fio, iperf3 and
their ARM64 loader/libraries from `/opt/fo-lab/workloads`. fo-lab prepares this
runtime from signed Debian snapshot packages when it builds the builder image.
Selected kernel sources, compiled selftests and test scripts come from the job.

The bundle records the source archive, compiler, toolchain metadata, preparation
script, Debian snapshot, package versions and package/file hashes. Verification
precedes atomic publication to the output directory. The tools' recorded kernel
revision must match the selected candidate's kernel source revision. A tool-build
failure is reported by the mandatory bundle-preflight item. That verdict does
not gate other cases: installation revalidates the actual bundle, and each load
operation requires a successful on-device baseline and its own runtime checks.
Missing tools or baseline fail the affected operations; final reporting still runs.

## Local build

On a Linux Docker host, provision the shared builder through fo-lab and run as an
unprivileged user:

```sh
python3 tools/build_workloads.py --kernel-revision KERNEL_SHA \
  --kernel-archive kernel.tar --output /path/to/new-tools-directory
```

The host command resolves the builder to its immutable image ID and runs the
checked-out script with the caller's UID and bounded CPU, memory and PID limits.
It requests no hardware resources.

`kernel.tar` must be a plain `git archive --format=tar COMMIT`; the embedded
commit ID is checked. Use `--kernel-source` for a Git repository, or omit both
source arguments to fetch the exact commit. The build uses committed sources.
Pass `--output` explicitly. Qualification looks for tools in `workload-tools/`
unless `--tools-dir` selects another directory.

`--runtime-bundle PATH` selects an explicit runtime whose manifest and checksum
hashes must match the toolchain metadata. `--pack-prepared` and
`--assemble-prepared` transfer compiled selftests and provenance; assembly
requires the identical runtime.

Kernel cases and optional static C build recipes are selected in
[`tests/linux/compute/selftests.json`](../../tests/linux/compute/selftests.json).
`tools/build_workloads.py` passes this file explicitly with `--selftest-spec`;
the Docker handoff copies it alongside the standalone builder. Product tests
verify that the produced manifest matches their selection. The standalone DUT
runner obtains its allowed binaries and aggregate completion set from that
manifest, and reporting accepts bounded selftest log names without importing
the product catalogue.

## Bundle layout and validation

```text
selftests/
bin/
libexec/
lib/
packages/
manifest.json
SHA256SUMS
builder-packages.tsv
toolchain-provenance.json
licenses/
```

Use `manifest.json` and `SHA256SUMS` for the bundle file inventory and hashes.
Selftests are statically linked AArch64 ELF files. Workload entry points use the
staged loader and libraries, preserving the target's libc. Build validation
checks architecture, direct/transitive dependencies, executable modes and file
hashes. Product tests verify runtime behavior under the
[workload profile](runs.md#workload-profile).

## Runtime workload settings

`tests/linux/workloads/workload_parameters.py` declares the selected CPU, RAM, UFS and
Ethernet workload settings. The product tests use these settings, and workload
preparation uploads this module beside `workload_agent.py`. Both files use only
the standard library. The run summary receives the same declaration; metric
export compares it with executed tool arguments before publishing measurements.

## MCU converter

fo-lab supplies `/opt/fo-lab-tools.pyz`, containing the offline MCU converter.
`FONE_LAB_TOOLS` can select a separately packaged archive for local checks.
Candidate selection records its SHA-256 and conversion policy; conversion
requires the same archive. See [MCU firmware and runtime checks](mcu.md).
