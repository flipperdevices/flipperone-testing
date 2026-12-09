import pytest
from fone_testing.platforms.linux.profiles import parse_listing, entry_profile

LISTING='''NAME  TYPE  ID  CREATED  LAST_USED  SIZE  PARENT  ORIGIN
@Desktop  <- booted  profile  300  today  now  1G  @Desktop_1299_stock (250)  @Desktop_1299_stock (250)
@Router  profile  301  today  never  1G  @Router_1299_stock (251)  @Router_1299_stock (251)
@Desktop_1299_stock  stock  250  today  never  1G  -  -
'''


def test_catalog_reads_booted_profiles_without_counting_stocks():
    assert parse_listing(LISTING)==[{'name':'@Desktop','booted':True,'id':'300'},
                                    {'name':'@Router','booted':False,'id':'301'}]
    assert parse_listing(LISTING.splitlines()[0] + '\n') == []
    assert parse_listing('\n'.join([LISTING.splitlines()[0], LISTING.splitlines()[3]])) == []


@pytest.mark.parametrize('text',[ '', 'NAME  TYPE\n',
    LISTING.replace('profile  301','profile  bad-id'),LISTING+LISTING.splitlines()[1] ])
def test_invalid_or_ambiguous_catalog_is_not_a_functional_pass(text):
    with pytest.raises(ValueError):parse_listing(text)


def test_boot_entry_requires_an_unambiguous_profile_root():
    assert entry_profile({'fields':{'options':['quiet rootflags=subvol=/@Router,compress=zstd']}})=='@Router'
    assert entry_profile({'fields':{'options':['rootflags=subvol=@Router rootflags=subvol=@Desktop']}}) is None


def test_profile_json_framing_accepts_the_real_ssh_banner_but_not_missing_results():
    from fone_testing.infrastructure.transports.commands import json_reply
    from fone_testing.runtime.errors import Failure
    assert json_reply(b'Hardware banner\nProfile: @Desktop\n{"root": {"fsroot": "/@Desktop"}}\n','probe')['root']['fsroot']=='/@Desktop'
    for bad in (b'',b'Hardware banner only',b'{broken}',b'[]'):
        with pytest.raises(Failure,match='probe: .*not a JSON object'):json_reply(bad,'probe')


def test_bls_artifacts_resolve_against_the_top_level_filesystem_not_boot(tmp_path):
    from fone_testing.platforms.linux.remote.profiles import boot_entries
    boot=tmp_path/'boot'/'loader'/'entries';boot.mkdir(parents=True)
    top=tmp_path/'top';modules=top/'@Minimal'/'usr'/'lib'/'modules'/'7.3';modules.mkdir(parents=True)
    (modules/'vmlinuz').write_bytes(b'kernel');(modules/'initrd').write_bytes(b'initrd')
    (boot/'minimal.conf').write_text('version 7.3\noptions rootflags=subvol=@Minimal\nlinux /@Minimal/usr/lib/modules/7.3/vmlinuz\ninitrd /@Minimal/usr/lib/modules/7.3/initrd\n')
    entries=boot_entries(boot,top)
    assert all(f['present'] for f in entries[0]['files'])
    (modules/'initrd').unlink()
    assert boot_entries(boot,top)[0]['files'][1]['present'] is False


def test_bls_path_escape_is_not_accepted_as_a_profile_artifact(tmp_path):
    from fone_testing.platforms.linux.remote.profiles import boot_entries
    boot=tmp_path/'entries';boot.mkdir();top=tmp_path/'top';top.mkdir()
    (tmp_path/'outside').write_bytes(b'not-a-kernel')
    (boot/'escape.conf').write_text('linux /../outside\n')
    assert boot_entries(boot,top)[0]['files'][0]['present'] is False


def test_boot_catalog_fingerprint_includes_unparsed_fields(tmp_path):
    from fone_testing.platforms.linux.remote.profiles import boot_entries
    entry = tmp_path / 'profile.conf'
    entry.write_text('title Original\nversion 7.3\noptions rootflags=subvol=@Desktop\n')
    before = boot_entries(tmp_path, tmp_path)[0]
    entry.write_text(entry.read_text().replace('title Original', 'title Changed'))
    after = boot_entries(tmp_path, tmp_path)[0]
    assert before['fields'] == after['fields']
    assert before['sha256'] != after['sha256']
