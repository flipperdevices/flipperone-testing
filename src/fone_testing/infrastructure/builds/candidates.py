#!/usr/bin/env python3
"""Resolve a coherent firmware bundle using metadata only; optionally download it.

The kernel release comes from the matching published linux-image package name,
never from a guessed version or from executing a downloaded artifact.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tempfile
import time
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse, urlsplit
from urllib.request import Request, urlopen


if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from fone_testing.platforms.linux.remote.profiles import Profile, profile_packs


BUILDBOT = "https://linux-images.flipp.dev/api/v2"
ARTIFACTS = "https://dl-linux-images.flipp.dev/"
BUNDLE_HOSTS = frozenset({
    "cdn-update.flipper.net.flipp.dev",
    "dl-linux-images.flipp.dev",
    "update.flipper.net.flipp.dev",
})
BUNDLE_ARCHIVE_SUFFIX = ".tar.zst"
MAX_ARTIFACT_BYTES = 8 * 1024**3
MAX_METADATA_BYTES = 16 * 1024**2
MAX_AGE_HOURS = 48
NIGHTLY = "nightly"
RELEASE_CANDIDATE = "release-candidate"
CHANNELS = (NIGHTLY, RELEASE_CANDIDATE)
PIN_POLICY = {
    "boot-menu": "dev", "btrfs-tools": "dev", "buildscripts": "dev",
    "flipctl": "dev", "installer": "dev", "installer-initramfs": "dev",
    "linux-bsp": "release-6.1", "linux-mainline": "flipper-devel",
    "mcu-firmware": "dev", "recovery": "dev", "rkbin": "master",
    "tee": "master", "tests": "dev", "tfa": "master", "u-boot": "rk3576",
}
SHA256 = re.compile(r"[0-9a-f]{64}")
REVISION = re.compile(r"[0-9a-f]{40}")


class ResolveError(ValueError):
    """Metadata is missing, incoherent, stale, or unsuitable for qualification."""


def require(condition, message):
    if not condition:
        raise ResolveError(message)


def one(values, description):
    values = list(values)
    require(len(values) == 1, f"Expected exactly one {description}; found {len(values)}")
    return values[0]


def valid_bundle_url(url, *, archive=False):
    if not isinstance(url, str):
        return False
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    return (parsed.scheme == "https" and parsed.netloc.lower() in BUNDLE_HOSTS
            and (not archive or parsed.path.endswith(BUNDLE_ARCHIVE_SUFFIX)))


def request(url):
    require(urlparse(url).scheme == "https", "Only HTTPS downloads are allowed")
    return urlopen(Request(url, headers={"User-Agent": "flipperone-system-tests/1", "Accept": "application/json, text/plain, */*"}), timeout=60)


class Client:
    def __init__(self):
        self.evidence = {}

    def text(self, url):
        for attempt in range(3):
            try:
                with request(url) as response:
                    raw = response.read(MAX_METADATA_BYTES + 1)
                break
            except HTTPError as exc:
                if exc.code not in (429, 500, 502, 503, 504) or attempt == 2:
                    raise
            except (URLError, TimeoutError, ConnectionError):
                if attempt == 2:
                    raise
            time.sleep(attempt + 1)
        require(len(raw) <= MAX_METADATA_BYTES, f"Metadata exceeds limit: {url}")
        self.evidence[url] = hashlib.sha256(raw).hexdigest()
        return raw.decode("utf-8")

    def json(self, url):
        return json.loads(self.text(url))


def properties(client, buildid):
    raw = one(client.json(f"{BUILDBOT}/builds/{buildid}/properties")["properties"], "property set")
    return {key: value[0] for key, value in raw.items()}


def successful_build(client, builderid, number):
    build = one(client.json(f"{BUILDBOT}/builders/{builderid}/builds/{number}")["builds"], "build")
    require(build["builderid"] == builderid and build["number"] == number, "Build identity mismatch")
    require(build.get("complete") is True and build.get("results") == 0, f"Build {builderid}/{number} is not successful")
    return build


def choose_build(client, number=None, *, channel=NIGHTLY):
    if number is not None:
        build = successful_build(client, 14, number)
        return build, properties(client, build["buildid"])
    query = f"{BUILDBOT}/builders/14/builds?limit=100&order=-number&property=bundle_channel"
    offset = 0
    while True:
        builds = client.json(f"{query}&offset={offset}")["builds"]
        for build in builds:
            if (build.get("complete") is True and build.get("results") == 0
                    and build.get("properties", {}).get("bundle_channel", [None])[0] == channel):
                return build, properties(client, build["buildid"])
        if len(builds) < 100 or channel == NIGHTLY:
            raise ResolveError(f"No successful {channel} bundle found")
        offset += len(builds)


def source_map(stamps):
    result = {}
    for source in stamps:
        name = source["codebase"]
        require(name not in result, f"Duplicate source: {name}")
        require(REVISION.fullmatch(source.get("revision", "")), f"Unpinned source: {name}")
        result[name] = source
    return result


def matching_sources(stamps, expected, required):
    sources = source_map(stamps)
    require(set(required) <= sources.keys(), "Missing upstream source revisions")
    for name, source in sources.items():
        require(name in expected and source["revision"] == expected[name]["revision"], f"Source revision mismatch: {name}")
    # Cached artifacts may have been built from another branch containing the
    # same commit. Revisions, not that historical branch label, establish identity.
    return sources


def file_map(files):
    result = {}
    for entry in files:
        path = entry["path"]
        require(path not in result and not PurePosixPath(path).is_absolute() and ".." not in PurePosixPath(path).parts,
                f"Invalid or duplicate artifact path: {path}")
        require(type(entry.get("size")) is int and entry["size"] > 0, f"Invalid artifact size: {path}")
        require(SHA256.fullmatch(entry.get("sha256", "")), f"Invalid artifact checksum: {path}")
        result[path] = entry
    return result


def mcu_publication_ref(ref):
    """Keep the original pin in provenance. Artifact keys always use short tags."""
    if ref == "dev":
        return ref
    tag = isinstance(ref, str) and re.fullmatch(r"(?:refs/tags/)?([0-9]+\.[0-9]+\.[0-9]+-rc[0-9]+)", ref)
    require(tag, "Unsupported MCU publication ref")
    return tag.group(1)


def validate_pins(pins, sources, channel):
    require(set(pins) == set(PIN_POLICY), "Bundle pin set changed")
    require(set(sources) == {*PIN_POLICY, "update-bundles"}, "Bundle source set does not match pin policy")
    require(sources["update-bundles"]["branch"] == channel, "Unexpected bundle definition branch")
    for name, branch in PIN_POLICY.items():
        pin = pins[name]
        if channel == NIGHTLY:
            require(pin == {"ref": branch}, f"Unexpected pin policy: {name}")
        else:
            require(isinstance(pin.get("ref"), str) and pin["ref"]
                    and pin.get("revision") == sources[name]["revision"], f"Invalid release pin: {name}")
        if name != "mcu-firmware":
            require(sources[name].get("branch") == pin["ref"], f"Unexpected source branch: {name}")

    # A tagged MCU can retain dev in the bundle stamp. The component must match the tag.
    ref = mcu_publication_ref(pins["mcu-firmware"]["ref"])
    branch = sources["mcu-firmware"].get("branch")
    require(branch == "dev" or mcu_publication_ref(branch) == ref, "Unexpected source branch: mcu-firmware")
    return ref


def validate_policy(props, manifest, channel):
    require(props.get("bundle_channel") == props.get("bundle_channel_id") == channel,
            f"Not a {channel} channel")
    definition = props["bundle_def"]
    require(definition.get("schema") == 1, "Unsupported bundle definition schema")
    require(manifest.get("schema") == 1, "Unsupported bundle manifest schema")
    sources = source_map(manifest["sourcestamps"])
    mcu_ref = validate_pins(definition["pins"], sources, channel)
    for name, source in sources.items():
        require(props["got_revision"].get(name) == source["revision"], f"Buildbot revision mismatch: {name}")
    return sources, mcu_ref


def kernel_release(files, revision):
    images = []
    for entry in files:
        match = re.fullmatch(r"linux-image-([A-Za-z0-9.+~\-]+)_[^/]+_arm64\.deb", entry["path"])
        if match and not match.group(1).endswith("-dbg"):
            images.append((match.group(1), entry))
    release, package = one(images, "AArch64 kernel image package")
    # The release is read verbatim from the Debian package name. This additional
    # assertion catches an artifact index pointing at a different source revision.
    suffix = re.search(r"-g([0-9a-f]{7,40})$", release)
    require(suffix is not None and revision.startswith(suffix.group(1)), "Kernel package release does not match source revision")
    return release, package


def validate_age(build, now, channel, max_age_hours):
    age = now - build["complete_at"]
    limit = MAX_AGE_HOURS if max_age_hours is None and channel == NIGHTLY else max_age_hours
    require(age >= -300, "Bundle completion is in the future")
    require(limit is None or age <= limit * 3600, f"Selected bundle is stale ({age / 3600:.1f} hours)")
    return limit


def resolve(client, build_number=None, *, now=None, max_age_hours=None, with_mcu=False, channel=NIGHTLY):
    require(channel in CHANNELS, f"Unsupported bundle channel: {channel}")
    build, props = choose_build(client, build_number, channel=channel)
    require(build["builderid"] == 14, "Unexpected bundle builder")
    now = time.time() if now is None else now
    age_limit = validate_age(build, now, channel, max_age_hours)
    require(props.get("bundle_channel") == channel, f"Not a {channel} channel")
    base = props["bundle_public_url"]
    require(valid_bundle_url(base), "Unexpected bundle publication URL")
    publication = urlsplit(base)
    directory = publication.path.rstrip("/") + "/"
    manifest_url = publication._replace(path=directory + "manifest.json").geturl()
    manifest = client.json(manifest_url)
    sources, mcu_ref = validate_policy(props, manifest, channel)
    bundle = manifest["bundle"]
    require(bundle["channel"] == channel and bundle["build"]["number"] == build["number"]
            and bundle["build"]["builder"] == "update-bundle", "Bundle build identity mismatch")
    require(bundle["version"] == props["bundle_version"], "Bundle version mismatch")
    require(bundle["definition"]["branch"] == channel
            and bundle["definition"]["revision"] == sources["update-bundles"]["revision"], "Bundle definition mismatch")
    fields = props["bundle_archive_file"].strip().split("\t")
    require(len(fields) == 4, "Malformed archive metadata")
    filename, size, _, digest = fields
    size = int(size)
    require(filename.endswith(BUNDLE_ARCHIVE_SUFFIX) and filename == bundle["archive"], "Archive name mismatch")
    require(0 < size <= MAX_ARTIFACT_BYTES and SHA256.fullmatch(digest), "Invalid archive size or SHA-256")
    checksums_url = publication._replace(path=directory + "SHA256SUMS").geturl()
    checksums = [line.split() for line in client.text(checksums_url).splitlines() if line.strip()]
    require(one((row for row in checksums if len(row) == 2 and row[1].lstrip("*") == filename), "archive checksum")[0] == digest,
            "Published archive checksum differs from Buildbot")
    files = file_map(manifest["files"])
    for item in manifest["items"]:
        matching_sources(item["sourcestamps"], sources, [])
    profile_item = one((item for item in manifest["items"] if item["name"] == "profile-packs"), "profile-packs item")
    require(profile_item["builder"] == "rootfs", "Unexpected profile builder")
    key = profile_item["artifact_key"]
    require(re.fullmatch(r"rootfs/[A-Za-z0-9=_-]+", key), "Unexpected rootfs artifact key")
    rootfs_url = ARTIFACTS + key + "/manifest.json"
    rootfs = client.json(rootfs_url)
    matching_sources(rootfs["sourcestamps"], sources, ["linux-mainline", "buildscripts", "tests", "linux-bsp", "btrfs-tools", "flipctl"])
    require(rootfs["build"]["builder"] == "rootfs", "Unexpected rootfs manifest builder")
    rootfs_number = rootfs["build"]["number"]
    successful_build(client, 11, rootfs_number)
    rootfs_files = file_map(rootfs["files"])
    profiles = profile_packs(rootfs_files, rootfs_number)
    require(profile_packs(files, rootfs_number, prefix="profile-packs/") == profiles,
            "Bundle and rootfs profile names differ")
    desktop = profiles[Profile.DESKTOP]
    for role, profile in profiles.items():
        suffix = "stock_pack" if role is Profile.BASE else "stock_inc_pack"
        name = f"{profile}_{rootfs_number}_{suffix}.zst"
        actual = files.get("profile-packs/" + name)
        expected = rootfs_files.get(name)
        require(actual is not None and expected is not None
                and all(actual[field] == expected[field] for field in ("sha256", "size")), f"Missing or incoherent {profile} profile pack")
    revision = sources["linux-mainline"]["revision"]
    scripts = sources["buildscripts"]["revision"]
    kernel_url = ARTIFACTS + f"linux-mainline/linux={revision}__scripts={scripts}/manifest.json"
    kernel = client.json(kernel_url)
    matching_sources(kernel["sourcestamps"], sources, ["linux-mainline", "buildscripts"])
    require(kernel["build"]["builder"] == "linux-mainline", "Unexpected kernel manifest builder")
    successful_build(client, 8, kernel["build"]["number"])
    kernel_files = file_map(kernel["files"])
    release, package = kernel_release(kernel_files.values(), revision)
    candidate = {"schema": 1, "hardware": "flipper-one", "linux": {
        "format": "bundle-tar-zst", "sha256": digest, "data_policy": "reset",
        "expect": {"BUILD_ID": str(rootfs_number), "kernel": release, "profile": desktop},
        "profiles": list(profiles.values()),
    }}
    archive_url = publication._replace(path=directory + quote(filename, safe="")).geturl()
    provenance = {
        "schema": 1, "resolved_at": datetime.fromtimestamp(now, timezone.utc).isoformat(),
        "max_age_hours": age_limit, "build": build, "bundle": bundle,
        "archive": {"url": archive_url, "sha256": digest, "size_bytes": size, "filename": "bundle.tar.zst", "verified_local": False},
        "manifest_url": manifest_url, "checksums_url": checksums_url,
        "sourcestamps": manifest["sourcestamps"], "pins": props["bundle_def"]["pins"],
        "rootfs": {"build_id": str(rootfs_number), "profile": desktop, "profiles": list(profiles.values()),
                   "manifest_url": rootfs_url, "build": rootfs["build"], "sourcestamps": rootfs["sourcestamps"]},
        "kernel": {"release": release, "revision": revision, "buildscripts_revision": scripts,
                   "manifest_url": kernel_url, "build": kernel["build"], "package": package, "sourcestamps": kernel["sourcestamps"]},
        "metadata_sha256": dict(client.evidence),
    }
    if with_mcu:
        from fone_testing.infrastructure.builds.mcu import resolve_metadata, validate_metadata
        provenance['mcu'] = resolve_metadata(client, manifest, sources, mcu_ref)
        validate_metadata(provenance['mcu'], sources['mcu-firmware']['revision'], mcu_ref)
        provenance['metadata_sha256'] = dict(client.evidence)
    return candidate, provenance


def file_sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(4 * 1024**2), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_archive(archive, output, *, open_url=request):
    """Keep/reuse only a complete verified archive; partial downloads restart."""
    size, digest = archive["size_bytes"], archive["sha256"]
    require(type(size) is int and 0 < size <= MAX_ARTIFACT_BYTES and SHA256.fullmatch(digest), "Invalid archive download constraints")
    target = Path(output) / "bundle.tar.zst"
    require(not target.is_symlink(), "Refusing symlink bundle cache")
    if target.is_file() and target.stat().st_size == size and file_sha256(target) == digest:
        return target
    temporary = None
    try:
        with open_url(archive["url"]) as response, tempfile.NamedTemporaryFile(dir=output, prefix=".bundle-", suffix=".part", delete=False) as stream:
            temporary = Path(stream.name)
            length = response.headers.get("Content-Length")
            require(length is None or int(length) == size, "Download Content-Length mismatch")
            actual = hashlib.sha256()
            total = 0
            while chunk := response.read(4 * 1024**2):
                total += len(chunk)
                require(total <= size, "Archive download exceeds its declared size")
                actual.update(chunk)
                stream.write(chunk)
            require(total == size and actual.hexdigest() == digest, "Archive download size/SHA-256 mismatch")
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return target


def write_json(path, data):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, prefix=".resolve-", delete=False) as stream:
        temporary = Path(stream.name)
        json.dump(data, stream, indent=2, sort_keys=True)
        stream.write("\n")
    temporary.replace(path)


def load_selection(directory, *, now=None, max_age_hours=None, channel=NIGHTLY):
    """Consume this run's prepared selection without querying for a newer build."""
    require(channel in CHANNELS, f"Unsupported bundle channel: {channel}")
    documents = []
    for name in ("candidate.json", "provenance.json"):
        path = Path(directory) / name
        require(not path.is_symlink() and path.is_file()
                and path.stat().st_size <= MAX_METADATA_BYTES, f"Invalid prepared {name}")
        documents.append(json.loads(path.read_text()))
    candidate, provenance = documents
    require(provenance.get("schema") == 1, "Unsupported prepared selection schema")
    build, bundle, archive = (provenance[key] for key in ("build", "bundle", "archive"))
    require(build["builderid"] == 14 and build["complete"] is True and build["results"] == 0,
            "Prepared build is not a successful update bundle")
    require(type(build["number"]) is int and bundle["channel"] == channel
            and bundle["build"]["builder"] == "update-bundle"
            and bundle["build"]["number"] == build["number"],
            "Prepared bundle identity mismatch")
    now = time.time() if now is None else now
    validate_age(build, now, channel, max_age_hours)
    sources = source_map(provenance["sourcestamps"])
    mcu_ref = validate_pins(provenance["pins"], sources, channel)
    kernel, rootfs = provenance["kernel"], provenance["rootfs"]
    matching_sources(kernel["sourcestamps"], sources, ["linux-mainline", "buildscripts"])
    matching_sources(rootfs["sourcestamps"], sources,
                     ["linux-mainline", "buildscripts", "tests", "linux-bsp", "btrfs-tools", "flipctl"])
    require(bundle["definition"]["branch"] == channel
            and bundle["definition"]["revision"] == sources["update-bundles"]["revision"],
            "Prepared bundle definition mismatch")
    require(kernel["revision"] == sources["linux-mainline"]["revision"]
            and kernel["buildscripts_revision"] == sources["buildscripts"]["revision"],
            "Prepared kernel revision mismatch")
    release, _ = kernel_release([kernel["package"]], kernel["revision"])
    # Older saved selections recorded just the boot profile in rootfs metadata.
    names = rootfs.get("profiles", candidate.get("linux", {}).get("profiles", []))
    profiles = {role: role.resolve(names) for role in Profile}
    desktop = profiles[Profile.DESKTOP]
    require(release == kernel["release"] and rootfs["profile"] == desktop
            and rootfs["build_id"] == str(rootfs["build"]["number"]),
            "Prepared kernel/rootfs identity mismatch")
    require(valid_bundle_url(archive["url"], archive=True)
            and archive["filename"] == "bundle.tar.zst", "Invalid prepared archive URL/name")
    require(type(archive["size_bytes"]) is int and 0 < archive["size_bytes"] <= MAX_ARTIFACT_BYTES
            and SHA256.fullmatch(archive["sha256"]), "Invalid prepared archive size/SHA-256")
    expected = {"schema": 1, "hardware": "flipper-one", "linux": {
        "format": "bundle-tar-zst", "sha256": archive["sha256"], "data_policy": "reset",
        "expect": {"BUILD_ID": rootfs["build_id"], "kernel": release, "profile": desktop},
        "profiles": list(profiles.values()),
    }}
    if 'mcu' in provenance:
        from fone_testing.infrastructure.builds.mcu import candidate_spec, validate_metadata
        validate_metadata(provenance['mcu'], sources['mcu-firmware']['revision'], mcu_ref)
        if 'image' in provenance['mcu']:
            expected['mcu'] = candidate_spec(provenance['mcu'])
            provenance['mcu']['image']['verified_local'] = False
    require(candidate == expected, "Prepared candidate does not match its provenance")
    # A different job's download flag is never evidence of a local archive.
    archive["verified_local"] = False
    return candidate, provenance


