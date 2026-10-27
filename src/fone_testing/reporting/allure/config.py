"""Shared S3 publication settings for report links and uploads."""
import os
import re

DEFAULT_BUCKET = 'bsb-qa-runners-crash-reports'
DEFAULT_REGION = 'eu-central-1'
DEFAULT_PREFIX = 'runner-logs/flipperone-system-tests/allure'


def report_prefix(suite):
    if not isinstance(suite, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', suite):
        raise ValueError('Invalid report suite')
    return os.environ.get('FONE_REPORT_S3_PREFIX', DEFAULT_PREFIX) + '/' + suite
