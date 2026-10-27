"""Bounded publication boundary for native pytest/Allure records."""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
from fone_testing.reporting.evidence.probe import scrub_json, scrub_text
from fone_testing.reporting.evidence.files import is_link, open_readonly
from fone_testing.runtime.artifacts import read_json, write_json as write_artifact_json
import xml.etree.ElementTree as ET

MAX_FILE = 8 * 1024 * 1024
MAX_TOTAL = 64 * 1024 * 1024
MAX_FILES = 4096
SENSITIVE = re.compile(r'password|passwd|secret|token|authorization|credential|access.?key', re.I)
VOLATILE = re.compile(r'^(?:run[ _-]?id|build[ _-]?id|rootfs|kernel|commit|version|lease|ready|environment)$', re.I)
RAW_CAPTURE = re.compile(r'(?:raw[ _-]*(?:uart|serial|console)|(?:uart|serial|console)[ _-]*(?:raw|rx|tx|capture)|serial\.jsonl)', re.I)
MIME = {'application/json': '.json', 'text/plain': '.txt', 'text/csv': '.csv', 'image/svg+xml': '.svg'}


class SanitizationError(ValueError):
    pass


def safe_attachment_path(path, *, root=None, limit=MAX_FILE):
    """Return a bounded regular file; refuse symlinks, including ancestors."""
    path = Path(path).absolute()
    if any(is_link(p) for p in (path, *path.parents)):
        raise SanitizationError('Symlink evidence is not permitted')
    if root is not None and path.parent != Path(root).absolute():
        raise SanitizationError('Attachment must be a direct child of the results directory')
    if not path.is_file() or not 0 <= path.stat().st_size <= limit:
        raise SanitizationError('Evidence must be a bounded regular file')
    return path


def read_file(path, *, root=None, limit=MAX_FILE):
    path = safe_attachment_path(path, root=root, limit=limit)
    with os.fdopen(open_readonly(path), 'rb') as stream:
        body = stream.read(limit + 1)
    if len(body) > limit:
        raise SanitizationError('Evidence exceeds its size limit')
    return body


def parse_json(body):
    def pairs(items):
        out = {}
        for key, value in items:
            if key in out:
                raise SanitizationError('Duplicate JSON key')
            out[key] = value
        return out
    def invalid(_):
        raise SanitizationError('Non-finite JSON value')
    try:
        return json.loads(body, object_pairs_hook=pairs, parse_constant=invalid)
    except (ValueError, UnicodeError, RecursionError):
        raise SanitizationError('Invalid JSON evidence') from None


def write_json(path, value):
    body = json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + '\n'
    write_text(path, body)


def write_text(path, body):
    path = Path(path)
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(body)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


