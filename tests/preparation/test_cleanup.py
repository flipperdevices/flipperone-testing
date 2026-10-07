"""No firmware API call: cleanup must also cover ordinary SSH test jobs."""
import os

from labgrid.driver import SSHDriver


def test_data_is_clean_between_leases(env):
    target = env.get_target('dut0')
    ssh = target.get_driver(SSHDriver)
    paths = '/etc/fo-lab-cleanup-ci /home/user/fo-lab-cleanup-ci'
    ssh.run_check('test ! -e /etc/fo-lab-cleanup-ci && test ! -e /home/user/fo-lab-cleanup-ci')
    stage = os.environ['FO_CLEANUP_STAGE']
    assert stage in ('dirty', 'clean')
    if stage == 'dirty':
        ssh.run_check('sudo -n touch ' + paths)
        ssh.run_check('test -f /etc/fo-lab-cleanup-ci && test -f /home/user/fo-lab-cleanup-ci')
