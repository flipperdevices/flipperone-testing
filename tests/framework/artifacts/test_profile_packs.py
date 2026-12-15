"""Check the profile packs shared by the rootfs and installer manifests."""
import pytest

from fone_testing.infrastructure.builds.candidates import validate_profile_packs
from fone_testing.sdk import Profile


@pytest.fixture
def manifests():
    rootfs = {profile.pack_name(101): {'size': 1, 'sha256': 'a' * 64} for profile in Profile}
    bundle = {'profile-packs/' + name: pack.copy() for name, pack in rootfs.items()}
    return rootfs, bundle


def test_matching_profile_packs(manifests):
    validate_profile_packs(*manifests, 101)


@pytest.mark.parametrize('profile', list(Profile))
def test_bundle_requires_every_profile(manifests, profile):
    rootfs, bundle = manifests
    del bundle['profile-packs/' + profile.pack_name(101)]
    with pytest.raises(ValueError, match='Missing or incoherent'):
        validate_profile_packs(rootfs, bundle, 101)


def test_extra_full_pack_is_rejected(manifests):
    rootfs, bundle = manifests
    bundle['profile-packs/Extra_101_stock_pack.zst'] = {'size': 1, 'sha256': 'b' * 64}
    with pytest.raises(ValueError, match='Multiple full'):
        validate_profile_packs(rootfs, bundle, 101)


@pytest.mark.parametrize('field,value', [('size', 2), ('sha256', 'b' * 64)])
def test_bundle_must_match_rootfs(manifests, field, value):
    rootfs, bundle = manifests
    bundle['profile-packs/' + Profile.DESKTOP.pack_name(101)][field] = value
    with pytest.raises(ValueError, match='Missing or incoherent'):
        validate_profile_packs(rootfs, bundle, 101)
