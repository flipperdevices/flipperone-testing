"""Names come from the selected build, including the verified PR archive."""
import io
import json
from pathlib import Path
import runpy
import tarfile

import pytest
import zstandard

from fone_testing.platforms.linux.remote.profiles import Profile, profile_packs

smoke = runpy.run_path(str(Path(__file__).parents[3] / 'tools/pr_linux_smoke.py'))


@pytest.mark.parametrize('desktop,base', [('Desktop-Computer', 'Basic'), ('Desktop', 'Minimal')])
def test_rootfs_and_smoke_choose_the_shipped_names(tmp_path, desktop, base):
    files = [f'{base}_101_stock_pack.zst', f'{desktop}_101_stock_inc_pack.zst',
             'Router_101_stock_inc_pack.zst', 'TV-Media-Box_101_stock_inc_pack.zst']
    assert list(profile_packs(files, 101).values()) == [desktop, base, 'Router', 'TV-Media-Box']
    manifest = json.dumps({'files': [
        {'path': 'profile-packs/' + name, 'size': 1, 'sha256': 'a' * 64} for name in files
    ]}).encode()
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode='w') as archive:
        entry = tarfile.TarInfo('bundle/manifest.json')
        entry.size = len(manifest)
        archive.addfile(entry, io.BytesIO(manifest))
    path = tmp_path / 'bundle.tar.zst'
    path.write_bytes(zstandard.ZstdCompressor().compress(data.getvalue()))
    assert smoke['bundle_desktop'](path, '101') == desktop
    with pytest.raises(ValueError, match='full profile pack'):
        smoke['bundle_desktop'](path, '102')


@pytest.mark.parametrize('extra', [
    'Minimal_101_stock_pack.zst', 'Unknown_101_stock_pack.zst', 'Basic_102_stock_pack.zst',
    'Desktop_101_stock_inc_pack.zst',
])
def test_bundle_cannot_add_another_base_or_desktop(extra):
    files = ['Basic_101_stock_pack.zst', 'Desktop-Computer_101_stock_inc_pack.zst', extra]
    with pytest.raises(ValueError, match='exactly one DESKTOP|one full profile pack'):
        profile_packs(['profile-packs/' + name for name in files], '101', prefix='profile-packs/',
                      roles=(Profile.DESKTOP, Profile.BASE))
