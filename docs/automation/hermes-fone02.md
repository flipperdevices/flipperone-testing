# Hermes · F1 02

This manual workflow runs Markdown user stories or a custom prompt in Hermes
sessions in CT 103. The
session's SSH terminal and file tools operate inside the job container
created by fo-lab. The job must hold exactly one lease for `fone02`.
The job environment includes the workspace, the lease paths and the
DUT resources granted by fo-lab.

## Choose stories or a custom prompt

The dedicated workflow has two modes:

| Input | Meaning |
| --- | --- |
| `mode=stories` | Run the selected stories from `docs/agent-tests/`; this is the default |
| `stories=all` | Run every story in sorted ID order, excluding README files |
| `stories=wifi/client,wifi/access-point` | Run only these IDs in the supplied order |
| `mode=prompt` | Run one custom investigation from the required `prompt` input |
| `timeout_minutes=10` | Deadline for each story or the custom prompt, in whole minutes (1–120) |

Do not supply `prompt` in stories mode. An invalid or empty selection is rejected
before firmware preparation. Stories are read from the committed workflow
revision, never from untracked or modified working files. Their paths, revisions
and content hashes are recorded in the results. The
[catalog and authoring format](../agent-tests/README.md) describe the first
Wi-Fi client, reconnection and access-point stories.

Each story gets a fresh Hermes session with up to 60 model iterations and its
own runtime budget from `timeout_minutes`, defaulting to ten minutes. The same
deadline applies in custom prompt mode. It includes tool execution, cleanup and
the final report; firmware preparation happens before the session starts.
The agent receives its budget in the investigation instructions and must wait
for checks to complete and verify cleanup before returning its report. The
chosen deadline is recorded as `timeout_seconds` in the structured results.
For example, allow 40 minutes for a prompt requesting 30 minutes of load, so
setup, cleanup and reporting also fit. Increasing the deadline does not raise
the separate 60-iteration limit.
The selection shares one lease and one bundle installation; there is no device
reset between stories. Each story must restore its temporary changes. Failure,
an inconclusive verdict or a session timeout does not suppress later stories.
Cancellation stops execution and records remaining stories as cancelled.
All selected stories must pass for the job to succeed. The hardware job has a
180-minute total limit, including queueing, bundle preparation and all sessions;
select a smaller set when its per-story budgets would exceed that limit.
Changing `timeout_minutes` does not raise this 180-minute job limit. Account
for firmware preparation (up to 90 minutes), equipment setup and report
publication when choosing the session deadline and story selection. Invalid
session deadlines are rejected before firmware preparation.

For the Wi-Fi catalog, configure the optional `FO_WIFI_SSH_KEY_B64` GitHub
secret used by the existing restricted MikroTik setup action. The launcher
passes only its prepared `FONE_WIFI_*` settings and identity-file paths to
the job shell, not the raw setup secret. AP stories additionally consume
the reserved-peer topology from `FONE_NETWORK_LINKS_JSON` through
`FONE_NETWORK_LINKS_CONFIG`; see [network peers](network-functions.md).
These settings do not reserve equipment: the lab owner must provide exclusive
use of the controller and peers. Missing prerequisites must be reported as
inconclusive, not as a pass. Temporary identity and topology files are removed
before artifact publication.

## Select the full Nightly bundle

Pass the Nightly bundle build number in `build_number`, or leave it empty
to select the latest successful Nightly. Both Linux and MCU are pinned by
that one bundle. fo-lab installs both components, boots Linux, and verifies
their write receipts and runtime identities before starting Hermes.
Installing the Linux bundle uses `data_policy=reset`, which resets the DUT's
shared `/home` and settings. The managed lease records both components for
baseline recovery. The artifact includes the manifest, provenance and
preparation report in `firmware/`.

As a first custom prompt, ask Hermes to check whether the Linux and MCU consoles
respond and report their versions. The terminal runs with the permissions
of the job account. Prompt instructions are not a hardware write restriction.

## Configure the CI endpoint

1. On CT 103, provision a separate Hermes data root such as
   `/home/hermes/.hermes-fone-ci` and configure its provider
   with `HERMES_HOME=/home/hermes/.hermes-fone-ci hermes model`.
   Use this root only for the workflow launcher. The job packages
   `.agents/skills/flipperone-context/` from its checked-out commit and sends
   it to the CT over the CI SSH connection. The CT launcher verifies and
   replaces the skill directory before starting Hermes, including its
   references and scripts. The report records its checkout revision.
2. In that data root set `terminal.backend: ssh` and leave the remote host,
   port, key and working directory to the per-run launcher. Keep
   `terminal.credential_files` and `terminal.env_passthrough` empty.
   Allow the launcher to start and stop that root's gateway for each run.
   The gateway inherits the tunnel settings before the one-shot connects.
