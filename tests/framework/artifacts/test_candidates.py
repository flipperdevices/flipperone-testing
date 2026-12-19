"""Downloaded artifacts are verified before atomic cache publication."""
import hashlib
import io

import pytest

from fone_testing.infrastructure.builds import candidates as resolver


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


@pytest.mark.parametrize("channel", resolver.CHANNELS)
@pytest.mark.parametrize("component", ["tests", "future-component", None])
def test_bundle_follows_published_sources_and_branches(channel, component):
    names = ["buildscripts", "linux-mainline"] + ([component] if component else [])
    stamps = [{"codebase": name, "branch": "next", "revision": "a" * 40} for name in names]
    pins = {name: {"ref": "next"} for name in names}
    if channel == resolver.RELEASE_CANDIDATE:
        for pin in pins.values():
            pin["revision"] = "a" * 40
    definition = {"codebase": "update-bundles", "branch": channel, "revision": "b" * 40}
    sources = resolver.bundle_sources([definition, *stamps], pins, channel)
    resolver.matching_sources(stamps, sources)
    with pytest.raises(resolver.ResolveError, match="Source revision mismatch"):
        resolver.matching_sources([{**stamps[0], "revision": "c" * 40}], sources)
