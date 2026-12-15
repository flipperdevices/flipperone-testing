"""Product defects with a filed report.

The case still runs and still checks the product. While the defect is present the
case is reported as an expected failure linked to its report. A strict mark
reports a fix as an unexpected pass, which is the signal to remove the mark.
"""
import allure
import pytest

UCSI_NOT_EXPOSED = ('flipperone-project', 83, 'the MCU firmware does not expose UCSI, so flipper-one-typec has no driver')
USB_MUX_NOT_FOUND = ('flipperone-project', 82, 'the MCU does not find the HD3SS3220 USB-C mux with the CPU off')
HELLO_CLOSE_TIMEOUT = ('flipperone-system-testing', 41, 'a quick Close tap leaves the hosted Hello World app running')


def _reference(issue):
    repo, number, summary = issue
    label = f'{repo}#{number}'
    return f'https://github.com/flipperdevices/{repo}/issues/{number}', label, f'{label}: {summary}'


def marks(issue, *, raises):
    """Marks for a case, or one parameter of a case, that fails only because of this defect."""
    url, label, reason = _reference(issue)
    return [allure.issue(url, label), pytest.mark.xfail(reason=reason, raises=raises, strict=True)]


def expected_failure(issue):
    """End the running case as an expected failure after it observed exactly this defect."""
    url, label, reason = _reference(issue)
    allure.dynamic.issue(url, label)
    pytest.xfail(reason)
