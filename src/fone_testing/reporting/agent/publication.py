"""Publish the finalized agent report site using the existing S3 publisher."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path
import re
import sys

from fone_testing.reporting.allure import publication as shared
from fone_testing.reporting.allure.config import DEFAULT_BUCKET, DEFAULT_REGION, report_prefix
from fone_testing.reporting.evidence.redaction import environment_secrets, scrub_text


MAX_FILES = 8000
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_SITE_BYTES = 256 * 1024 * 1024
TRACE_FILE = re.compile(
    r"(?:index\.html|journal\.html|execution\.json|summary\.json|manifest\.json"
    r"|events\.jsonl|tool-results\.jsonl"
    r"|actions/(?:T[0-9]{4,}\.json|C[0-9]{4,}(?:-(?:start|result)\.json"
    r"|\.(?:command\.sh|stdin\.txt|stdout\.txt|stderr\.txt))))")
STORY = re.compile(r"[a-z0-9][a-z0-9_-]*(?:/[a-z0-9][a-z0-9_-]*)*")
CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".json": "application/json",
                 ".jsonl": "application/x-ndjson", ".txt": "text/plain; charset=utf-8",
                 ".sh": "text/plain; charset=utf-8"}


def selected_path(relative):
    if relative == "index.html":
        return True
    if relative.startswith("trace/"):
        return bool(TRACE_FILE.fullmatch(relative[6:]))
    if relative.startswith("cases/") and "/trace/" in relative:
        story, asset = relative[6:].rsplit("/trace/", 1)
        return bool(STORY.fullmatch(story) and TRACE_FILE.fullmatch(asset))
    return False


def read_asset(path, expected=None):
    with path.open("rb") as stream:
        body = stream.read(MAX_FILE_BYTES + 1)
    if len(body) > MAX_FILE_BYTES:
        raise shared.PublicationError("A report file exceeds 64 MiB")
    # AWS credentials are only introduced at publication time. Never publish a
    # previously unknown credential if it appears in the selected report bytes.
    text = body.decode("utf-8")
    if scrub_text(text, environment_secrets(os.environ)) != text:
        raise shared.PublicationError("Report contains an unredacted publisher credential")
    digest = hashlib.sha256(body).hexdigest()
    if expected is not None and digest != expected:
        raise shared.PublicationError("Report file differs from its finalized checksum")
    return body, digest


def inventory(directory):
    if directory.is_symlink() or not directory.is_dir():
        raise shared.PublicationError("Input must be a regular report directory")
    root = directory.resolve()
    files, total, manifests = [], 0, {}
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory).as_posix()
        if path.is_symlink() and (relative in {"trace", "cases"} or
                                  relative.startswith(("trace/", "cases/"))):
            raise shared.PublicationError("Report trace paths must not be symlinks")
        if not selected_path(relative):
            continue
        if path.is_symlink() or any(parent.is_symlink() for parent in path.parents if parent.is_relative_to(directory)):
            raise shared.PublicationError("Report files and their directories must not be symlinks")
        if not path.is_file() or not path.resolve().is_relative_to(root):
            raise shared.PublicationError("Selected report asset must be a regular file inside the report")
        size = path.stat().st_size
        total += size
        if size > MAX_FILE_BYTES or total > MAX_SITE_BYTES or len(files) >= MAX_FILES:
            raise shared.PublicationError("Report site exceeds publication limits")
        body, digest = read_asset(path)
        if relative != "index.html":
            trace = next(parent for parent in path.parents if parent.name == "trace")
            if trace not in manifests:
                manifest = trace / "manifest.json"
                if manifest.is_symlink() or not manifest.is_file():
                    raise shared.PublicationError("Trace is not finalized; publication requires its manifest")
                manifests[trace] = {name.replace("\\", "/"): value for name, value in
                                    json.loads(read_asset(manifest)[0])["sha256"].items()}
            if path.name != "manifest.json":
                expected = manifests[trace].get(path.relative_to(trace).as_posix())
                if expected != digest:
                    raise shared.PublicationError("Trace asset differs from its finalized manifest")
        files.append({"path": path, "relative": relative, "sha256": digest, "size": len(body)})
    if not any(item["relative"] == "index.html" and item["size"] for item in files):
        raise shared.PublicationError("Report entry index.html is missing or empty")
    return files


def publish_site(client, files, bucket, region, base, key, *, workers=8):
    prefix = key.removesuffix("index.html")

    def upload(item):
        body, digest = read_asset(item["path"], item["sha256"])
        asset_key = prefix + item["relative"]
        url = shared.public_url(bucket, region, base, asset_key)
        content_type = CONTENT_TYPES[item["path"].suffix]
        reused = shared.put_report(client, bucket, asset_key, body, digest, content_type=content_type)
        shared.verify_public(url, body, accept=content_type.split(";", 1)[0])
        return int(reused)

    assets = [item for item in files if item["relative"] != "index.html"]
    # Create one SDK client in the caller, then share it with bounded workers.
    # Dependencies are uploaded and verified before exposing the entry page.
    executor = ThreadPoolExecutor(max_workers=workers)
    try:
        futures = [executor.submit(upload, item) for item in assets]
        reused = sum(future.result() for future in as_completed(futures))
    finally:
        executor.shutdown(wait=True, cancel_futures=True)
    entry = next(item for item in files if item["relative"] == "index.html")
    return reused + upload(entry)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="Finalized agent report directory")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--bucket", default=DEFAULT_BUCKET)
    parser.add_argument("--region", default=DEFAULT_REGION)
    parser.add_argument("--suite", default="hermes-fone02")
    parser.add_argument("--prefix")
    parser.add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID"))
    parser.add_argument("--run-attempt", default=os.environ.get("GITHUB_RUN_ATTEMPT"))
    parser.add_argument("--public-base-url")
    args = parser.parse_args(argv)
    state = {"schema": 1, "status": "failed", "stage": "configuration", "error": "Publication did not complete"}
    # The receipt is deliberately outside the published selection.
    output, source = args.output.resolve(), args.input.resolve()
    if output.is_relative_to(source) and selected_path(output.relative_to(source).as_posix()):
        print("Publication receipt must not overwrite a report asset", file=sys.stderr)
        return 1
    try:
        shared.write_json(args.output, state)
        key = shared.object_key(report_prefix(args.suite) if args.prefix is None else args.prefix,
                                args.run_id, args.run_attempt)
        url = shared.public_url(args.bucket, args.region, args.public_base_url, key)
        files = inventory(args.input)
        state.update(stage="upload-and-verification", key=key, bucket=args.bucket, region=args.region,
                     files=len(files), size_bytes=sum(item["size"] for item in files))
        shared.write_json(args.output, state)
        reused = publish_site(shared.make_client(args.region), files, args.bucket, args.region,
                              args.public_base_url, key)
        state.update(status="published", stage="complete", report_url=url,
                     verified_files=len(files), reused_files=reused)
        state.pop("error", None)
        shared.write_json(args.output, state)
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
                stream.write(f"report_url={url}\n")
        shared.github_summary(state)
        print(json.dumps({"status": state["status"], "report_url": url, "verified_files": len(files)}))
        return 0
    except Exception as error:
        state.update(status="failed", error=shared.safe_error(error))
        shared.write_json(args.output, state)
        shared.github_summary(state)
        print(state["error"], file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
