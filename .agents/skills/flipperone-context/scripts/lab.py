#!/usr/bin/env python3
"""Read-only look at the labs described in your environments file.

The file is yours and stays outside the repository; its format is shown in
assets/environments.example.toml. Nothing here changes a lab: the commands
read the service status, its logs and the GitHub run list.
"""

import argparse
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tomllib

SKILL = Path(__file__).resolve().parent.parent
EXAMPLE = SKILL / "assets" / "environments.example.toml"
DEFAULT_FILE = Path.home() / ".config" / "flipperone" / "environments.toml"
ENV_VAR = "FLIPPERONE_ENVIRONMENTS"
KINDS = ("fo-lab", "direct")
LOG_FILES = ("events.jsonl", "serial.jsonl", "session.json", "crash_detected.flag")
SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
ACTIVE = ("queued", "in_progress", "waiting", "pending", "requested")


class Problem(Exception):
    pass


def environments_path(args):
    if args.environments:
        return args.environments
    if os.environ.get(ENV_VAR):
        return Path(os.environ[ENV_VAR])
    return DEFAULT_FILE


def load(args):
    path = environments_path(args).expanduser()
    if not path.is_file():
        raise Problem(
            f"No environments file at {path}.\n"
            f"Copy {EXAMPLE} there (or set {ENV_VAR}) and describe your own environments.\n"
            "Do not guess hosts: ask the person which lab they mean."
        )
    with path.open("rb") as stream:
        data = tomllib.load(stream)
    environments = {name: entry for name, entry in data.items() if isinstance(entry, dict)}
    for name, entry in environments.items():
        if entry.get("kind") not in KINDS:
            raise Problem(f"{path}: [{name}] kind must be one of {', '.join(KINDS)}")
    return path, environments


def pick(args, kind=None):
    path, environments = load(args)
    entry = environments.get(args.name)
    if entry is None:
        raise Problem(f"{path} has no [{args.name}]; it has: {', '.join(environments) or 'nothing'}")
    if kind and entry["kind"] != kind:
        raise Problem(f"[{args.name}] is kind {entry['kind']!r}: there is no {kind} service to query")
    return path, entry


def safe(value, what):
    if not SAFE_NAME.fullmatch(value):
        raise Problem(f"Unexpected characters in {what}: {value!r}")
    return value


def shell_vars(entry):
    """The entry's settings as shell assignments for the remote script."""
    values = {
        "SERVICE": entry.get("service", ""),
        "DIR": entry.get("service_dir", ""),
        "CONFIG": entry.get("config", ""),
        "LOGS": entry.get("log_dir", ""),
        "PORT": str(int(entry.get("status_port", 0) or 0)),
        "DEPLOYED": entry.get("deployed_file", ""),
        "SUDO": "sudo -n" if entry.get("sudo") else "",
    }
    return "".join(f"{key}={shlex.quote(str(value))}\n" for key, value in values.items())


PRELUDE = r"""
set -u
section() { printf '\n== %s ==\n' "$1"; }
fo_lab() {
    ( [ -z "$DIR" ] || cd "$DIR" || exit 1
      $SUDO env ${DIR:+PYTHONPATH="$DIR"} python3 -m fo_lab "$@" ${CONFIG:+--config "$CONFIG"} )
}
"""

STATUS = r"""
if [ -n "$SERVICE" ]; then
    section "service $SERVICE"
    systemctl show "$SERVICE" --no-pager -p ActiveState -p SubState -p ActiveEnterTimestamp -p NRestarts
fi
if [ "$PORT" != 0 ]; then
    section "http on loopback"
    for path in healthz readyz; do
        printf '%s: ' "$path"
        curl -s -m 5 -w ' [%{http_code}]\n' "http://127.0.0.1:$PORT/$path" | head -c 1500 || echo unreachable
    done
fi
section "places, jobs and queue"
fo_lab status
if [ -n "$DEPLOYED" ]; then
    section "deployed revision ($DEPLOYED)"
    head -n 20 "$DEPLOYED"
fi
if [ -n "$LOGS" ]; then
    section "disk under $LOGS"
    df -h "$LOGS"
fi
"""

STATUS_FULL = r"""
if [ -n "$SERVICE" ]; then
    section "service journal, last 40 lines"
    $SUDO journalctl -u "$SERVICE" -n 40 --no-pager
fi
if [ -n "$LOGS" ]; then
    section "newest job sessions"
    $SUDO ls -1t "$LOGS/jobs" | head -n 10
fi
"""

LOGS_LIST = r"""
[ -n "$LOGS" ] || { echo "this environment has no log_dir"; exit 1; }
if [ "$WHERE" = jobs ]; then
    # A lease of emulated places, or one whose sessions were pruned, leaves an empty directory.
    section "newest leases with evidence in $LOGS/jobs (lease: places)"
    $SUDO sh -c 'cd "$1" && ls -1t | while read -r lease; do
        places=$(ls -1 "$lease" | tr "\n" " ")
        [ -n "$places" ] && printf "%s: %s\n" "$lease" "$places"
    done | head -n "$2"' sh "$LOGS/jobs" "$LINES"
else
    section "newest sessions in $LOGS/$WHERE"
    $SUDO ls -1t "$LOGS/$WHERE" | head -n "$LINES"
fi
"""

LOGS_LEASE = r"""
[ -n "$LOGS" ] || { echo "this environment has no log_dir"; exit 1; }
base="$LOGS/jobs/$LEASE"
section "places in lease $LEASE"
$SUDO ls -1 "$base" || exit 1
[ -n "$PLACE" ] || PLACE=$($SUDO ls -1 "$base" | head -n 1)
if [ -z "$PLACE" ]; then
    echo "no captured session for this lease: it used only emulated places, or its sessions were pruned (then look in the artifacts of the run)"
    exit 1
fi
dir="$base/$PLACE"
section "files in $dir"
$SUDO ls -la "$dir"
section "session.json"
$SUDO cat "$dir/session.json"
if [ "$FILE" != session.json ]; then
    section "$FILE, last $LINES lines"
    $SUDO tail -n "$LINES" "$dir/$FILE"
fi
"""


