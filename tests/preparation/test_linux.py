from labgrid.driver import SSHDriver


def test_linux_ssh_is_usable_after_preparation(env):
    # No skip on unavailable SSH: preparation promised a ready Linux device.
    target = env.get_target('dut0')
    ssh = target.get_driver(SSHDriver)
    assert ssh.run_check('uname -r') == ['7.3.0-rc2-g28eede17bed1']
    assert ssh.run_check('. /etc/os-release; printf "%s\\n" "$BUILD_ID"') == ['1178']
