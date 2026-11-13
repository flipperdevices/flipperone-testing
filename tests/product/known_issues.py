"""Product defects with a filed report.

The case still runs and still checks the product. While the defect is present the
case is reported as an expected failure linked to its report; once the product is
fixed the case fails as an unexpected pass, which is the signal to remove the mark.
"""
import allure
import pytest

PROJECT = 'https://github.com/flipperdevices/flipperone-project/issues/'
UCSI_NOT_EXPOSED = (83, 'the MCU firmware does not expose UCSI, so flipper-one-typec has no driver')
USB_MUX_NOT_FOUND = (82, 'the MCU does not find the HD3SS3220 USB-C mux with the CPU off')


def _reason(issue):
    number, summary = issue
    return f'flipperone-project#{number}: {summary}'


def marks(issue, *, raises):
    """Marks for a case, or one parameter of a case, that fails only because of this defect."""
    return [allure.issue(PROJECT + str(issue[0]), f'flipperone-project#{issue[0]}'),
            pytest.mark.xfail(reason=_reason(issue), raises=raises, strict=True)]


def expected_failure(issue):
    """End the running case as an expected failure after it observed exactly this defect."""
    allure.dynamic.issue(PROJECT + str(issue[0]), f'flipperone-project#{issue[0]}')
    pytest.xfail(_reason(issue))
