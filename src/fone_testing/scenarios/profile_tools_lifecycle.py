#!/usr/bin/env python3
"""Create, snapshot, rename, restore and delete a profile with the shipped tools (stdlib only).

Run under ``unshare --mount --propagation private`` on a disposable filesystem seeded with the
real installed stock root; no synthetic kernel, initrd, rootfs or profile stands in for it.
"""
import sys
import uuid

import _profile_volume


def profile_lifecycle():
    with _profile_volume.volume() as (top, device, stock, root):
        name = '@QA-' + uuid.uuid4().hex
        renamed = name + '-renamed'
        with _profile_volume.step('Create a profile from the golden stock with create-profile'):
            _profile_volume.run('create-profile', '-d', device, '-y', '@stock-snapshots/' + stock, name)
            created = _profile_volume.info(top / name)
            boot_entries = _profile_volume.entries(top, name)
        marker = 'etc/qa-profile-sentinel'
        with _profile_volume.step('Write a marker file and save a restore point with create-snapshot'):
            (top / name / marker).write_text('before snapshot\n')
            _profile_volume.run('create-snapshot', '-d', device, '-p', name, 'qa-restore')
            snapshots = list((top / '@snapshots').glob(name + '_*'))
            if len(snapshots) != 1:
                raise RuntimeError('create-snapshot did not create exactly one owned restore point')
            snapshot = snapshots[0]
            saved = _profile_volume.info(snapshot)
        with _profile_volume.step('Rename the profile with rename-profile and read its boot entries'):
            _profile_volume.run('rename-profile', '-d', device, name, renamed)
            after_rename = _profile_volume.info(top / renamed)
            renamed_entries = _profile_volume.entries(top, renamed)
        with _profile_volume.step('Change the marker file, then restore the profile from the restore point'):
            (top / renamed / marker).write_text('after snapshot\n')
            _profile_volume.run('create-profile', '-d', device, '-y', '--no-keep', '@snapshots/' + snapshot.name, renamed)
            restored = _profile_volume.info(top / renamed)
            contents = (top / renamed / marker).read_text()
        with _profile_volume.step('Delete the profile and its restore point, then look for leftovers'):
            _profile_volume.run('delete-profile', '-d', device, '-y', renamed)
            _profile_volume.run('delete-snapshot', '-d', device, '-y', '@snapshots/' + snapshot.name)
            leftovers = [str(path.relative_to(top))
                         for parent in (top, top / '@snapshots', top / 'boot/loader/entries')
                         for path in parent.iterdir() if name.lstrip('@') in path.name]
        return {'created': created, 'saved': saved, 'renamed': after_rename, 'restored': restored,
                'restored_contents': contents, 'boot_entries': boot_entries,
                'renamed_entries': renamed_entries, 'leftovers': leftovers}


def scenario(request):
    return profile_lifecycle()


if __name__ == '__main__':
    raise SystemExit(_profile_volume.serve(sys.argv[1:], scenario, ()))
