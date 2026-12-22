# Application, profile and update behavior

These cases exercise shipped product interfaces in an existing Linux fo-lab
lease. Select the cases for the runtime under test explicitly. Each case acquires
its own observations and temporary state; it neither consumes the result of a
previous case nor skips after another case fails. Missing software, equipment,
artifact selection or execution budget fails that case's prerequisite.

These core feature cases are mandatory in nightly qualification's
`functional-features` phase. They run after workload and reboot observations,
against the same selected candidate and lease. Before each new case, the guard
reads Linux build/kernel/profile and MCU identity again; an earlier successful
install is not used as proof of the current image. A mismatch fails the current
case rather than attributing a baseline observation to the candidate.

Full Nightly and Release Candidate also run the profile catalog, Desktop-Computer/Basic
boot and rollback, physical MediaBox HDMI playback and the two live user-update
cases. See [profile scenarios](linux-profile-tests.md),
[coverage boundaries](../reference/functional-coverage.md) and
[the complete execution plan](runs.md).

For a standalone feature attempt in Actions, select `suite=features` in
`test-linux.yml`. It calls the reusable `test-features.yml`, which also supports
manual dispatch, and selects applications, profiles, network links, the Wi-Fi
station transfer across an access point interruption and hidden Wi-Fi together.
`linux_update_build` supplies the newer rootfs build;
`linux_update_source_build` optionally supplies a real older source for that
target. The standalone feature run has a 4,800-second execution budget and a
120-minute job timeout for preparation and report finalization.
`network_links_json` supplies the reserved-peer topology. Peer keys and
known-host files must already be available at the declared paths in the job;
the workflow does not invent clients, credentials or device software. Empty
inputs leave the affected cases to report their own missing prerequisites while
unrelated cases continue. Native Allure/JUnit evidence is retained on failure.
For a focused lifecycle rerun, use `suite=features` and
`feature_scope=app-manager-lifecycle`. It selects only that scenario and reports
under its own `app-manager-lifecycle` scope; the default remains all feature cases.

The standalone feature workflow uses the Linux runtime already prepared by
fo-lab and requests Linux restoration at lease teardown. It neither installs a Slint/legacy backend
to make a case pass nor changes the selected OS profile. Runtime applicability
and equipment requirements below therefore still apply.

Nightly qualification obtains the update target from the selected candidate's
rootfs `BUILD_ID`, not from `linux_update_build` or the bundle build number.
Supply `linux_update_source_build` to the nightly workflow or its callers;
scheduled runs and empty inputs use repository variable
`FONE_LINUX_UPDATE_SOURCE_BUILD`. It is an override: without it the helper
chooses the source itself, as described under Profiles and Linux update. Supply
reserved peers through
`network_links_json` or `FONE_NETWORK_LINKS_JSON`. These are resource inputs, not
prior-test verdicts. Missing inputs fail only their affected cases.

## Runtime contracts

The Slint implementation provides desktop IPC, grayscale frame streaming and
the App Manager endpoints. MediaBox is not an endpoint of it: the image ships a
TV Media Box profile whose `kodi.service` starts Kodi at boot. Finding a feature
in a source tree does not establish that the selected image ships it.

| Capability | Product interface exercised | Observable result |
| --- | --- | --- |
| FlipCTL event loop | `/run/user/<service-uid>/flipctl.sock`, `ping` | The live panel event loop answers `ok flipctl`; its systemd service is active. |
| Remote display | HTTP `GET /stream` | A complete, nonuniform 256×144 grayscale frame arrives; heartbeats alone cannot pass. |
| App discovery and removal | `/apps.json`, `/apps/remove` | A unique script is discovered without execution; uninstall removes its file, state and cache and preserves an adjacent file. |
| Invalid app actions | `/apps/run`, `/apps/remove` | An unknown key is refused and the installed app inventory is preserved. |
| App installation and launch | `/apps/install`, `/apps/run`, `/input` | Hello World matches catalogue SHA-256/size, runs as the service user in its own working directory, exits via the Close soft key and is completely uninstalled. |
| MediaBox | `boot-profile` into a clone of TV Media Box, `kodi.service` | Kodi's real process survives startup observations, exits when the service stops and returns when it starts. An active unit alone cannot pass. |
| Profiles | `create-profile`, `create-snapshot`, `rename-profile`, `delete-profile`, `delete-snapshot` | Actual subvolume UUIDs/ancestry, read-only snapshot, restored content and cleanup agree with the operations. |
| Linux profile update | `update-profile --force`, `update-profile --rollback` | A newer rootfs origin replaces the old one, configuration survives, forced system changes are dropped and rollback restores the original root identity and data. |

