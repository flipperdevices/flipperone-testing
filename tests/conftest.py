"""Shared fixtures; each module names the resource or observation it owns."""
from tests.fixtures.candidate import (  # noqa: F401
    candidate_preparation, mcu_units_preparation, verified_candidate_pair,
    verify_selected_candidate,
)
from tests.fixtures.mcu import (  # noqa: F401
    mcu_observations, begin_mcu_observations, expected_mcu_identity,
    mcu_continuity_window, mcu_log_evidence, mcu_runtime_mode, prepared_mcu_uid,
    record_mcu_uptime,
)
from tests.fixtures.workloads import (  # noqa: F401
    workload_observations, retained_ufs_storage, expected_linux_identity,
    linux_before_workloads, linux_identity, planned_reboot, ufs_write, workload_baseline,
)
from tests.fixtures.applications import run_application  # noqa: F401
from tests.fixtures.profiles import (  # noqa: F401
    product_profile_snapshot, expected_product_profile, profile_helper,
    profile_session, ensure_router_profile,
)
from tests.fixtures.user_update import (  # noqa: F401
    update_selection, linux_update_request, _release_sources, update_builds,
    user_update_session,
)
