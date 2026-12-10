"""Resolver tests use metadata fixtures and in-memory archives, never a DUT."""

import copy
import hashlib
import importlib.util
import io
import json
from pathlib import Path

import pytest


SPEC = importlib.util.spec_from_file_location("nightly_resolve", Path(__file__).parents[3] / "src/fone_testing/domains/firmware" / "candidates.py")
resolver = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(resolver)
NOW = 1_800_000_000
BUILD_LIST = f"{resolver.BUILDBOT}/builders/14/builds?limit=100&order=-number&property=bundle_channel"


class FakeClient:
    def __init__(self, documents):
        self.documents = documents
        self.evidence = {}

    def text(self, url):
        result = self.documents[url]
        text = result if isinstance(result, str) else json.dumps(result)
        self.evidence[url] = hashlib.sha256(text.encode()).hexdigest()
        return text

    def json(self, url):
        return json.loads(self.text(url))


@pytest.fixture
def publication_root():
    return "https://update.flipper.net.flipp.dev/bundles"


@pytest.fixture
def fixture(publication_root):
    branches = {**resolver.PIN_POLICY, "update-bundles": "nightly"}
    sources = [{"codebase": name, "branch": branch, "revision": hashlib.sha1(name.encode()).hexdigest()}
               for name, branch in branches.items()]
    source = {value["codebase"]: value for value in sources}
    release = "7.3.0-rc7-g" + source["linux-mainline"]["revision"][:12]
    digest = "b" * 64
    build = {"builderid": 14, "buildid": 8088, "number": 97, "complete": True, "results": 0, "complete_at": NOW - 3600}
    base = f"{publication_root}/nightly/test-97/"
    archive = "flipperone-update-test-nightly-97.tar.zst"
    bundle = {"channel": "nightly", "version": "test", "archive": archive,
              "build": {"builder": "update-bundle", "number": 97, "timestamp": NOW - 3600,
                        "url": "https://linux-images.flipp.dev/#/builders/14/builds/97"},
              "definition": {"branch": "nightly", "revision": source["update-bundles"]["revision"],
                             "path": "bundle.yaml", "repository": "https://github.com/flipperdevices/flipperone-update-bundles"}}
    profiles = [{"path": name, "size": 123, "sha256": digest}
                for name in ("Minimal_1228_stock_pack.zst", "Desktop_1228_stock_inc_pack.zst",
                             "Router_1228_stock_inc_pack.zst", "TV-Media-Box_1228_stock_inc_pack.zst")]
    rootfs_sources = [source[name] for name in ("linux-mainline", "buildscripts", "tests", "linux-bsp", "btrfs-tools", "flipctl")]
    item = {"name": "profile-packs", "builder": "rootfs", "artifact_key": "rootfs/tests=pinned", "sourcestamps": rootfs_sources}
    manifest = {"schema": 1, "bundle": bundle, "sourcestamps": sources, "items": [item],
                "files": [{**value, "path": "profile-packs/" + value["path"]} for value in profiles]}
    props = {"bundle_channel": "nightly", "bundle_channel_id": "nightly", "bundle_public_url": base,
             "bundle_version": "test", "bundle_archive_file": f"{archive}\t123\t{NOW}\t{digest}",
             "bundle_def": {"schema": 1, "pins": {name: {"ref": branch} for name, branch in resolver.PIN_POLICY.items()}},
             "got_revision": {value["codebase"]: value["revision"] for value in sources}}
    rootfs = {"build": {"builder": "rootfs", "number": 1228}, "sourcestamps": rootfs_sources, "files": profiles}
    kernel = {"build": {"builder": "linux-mainline", "number": 1376}, "sourcestamps": [source["linux-mainline"], source["buildscripts"]],
              "files": [{"path": f"linux-image-{release}_7.3.0-1_arm64.deb", "size": 456, "sha256": digest}]}
    kernel_url = resolver.ARTIFACTS + f"linux-mainline/linux={source['linux-mainline']['revision']}__scripts={source['buildscripts']['revision']}/manifest.json"
    documents = {
        BUILD_LIST + "&offset=0": {"builds": [{**build, "properties": {"bundle_channel": ["nightly", "fixture"]}}]},
        f"{resolver.BUILDBOT}/builders/14/builds/97": {"builds": [build]},
        f"{resolver.BUILDBOT}/builds/8088/properties": {"properties": [{key: [value, "fixture"] for key, value in props.items()}]},
        base + "manifest.json": manifest, base + "SHA256SUMS": f"{digest}  {archive}\n",
        resolver.ARTIFACTS + "rootfs/tests=pinned/manifest.json": rootfs, kernel_url: kernel,
        f"{resolver.BUILDBOT}/builders/11/builds/1228": {"builds": [{**build, "builderid": 11, "number": 1228}]},
        f"{resolver.BUILDBOT}/builders/8/builds/1376": {"builds": [{**build, "builderid": 8, "number": 1376}]},
    }
    return {"documents": documents, "client": FakeClient(documents), "build": build, "props": props, "manifest": manifest,
            "kernel": kernel, "rootfs": rootfs, "release": release, "base": base}


