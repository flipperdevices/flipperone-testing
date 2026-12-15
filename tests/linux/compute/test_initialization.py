"""Linux initialization tests for compute."""
import allure
import pytest
from tests.linux.assertions import require
from tests.linux import board_expectations as board


pytestmark = [pytest.mark.fone_platform("linux"), pytest.mark.linux_smoke, pytest.mark.device_baseline]


@allure.epic('Graphics & Video')
@allure.feature('GPU initialization')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='GPU',
    suite='Hardware',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux', 'Flipper One Device'),
    interfaces=('Linux Service',),
    release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'),
    criticality='High',
)
class TestComputeInitialization:
    @allure.title('Verify the GPU driver and render node')
    @pytest.mark.fone_identity('bbe6f7b6b70881b14c4e00b43ef83cfe', testops_id=14927,
        legacy_full_name='tests.product.compute.test_initialization.TestComputeInitialization#test_gpu_initialized')
    def test_gpu_initialized(self, devices, reporting):
        render_nodes = [d for d in devices['drm'] if d['name'].startswith('renderD')]
        gpu = require(render_nodes, 'GPU render node', driver='panfrost', reporting=reporting)
        with reporting.step('Verify the GPU render node has a character device'):
            assert gpu['devnode'], f'GPU character device missing: {gpu}'


@allure.epic('Platform')
@allure.feature('Processor initialization')
@pytest.mark.fone_metadata(
    test_type='Functional',
    component='CPU',
    suite='Hardware',
    level='Integration',
    intent='Technical',
    primary_system='CPU Linux',
    systems=('CPU Linux', 'Flipper One Device'),
    interfaces=('Linux Service',),
    release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'),
    criticality='Core',
)
@pytest.mark.usefixtures('engineering_board')
class TestProcessorInitialization:
    @allure.title('Verify all eight CPU cores are online')
    @pytest.mark.fone_identity('9c7899b2531afb2ec18b16da1913559f', testops_id=15195,
        legacy_full_name='tests.product.compute.test_initialization.TestProcessorInitialization#test_cpu_cores_online')
    def test_cpu_cores_online(self, devices, reporting):
        with reporting.step(f'Verify CPU cores {board.CPU_ONLINE} are present and online'):
            reporting.attach_json('CPU online mask', {'online': devices['cpu_online'], 'cpus': devices['cpu']})
            assert devices['cpu_online'] == board.CPU_ONLINE, f'Online CPUs: {devices["cpu_online"]}'
            assert len(devices['cpu']) == board.CPU_COUNT and all(cpu['online'] for cpu in devices['cpu']), devices['cpu']
            assert {cpu['name'] for cpu in devices['cpu']} == {f'cpu{i}' for i in range(board.CPU_COUNT)}, devices['cpu']

    @pytest.mark.parametrize('name,cpus,max_khz', board.CPU_POLICIES, ids=['little-cores', 'big-cores'])
    @allure.title('CPU frequency policy initialization: {name}')
    @pytest.mark.fone_identity('401212318903293bf5415c9f51647005', testops_id=15183,
        legacy_full_name='tests.product.compute.test_initialization.TestProcessorInitialization#test_cpu_frequency_policy')
    def test_cpu_frequency_policy(self, devices, name, cpus, max_khz, reporting):
        policy = require(devices['cpufreq'], f'cpufreq {name}', name=name, cpus=cpus, driver='cpufreq-dt',
                         reporting=reporting)
        with reporting.step(f'Verify {name} allows a maximum of {max_khz} kHz'):
            assert policy['max_khz'] == max_khz, f'{name}: maximum {policy["max_khz"]} kHz, expected {max_khz}'

    @allure.title('Verify Linux sees the installed RAM')
    @pytest.mark.fone_metadata(component='RAM')
    @pytest.mark.fone_identity('b6cfa19864620083625e74cca489d8ae', testops_id=15186,
        legacy_full_name='tests.product.compute.test_initialization.TestProcessorInitialization#test_ram_size')
    def test_ram_size(self, devices, reporting):
        with reporting.step(f'Verify MemTotal is at least {board.MIN_RAM_KB} kB'):
            total, unit = devices['meminfo']['MemTotal'].split()
            reporting.attach_json('Memory size', {'MemTotal': devices['meminfo']['MemTotal']})
            assert unit == 'kB' and int(total) >= board.MIN_RAM_KB, f'MemTotal {total} {unit}'

    @pytest.mark.parametrize('zone', board.THERMAL_ZONES)
    @allure.title('Thermal zone initialization: {zone}')
    @pytest.mark.fone_metadata(component='Thermal')
    @pytest.mark.fone_identity('9253983985e643325128dc43e1f0a66e', testops_id=15185,
        legacy_full_name='tests.product.compute.test_initialization.TestProcessorInitialization#test_thermal_zone_initialized')
    def test_thermal_zone_initialized(self, devices, zone, reporting):
        sensor = require(devices['thermal'], f'thermal zone {zone}', type=zone, reporting=reporting)
        with reporting.step(f'Verify {zone} reads between {board.THERMAL_MC[0] // 1000} and {board.THERMAL_MC[1] // 1000} C'):
            assert sensor['temp'] is not None and board.THERMAL_MC[0] <= sensor['temp'] <= board.THERMAL_MC[1], sensor
