"""Shared S3 publication settings for report links and uploads."""
import os
import re
from urllib.parse import urlsplit

DEFAULT_BUCKET = 'bsb-qa-runners-crash-reports'
DEFAULT_REGION = 'eu-central-1'
DEFAULT_PREFIX = 'runner-logs/flipperone-system-tests/allure'


def https_url(value):
    """Validate a public report/provenance link without credentials or query data."""
    if not value:
        return None
    parsed = urlsplit(value)
    if parsed.scheme != 'https' or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('Report links must be HTTPS without credentials or query strings')
    return value


def report_prefix(suite):
    if not isinstance(suite, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', suite):
        raise ValueError('Invalid report suite')
    return os.environ.get('FONE_REPORT_S3_PREFIX', DEFAULT_PREFIX) + '/' + suite
