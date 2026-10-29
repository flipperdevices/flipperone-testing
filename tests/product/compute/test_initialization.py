"""Linux initialization tests for compute."""
import allure
import pytest
from tests.product.linux_assertions import require


pytestmark = [pytest.mark.fone_platform("linux"), pytest.mark.linux_smoke, pytest.mark.device_baseline]


@allure.epic('Graphics & Video')
@allure.feature('GPU initialization')
@pytest.mark.fone_metadata(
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
    def test_gpu_initialized(self, devices, reporting):
        render_nodes = [d for d in devices['drm'] if d['name'].startswith('renderD')]
        gpu = require(render_nodes, 'GPU render node', driver='panfrost', reporting=reporting)
        assert gpu['devnode'], f'GPU character device missing: {gpu}'


@allure.epic('Platform')
@allure.feature('Processor initialization')
@pytest.mark.fone_metadata(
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
class TestProcessorInitialization:
    @allure.title('Verify all eight CPU cores are online')
    def test_cpu_cores_online(self, devices, reporting):
        reporting.attach_json('CPU online mask', {'online': devices['cpu_online'], 'cpus': devices['cpu']})
        assert devices['cpu_online'] == '0-7', f'Online CPUs: {devices["cpu_online"]}'
        assert len(devices['cpu']) == 8 and all(cpu['online'] for cpu in devices['cpu']), devices['cpu']

    @pytest.mark.parametrize('name,cpus,max_khz', [
        ('policy0', '0 1 2 3', 2016000),
        ('policy4', '4 5 6 7', 2208000),
    ], ids=['little-cores', 'big-cores'])
    @allure.title('CPU frequency policy initialization: {name}')
    def test_cpu_frequency_policy(self, devices, name, cpus, max_khz, reporting):
        policy = require(devices['cpufreq'], f'cpufreq {name}', name=name, cpus=cpus, driver='cpufreq-dt',
                         reporting=reporting)
        assert policy['max_khz'] == max_khz, f'{name}: maximum {policy["max_khz"]} kHz, expected {max_khz}'

    @allure.title('Verify Linux sees the installed RAM')
    @pytest.mark.fone_metadata(component='RAM')
    def test_ram_size(self, devices, reporting):
        total, unit = devices['meminfo']['MemTotal'].split()
        reporting.attach_json('Memory size', {'MemTotal': devices['meminfo']['MemTotal']})
        assert unit == 'kB' and int(total) >= 7_900_000, f'MemTotal {total} {unit}'

    @pytest.mark.parametrize('zone', ['package-thermal', 'bigcore-thermal', 'littlecore-thermal', 'gpu-thermal',
                                      'npu-thermal', 'ddr-thermal', 'bq28z620-0'])
    @allure.title('Thermal zone initialization: {zone}')
    @pytest.mark.fone_metadata(component='Thermal')
    def test_thermal_zone_initialized(self, devices, zone, reporting):
        sensor = require(devices['thermal'], zone, type=zone, reporting=reporting)
        # A plausibility window: checkpoints after stress legitimately read up to about 85 C.
        assert sensor['temp'] is not None and -20_000 <= sensor['temp'] <= 105_000, sensor
