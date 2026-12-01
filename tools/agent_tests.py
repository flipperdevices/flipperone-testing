"""Select committed Markdown user stories for a Hermes hardware run."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys


MAX_PROMPT = 8_000
MAX_TIMEOUT_MINUTES = 120
STORIES_PATH = PurePosixPath("docs/agent-tests")
STORY_ID = re.compile(r"[a-z0-9][a-z0-9_-]*(?:/[a-z0-9][a-z0-9_-]*)*")


class SelectionError(ValueError):
    """The requested investigations cannot be selected from this checkout."""


def reporting_variants(body):
    """Optional Markdown catalog; IDs are local to the containing story."""
    section = re.search(r"^## Reporting variants\s*\n(.*?)(?=^## |\Z)", body, re.M | re.S)
    if not section:
        return []
    variants = []
    for line in section[1].splitlines():
        if not line.startswith("|"):
            continue
        columns = [column.strip() for column in line.strip("|").split("|")]
        if columns[0] == "Variant ID" or set(columns[0]) <= {"-", ":", " "}:
            continue
        if (len(columns) != 3 or not STORY_ID.fullmatch(columns[0]) or len(columns[0]) > 120
                or not columns[1] or not columns[2] or columns[0] in {row["id"] for row in variants}):
            raise SelectionError("Reporting variants require unique lowercase IDs, labels and expected observations.")
        variants.append(dict(zip(("id", "label", "expected"), columns)))
    if not variants:
        raise SelectionError("Reporting variants must contain at least one variant.")
    return variants


def session_timeout_seconds(minutes):
    if type(minutes) is not int or not 1 <= minutes <= MAX_TIMEOUT_MINUTES:
        raise SelectionError(f"Session timeout must be a whole number from 1 to {MAX_TIMEOUT_MINUTES} minutes.")
    return minutes * 60


def custom_prompt(raw):
    value = json.loads(raw)
    if not isinstance(value, str) or not 0 < len(value.strip()) <= MAX_PROMPT:
        raise SelectionError(f"Enter a custom prompt of 1–{MAX_PROMPT} characters.")
    return value.strip()


def select_stories(workspace, selection="all", raw_prompt='""'):
    if json.loads(raw_prompt) != "":
        raise SelectionError("Stories mode does not accept a custom prompt; choose prompt mode instead.")
    git = ["git", "-C", str(workspace)]
    revision = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True, timeout=10).strip()
    if os.environ.get("GITHUB_SHA", revision) != revision:
        raise SelectionError("The story revision does not match the workflow run.")
    entries = subprocess.check_output(
        [*git, "ls-tree", "-r", "--format=%(objectmode) %(path)", revision, "--", str(STORIES_PATH) + "/"],
        text=True, timeout=10,
    ).splitlines()
    catalog = {}
    for entry in entries:
        mode, path = entry.split(" ", 1)
        relative = PurePosixPath(path).relative_to(STORIES_PATH)
        if relative.suffix != ".md" or relative.name.lower() == "readme.md":
            continue
        if mode not in ("100644", "100755"):
            raise SelectionError(f"Story must be a regular committed file: {path}")
        identifier = str(relative.with_suffix(""))
        if not STORY_ID.fullmatch(identifier):
            raise SelectionError(f"Invalid story filename: {path}")
        catalog[identifier] = path
    requested = re.split(r"[,\s]+", selection.strip())
    identifiers = sorted(catalog) if requested == ["all"] else [name.removesuffix(".md") for name in requested]
    if not identifiers or not all(identifiers):
        raise SelectionError(f"Select all or at least one story ID from {STORIES_PATH}/.")
    if len(set(identifiers)) != len(identifiers):
        raise SelectionError("Select each story only once.")
    unknown = [name for name in identifiers if name not in catalog]
    if unknown:
        raise SelectionError("Unknown agent story: " + ", ".join(unknown))
    stories = []
    for identifier in identifiers:
        path = catalog[identifier]
        body = subprocess.check_output([*git, "show", f"{revision}:{path}"], timeout=10).decode("utf-8")
        prompt = (
            f"Verify user story {identifier} from {path} at revision {revision}.\n"
            "Check every acceptance criterion and report evidence for each. Missing prerequisites "
            "or unverified criteria require an inconclusive verdict; an observed product defect "
            "requires failed. Do not claim a pass from configuration or test selection alone.\n\n"
            + body
        )
        if not body.strip() or len(prompt) > MAX_PROMPT:
            raise SelectionError(f"Story {identifier} is empty or exceeds the {MAX_PROMPT}-character prompt budget.")
        stories.append({"id": identifier, "source": path, "revision": revision,
                        "sha256": sha256(body.encode("utf-8")).hexdigest(), "prompt": prompt,
                        "variants": reporting_variants(body)})
    return stories


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("stories", "prompt"), required=True)
    parser.add_argument("--stories", default="all", help="all, or comma/space-separated story IDs")
    parser.add_argument("--timeout-minutes", type=int, default=10,
                        help="Per-session deadline, including cleanup and the report (1–120 minutes)")
    args = parser.parse_args()
    try:
        session_timeout_seconds(args.timeout_minutes)
        raw = os.environ.get("HERMES_CI_PROMPT_JSON", '""')
        if args.mode == "prompt":
            custom_prompt(raw)
            selected = [{"id": "custom-prompt"}]
        else:
            selected = select_stories(Path(__file__).resolve().parents[1], args.stories, raw)
        print(json.dumps({"mode": args.mode, "timeout_minutes": args.timeout_minutes, "cases": [
            {key: value for key, value in story.items() if key != "prompt"} for story in selected
        ]}, indent=2))
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(f"Agent test selection failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
