"""Faults in real profile handovers and rollback receipts cannot become passes."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from tests.product.profiles import assertions
from fone_testing.domains.profiles.lifecycle import ProfileScenario, profile_scenario
from fone_testing.runtime.errors import ConnectionLost, Failure


@pytest.fixture
def receipt():
    root = {'UUID': 'original', 'Parent UUID': 'stock', 'Subvolume ID': '300'}
    runtime = {'fstype': 'btrfs', 'uuid': 'fs', 'fsroot': '/@Desktop', 'kernel': '7.3',
        'hostname': 'flipper', 'running_hostname': 'flipper', 'boot_id': 'boot1',
        'ssh_invocation': 'a'*32, 'ssh_active': 'active', 'default_target_active': 'active',
        'default_target': 'graphical.target', 'system_running': 'running', 'failed_units': '',
        'origin_sentinel': None, 'profile': {'name': '@Desktop', 'subvolume': root,
            'release': {'BUILD_ID': '1178'}, 'hostname': 'flipper', 'machine_id': 'b'*32}}
    guard = {name: {'config': {'etc/hostname': 'hash'}, 'test_state': {'changed.conf': None}}
             for name in ('@Desktop', '@Minimal')}
    original = {'name': '@Desktop', 'filesystem_uuid': 'fs', 'subvolume': root,
        'name_new': '@Desktop_FoTest_abc', 'guard': guard, 'catalog': {'@Desktop': root},
        'entries': ['original entry'], 'runtime': runtime, 'stock_release': {'BUILD_ID': '1178'},
        'stock_kernels': ['7.3'], 'stock_default_target': 'graphical.target', 'stock_subvolume': {'UUID': 'stock'}}
    return {'original': original, 'restored': {'runtime': deepcopy(runtime), 'guard': deepcopy(original['guard']),
        'catalog': deepcopy(original['catalog']), 'entries': deepcopy(original['entries'])}}


def test_exact_original_return_passes(receipt):
    assertions.restored(receipt['restored'], receipt['original'])


@pytest.mark.parametrize('fault', ['wrong-root', 'wrong-uuid', 'config', 'shipped-config', 'shipped-test-data',
                                   'leftover', 'catalog', 'hostname', 'new-failed-unit'])
def test_a_ready_ssh_server_is_not_proof_of_original_return(receipt, fault):
    result = receipt['restored']
    if fault == 'wrong-root': result['runtime']['fsroot'] = '/@Other'
    elif fault == 'wrong-uuid': result['runtime']['profile']['subvolume']['UUID'] = 'replacement'
    elif fault == 'config': result['guard']['@Desktop']['config']['etc/hostname'] = 'changed'
    elif fault == 'shipped-config': result['guard']['@Minimal']['config']['etc/hostname'] = 'changed'
    elif fault == 'shipped-test-data': result['guard']['@Minimal']['test_state']['changed.conf'] = 'leaked'
    elif fault == 'leftover': result['catalog']['@Leftover_old'] = {'UUID': 'old'}
    elif fault == 'catalog': result['entries'] = ['changed entry']
    elif fault == 'hostname': result['runtime']['hostname'] = 'other'
    elif fault == 'new-failed-unit': result['runtime']['failed_units'] = 'ssh.service loaded failed failed SSH'
    with pytest.raises(AssertionError): assertions.restored(result, receipt['original'])


@pytest.mark.parametrize('fault', [None, 'stale-data', 'added-file', 'wrong-ancestry', 'hostname'])
def test_rollback_checks_data_and_snapshot_identity(receipt, fault):
    original = receipt['original']; value = deepcopy(original['runtime'])
    point = {'snapshot_readonly': True, 'snapshot_subvolume': {'UUID': 'snapshot'}, 'runtime': deepcopy(value)}
    value['profile']['subvolume'] = {'UUID': 'rolled', 'Parent UUID': 'snapshot'}
    value['profile']['state'] = {'changed.conf': 'before-token\n', 'removed.conf': 'keep-token\n', 'added.conf': None}
    if fault == 'stale-data': value['profile']['state']['changed.conf'] = 'after-token\n'
    elif fault == 'added-file': value['profile']['state']['added.conf'] = 'still here'
    elif fault == 'wrong-ancestry': value['profile']['subvolume']['Parent UUID'] = 'unrelated'
    elif fault == 'hostname': value['hostname'] = 'not reverted'
    if fault:
        with pytest.raises(AssertionError): assertions.rolled_back(value, original, {'subvolume': {'UUID': 'old'}}, point, 'token')
    else: assertions.rolled_back(value, original, {'subvolume': {'UUID': 'old'}}, point, 'token')


def test_finalizer_runs_after_product_assertion_failure(monkeypatch):
    import fone_testing.domains.profiles.lifecycle as module
    context = SimpleNamespace(deadline=100, known_hosts='initial')
    scenario = SimpleNamespace(begin=Mock(), restore=Mock(), old_hosts='initial')
    monkeypatch.setattr(module, 'ProfileScenario', lambda *args: scenario)
    with pytest.raises(AssertionError):
        with profile_scenario(context, 'Desktop'):
            raise AssertionError('functional failure')
    scenario.restore.assert_called_once()
    assert context.deadline == 100 and context.known_hosts == 'initial'


class Handover:
    """A DUT that ends the held SSH session ``ends_after`` seconds after the boot request, or never."""

    def __init__(self, monkeypatch, tmp_path, receipt, ends_after, returncode=None):
        import fone_testing.domains.profiles.lifecycle as module
        self.now, self.ends_after, self.returncode, self.events = 0.0, ends_after, returncode, []
        monkeypatch.setattr(module.time, 'sleep', self.sleep)
        lab = SimpleNamespace(switch_runtime=lambda state: self.events.append(('fo-lab', self.now)))
        self.context = SimpleNamespace(reporting=None, known_hosts=tmp_path / 'known', output=tmp_path,
                                       shell=SimpleNamespace(run=Mock(side_effect=self.run)),
                                       dut=SimpleNamespace(lab=lab), remaining=lambda cap: cap)
        self.scenario = ProfileScenario(self.context, 'Desktop')
        self.scenario.original = receipt['original']
        self.scenario.last = deepcopy(receipt['original']['runtime'])
        self.observed = deepcopy(self.scenario.last)
        self.observed['ssh_invocation'] = 'c' * 32
        self.scenario._probe = Mock(return_value=self.observed)

    def sleep(self, seconds):
        self.now += seconds

    def run(self, argv, label, **options):
        self.events.append((label, self.now))
        if label != 'await-profile-handover':
            return SimpleNamespace(returncode=0)
        assert argv == ['sleep', '60'] and options == {'timeout': 80, 'check': False}
        if self.ends_after is None:
            self.now += 60
            return SimpleNamespace(returncode=0)
        self.now += self.ends_after
        if self.returncode is None:
            raise ConnectionLost('DUT SSH connection failed (exit 255)')
        return SimpleNamespace(returncode=self.returncode)

    def boot(self):
        return self.scenario.boot('@Desktop', self.scenario.original['subvolume'])


@pytest.mark.parametrize('ends_after, returncode', [(4, None), (22, None), (9, 143)])
def test_fo_lab_is_asked_only_after_the_handover_and_the_next_boot(monkeypatch, tmp_path, receipt, ends_after, returncode):
    # A reboot announced 22 s after the request used to meet fo-lab 20 s after it.
    dut = Handover(monkeypatch, tmp_path, receipt, ends_after, returncode)
    assert dut.boot() == dut.observed
    assert dut.events == [('request-profile-boot', 0), ('await-profile-handover', 0), ('fo-lab', ends_after + 25)]


def test_the_boot_request_does_not_let_the_timer_fire_late(monkeypatch, tmp_path, receipt):
    dut = Handover(monkeypatch, tmp_path, receipt, 4)
    dut.boot()
    argv = dut.context.shell.run.call_args_list[0].args[0]
    assert argv[:3] == ['sudo', '-n', 'systemd-run'] and argv[-2:] == ['boot-profile', '@Desktop']
    assert '--on-active=2s' in argv and '--timer-property=AccuracySec=100ms' in argv


def test_a_profile_that_keeps_running_fails_without_asking_fo_lab(monkeypatch, tmp_path, receipt):
    dut = Handover(monkeypatch, tmp_path, receipt, None)
    with pytest.raises(Failure, match='still up 60 seconds after the boot request'):
        dut.boot()
    assert [name for name, _ in dut.events] == ['request-profile-boot', 'await-profile-handover'], \
        'fo-lab would reset the CPU it finds busy'


def test_the_wait_for_the_next_boot_ends_with_the_test_deadline(monkeypatch, tmp_path, receipt):
    dut = Handover(monkeypatch, tmp_path, receipt, 4)
    dut.context.remaining = lambda cap: min(cap, 3)
    dut.boot()
    assert dut.events[-1] == ('fo-lab', 7)


@pytest.mark.parametrize('changed', [True, False])
def test_soft_reboot_requires_a_new_service_invocation_even_when_kernel_boot_id_is_unchanged(monkeypatch, receipt, tmp_path, changed):
    import fone_testing.domains.profiles.lifecycle as module
    monkeypatch.setattr(module.time, 'sleep', lambda _: None)
    context = SimpleNamespace(reporting=None, known_hosts=tmp_path/'known', output=tmp_path, remaining=lambda cap: cap,
        shell=SimpleNamespace(run=Mock(side_effect=[None, ConnectionLost('closed')])),
        dut=SimpleNamespace(lab=SimpleNamespace(switch_runtime=Mock())))
    scenario = ProfileScenario(context, 'Desktop');scenario.original=receipt['original']
    scenario.last=deepcopy(receipt['original']['runtime'])
    observed=deepcopy(scenario.last)
    if changed:observed['ssh_invocation']='c'*32
    scenario._probe=Mock(return_value=observed)
    if changed:assert scenario.boot('@Desktop', scenario.original['subvolume']) == observed
    else:
        with pytest.raises(Failure, match='new kernel boot or SSH'):scenario.boot('@Desktop', scenario.original['subvolume'])


def test_each_profile_uses_its_own_shipped_kernel_and_build(receipt):
    original = receipt['original']
    value = deepcopy(original['runtime'])
    original['stock_release'] = {'BUILD_ID': 'new-build'}
    original['stock_kernels'] = ['8.1-product']
    value['kernel'] = '8.1-product'
    value['profile']['release'] = {'BUILD_ID': 'new-build'}
    assertions.active(value, original, {'name': '@Desktop', 'subvolume': original['subvolume']})
    value['kernel'] = 'unrelated-kernel'
    with pytest.raises(AssertionError, match='selected golden base'):
        assertions.active(value, original, {'name': '@Desktop', 'subvolume': original['subvolume']})


def test_recovered_cleanup_still_fails_and_uses_the_console_profile_identity(monkeypatch, receipt, tmp_path):
    original = receipt['original']
    clone = {'name': original['name_new'], 'subvolume': {'UUID': 'clone'}}
    active = deepcopy(original['runtime'])
    active['fsroot'] = '/' + clone['name'];active['profile'] = clone
    returned = deepcopy(original['runtime']);returned['origin_sentinel'] = 'original-token\n'
    def rediscover(_):
        (tmp_path/'runtime-linux.json').write_text('{"report":{"versions":{"linux":{"profile":"Desktop_FoTest_abc"}}}}')
    context = SimpleNamespace(reporting=None, known_hosts=tmp_path/'original-hosts', output=tmp_path,
        dut=SimpleNamespace(lab=SimpleNamespace(switch_runtime=rediscover)))
    scenario = ProfileScenario(context, 'Desktop');scenario.original=original;scenario.target=clone
    scenario.mutated=True;scenario.request['token']='token'
    scenario._probe=Mock(side_effect=[Failure('lost SSH'), active, receipt['restored']])
    scenario.boot=Mock(return_value=returned)
    with pytest.raises(Failure, match='needed recovery'):
        scenario.restore()
    scenario.boot.assert_called_once_with('@Desktop', original['subvolume'])
    assert scenario.restored == receipt['restored'] and context.known_hosts == tmp_path/'original-hosts'