class Sanitizer:
    def __init__(self, secrets=()):
        self.secrets = set()
        for secret in secrets:
            self.register_secret(secret)

    def register_secret(self, value):
        if isinstance(value, str) and value and value != '[redacted]':
            self.secrets.add(value)

    def discover(self, value):
        if isinstance(value, dict):
            for key, item in value.items():
                if SENSITIVE.search(str(key)) and isinstance(item, str):
                    self.register_secret(item)
                self.discover(item)
        elif isinstance(value, list):
            for item in value:
                self.discover(item)

    @classmethod
    def from_environment(cls, environment=None):
        environment = os.environ if environment is None else environment
        result = cls(value for key, value in environment.items() if SENSITIVE.search(key))
        lease = environment.get('FO_LEASE')
        if lease:
            # The lease is used only to learn secret literals, never attached.
            result.discover(parse_json(read_file(lease, limit=1024 * 1024)))
        return result

    def clean_text(self, value):
        if not isinstance(value, str):
            raise SanitizationError('Text attachment must be text')
        if len(value.encode('utf-8')) > MAX_FILE:
            raise SanitizationError('Text exceeds its size limit')
        from fone_testing.reporting.evidence.probe import scrub_text
        value = scrub_text(value, self.secrets)
        value = re.sub(r'(?i)(\b(?:Bearer|Basic)\s+)[A-Za-z0-9._~+/=-]+', r'\1[redacted]', value)
        value = re.sub(r'(?i)(https?://)[^/@\s]+:[^/@\s]+@', r'\1[redacted]@', value)
        value = re.sub(r'''(?ix)((?:\b[\w-]*(?:password|passwd|token|secret|credential|access_key)[\w-]*|\bSSHPASS|\bauthorization)\b["']?\s*(?:[:=]\s*|\s+))(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;}]+)''', r'\1[redacted]', value)
        value = re.sub(r'''(?i)(\bsshpass\s+-p\s*)(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s]+)''', r'\1[redacted]', value)
        return value

    def clean_json(self, value, _depth=0):
        if _depth > 40:
            raise SanitizationError('Evidence nesting exceeds its limit')
        if isinstance(value, dict):
            return {self.clean_text(str(key)): '[redacted]' if SENSITIVE.search(str(key)) else self.clean_json(item, _depth + 1)
                    for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            if len(value) > 100000:
                raise SanitizationError('Evidence list exceeds its limit')
            return [self.clean_json(item, _depth + 1) for item in value]
        if isinstance(value, str):
            return self.clean_text(value)
        if value is None or isinstance(value, (bool, int)):
            return value
        if isinstance(value, float) and math.isfinite(value):
            return value
        raise SanitizationError('Unsupported JSON evidence value')

    def clean_result(self, value):
        self.discover(value)
        for parameter in value.get('parameters') or []:
            if SENSITIVE.search(str(parameter.get('name', ''))):
                self.register_secret(parameter.get('value'))
        result = self.clean_json(value)
        if result.get('parameters'):
            result['parameters'] = [p for p in result['parameters']
                                    if p.get('name') != '_fone_profile_case']
        # Preserve existing history when moving product checks into their suites.
        # Runtime parameters still keep Linux, MCU and integration histories apart.
        for current, stable in (
            ('tests.integration.test_nightly', 'tests.nightly.test_linux'),
            ('tests.linux.test_devices.TestLinuxDevices', 'tests.preparation.test_linux_devices'),
        ):
            full_name = result.get('fullName', '')
            if isinstance(full_name, str) and full_name.startswith((current + '#', current + '.')):
                result['fullName'] = stable + full_name[len(current):]
                result['testCaseId'] = hashlib.md5(result['fullName'].encode()).hexdigest()
                break
        for parameter in result.get('parameters') or []:
            name = str(parameter.get('name', ''))
            if SENSITIVE.search(name) or VOLATILE.fullmatch(name):
                parameter['excluded'] = True
            if SENSITIVE.search(name) or name.lower() in ('lease', 'ready', 'environment'):
                parameter['value'] = '[redacted]'
        if result.get('fullName'):
            identity = [result['fullName'], sorted((str(p.get('name')), str(p.get('value')))
                        for p in result.get('parameters') or [] if not p.get('excluded'))]
            result['historyId'] = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
        return result

    def validate_attachment(self, attachment):
        if not isinstance(attachment, dict):
            raise SanitizationError('Invalid attachment record')
        source, mime = attachment.get('source'), attachment.get('type')
        if (not isinstance(source, str) or '/' in source or '\\' in source or
                not re.fullmatch(r'[A-Za-z0-9_-]+-attachment\.(?:txt|json|csv|svg)', source)):
            raise SanitizationError('Unsafe attachment filename')
        if mime not in MIME or not source.endswith(MIME[mime]):
            raise SanitizationError('Unsupported attachment type')
        if RAW_CAPTURE.search(str(attachment.get('name', ''))):
            raise SanitizationError('Raw console captures are not report attachments')
        return source

    def clean_svg(self, text):
        """Allow generated charts, not active SVG documents or external resources."""
        text = self.clean_text(text)
        if '<!DOCTYPE' in text.upper() or '<!ENTITY' in text.upper():
            raise SanitizationError('SVG entities are not permitted')
        try:
            tree = ET.fromstring(text)
        except ET.ParseError:
            raise SanitizationError('Invalid SVG attachment') from None
        allowed = {'svg', 'g', 'path', 'polyline', 'polygon', 'line', 'text', 'tspan', 'title',
                   'desc', 'style', 'rect', 'circle', 'ellipse', 'defs', 'clipPath'}
        if tree.tag.rsplit('}', 1)[-1] != 'svg':
            raise SanitizationError('Expected SVG chart')
        for element in tree.iter():
            if element.tag.rsplit('}', 1)[-1] not in allowed:
                raise SanitizationError('Active or unsupported SVG content')
            if element.tag.rsplit('}', 1)[-1] == 'style' and re.search(r'url\s*\(|@import', element.text or '', re.I):
                raise SanitizationError('External SVG styles are not permitted')
            for key, value in element.attrib.items():
                key = key.rsplit('}', 1)[-1].lower()
                if key.startswith('on') or key in ('href', 'src') or re.search(r'url\s*\(|javascript:', value, re.I):
                    raise SanitizationError('External or active SVG attributes are not permitted')
        return text

    def sanitize_results(self, directory):
        directory = Path(directory).absolute()
        if any(is_link(p) for p in (directory, *directory.parents)) or not directory.is_dir():
            raise SanitizationError('Results must be a regular directory')
        files = list(directory.iterdir())
        if len(files) > MAX_FILES:
            raise SanitizationError('Too many result files')
        bodies, records = {}, {}
        for path in files:
            body = read_file(path, root=directory)
            bodies[path.name] = body
            if sum(map(len, bodies.values())) > MAX_TOTAL:
                raise SanitizationError('Results exceed the total size limit')
            if (re.fullmatch(r'[A-Za-z0-9_-]+-(?:result|container|perf)\.json', path.name)
                    or path.name in ('fone-run.json', 'fone-metrics.json')):
                records[path.name] = parse_json(body)
                self.discover(records[path.name])
                if path.name.endswith('-perf.json'):
                    value = records[path.name]
                    if (not isinstance(value, list) or any(not isinstance(m, dict) or
                            not all(isinstance(m.get(k), str) and m[k] for k in ('id', 'key')) or
                            not all(isinstance(m.get(k), (int, float)) and not isinstance(m[k], bool) and math.isfinite(m[k])
                                    for k in ('value', 'start', 'stop')) for m in value)):
                        raise SanitizationError('Performance records require finite numeric samples')
                elif not isinstance(records[path.name], dict):
                    raise SanitizationError('Expected a JSON object')
            elif not re.fullmatch(r'[A-Za-z0-9_-]+-attachment\.(?:txt|json|csv|svg)', path.name):
                raise SanitizationError('Unexpected file in native results directory')
        referenced = {}
        def visit(value):
            if isinstance(value, dict):
                attachments = value.get('attachments') or []
                if not isinstance(attachments, list):
                    raise SanitizationError('Native attachments must be a list')
                for attachment in attachments:
                    source = self.validate_attachment(attachment)
                    referenced[source] = attachment['type']
                for item in value.values():
                    visit(item)
            elif isinstance(value, list):
                for item in value:
                    visit(item)
        for name, value in records.items():
            # Metadata and metrics can contain an attachment count. Only the
            # official result/container schema owns attachment references.
            if name.endswith(('-result.json', '-container.json')):
                visit(value)
        if set(bodies) - set(records) != set(referenced):
            raise SanitizationError('Missing or unreferenced native attachment')
        # Validate everything before rewriting any file.
        cleaned = {}
        for name, value in records.items():
            value = self.clean_result(value) if isinstance(value, dict) else self.clean_json(value)
            cleaned[name] = json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + '\n'
        for name, mime in referenced.items():
            try:
                text = bodies[name].decode('utf-8')
            except UnicodeError:
                raise SanitizationError('Attachments must be UTF-8 text') from None
            cleaned[name] = (json.dumps(self.clean_json(parse_json(text)), ensure_ascii=False, indent=2) + '\n'
                             if mime == 'application/json' else self.clean_svg(text) if mime == 'image/svg+xml'
                             else self.clean_text(text))
        for name, text in cleaned.items():
            write_text(directory / name, text)
        return {'status': 'passed', 'files': len(files), 'attachments': len(referenced),
                'automatic_capture': False, 'raw_uart_exported': False, 'sanitizer_source': 'fone-native-v1'}


def sanitize_results(directory, sanitizer=None):
    return (sanitizer or Sanitizer.from_environment()).sanitize_results(directory)


def sanitize_artifact(path, secrets):
    if path.suffix == '.json':
        write_artifact_json(path, scrub_json(read_json(path), secrets))
    elif path.suffix == '.jsonl':
        rows = [scrub_json(json.loads(row), secrets) for row in path.read_text().splitlines()]
        path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    elif path.suffix == '.xml':
        tree = ET.parse(path)
        for element in tree.iter():
            element.attrib = {key: scrub_text(value, secrets) for key, value in element.attrib.items()}
            for field in ('text', 'tail'):
                value = getattr(element, field)
                if value is not None:
                    setattr(element, field, scrub_text(value, secrets))
        tree.write(path, encoding='utf-8', xml_declaration=True)
    else:
        path.write_text(scrub_text(path.read_text(errors='replace'), secrets))
