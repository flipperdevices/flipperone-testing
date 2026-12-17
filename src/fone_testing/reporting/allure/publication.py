#!/usr/bin/env python3
"""Publish a compact HTML report and its separate, verified evidence downloads."""
from __future__ import annotations

import argparse
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from fone_testing.reporting.evidence.files import MAX_FILE, MAX_TOTAL, read_file, read_json, write_json
from fone_testing.reporting.evidence.redaction import environment_secrets, scrub_text
from fone_testing.reporting.allure.mcu_crashes import stack_name
from fone_testing.reporting.allure.config import DEFAULT_BUCKET, DEFAULT_REGION, report_prefix


MAX_REPORT_BYTES = 16 * 1024 * 1024
CONTENT_TYPE = "text/html; charset=utf-8"
STACK_TYPE = "text/plain; charset=utf-8"


class PublicationError(ValueError):
    pass


def object_key(prefix, run_id, attempt):
    if not all(isinstance(value, str) and re.fullmatch(r"[1-9][0-9]*", value)
               for value in (run_id, attempt)):
        raise PublicationError("Run ID and attempt must be positive decimal IDs")
    if (not isinstance(prefix, str) or len(prefix) > 512 or
            any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", part)
                for part in prefix.split("/"))):
        raise PublicationError("Invalid object prefix; use nonempty path segments without traversal")
    key = f"{prefix}/{run_id}/{attempt}/index.html"
    if len(key.encode()) > 1024:
        raise PublicationError("Object key exceeds the S3 limit")
    return key


def public_url(bucket, region, base, key):
    if (not isinstance(bucket, str) or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket)
            or ".." in bucket):
        raise PublicationError("Invalid S3 bucket name")
    if not isinstance(region, str) or not re.fullmatch(r"[a-z]{2}(?:-[a-z0-9]+)+-\d+", region):
        raise PublicationError("Invalid AWS region")
    base = base or f"https://{bucket}.s3.{region}.amazonaws.com"
    parsed = urlparse(base)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or any(c.isspace() for c in base)
            or any(part in (".", "..") for part in parsed.path.split("/"))):
        raise PublicationError("Public base URL must be HTTPS without credentials, query, or traversal")
    return base.rstrip("/") + "/" + key


def s3_error_code(error):
    response = getattr(error, "response", None)
    if isinstance(response, dict):
        details = response.get("Error")
        if isinstance(details, dict):
            return str(details.get("Code", ""))
    return ""


def put_report(client, bucket, key, body, digest, *, content_type=CONTENT_TYPE, disposition="inline"):
    """A conditional PUT is the only write. A matching existing object is a retry."""
    try:
        client.put_object(Bucket=bucket, Key=key, Body=body, ContentType=content_type,
                          ContentDisposition=disposition, ServerSideEncryption="AES256",
                          Metadata={"sha256": digest}, IfNoneMatch="*")
        return False
    except Exception as error:
        if s3_error_code(error) not in ("PreconditionFailed", "412"):
            raise
    existing = client.head_object(Bucket=bucket, Key=key)
    if (existing.get("Metadata", {}).get("sha256") != digest
            or existing.get("ContentLength") != len(body)):
        raise PublicationError("An object with different content already exists; refusing overwrite")
    return True