Source contracts live in
[FlipCTL IPC](https://github.com/flipperdevices/flipctl-slint/blob/dev/crates/flipper-ui/src/ipc.rs),
[the Slint remote server](https://github.com/flipperdevices/flipctl-slint/blob/dev/crates/flipper-ui/src/remote/mod.rs),
[the app catalogue](https://github.com/flipperdevices/flipctl-apps/blob/dev/apps.toml),
and [the profile tools](https://github.com/flipperdevices/flipperos-btrfs-tools/tree/dev/scripts).
When those contracts change, update their adapter and assertions together.

## Slint FlipCTL and App Manager

The image must run `flipctl.service` with its Slint remote interface on localhost
port 8899, and have Python 3.11 or newer. The helper reads the actual service UID
and home/XDG directories from its live process rather than guessing a username.
It requires noninteractive sudo inside the lease.

The install/run/close/uninstall lifecycle launches the actual installed
`/usr/bin/flipctl --headless` binary as the service user in a separate session,
with a private home, XDG directories and localhost port. It needs headless app
hosting (including sway) enabled in that installed binary. Existing user apps
are preserved. The fixture uses the published `hello-aarch64.fap.AppImage`;
its catalogue entry must not install an additional runtime dependency.
The service UID must be non-root. Before executing FlipCTL, the fixture sets
and verifies Linux `no_new_privs`, then checks the executed process has no
permitted, effective or ambient capabilities. This blocks privileged startup
actions such as FlipCTL's live-profile backup reaper through `sudo`; changing
HOME alone would not isolate them. All descendants inherit the privilege barrier.
Hello uses the type-2 runtime's [extract-and-run mode](https://docs.appimage.org/user-guide/troubleshooting/fuse.html#extract-and-run-type-2-appimages)
with extraction under the private temporary directory. This scenario verifies
the real App Manager transaction and hosted app lifecycle; privileged system
actions and the normal FUSE mounting path need separate coverage.
The device needs access to its configured catalogue and artifact URLs.
The test reads the service's `FLIPCTL_APPS_URL` override when present and
compares installed bytes against that catalogue's own digest and size.
The catalogue entry and artifact must remain unchanged during the transaction.

Before sending Close, the lifecycle waits for Hello's own PID to have a mapped,
visible, keyboard-focused window in the private compositor on two consecutive
observations. A running process and the remote stream's cached panel/spinner
frame are insufficient: both can exist before an app can receive input. The
test sends Close once after readiness, then checks process exit and uninstall.
Failures retain the observed app PID/window and a bounded set of panel
input/render lifecycle messages before removing the private fixture.

```sh
python3 -m pytest tests/flipctl/test_apps.py \
  --system-timeout-seconds 1800 --system-output test-results/applications \
  --alluredir test-results/applications/allure-results -v
```

Failed discovery still removes the unique script fixture and any newly created
empty parents, preserving the ownership of existing directories. Interrupted
lifecycle execution stops the complete isolated panel session, including
downloader, compositor and app process groups, and verifies termination before
removing its private root and partial downloads. This matters because the
product's downloader can outlive an HTTP request timeout. A cleanup failure is
reported as failure. The installed service is observed by the separate IPC,
frame, discovery/removal and invalid-action tests; it is never replaced or
restarted to make the lifecycle fixture pass.

## TV Media Box

The lab installs the TV Media Box profile next to Desktop-Computer. The case clones it
from its golden stock, boots the clone with the shipped `boot-profile` command
and returns to the original root afterwards, exactly as the
[profile boot cases](linux-profile-tests.md) do; the installed profile itself is
never booted or changed. In the clone `kodi.service` starts Kodi under Cage once
`kodi-display-gate` sees a connected HDMI or DP display, so the DUT needs one.

```sh
python3 -m pytest tests/e2e/mediabox/test_lifecycle.py \
  --system-timeout-seconds 900 --system-output test-results/mediabox -v
```

The scenario watches the `kodi.bin` process for three consecutive seconds under
an active unit, stops the service, requires the process to be gone, then starts
the service and watches Kodi again. It does not establish decoded video, audible
HDMI output, display image quality, CEC key delivery or TV power behavior. Those
need separate media fixtures and an external display/audio/CEC oracle.

## Profiles and Linux update

These cases execute the installed product tools on the DUT with genuine product
rootfs artifacts. Each creates a private mount namespace and its own sparse
loop filesystem: 8 GiB for profile lifecycle and 16 GiB for Linux update. A
read-only golden stock belonging to the booted profile
is transferred using real `btrfs send`/`receive`, then used to create the test
profile. No placeholder kernel or initrd stands in for a product image. Boot
entries must resolve to nonempty kernel/initrd files within the owned filesystem.

The disposable filesystem is deliberate: the updater prunes unused golden
stocks on the filesystem it operates on. Running it against a temporary profile
on the live drive could therefore alter unrelated installed stock inventory.

The DUT needs at least 4 GiB free scratch storage for profile lifecycle and
20 GiB for Linux update, plus Btrfs, loop-device support, `unshare`, GNU `timeout`
and the shipped profile tools. The update allocation accounts for its larger
image, downloads outside that image and remaining physical free space. The
shipped updater also checks free space inside the loop filesystem relative to
the compressed streams it will receive; sparse capacity alone does not satisfy
that check or guarantee physical backing storage. Larger rootfs artifacts may
need more space or a larger fixture than these bounded sizes.
The runtime helper kills its command process groups before unmounting, detaches
the owned loop device and removes the image. It never recursively removes a
mount path whose unmount failed; such a failure remains visible for recovery.

Run long standalone scenarios separately with sufficient session time:

```sh
python3 -m pytest tests/linux/profiles/test_lifecycle.py::test_profile_create_snapshot_restore_delete \
  --system-timeout-seconds 1800 --system-output test-results/profiles -v

FO_TEST_LINUX_UPDATE_BUILD=TARGET_ROOTFS_BUILD \
FO_TEST_LINUX_UPDATE_SOURCE_BUILD=OLDER_ROOTFS_BUILD \
python3 -m pytest tests/linux/profiles/test_lifecycle.py::test_linux_profile_update_and_rollback \
  --system-timeout-seconds 2400 --system-output test-results/linux-update -v
```

Both profile update variants also accept `--user-update-source-build` and
`--user-update-target-build`; CLI options take precedence over the environment.
Qualification pins the target to the selected candidate and rejects a different
explicit target.

Replace the symbolic build values with actual numeric rootfs builds. The source
must be older than the target and publish the booted profile's kind and its
Basic dependency. When no source is supplied in a standalone run, the installed
stock can serve as the source only if the target is newer.

In qualification the running stock normally already matches the selected target.
The helper therefore uses the real product updater to bootstrap an older build
on the disposable filesystem: the requested one, or, when none is requested, the
newest build below the target that `update-profile --list --all` offers from the
target's own channel. Builds of other channels, such as pull requests, are never
chosen, and a list without the target or without an older build fails the case. It verifies the older root and its
read-only stock, creates a clean profile from that stock, then measures the
upgrade to the selected candidate build and rollback to the older root. No live
profile is downgraded, no source version is fabricated, and the original running
root and boot order stay unchanged. For explicit source builds, bootstrap uses
the [same pinned manifest](linux-profile-tests.md#user-update-and-invalid-package-recovery)
as the live update cases. The measured upgrade uses the default update directory.
Both transactions use the product's digest verification. The updated root must report the selected `BUILD_ID`
and descend from the actual target stock UUID; rollback must restore the old
`BUILD_ID`. It intentionally modifies one owned `/etc` file and one
owned `/usr/lib` file: the former must migrate, the latter must be discarded by
`--force`, and the old profile must be retained for rollback. The original
filesystem, running root and boot order are preserved.

These scenarios prove profile filesystem transactions and the Linux profile
update/rollback path. They do not boot the created/updated root, update U-Boot or
recovery firmware, exercise power-loss interruption, or establish that every
profile's services work. A full update acceptance scenario must additionally
boot the updated profile, rediscover its address through the leased console,
assert its build/kernel/root identity and services, and return to the original
profile with an independent recovery path.

## MCU update availability

The inspected installer bundle contract explicitly ignores the `mcu/` payload:
[installer bundle handling](https://github.com/flipperdevices/flipperos-installer/blob/dev/src/core/bundle.rs).
The inspected Linux product scripts expose MCU control, not an MCU firmware
update transaction. Existing `fo prepare`/SWD installation and MCU readback
checks establish lab programming, not a user updating MCU firmware from Linux
or the installer. Do not describe those checks as covering this requested path.
Add the functional case when an owning product updater exposes the real write,
reconnect/restart and version/readback contract.