def run_remote(entry, script, args):
    script = shell_vars(entry) + script
    command = ["bash", "-s"]
    if entry.get("container"):
        command = ["docker", "exec", "-i", entry["container"], *command]
    if entry.get("ssh"):
        command = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", entry["ssh"], shlex.join(command)]
    if args.print:
        print("# " + shlex.join(command))
        print(script.strip())
        return 0
    return subprocess.run(command, input=script, text=True, timeout=args.timeout, check=False).returncode


def refuse_example(path):
    if path.resolve() == EXAMPLE.resolve():
        raise Problem("This is the example file with invented hosts. Copy it and describe your own environments.")


def cmd_envs(args):
    path, environments = load(args)
    print(f"# {path}")
    for name, entry in environments.items():
        reach = entry.get("ssh") and f"ssh {entry['ssh']}" or entry.get("container") and f"container {entry['container']}" or "local"
        shared = "shared" if entry.get("shared") else "own"
        print(f"{name}: {entry['kind']}, {shared}, {reach} - {entry.get('description', '')}")
        for key in ("runner_labels", "places", "repositories"):
            if entry.get(key):
                print(f"    {key}: {', '.join(entry[key])}")
        for key in ("board", "owner"):
            if entry.get(key):
                print(f"    {key}: {entry[key]}")
        for line in str(entry.get("notes", "")).strip().splitlines():
            print(f"    note: {line}")
    return 0


def cmd_status(args):
    path, entry = pick(args, "fo-lab")
    if not args.print:
        refuse_example(path)
    return run_remote(entry, PRELUDE + STATUS + (STATUS_FULL if args.full else ""), args)


def cmd_logs(args):
    path, entry = pick(args, "fo-lab")
    if not args.print:
        refuse_example(path)
    lines = f"LINES={max(1, args.lines)}\n"
    place = safe(args.place, "place") if args.place else ""
    if not args.lease:
        where = place or "jobs"
        return run_remote(entry, f"WHERE={where}\n{lines}" + PRELUDE + LOGS_LIST, args)
    if args.file == "serial.jsonl":
        print("lab: serial logs can contain credentials and test data; quote lines, do not paste the log", file=sys.stderr)
    settings = f"LEASE={safe(args.lease, 'lease')}\nPLACE={place}\nFILE={args.file}\n{lines}"
    return run_remote(entry, settings + PRELUDE + LOGS_LEASE, args)


def cmd_runs(args):
    _, entry = pick(args)
    repositories = entry.get("repositories") or []
    if not repositories:
        raise Problem(f"[{args.name}] lists no repositories")
    fields = "databaseId,workflowName,status,createdAt,headBranch,event,url"
    for repository in repositories:
        command = ["gh", "run", "list", "-R", repository, "--limit", str(args.limit), "--json", fields]
        if args.print:
            print(shlex.join(command))
            continue
        proc = subprocess.run(command, capture_output=True, text=True, timeout=args.timeout, check=False)
        print(f"== {repository} ==")
        if proc.returncode:
            print(f"   gh failed: {proc.stderr.strip()}")
            continue
        active = [run for run in json.loads(proc.stdout) if run["status"] in ACTIVE]
        for run in active:
            print(f"   {run['status']:11} {run['createdAt']} {run['workflowName']} [{run['headBranch']}, {run['event']}] {run['url']}")
        if not active:
            print(f"   no active runs among the last {args.limit}")
    print("Runs on hosted runners are listed too: check runs-on of the workflow before blaming a run for a busy device.")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--environments", type=Path, default=None,
                        help=f"Environments file; default: ${ENV_VAR} or {DEFAULT_FILE}")
    parser.add_argument("--print", action="store_true", help="Show the commands instead of running them")
    parser.add_argument("--timeout", type=int, default=90, help="Seconds for one remote call")
    commands = parser.add_subparsers(dest="command", required=True)

    envs = commands.add_parser("envs", help="List the environments in the file; no network")
    envs.set_defaults(handler=cmd_envs)

    status = commands.add_parser("status", help="Service state, readiness, places, jobs and queue of a fo-lab")
    status.add_argument("name")
    status.add_argument("--full", action="store_true", help="Also the service journal and the newest job sessions")
    status.set_defaults(handler=cmd_status)

    logs = commands.add_parser("logs", help="Captured sessions of a fo-lab: list them, or read one lease")
    logs.add_argument("name")
    logs.add_argument("--lease", help="Lease id from the job log; without it the newest sessions are listed")
    logs.add_argument("--place", help="Place name; with no lease, lists that place's own sessions")
    logs.add_argument("--file", choices=LOG_FILES, default="events.jsonl")
    logs.add_argument("--lines", type=int, default=60)
    logs.set_defaults(handler=cmd_logs)

    runs = commands.add_parser("runs", help="Active GitHub runs of the repositories that share an environment")
    runs.add_argument("name")
    runs.add_argument("--limit", type=int, default=30, help="How many latest runs to look through per repository")
    runs.set_defaults(handler=cmd_runs)

    args = parser.parse_args()
    try:
        return args.handler(args)
    except Problem as exc:
        print(f"lab: {exc}", file=sys.stderr)
        return 2
    except (OSError, tomllib.TOMLDecodeError, subprocess.TimeoutExpired) as exc:
        print(f"lab: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