def resolve(fixture, **kwargs):
    return resolver.resolve(fixture["client"], now=NOW, **kwargs)


@pytest.mark.parametrize("number", [None, 97])
def test_resolves_exact_candidate_without_download(fixture, number):
    candidate, provenance = resolve(fixture, build_number=number)
    assert candidate == {"schema": 1, "hardware": "flipper-one", "linux": {
        "format": "bundle-tar-zst", "data_policy": "reset", "sha256": "b" * 64,
        "expect": {"BUILD_ID": "1228", "profile": "Desktop", "kernel": fixture["release"]},
        "profiles": ["Desktop", "Minimal", "Router", "TV-Media-Box"],
    }}
    assert provenance["archive"]["size_bytes"] == 123
    assert provenance["archive"]["verified_local"] is False
    assert provenance["metadata_sha256"]


def test_cached_artifact_branch_alias_is_allowed_only_with_identical_revision(fixture):
    fixture["kernel"]["sourcestamps"] = copy.deepcopy(fixture["kernel"]["sourcestamps"])
    fixture["kernel"]["sourcestamps"][0]["branch"] = "old-feature-branch"
    resolve(fixture)
    fixture["kernel"]["sourcestamps"][0]["revision"] = "f" * 40
    with pytest.raises(resolver.ResolveError, match="revision mismatch"):
        resolve(fixture)


def test_rejects_stale_bundle_even_with_explicit_build_number(fixture):
    fixture["build"]["complete_at"] = NOW - 49 * 3600
    with pytest.raises(resolver.ResolveError, match="stale"):
        resolve(fixture, build_number=97)


def test_selects_success_not_in_progress(fixture):
    builds = fixture["documents"][BUILD_LIST + "&offset=0"]["builds"]
    builds.insert(0, {**builds[0], "number": 98, "complete": False, "results": None})
    assert resolve(fixture)[1]["build"]["number"] == 97


@pytest.fixture
def rc_fixture(fixture):
    channel = "release-candidate"
    fixture["build"]["complete_at"] = NOW - 14 * 24 * 3600
    props = fixture["props"]
    bundle = fixture["manifest"]["bundle"]
    props["bundle_channel"] = props["bundle_channel_id"] = bundle["channel"] = channel
    bundle["definition"]["branch"] = channel
    for source in fixture["manifest"]["sourcestamps"]:
        if source["codebase"] == "update-bundles":
            source["branch"] = channel
        else:
            props["bundle_def"]["pins"][source["codebase"]]["revision"] = source["revision"]
    base = fixture["base"].replace("/nightly/", f"/{channel}/")
    props["bundle_public_url"] = base
    documents = fixture["documents"]
    for name in ("manifest.json", "SHA256SUMS"):
        documents[base + name] = documents.pop(fixture["base"] + name)
    builds = documents[BUILD_LIST + "&offset=0"]["builds"]
    build = builds[0]
    build["properties"]["bundle_channel"][0] = channel
    builds.insert(0, {
        **build, "number": 98, "buildid": 8089, "properties": {"bundle_channel": ["nightly", "fixture"]},
    })
    raw_props = documents[f"{resolver.BUILDBOT}/builds/8088/properties"]["properties"][0]
    raw_props.update({key: [value, "fixture"] for key, value in props.items()})
    return fixture