3. Install `tools/hermes_ci.py` from the reviewed revision at
   `/opt/hermes-ci/hermes_ci.py`, readable by the Hermes user and writable
   by the administrator. Give the Hermes account write access to the
   CI data root. The CT launcher uses system Python and OpenSSH,
   the installed Hermes executable and its configured model.
   The job and CT launcher use protocol 2 for checkout skill transfer.
   Story selection and result aggregation run in the job and reuse that protocol.
   Non-default session deadlines are negotiated in the protocol-2 greeting;
   the launcher must acknowledge the requested seconds before the session starts.
   Update the CT launcher to use `timeout_minutes` values other than 10. A
   launcher without this capability is rejected with a deployment diagnostic,
   rather than silently running with its fixed deadline. The default retains
   the original protocol-2 greeting for existing launchers and jobs.
   Deploy the reviewed launcher revision to apply its updated investigation
   instructions: Wi-Fi stories need explicitly requested temporary network/profile
   changes and cleanup. `tools/agent_tests.py`
   runs only in the checked-out job and need not be installed on the CT.
4. Configure a separate OpenSSH listener reachable from the fo-lab job
   network. Choose its listen address and port for the deployment. Set
   the following options in that listener's config, substituting the
   actual installation paths where needed. Start it with the
   corresponding administrator-managed service. Pin its host key from
   the CT console.

   ```text
   HostKey /etc/ssh/ssh_host_ed25519_key
   PidFile /run/sshd-hermes-ci.pid
   UsePAM yes
   AllowUsers hermes
   AuthorizedKeysFile /etc/hermes-ci/authorized_keys
   AuthenticationMethods publickey
   PasswordAuthentication no
   KbdInteractiveAuthentication no
   PermitRootLogin no
   AllowTcpForwarding remote
   PermitListen 127.0.0.1:*
   PermitOpen none
   GatewayPorts no
   PermitTTY no
   AllowAgentForwarding no
   X11Forwarding no
   PermitUserRC no
   PermitUserEnvironment no
   ForceCommand /usr/bin/python3 /opt/hermes-ci/hermes_ci.py agent --hermes /home/hermes/.local/bin/hermes --home /home/hermes/.hermes-fone-ci
   ```

   Install a dedicated workflow trigger public key in
   `/etc/hermes-ci/authorized_keys`. The trigger sends one request over
   this listener. The return shell uses fresh keys and a dynamically
   allocated loopback port valid for that connection. The job proves
   the return shell is its own before prompting Hermes.

5. Create the GitHub environment `hermes-fone02` with deployment restricted
   to trusted workflow refs. Set `HERMES_CI_HOST` and `HERMES_CI_PORT` as
   environment variables, `HERMES_CI_KNOWN_HOSTS` to the pinned OpenSSH
   known-hosts line for that host and port, and `HERMES_CI_SSH_KEY_B64` as the
   single-line base64 encoding of the dedicated trigger private-key file.
   The single-line representation is required by the fo-lab job environment. The model credentials stay in
   the CT profile. The workflow token is read-only and checkout
   credentials are discarded before opening the job shell.

The workflow uses the existing `fo-test:runtime` image and installs
AsyncSSH alongside the test dependencies. It starts the return shell
under the existing job UID and uses an outbound connection to the CT.
No inbound port mapping on the job container is required.

## End of a run

### Execution journal and live progress

The Actions log shows story starts and finishes and agent-announced milestones,
including explicit variant IDs and attempt numbers. Tool calls, file reads and
SSH housekeeping stay in the downloadable journal. A heartbeat is printed only
after at least two minutes without recorded activity, at most once per two
minutes; elapsed and idle time do not imply that a test passed.

Scope variants with a stable ID from the committed story's Reporting variants
table, and increment the attempt number after an interrupted invocation:

~~~sh
python3 tools/agent_trace.py milestone execute "5 GHz WPA2" \
  --scenario 5ghz/wpa2 --attempt 1
~~~

Close each attempt with a report milestone and --outcome, --observed and
--cleanup; see the [story authoring guide](../agent-tests/README.md). Custom
prompts can declare their own variant IDs. Unscoped announcements remain in the
raw timeline; the reporter never guesses scopes from labels or final prose.

Announcements describe intent. Launcher and job-executor records describe
observed runtime events. Scope, observations, cleanup and outcome remain agent
claims, with links to separately captured actions and responses.

Every story and custom prompt has a trace/ directory:

| File | Contents |
| --- | --- |
| index.html | Variants, attempts, expected/observed behavior, cleanup, runtime remarks and evidence links |
| execution.json | Structured variants, attempts and references to recorded actions |
| journal.html | Complete expandable tools, arguments, responses, milestones and captured SSH commands |
| events.jsonl | Timestamped events, including partial activity before failure |
| tool-results.jsonl | All captured tool calls and responses |
| actions/ | Per-action JSON and redacted SSH command, stdin, stdout and stderr files |
| summary.json | Counts, recovery coverage, variant summaries and capture-limit indicators |
| manifest.json | SHA-256 of redacted files for integrity checks; not an authenticity signature |

The complete tool records are also copied to the story's tool-results.jsonl.
Hermes's stream limits individual outputs to 5000 characters; the launcher
recovers stored tool inputs and results from that CI session's database after
the gateway stops. It excludes assistant prose and reasoning. If recovery is
unavailable, streamed events remain, and truncated responses stay marked.
SSH stdin/stdout/stderr are captured independently by the job executor.

