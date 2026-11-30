#!/usr/bin/env python3
"""Read-only look at the lab described in your .env file.

The variables are listed in .env.example next to SKILL.md; the filled-in
.env stays on your machine. Nothing here changes a lab: the commands read
the service status, its captured logs and the GitHub run list.
"""

import argparse
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

SKILL = Path(__file__).resolve().parent.parent
EXAMPLE = SKILL / ".env.example"
HOME_FILE = Path.home() / ".config" / "flipperone" / ".env"
FILE_VAR = "FLIPPERONE_ENV"
PREFIXES = ("FONE_LAB_", "FONE_DUT_")
SECRET = re.compile(r"PASSWORD|TOKEN|SECRET|KEY")
LOG_FILES = ("events.jsonl", "serial.jsonl", "session.json", "crash_detected.flag")
SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
ACTIVE = ("queued", "in_progress", "waiting", "pending", "requested")


class Problem(Exception):
    pass


def repository_root():
    proc = subprocess.run(["git", "-C", str(SKILL), "rev-parse", "--show-toplevel"],
                          capture_output=True, text=True, check=False)
    return Path(proc.stdout.strip()) if proc.returncode == 0 and proc.stdout.strip() else None


def env_file(args):
    """The first existing of: --env-file, $FLIPPERONE_ENV, <repository>/.env, ~/.config/flipperone/.env."""
    if args.env_file:
        return args.env_file.expanduser()
    if os.environ.get(FILE_VAR):
        return Path(os.environ[FILE_VAR]).expanduser()
    root = repository_root()
    candidates = ([root / ".env"] if root else []) + [HOME_FILE]
    return next((path for path in candidates if path.is_file()), candidates[0])


def parse(path):
    values = {}
    for number, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        line = line.removeprefix("export ").strip()
        name, separator, value = line.partition("=")
        if not separator or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name.strip()):
            raise Problem(f"{path}:{number}: expected NAME=value")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[name.strip()] = value
    return values


def load(args):
    """Settings from the file, overridden by the process environment."""
    path = env_file(args)
    if not path.is_file():
        raise Problem(
            f"No settings file at {path}.\n"
            f"Copy {EXAMPLE} there (or set {FILE_VAR}) and fill in your own lab.\n"
            "Do not guess hosts: ask the person which lab they mean."
        )
    values = {name: value for name, value in parse(path).items() if name.startswith(PREFIXES)}
    values.update({name: value for name, value in os.environ.items() if name.startswith(PREFIXES)})
    return path, values


def lab(args):
    path, values = load(args)
    if path.resolve() == EXAMPLE.resolve() and not args.print:
        raise Problem("This is the example file with invented values. Copy it to .env and describe your own lab.")
    if not (values.get("FONE_LAB_SSH") or values.get("FONE_LAB_CONTAINER") or values.get("FONE_LAB_SERVICE")):
        raise Problem(f"{path} describes no lab: FONE_LAB_SSH, FONE_LAB_CONTAINER and FONE_LAB_SERVICE are all empty")
    return values


def truthy(value):
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def safe(value, what):
    if not SAFE_NAME.fullmatch(value):
        raise Problem(f"Unexpected characters in {what}: {value!r}")
    return value


def shell_vars(values):
    """The lab settings as shell assignments for the remote script."""
    port = values.get("FONE_LAB_STATUS_PORT", "").strip() or "0"
    if not port.isdigit():
        raise Problem(f"FONE_LAB_STATUS_PORT must be a number, got {port!r}")
    settings = {
        "SERVICE": values.get("FONE_LAB_SERVICE", ""),
        "DIR": values.get("FONE_LAB_DIR", ""),
        "CONFIG": values.get("FONE_LAB_CONFIG", ""),
        "LOGS": values.get("FONE_LAB_LOG_DIR", ""),
        "PORT": port,
        "DEPLOYED": values.get("FONE_LAB_DEPLOYED_FILE", ""),
        "SUDO": "sudo -n" if truthy(values.get("FONE_LAB_SUDO", "")) else "",
    }
    return "".join(f"{key}={shlex.quote(value)}\n" for key, value in settings.items())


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
"""

# A lease of emulated places, or one whose sessions were pruned, leaves an empty directory.
LEASES = r"""
[ -n "$LOGS" ] || { echo "no log directory configured (FONE_LAB_LOG_DIR)"; exit 1; }
section "newest leases with evidence in $LOGS/jobs (lease: places)"
$SUDO sh -c 'cd "$1" && ls -1t | while read -r lease; do
    places=$(ls -1 "$lease" | tr "\n" " ")
    [ -n "$places" ] && printf "%s: %s\n" "$lease" "$places"
