"""Linux initialization tests for compute."""
import allure
import pytest
from tests.product.linux_assertions import require


pytestmark = [pytest.mark.fo_platform("linux"), pytest.mark.linux_smoke, pytest.mark.device_baseline]


class TestComputeInitialization:
    @allure.epic('Graphics & Video')
    @allure.feature('GPU initialization')
    @pytest.mark.fo_metadata(
        component='GPU', suite='Hardware', level='Integration',
        intent="Technical", primary_system='CPU Linux', systems=('CPU Linux', 'Flipper One Device'),
        interfaces=('Linux Service',), release_lanes=('Smoke', 'RC', 'Regression', 'Nightly'), criticality='High',
    )
    @allure.title('Verify the GPU driver and render node')
    def test_gpu_initialized(self, devices, reporting):
        render_nodes = [d for d in devices['drm'] if d['name'].startswith('renderD')]
        gpu = require(render_nodes, 'GPU render node', driver='panfrost', reporting=reporting)
        assert gpu['devnode'], f'GPU character device missing: {gpu}'
