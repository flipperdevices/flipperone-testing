"""Explicit recovery selection, separate from runtime continuity checks."""
from fone_testing.execution.profiles import Selection


MCU_RECOVERY=(Selection('mcu-recovery',(
    'tests/product/firmware/test_mcu_recovery.py::TestMcuRecovery',)),)