done | head -n "$2"' sh "$LOGS/jobs" "$LINES"
"""

PLACE_SESSIONS = r"""
[ -n "$LOGS" ] || { echo "no log directory configured (FONE_LAB_LOG_DIR)"; exit 1; }
section "newest sessions in $LOGS/$PLACE"
$SUDO ls -1t "$LOGS/$PLACE" | head -n "$LINES"
"""

LEASE = r"""
[ -n "$LOGS" ] || { echo "no log directory configured (FONE_LAB_LOG_DIR)"; exit 1; }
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


def run_remote(values, script, args):
    script = shell_vars(values) + script
    command = ["bash", "-s"]
    if values.get("FONE_LAB_CONTAINER"):
        command = ["docker", "exec", "-i", values["FONE_LAB_CONTAINER"], *command]
    if values.get("FONE_LAB_SSH"):
        command = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", values["FONE_LAB_SSH"], shlex.join(command)]
    if args.print:
        print("# " + shlex.join(command))
        print(script.strip())
        return 0
    return subprocess.run(command, input=script, text=True, timeout=args.timeout, check=False).returncode


def cmd_env(args):
    path, values = load(args)
    print(f"# {path}; variables set in the process environment win")
    for name in sorted(values):
        value = values[name]
        if value and SECRET.search(name):
            value = "(set, hidden)"
        print(f"{name}={value or '(empty)'}")
    return 0


def cmd_status(args):
    return run_remote(lab(args), "LINES=10\n" + PRELUDE + STATUS + (STATUS_FULL + LEASES if args.full else ""), args)


def cmd_logs(args):
    values = lab(args)
    place = safe(args.place, "place") if args.place else ""
    settings = f"LINES={max(1, args.lines)}\nPLACE={place}\n"
    if not args.lease:
        return run_remote(values, settings + PRELUDE + (PLACE_SESSIONS if place else LEASES), args)
    if args.file == "serial.jsonl":
        print("lab: serial logs can contain credentials and test data; quote lines, do not paste the log", file=sys.stderr)
    settings += f"LEASE={safe(args.lease, 'lease')}\nFILE={args.file}\n"
    return run_remote(values, settings + PRELUDE + LEASE, args)


def cmd_runs(args):
    _, values = load(args)
    repositories = [name.strip() for name in values.get("FONE_LAB_REPOSITORIES", "").split(",") if name.strip()]
    if not repositories:
        raise Problem("FONE_LAB_REPOSITORIES is empty")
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
    parser.add_argument("--env-file", type=Path, default=None,
                        help=f"Settings file; default: ${FILE_VAR}, then .env of this repository, then {HOME_FILE}")
    parser.add_argument("--print", action="store_true", help="Show the commands instead of running them")
    parser.add_argument("--timeout", type=int, default=90, help="Seconds for one remote call")
    commands = parser.add_subparsers(dest="command", required=True)

    env = commands.add_parser("env", help="Show which settings are in effect, secrets hidden; no network")
    env.set_defaults(handler=cmd_env)

    status = commands.add_parser("status", help="Service state, readiness, places, jobs and queue")
    status.add_argument("--full", action="store_true", help="Also the service journal and the newest leases")
    status.set_defaults(handler=cmd_status)

    logs = commands.add_parser("logs", help="Captured sessions: list them, or read one lease")
    logs.add_argument("--lease", help="Lease id from the job log; without it the newest leases are listed")
    logs.add_argument("--place", help="Place name; with no lease, lists that place's own sessions")
    logs.add_argument("--file", choices=LOG_FILES, default="events.jsonl")
    logs.add_argument("--lines", type=int, default=60)
    logs.set_defaults(handler=cmd_logs)

    runs = commands.add_parser("runs", help="Active GitHub runs of the repositories that share the lab")
    runs.add_argument("--limit", type=int, default=30, help="How many latest runs to look through per repository")
    runs.set_defaults(handler=cmd_runs)

    args = parser.parse_args()
    try:
        return args.handler(args)
    except Problem as exc:
        print(f"lab: {exc}", file=sys.stderr)
        return 2
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"lab: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