SQLite remains an internal detail of the Hermes adapter. Report structure and
rendering consume events and JSONL; they do not read a database or require a
separate test database.

Capture bounds remain explicit: 2 MiB per field or command stream, 32 MiB of
payload per story, and a 4 MiB transfer-frame preparation limit. Reaching a limit
is disclosed with affected action IDs and stream byte counts. Native tool
truncation may also apply. Credentials are redacted before publication.

The Summary is a compact story/variant table with runtime remarks. Detailed
prompts and agent interpretation are collapsed, and the complete command list
is kept in journal.html. Download and unpack the artifact and open root
index.html in stories mode; cases/<story-id>/trace/index.html holds each story.
Action links jump to the corresponding entry in journal.html.

Variant scopes and attempt numbers are explicit announcements, not inferred
execution coverage. A running foreground harness can link to several variants.
The outcome counter counts variants whose latest attempt has an explicitly
reported outcome; merely announcing a start does not increment it.
Absent announcements, results or cleanup are shown as not reported; unfinished
commands remain visible. A passed verdict is displayed alongside nonzero exits
and runtime errors. This does not independently validate acceptance criteria or
change the agent verdict or job success policy.
The main runtime remarks use returned tool statuses. Low-level SSH helper
probes and shutdown diagnostics are kept in a separate expandable section and
the raw journal, so they do not inflate the main error counter.

The job negotiates trace format 1 in the protocol-2 greeting. Update the CT
launcher before using the tracing job revision. The reporting=1 capability in
the greeting and run
request asks the launcher to instruct the agent to emit structured scopes.
Update the launcher when adopting this reporting revision; an older launcher
is rejected with a deployment diagnostic before starting Hermes. Existing jobs
without reporting=1 retain the original milestone instructions; jobs without
tracing retain the single-result protocol.

The launcher holds one CI profile lock while the one-shot process is
active. A successful process and a final verdict and report complete the
investigation. A failed or inconclusive verdict makes the hardware job
red while preserving the report. An agent error, timeout, or interrupted
transport has its own execution status. A follow-up summary identifies
runs which ended before a report was available, including lease failures.

### Open the report in S3

The workflow publishes the report site using the same bucket, region, credentials
and immutable upload/anonymous verification functions as the Allure publisher.
The default entry URL is:

~~~text
https://bsb-qa-runners-crash-reports.s3.eu-central-1.amazonaws.com/runner-logs/flipperone-system-tests/allure/hermes-fone02/<run_id>/<attempt>/index.html
~~~

The root page, story pages, full journals and their redacted JSON/JSONL/action
files keep their relative paths, so evidence links work in the browser.
Firmware downloads, raw lease/configuration files and unrelated workspace
files are outside the publication selection. Every trace must have its finalized
manifest, and selected trace bytes must match its checksums before uploading.

The publisher reuses existing conditional uploads and checks every object's
anonymous HTTPS response. Dependencies are verified before the entry page is
uploaded. It refuses different-content overwrites. Publication is bounded to
8,000 files, 64 MiB per file and 256 MiB total, with eight concurrent workers.
The original single-file Allure publisher and its limits are unchanged.

QA_AWS_ACCESS_KEY_ID and QA_AWS_SECRET_ACCESS_KEY are required by the reusable
workflow and are forwarded by framework-validation. They are exposed only in
the publication step, after Hermes has stopped. A verified report_url is exposed
as a workflow output and linked in the Summary. Publication has its own status:
it can fail even if the agent assessment is passed.

The existing GitHub artifact remains available and includes publication.json.
No new report generator, Allure conversion or separate database is required.

The workflow writes the available Markdown report to the run Summary
and uploads it with `result.json` and any captured tool outputs. On
normal completion or a session timeout the connector closes before
report publication. On cancellation the connection and session are
terminated. fo-lab removes the job container and returns the lease.

For story selections, root `result.json` contains the aggregate outcome and
one entry per selected story. `cases/<story-id>/` holds each story's own
`report.md`, `result.json` and available `tool-results.jsonl`. The root report is
updated after each session, and unfinished stories cannot make a partial run
appear passed. Custom prompts retain the original root-level report layout.

The dedicated workflow becomes available for direct dispatch once it is
on the default branch. For a branch pilot, dispatch the registered
`framework-validation.yml` workflow on the pilot branch:

- `fone02_mode=stories` and `fone02_stories=all` (or a list of IDs) run the catalog.
- `fone02_mode=prompt` and `fone02_prompt` run a custom investigation.
- `fone02_mode=framework` with a blank prompt runs framework validation.
- `fone02_timeout_minutes` sets the same per-session deadline (default 10).

For compatibility, a nonempty prompt with the default `framework` choice still
selects a custom investigation. `fone02_build_number` selects a specific Nightly
bundle. The branch workflow calls the same F1 02 job.

For a local transport check, install the test requirements and
`asyncssh==2.24.2`, then run
`python3 -m pytest -q tests/framework/unit/test_agent_stories.py tests/framework/integration/test_hermes_ci.py`.
The integration test uses a mock Hermes process and a simulated lease.