@pytest.mark.parametrize("number", [None, 97])
def test_rc_resolves_only_the_requested_channel_and_reloads_selection(rc_fixture, tmp_path, number):
    channel = "release-candidate"
    candidate, provenance = resolve(rc_fixture, channel=channel, build_number=number)
    assert provenance["build"]["number"] == 97
    assert provenance["bundle"]["channel"] == channel
    save_selection(tmp_path, candidate, provenance)
    assert resolver.load_selection(tmp_path, now=NOW, channel=channel)[0] == candidate
    with pytest.raises(resolver.ResolveError, match="bundle identity mismatch"):
        resolver.load_selection(tmp_path, now=NOW)



@pytest.mark.parametrize("ref", ["0.2.0-rc2", "refs/tags/0.2.0-rc2"])
def test_rc_tag_pin_accepts_a_branch_stamp_only_with_the_pinned_revision(rc_fixture, tmp_path, ref):
    pin = rc_fixture["props"]["bundle_def"]["pins"]["mcu-firmware"]
    pin["ref"] = ref
    candidate, provenance = resolve(rc_fixture, channel="release-candidate", build_number=97)
    assert provenance["pins"]["mcu-firmware"]["ref"] == ref
    save_selection(tmp_path, candidate, provenance)
    assert resolver.load_selection(tmp_path, now=NOW, channel="release-candidate")[0] == candidate

    pin["revision"] = "f" * 40
    with pytest.raises(resolver.ResolveError, match="Invalid release pin: mcu-firmware"):
        resolve(rc_fixture, channel="release-candidate", build_number=97)


def test_rc_rejects_an_explicit_nightly_build(fixture):
    with pytest.raises(resolver.ResolveError, match="Not a release-candidate channel"):
        resolve(fixture, build_number=97, channel="release-candidate")


def test_rc_search_continues_past_a_page_of_newer_nightlies(rc_fixture):
    documents = rc_fixture["documents"]
    nightly, rc = documents[BUILD_LIST + "&offset=0"]["builds"]
    documents[BUILD_LIST + "&offset=0"]["builds"] = [
        {**nightly, "number": number} for number in range(197, 97, -1)
    ]
    documents[BUILD_LIST + "&offset=100"] = {"builds": [rc]}
    assert resolve(rc_fixture, channel="release-candidate")[1]["build"]["number"] == 97


def test_rc_rejects_a_pin_that_disagrees_with_the_manifest(rc_fixture):
    rc_fixture["props"]["bundle_def"]["pins"]["linux-mainline"]["revision"] = "f" * 40
    with pytest.raises(resolver.ResolveError, match="Invalid release pin: linux-mainline"):
        resolve(rc_fixture, channel="release-candidate")


def test_rejects_changed_pin_policy(fixture):
    fixture["props"]["bundle_def"]["pins"]["linux-mainline"] = {"ref": "feature"}
    with pytest.raises(resolver.ResolveError, match="pin policy"):
        resolve(fixture)


def test_rejects_changed_source_branch(fixture):
    fixture["manifest"]["sourcestamps"][0]["branch"] = "feature"
    with pytest.raises(resolver.ResolveError, match="source branch"):
        resolve(fixture)


def test_rejects_mixed_profile_versions(fixture):
    fixture["manifest"]["files"][1]["path"] = "profile-packs/Desktop_1229_stock_inc_pack.zst"
    with pytest.raises(resolver.ResolveError, match="Desktop"):
        resolve(fixture)


@pytest.mark.parametrize("profile", ["Router", "TV-Media-Box"])
def test_rejects_a_bundle_without_a_profile_the_lab_installs(fixture, profile):
    fixture["manifest"]["files"] = [row for row in fixture["manifest"]["files"] if profile + "_" not in row["path"]]
    with pytest.raises(resolver.ResolveError, match=profile):
        resolve(fixture)


