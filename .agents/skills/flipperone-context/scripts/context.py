#!/usr/bin/env python3
"""Read-only inventory of the repositories that sit next to this one."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys


def redact(text):
    """Hide credentials embedded in a remote URL."""
    return re.sub(r"(?i)(https?://)[^/@\s]+:[^/@\s]+@", r"\1[redacted]@", text)


def git(path, *args):
    proc = subprocess.run(
        ["git", "--no-optional-locks", "-C", str(path), *args],
        capture_output=True, text=True, timeout=30, check=False,
    )
    if proc.returncode:
        return {"error": redact(proc.stderr.strip()), "exit_code": proc.returncode}
    return redact(proc.stdout.strip())


def default_root():
    """Parent directory of the repository that contains this script."""
    top = git(Path(__file__).resolve().parent, "rev-parse", "--show-toplevel")
    if isinstance(top, str) and top:
        return Path(top).parent
    return Path.cwd()


def inventory(args):
    root = args.root.resolve()
    if not root.is_dir():
        raise ValueError(f"Workspace absent: {root}")
    if args.repo:
        directories = []
        for name in args.repo:
            path = root / name
            if Path(name).name != name or not path.is_dir() or path.resolve().parent != root:
                raise ValueError(f"Not a direct workspace directory: {name}")
            directories.append(path)
    else:
        directories = sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))
    entries = []
    for path in directories:
        entry = {"directory": path.name}
        if path.is_symlink():
            entry.update(kind="symlink", target=str(path.resolve()))
        elif (path / ".git").exists():
            entry.update(
                # A linked worktree has a .git file; its clone is common_git_dir.
                kind="git-worktree" if (path / ".git").is_file() else "git",
                origin=git(path, "config", "--get", "remote.origin.url"),
                head=git(path, "log", "-1", "--format=%h %cs %s"),
                common_git_dir=git(path, "rev-parse", "--git-common-dir"),
                status=git(path, "status", "--short", "--branch", "--untracked-files=normal"),
            )
        else:
            entry.update(kind="directory-without-own-git")
        entries.append(entry)
    print(json.dumps({
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "root": str(root),
        "network": "not accessed; remote refs may be stale",
        "entries": entries,
    }, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=None,
                        help="Workspace directory; default: parent of this repository")
    commands = parser.add_subparsers(dest="command", required=True)
    repos = commands.add_parser("repos", help="Local git HEAD and status; no fetch, no writes")
    repos.add_argument("--repo", action="append", help="Direct child directory; repeat to select several")
    repos.set_defaults(handler=inventory)
    args = parser.parse_args()
    if args.root is None:
        args.root = default_root()
    try:
        args.handler(args)
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        print(f"context: {redact(str(exc))}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
