"""The one rule table for recognising and masking credentials in evidence.

Reports and artifacts are published. Every module that writes text or JSON
towards them asks these functions; add a rule here, never beside a caller.
"""
from __future__ import annotations

import json
import re

REDACTED = '[redacted]'

# A JSON key, test parameter or environment variable with such a name holds a credential.
SENSITIVE_KEY = re.compile(
    r'password|passwd|passphrase|psk|secret|token|authorization|credential'
    r'|private.?key|access.?key|api.?key', re.I)

# A flag stored under a credential-like name ("password_required": "no") is not
# a secret. Masking such a word everywhere would shred the rest of the report.
_FLAG_VALUE = re.compile(r'true|false|yes|no|on|off|ok|none|null|\d{1,2}', re.I)

_DEFAULT_CREDENTIALS = re.compile(r'^[^\r\n]*\bdefault[ \t]+credentials\b[^\r\n]*', re.I | re.M)

_VALUE = r'''(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;}]+)'''
# Bounded prefixes keep matching linear on long hyphenated or base64url text.
_TEXT_RULES = (
    # Before the assignment rule, which would take "-p" for the value.
    (re.compile(r'''(?i)(\bsshpass\s+-p\s*)(?:"[^"\r\n]*"|'[^'\r\n]*'|\S+)'''), r'\1' + REDACTED),
    (re.compile(r'(?i)(\b(?:Bearer|Basic)\s+)[A-Za-z0-9._~+/=-]+'), r'\1' + REDACTED),
    (re.compile(r'(?i)(https?://)[^/@\s]+:[^/@\s]+@'), r'\1' + REDACTED + '@'),
    (re.compile(r'-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)', re.S),
     '[redacted private key]'),
    # name=value, name: value and "name value".
    (re.compile(r'''(?i)((?:\b[\w-]{0,64}(?:password|passwd|token|secret|credential|access_key)[\w-]*'''
                r'''|\bSSHPASS(?!\s+-)|\bauthorization)\b["']?\s*(?:[:=]\s*|\s+))''' + _VALUE), r'\1' + REDACTED),
    # Only name=value and name: value: these words are also ordinary option
    # values, as in "key-mgmt wpa-psk".
    (re.compile(r'''(?i)(\b[\w.-]{0,64}(?:psk|passphrase|private[_-]?key|api[_-]?key)[\w-]*["']?\s*[:=]\s*)'''
                + _VALUE), r'\1' + REDACTED),
)


def is_sensitive_key(name):
    return bool(SENSITIVE_KEY.search(str(name)))


def _written_forms(secret):
    """The secret verbatim and as a shell word or a JSON string spells it.

    A command line and a JSON request quote their values: shlex writes an
    apostrophe as ``'"'"'``, twice over for a remote command inside an ssh
    command line, and JSON escapes quotes, backslashes and, by default,
    non-ASCII text. The literal alone never matches there.
    """
    quoted = secret.replace("'", "'\"'\"'")
    return {secret, quoted, quoted.replace("'", "'\"'\"'"),
            json.dumps(secret)[1:-1], json.dumps(secret, ensure_ascii=False)[1:-1]}


def scrub_text(text, secrets=()):
    """Mask known secret literals, including multiline values, and credential notices."""
    if isinstance(secrets, str):
        secrets = (secrets,)
    ranges = [match.span() for match in _DEFAULT_CREDENTIALS.finditer(text)]
    for secret in secrets:
        if isinstance(secret, str) and secret:
            for form in _written_forms(secret):
                ranges.extend(match.span() for match in re.finditer(re.escape(form), text))
    # Match against the original text: replacing a short secret first must not
    # hide a longer secret or the "Default credentials" marker from detection.
    merged = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    output, cursor = [], 0
    for start, end in merged:
        output.extend((text[cursor:start], REDACTED))
        cursor = end
    output.append(text[cursor:])
    return ''.join(output)


def clean_text(text, secrets=()):
    """Mask known literals, then every credential shape recognisable without knowing its value."""
    text = scrub_text(text, secrets)
    for pattern, replacement in _TEXT_RULES:
        text = pattern.sub(replacement, text)
    return text


def scrub_json(value, secrets=()):
    """Preserve JSON keys and types while masking sensitive values recursively."""
    secrets = (secrets,) if isinstance(secrets, str) else tuple(secrets)
    if isinstance(value, dict):
        return {key: REDACTED if is_sensitive_key(key) else scrub_json(item, secrets)
                for key, item in value.items()}
    if isinstance(value, list):
        return [scrub_json(item, secrets) for item in value]
    if isinstance(value, str):
        return scrub_text(value, secrets)
    return value


def _is_secret_literal(value):
    return (isinstance(value, str) and bool(value) and value != REDACTED
            and not _FLAG_VALUE.fullmatch(value))


def sensitive_values(value):
    """Yield the credential literals stored under sensitive keys of a JSON value."""
    if isinstance(value, dict):
        for key, item in value.items():
            if is_sensitive_key(key) and _is_secret_literal(item):
                yield item
            else:
                yield from sensitive_values(item)
    elif isinstance(value, list):
        for item in value:
            yield from sensitive_values(item)


def environment_secrets(environment):
    """Values of the environment variables that carry a credential."""
    return {value for key, value in environment.items()
            if is_sensitive_key(key) and _is_secret_literal(value)}