def test_rejects_profile_content_mismatch(fixture):
    fixture["rootfs"]["files"][0]["sha256"] = "f" * 64
    with pytest.raises(resolver.ResolveError, match="Minimal"):
        resolve(fixture)


def test_rejects_failed_upstream_kernel(fixture):
    fixture["documents"][f"{resolver.BUILDBOT}/builders/8/builds/1376"]["builds"][0]["results"] = 2
    with pytest.raises(resolver.ResolveError, match="not successful"):
        resolve(fixture)


def test_rejects_disagreeing_published_checksum(fixture):
    fixture["documents"][fixture["base"] + "SHA256SUMS"] = "f" * 64 + "  flipperone-update-test-nightly-97.tar.zst\n"
    with pytest.raises(resolver.ResolveError, match="checksum differs"):
        resolve(fixture)


@pytest.mark.parametrize("name", ["linux-image-7.3.0_other_arm64.deb", "linux-image-7.3.0-gabcdef0_other_arm64.deb", "linux-image-7.3.0_other_amd64.deb"])
def test_never_guesses_kernel_release(fixture, name):
    fixture["kernel"]["files"][0]["path"] = name
    with pytest.raises(resolver.ResolveError):
        resolve(fixture)


def test_ambiguous_kernel_packages_rejected(fixture):
    fixture["kernel"]["files"].append({**fixture["kernel"]["files"][0], "path": "linux-image-7.3.0-gabcdef0_1_arm64.deb"})
    with pytest.raises(resolver.ResolveError, match="exactly one"):
        resolve(fixture)


class Response(io.BytesIO):
    def __init__(self, data, length=None):
        super().__init__(data)
        self.headers = {} if length is None else {"Content-Length": str(length)}


