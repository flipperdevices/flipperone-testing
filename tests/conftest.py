"""Test-owned observations used by product and preparation checks."""
from tests.device_fixtures import (  # noqa: F401
    candidate_preparation, ensure_router_profile, mcu_units_preparation,
    profile_session, user_update_session, verified_candidate_pair, verify_selected_candidate,
)
from tests.mcu_fixtures import (  # noqa: F401
    mcu_observations, begin_mcu_observations, expected_mcu_identity, mcu_continuity_window,
    mcu_log_evidence, mcu_runtime_mode, prepared_mcu_uid, record_mcu_uptime,
)
from tests.workload_fixtures import (  # noqa: F401
    workload_observations, retained_ufs_storage, expected_linux_identity, linux_before_workloads,
    linux_identity, planned_reboot, ufs_write, workload_baseline,
)
