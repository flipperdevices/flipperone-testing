"""GitHub Actions crash details from the sanitized audit and verified publication."""
import re

from fone_testing.reporting.evidence.files import read_json
from .config import https_url
from .mcu_crashes import stack_name


def _code(value):
    # Keep test parameters and firmware strings inside a single Markdown span.
    text = ' '.join(str(value).split()).replace('`', "'")
    return f"`{text[:160]}`"


def _link(label, url):
    if not url or re.search(r'[\s()<>\\]', url):
        return ''
    try:
        return f'[{label}]({https_url(url)})'
    except ValueError:
        return ''


def report_links(directory, *, rendered, published, artifact_url):
    crashes = read_json(directory / 'audit.json').get('mcu_crashes', []) if rendered else []
    if not crashes:
        link = _link('Download report and sanitized evidence', artifact_url)
        return link + '\n' if link else ''
    urls = {}
    links = []
    if published:
        state = read_json(directory / 'publication.json')
        if state['status'] == 'published':
            urls = {item['name']: item['url'] for item in state.get('evidence', [])}
            links = [_link('Allure report', state['report_url']),
                     _link('Diagnostics ZIP', urls.get('run-evidence.zip')),
                     _link('Evidence index', urls.get('evidence-index.json'))]
    lines = [f'### MCU crashes ({len(crashes)})', '']
    for number, crash in enumerate(crashes, 1):
        details = [_code(crash['kind'])]
        if crash.get('test'):
            details.append(_code(crash['test']))
        if crash['version'] != 'Unknown':
            details.append('MCU ' + _code(crash['version']))
        if crash.get('recovered') is True:
            details.append('DUT recovered')
        elif crash.get('recovered') is False:
            details.append('**DUT recovery failed**')
        trace = _link('Stack trace', urls.get(stack_name(number)))
        if trace:
            details.append(trace)
        lines.append('- ' + ' · '.join(details))
    lines.append('')
    links.append(_link('GitHub artifact', artifact_url))
    lines.append(' · '.join(filter(None, links)) or 'No diagnostic artifacts were published.')
    return '\n'.join(lines) + '\n'