def archive(data):
    return {"url": "https://example.test/bundle.tar.zst", "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def test_download_verifies_then_reuses_only_complete_cache(tmp_path):
    data = b"verified artifact"
    expected = archive(data)
    target = resolver.download_archive(expected, tmp_path, open_url=lambda _: Response(data))
    assert target.read_bytes() == data
    assert resolver.download_archive(expected, tmp_path, open_url=lambda _: pytest.fail("verified cache was downloaded")) == target
    target.write_bytes(b"corrupt artifact!")
    resolver.download_archive(expected, tmp_path, open_url=lambda _: Response(data))
    assert target.read_bytes() == data


@pytest.mark.parametrize("payload,length", [(b"truncated", None), (b"wrong bytes", 11), (b"01234567890123456789", None)])
def test_failed_download_is_not_published_and_partial_is_removed(tmp_path, payload, length):
    with pytest.raises(resolver.ResolveError):
        resolver.download_archive(archive(b"right bytes"), tmp_path, open_url=lambda _: Response(payload, length))
    assert list(tmp_path.iterdir()) == []


def test_rejects_over_8gib_before_network(tmp_path):
    expected = {**archive(b"x"), "size_bytes": resolver.MAX_ARTIFACT_BYTES + 1}
    with pytest.raises(resolver.ResolveError, match="constraints"):
        resolver.download_archive(expected, tmp_path, open_url=lambda _: pytest.fail("oversized download opened"))


def save_selection(directory, candidate, provenance):
    for name, value in (("candidate", candidate), ("provenance", provenance)):
        (directory / (name + ".json")).write_text(json.dumps(value))


def test_prepared_selection_keeps_build_and_requires_local_verification(fixture, tmp_path):
    candidate, provenance = resolve(fixture)
    provenance["archive"]["verified_local"] = True
    save_selection(tmp_path, candidate, provenance)
    selected, prepared = resolver.load_selection(tmp_path, now=NOW)
    assert selected == candidate
    assert prepared["build"]["number"] == 97
    assert prepared["archive"]["verified_local"] is False


@pytest.mark.parametrize("mutation", [
    lambda c, p: c["linux"].update(sha256="c" * 64),
    lambda c, p: c["linux"]["expect"].update(BUILD_ID="1230"),
    lambda c, p: p["kernel"].update(revision="f" * 40),
    lambda c, p: p["build"].update(complete_at=NOW - 49 * 3600),
    lambda c, p: p["build"].update(results=2),
    lambda c, p: p["pins"]["tests"].update(ref="feature"),
    lambda c, p: p["bundle"]["build"].update(number=98),
])
def test_prepared_selection_rejects_mixed_stale_or_invalid_inputs(fixture, tmp_path, mutation):
    candidate, provenance = resolve(fixture)
    mutation(candidate, provenance)
    save_selection(tmp_path, candidate, provenance)
    with pytest.raises(resolver.ResolveError):
        resolver.load_selection(tmp_path, now=NOW)


def test_prepared_selection_allows_another_archive_path_on_an_approved_server(fixture, tmp_path):
    candidate, provenance = resolve(fixture)
    url = "https://cdn-update.flipper.net.flipp.dev/objects/another+name.tar.zst?download=1"
    provenance["archive"]["url"] = url
    save_selection(tmp_path, candidate, provenance)

    assert resolver.load_selection(tmp_path, now=NOW)[1]["archive"]["url"] == url


@pytest.mark.parametrize("url", [
    "http://cdn-update.flipper.net.flipp.dev/bundle.tar.zst",
    "https://cdn-update.flipper.net.flipp.dev.example.test/bundle.tar.zst",
    "https://cdn-update.flipper.net.flipp.dev@elsewhere.test/bundle.tar.zst",
    "https://cdn-update.flipper.net.flipp.dev/bundle.zip?filename=bundle.tar.zst",
])
def test_prepared_selection_rejects_bad_server_or_extension(fixture, tmp_path, url):
    candidate, provenance = resolve(fixture)
    provenance["archive"]["url"] = url
    save_selection(tmp_path, candidate, provenance)

    with pytest.raises(resolver.ResolveError, match="Invalid prepared archive URL/name"):
        resolver.load_selection(tmp_path, now=NOW)


@pytest.mark.parametrize("publication_root", [
    "https://update.flipper.net.flipp.dev/bundles",
    "https://cdn-update.flipper.net.flipp.dev/any/object/store",
])
def test_download_prepared_selection_does_not_query_latest(fixture, tmp_path, monkeypatch):
    candidate, provenance = resolve(fixture)
    save_selection(tmp_path, candidate, provenance)
    monkeypatch.setattr(resolver.time, "time", lambda: NOW)
    monkeypatch.setattr(resolver, "Client", lambda: pytest.fail("Prepared selection queried Buildbot"))
    downloads = []
    monkeypatch.setattr(resolver, "download_archive", lambda archive, out: downloads.append((archive.copy(), out)))
    output = tmp_path / "downloaded"
    assert resolver.main(["--from-selection", str(tmp_path), "--output", str(output), "--download"]) == 0
    assert len(downloads) == 1
    assert downloads[0][0]["url"] == fixture["base"] + fixture["manifest"]["bundle"]["archive"]
    assert json.loads((output / "candidate.json").read_text()) == candidate
    assert json.loads((output / "provenance.json").read_text())["archive"]["verified_local"] is True


def mcu_fixture(fixture):
    from fone_testing.domains.firmware.mcu import INDEX
    source = next(s for s in fixture['manifest']['sourcestamps'] if s['codebase']=='mcu-firmware')
    revision = source['revision']
    key = 'mcu-firmware/mcu='+revision
    file = {'path':'f2/flipperone-mcu-firmware.uf2','sha256':'c'*64,'size':512}
    fixture['manifest']['items'].append({'name':'mcu-firmware','builder':'mcu-firmware','artifact_key':key,'sourcestamps':[source]})
    fixture['manifest']['files'].append({**file,'path':'mcu/'+file['path']})
    fixture['documents'][resolver.ARTIFACTS+key+'/manifest.json'] = {
        'build':{'builder':'mcu-firmware','number':240},'sourcestamps':[source], 'files':[file]}
    fixture['documents'][f'{resolver.BUILDBOT}/builders/12/builds/240'] = {
        'builds':[{**fixture['build'],'builderid':12,'number':240}]}
    fixture['documents'][INDEX] = '<a href="flipper-one-mcu-partition-table-dev-18092026-'+revision[:8]+'.uf2">table</a>'
    return file


@pytest.mark.parametrize('table_revision', [None, 'b73307de'])
def test_coherent_dev_mcu_is_selected_without_downloading_or_changing_linux(fixture, tmp_path, monkeypatch, table_revision):
    import fone_testing.domains.firmware.mcu as mcu
    monkeypatch.setattr(mcu, 'converter', lambda: {'sha256': 'e'*64, 'policy': {
        'schema': 1, 'layout': 'qualified-f1-f2-ab', 'flash_end': '0x10f02000',
        'partition_table_sha256': 'f'*64}})
    mcu_fixture(fixture)
    if table_revision:
        fixture['documents'][mcu.INDEX] = (
            f'<a href="flipper-one-mcu-partition-table-dev-23102026-{table_revision}.uf2">table</a>')
    candidate, provenance = resolver.resolve(fixture['client'], now=NOW, with_mcu=True)
    assert 'mcu' not in candidate and provenance['mcu']['branch']=='dev'
    assert provenance['mcu']['target']=='2' and provenance['mcu']['build']['results']==0
    for name, value in [('candidate.json',candidate),('provenance.json',provenance)]:
        (tmp_path/name).write_text(json.dumps(value))
    observed, selected = resolver.load_selection(tmp_path, now=NOW)
    assert observed==candidate and selected['mcu']==provenance['mcu']
    provenance['mcu']['partition_table']['sha256']='d'*64
    (tmp_path/'provenance.json').write_text(json.dumps(provenance))
    with pytest.raises(ValueError, match='partition'):
        resolver.load_selection(tmp_path, now=NOW)


def test_rc_mcu_uses_the_tagged_component_artifact_and_checks_its_identity(rc_fixture, tmp_path, monkeypatch):
    from fone_testing.domains.firmware import mcu
    monkeypatch.setattr(mcu, 'converter', lambda: {'sha256': 'e'*64, 'policy': {
        'schema': 1, 'layout': 'qualified-f1-f2-ab', 'flash_end': '0x10f02000',
        'partition_table_sha256': 'f'*64}})
    firmware = mcu_fixture(rc_fixture)
    pin = rc_fixture['props']['bundle_def']['pins']['mcu-firmware']
    pin['ref'] = '0.2.0-rc2'
    item = rc_fixture['manifest']['items'][-1]
    old_url = resolver.ARTIFACTS + item['artifact_key'] + '/manifest.json'
    item['artifact_key'] += '__ref=' + pin['ref']
    url = resolver.ARTIFACTS + item['artifact_key'] + '/manifest.json'
    component = rc_fixture['documents'].pop(old_url)
    component['sourcestamps'] = copy.deepcopy(component['sourcestamps'])
    component['sourcestamps'][0]['branch'] = pin['ref']
    rc_fixture['documents'][url] = component
    candidate, provenance = resolver.resolve(rc_fixture['client'], now=NOW, channel='release-candidate', with_mcu=True)
    assert provenance['mcu']['manifest_url'] == url
    assert provenance['mcu']['branch'] == pin['ref']
    assert provenance['mcu']['firmware']['sha256'] == firmware['sha256']
    save_selection(tmp_path, candidate, provenance)
    assert resolver.load_selection(tmp_path, now=NOW, channel='release-candidate')[1]['mcu'] == provenance['mcu']
    component['sourcestamps'][0]['revision'] = 'f' * 40
    with pytest.raises(ValueError, match='MCU source revision mismatch'):
        resolver.resolve(rc_fixture['client'], now=NOW, channel='release-candidate', with_mcu=True)


@pytest.mark.parametrize('suffix', ['__ref=../tag', '__ref=tag?other=1', '__ref=dev', '/other'])
def test_mcu_rejects_noncanonical_component_artifact_keys(fixture, suffix):
    mcu_fixture(fixture)
    fixture['manifest']['items'][-1]['artifact_key'] += suffix
    with pytest.raises(ValueError, match='MCU artifact identity mismatch'):
        resolver.resolve(fixture['client'], now=NOW, with_mcu=True)


@pytest.mark.parametrize('table_link', [
    'https://example.test/flipper-one-mcu-partition-table-dev-23102026-b73307de.uf2',
    '../flipper-one-mcu-partition-table-dev-23102026-b73307de.uf2',
    'flipper-one-mcu-partition-table-release-23102026-b73307de.uf2',
    'flipper-one-mcu-partition-table-dev-23102026-b73307de.uf2?other=1',
])
def test_mcu_partition_table_must_be_an_official_dev_index_entry(fixture, table_link):
    from fone_testing.domains.firmware.mcu import INDEX
    mcu_fixture(fixture)
    fixture['documents'][INDEX] = f'<a href="{table_link}">table</a>'
    with pytest.raises(ValueError, match='published dev partition table'):
        resolver.resolve(fixture['client'], now=NOW, with_mcu=True)


def test_mcu_bundle_and_component_checksum_must_agree(fixture):
    file=mcu_fixture(fixture);file['sha256']='d'*64
    with pytest.raises(ValueError, match='checksum'):
        resolver.resolve(fixture['client'], now=NOW, with_mcu=True)


def test_mcu_only_candidate_download_preserves_provenance_without_a_linux_archive(fixture, tmp_path, monkeypatch):
    from fone_testing.domains.firmware import mcu
    mcu_fixture(fixture)
    monkeypatch.setattr(resolver, 'Client', lambda: fixture['client'])
    monkeypatch.setattr(resolver.time, 'time', lambda: NOW)
    monkeypatch.setattr(mcu, 'converter', lambda: {'sha256': 'e' * 64, 'policy': {
        'partition_table_sha256': 'f' * 64}})
    monkeypatch.setattr(resolver, 'download_archive', lambda *_: pytest.fail('MCU-only run downloaded Linux'))

    def download(metadata, output, *, open_url):
        assert metadata['build']['number'] == 240
        assert output == tmp_path
        metadata['image'] = {'verified_local': True}
        return {'format': 'uf2', 'expect': {'rp2350_firmware_commit': metadata['revision'][:8]}}

    monkeypatch.setattr(mcu, 'download_image', download)
    summary = tmp_path / 'summary.md'
    assert resolver.main(['--mcu-only', '--download', '--output', str(tmp_path),
                          '--github-summary', str(summary), '--build-number', '97']) == 0
    manifest = json.loads((tmp_path / 'candidate.json').read_text())
    provenance = json.loads((tmp_path / 'provenance.json').read_text())
    assert manifest == {'schema': 1, 'hardware': 'flipper-one', 'mcu': {
        'format': 'uf2', 'expect': {'rp2350_firmware_commit': provenance['mcu']['revision'][:8]},
    }}
    assert not provenance['archive']['verified_local']
    assert provenance['mcu']['image']['verified_local']
    assert 'MCU build: `240`' in summary.read_text()
    assert provenance['mcu']['revision'] in summary.read_text()


def test_explicit_mcu_revision_is_qualified_independently_of_the_linux_bundle(fixture, monkeypatch):
    from fone_testing.domains.firmware import mcu
    mcu_fixture(fixture)
    monkeypatch.setattr(mcu, 'converter', lambda: {'sha256': 'e'*64, 'policy': {
        'schema': 1, 'layout': 'qualified-f1-f2-ab', 'flash_end': '0x10f02000',
        'partition_table_sha256': 'f'*64}})
    revision = next(s for s in fixture['manifest']['sourcestamps'] if s['codebase']=='mcu-firmware')['revision']
    # An explicit MCU publication can differ from Linux's bundled component,
    # but its own successful build and full source identity remain mandatory.
    fixture['manifest']['files'][-1]['sha256'] = 'd'*64
    selected = mcu.resolve_revision(fixture['client'], revision)
    assert selected['revision'] == revision and selected['firmware']['sha256'] == 'c'*64
    fixture['documents'][f'{resolver.BUILDBOT}/builders/12/builds/240']['builds'][0]['results'] = 2
    with pytest.raises(ValueError, match='not successful'):
        mcu.resolve_revision(fixture['client'], revision)