def verify_public(url, body, *, opener=None, accept="text/html"):
    """A bounded, anonymous GET must return the exact uploaded bytes."""
    opener = opener or urlopen
    request = Request(url, headers={"Accept": accept, "User-Agent": "flipperone-system-tests-report/1"})
    deadline = time.monotonic() + 30
    with opener(request, timeout=15) as response:
        if response.status != 200:
            raise PublicationError("Public report did not return HTTP 200")
        length = response.headers.get("Content-Length")
        if length is not None and length != str(len(body)):
            raise PublicationError("Public report Content-Length differs from the uploaded report")
        chunks, total = [], 0
        # read1 returns available bytes after one buffered read, allowing an
        # overall deadline even when a server continuously trickles bytes.
        read = getattr(response, "read1", response.read)
        while total <= len(body):
            if time.monotonic() >= deadline:
                raise PublicationError("Public report verification exceeded its time budget")
            chunk = read(min(65536, len(body) + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        observed = b"".join(chunks)
    if len(observed) != len(body) or hashlib.sha256(observed).digest() != hashlib.sha256(body).digest():
        raise PublicationError("Public report content does not match the uploaded SHA-256")


class EvidenceLinks(HTMLParser):
    """The report's local evidence links, independent of generator metadata."""
    def __init__(self, body):
        super().__init__()
        self.paths = set()
        self.feed(body.decode('utf-8'))

    def handle_starttag(self, tag, attrs):
        if tag != 'a':
            return
        href = dict(attrs).get('href') or ''
        if href.startswith(('evidence/', './evidence/')):
            self.paths.add(href.removeprefix('./'))


def evidence_files(html, body):
    """Check the generated inventory before publishing any evidence."""
    directory = html.parent / 'evidence'
    audit = html.parent / 'generation-audit.json'
    try:
        links = EvidenceLinks(body).paths
        evidence = read_json(audit).get('evidence') if audit.exists() else None
        if not evidence:
            if directory.exists() or links:
                raise ValueError('Evidence downloads have no generation inventory')
            return []
        expected = {
            'run-evidence.zip': ('application/zip', MAX_TOTAL + MAX_FILE, evidence.get('zip_bytes'), evidence.get('zip_sha256')),
            'evidence-index.json': ('application/json', MAX_FILE, evidence.get('manifest_bytes'), evidence.get('manifest_sha256')),
        }
        for number, stack in enumerate(evidence.get('stacks', []), 1):
            expected[stack_name(number)] = (STACK_TYPE, MAX_FILE, stack.get('bytes'), stack.get('sha256'))
        if (links != {'evidence/run-evidence.zip', 'evidence/evidence-index.json'}
                or evidence.get('delivery') != 'external'
                or evidence.get('archive') != 'evidence/run-evidence.zip'
                or evidence.get('manifest') != 'evidence/evidence-index.json'
                or directory.is_symlink() or not directory.is_dir()
                or {path.name for path in directory.iterdir()} != set(expected)):
            raise ValueError('Invalid evidence inventory')
        files = []
        for name, (mime, limit, size, checksum) in expected.items():
            content = read_file(directory / name, root=directory, limit=limit)
            if len(content) != size or hashlib.sha256(content).hexdigest() != checksum:
                raise ValueError('Evidence bytes differ from the generation inventory')
            files.append((name, content, checksum, mime))
        return files
    except (OSError, ValueError, TypeError, AttributeError):
        raise PublicationError('Evidence downloads are missing, unsafe or differ from the generated report') from None


def make_client(region):
    import boto3
    from botocore.config import Config
    # Bound SDK calls; rerunning this publisher safely retries the conditional PUT.
    return boto3.client("s3", region_name=region, config=Config(
        connect_timeout=5, read_timeout=15, retries={"total_max_attempts": 1, "mode": "standard"}))


def safe_error(error):
    if isinstance(error, PublicationError):
        message = str(error)
    elif isinstance(error, HTTPError):
        message = f"Public report verification failed (HTTP {error.code})"
    elif isinstance(error, URLError):
        message = "Public report verification failed (network error)"
    elif isinstance(error, ImportError):
        message = "The runner image needs boto3 and botocore with conditional PutObject support"
    elif type(error).__name__ == "ParamValidationError":
        message = "S3 request validation failed; use an SDK supporting PutObject IfNoneMatch"
    else:
        code = s3_error_code(error)
        if re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", code):
            message = f"S3 request failed ({code})"
        else:
            message = f"Publication failed ({type(error).__name__})"
    return scrub_text(message, environment_secrets(os.environ))


def github_summary(state):
    path = os.getenv("GITHUB_STEP_SUMMARY")
    if not path:
        return
    text = (f"S3 report publication: **published** — [HTML report]({state['report_url']})\n"
            if state["status"] == "published" else
            f"S3 report publication: **failed** — {state['error']}\n")
    with open(path, "a") as stream:
        stream.write("\n" + text + "\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("test-results/report-publication.json"))
    parser.add_argument("--bucket", default=DEFAULT_BUCKET)
    parser.add_argument("--region", default=DEFAULT_REGION)
    parser.add_argument("--suite", default="nightly-linux")
    parser.add_argument("--prefix", help="Override the configured S3 prefix including the suite")
    parser.add_argument("--run-id", default=os.getenv("GITHUB_RUN_ID"))
    parser.add_argument("--run-attempt", default=os.getenv("GITHUB_RUN_ATTEMPT"))
    parser.add_argument("--public-base-url")
    args = parser.parse_args(argv)
    state = {"schema": 1, "status": "failed", "stage": "configuration",
             "error": "Publication did not complete"}
    if args.input.resolve() == args.output.resolve():
        print("Publication output must not overwrite the HTML input", file=sys.stderr)
        return 1
    try:
        # A kill/timeout must leave an explicitly unsuccessful state on disk.
        write_json(args.output, state)
        prefix = report_prefix(args.suite) if args.prefix is None else args.prefix
        key = object_key(prefix, args.run_id, args.run_attempt)
        url = public_url(args.bucket, args.region, args.public_base_url, key)
        if args.input.is_symlink() or not args.input.is_file() or args.input.suffix.lower() != ".html":
            raise PublicationError("Input must be one regular HTML file")
        if not 0 < args.input.stat().st_size <= MAX_REPORT_BYTES:
            raise PublicationError("HTML report must be nonempty and at most 16 MiB")
        body = args.input.read_bytes()
        if not 0 < len(body) <= MAX_REPORT_BYTES:
            raise PublicationError("HTML report changed size while reading")
        downloads = evidence_files(args.input, body)
        digest = hashlib.sha256(body).hexdigest()
        state.update(bucket=args.bucket, region=args.region, key=key, sha256=digest,
                     size_bytes=len(body), stage="upload")
        write_json(args.output, state)
        client = make_client(args.region)
        if downloads:
            state['evidence'] = []
        for name, content, checksum, mime in downloads:
            evidence_key = key.rsplit('/', 1)[0] + '/evidence/' + name
            evidence_url = public_url(args.bucket, args.region, args.public_base_url, evidence_key)
            state.update(stage='evidence-upload')
            write_json(args.output, state)
            disposition = 'inline' if mime == STACK_TYPE else f'attachment; filename="{name}"'
            reused = put_report(client, args.bucket, evidence_key, content, checksum,
                                content_type=mime, disposition=disposition)
            state.update(stage='evidence-verification')
            write_json(args.output, state)
            verify_public(evidence_url, content, accept=mime)
            state['evidence'].append({'name': name, 'key': evidence_key, 'url': evidence_url,
                                      'sha256': checksum, 'size_bytes': len(content), 'idempotent': reused})
        # Publish the entry point only after all evidence is available.
        state.update(stage='upload')
        write_json(args.output, state)
        idempotent = put_report(client, args.bucket, key, body, digest)
        state.update(uploaded=True, idempotent=idempotent, stage="public-verification")
        write_json(args.output, state)
        verify_public(url, body)
        state.update(status="published", stage="complete", report_url=url)
        state.pop("error")
        write_json(args.output, state)
        if os.getenv("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
                stream.write(f"report_url={url}\n")
        github_summary(state)
        print(json.dumps({"status": "published", "report_url": url, "idempotent": idempotent}))
        return 0
    except Exception as error:
        state.update(status="failed", error=safe_error(error))
        state.pop("report_url", None)
        try:
            write_json(args.output, state)
            github_summary(state)
        except OSError:
            print("Could not save publication status", file=sys.stderr)
        print(state["error"], file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