def write_selection_summary(path, provenance, *, mcu_only):
    bundle = provenance['bundle']
    lines = ['### Selected firmware',
             f"- Bundle: `{bundle['version']}` (`{bundle['channel']}`, build `{provenance['build']['number']}`)"]
    if not mcu_only:
        lines += [f"- Linux rootfs build: `{provenance['rootfs']['build_id']}`",
                  f"- Linux kernel: `{provenance['kernel']['release']}`"]
    if 'mcu' in provenance:
        mcu = provenance['mcu']
        lines += [f"- MCU build: `{mcu['build']['number']}`",
                  f"- MCU revision: `{mcu['revision']}` (target `{mcu['target']}`)"]
    with Path(path).open('a', encoding='utf-8') as stream:
        stream.write('\n'.join(lines) + '\n\n')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--build-number", type=int)
    selection.add_argument("--from-selection", type=Path,
                           help="Use candidate/provenance from the preparation job; never reselect latest")
    parser.add_argument("--channel", choices=CHANNELS, default=NIGHTLY)
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--with-mcu", action="store_true", help="Include the MCU image pinned by the bundle")
    parser.add_argument("--mcu-only", action="store_true", help="Download only the MCU from the selected bundle")
    parser.add_argument("--github-summary", type=Path, help="Append the selected firmware versions to this job summary")
    parser.add_argument("--max-age-hours", type=float, help="Maximum bundle age; defaults to 48 hours for nightly")
    args = parser.parse_args(argv)
    if args.mcu_only and not args.download:
        parser.error("--mcu-only requires --download")
    with_mcu = args.with_mcu or args.mcu_only
    try:
        require(args.max_age_hours is None or 0 < args.max_age_hours <= 168,
                "Maximum age must be between 0 and 168 hours")
        if args.from_selection:
            candidate, provenance = load_selection(args.from_selection, max_age_hours=args.max_age_hours,
                                                   channel=args.channel)
        else:
            candidate, provenance = resolve(Client(), args.build_number, max_age_hours=args.max_age_hours,
                                            with_mcu=with_mcu, channel=args.channel)
        require(not with_mcu or 'mcu' in provenance, 'Prepared selection has no MCU firmware')
        args.output.mkdir(parents=True, exist_ok=True)
        if args.mcu_only:
            candidate = {key: candidate[key] for key in ('schema', 'hardware')}
            (args.output / 'candidate.json').unlink(missing_ok=True)
        else:
            write_json(args.output / "candidate.json", candidate)
        write_json(args.output / "provenance.json", provenance)
        if args.github_summary:
            write_selection_summary(args.github_summary, provenance, mcu_only=args.mcu_only)
        if args.download:
            if not args.mcu_only:
                download_archive(provenance["archive"], args.output)
                provenance["archive"]["verified_local"] = True
            if 'mcu' in provenance:
                from fone_testing.infrastructure.builds.mcu import download_image
                candidate['mcu'] = download_image(provenance['mcu'], args.output, open_url=request)
                write_json(args.output / 'candidate.json', candidate)
            write_json(args.output / "provenance.json", provenance)
        result = {"candidate": str(args.output / "candidate.json"), "build_number": provenance["build"]["number"]}
        if args.mcu_only:
            result.update(mcu=provenance['mcu']['image'], expect=candidate['mcu']['expect'])
        else:
            result.update(archive=provenance["archive"], expect=candidate["linux"]["expect"])
        print(json.dumps(result, indent=2))
        return 0
    except (ResolveError, KeyError, TypeError, ValueError, OSError, HTTPError, URLError) as exc:
        print(f"{args.channel} bundle resolution failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
