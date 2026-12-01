# Agent user stories

Each Markdown file below this directory is one independently reported user
story for Hermes to verify on a leased Flipper One. README files are guidance,
not executable stories. Use lowercase filenames with letters, digits, hyphens
and underscores; directories group related capabilities.

The workflow consumes these files as test inputs. Story edits change the checks
the agent runs.

The story ID is its relative path without the extension:

| Story ID | User behavior |
| --- | --- |
| [wifi/client](wifi/client.md) | Join Wi-Fi as a client: 2.4/5 GHz and open/WPA2/WPA3 networks |
| [wifi/client-reconnect](wifi/client-reconnect.md) | Rejoin the same network after an AP interruption and resume traffic |
| [wifi/access-point](wifi/access-point.md) | Serve a real client from One's Router AP on 2.4/5 GHz |

In the Hermes workflow select `mode=stories` and `stories=all`, or a
comma-separated list such as `wifi/client,wifi/access-point`. Explicit lists
run in the supplied order; `all` runs in sorted ID order. Each story starts
a fresh Hermes session with up to 60 model iterations, its own report and a
deadline set by `timeout_minutes` (1–120 minutes, default 10). The deadline
includes tool execution, cleanup and reporting; the agent receives this budget
in its instructions. In the branch pilot use `fone02_timeout_minutes`. The job
installs one bundle and holds one DUT lease for the whole selection. Sessions
share the DUT, so each story must restore its temporary changes before returning.

During execution, announce preflight, setup, each scenario variant, cleanup and
reporting with `python3 tools/agent_trace.py milestone PHASE LABEL`.
The phase is `preflight`, `setup`, `execute`, `cleanup` or `report`.
Use an explicit variant label, for example `wifi/client: 2.4 GHz WPA3`.
These announcements describe intent; the execution journal separately records
tool calls, arguments, returned data and SSH command outcomes.

In the final report name the existing tests actually executed and any custom
diagnostic scripts, and connect observations to their exact commands or paths.
The artifact's `trace/index.html` contains the expandable action history.
The verdict is explicitly an agent assessment, pending independent validation
of acceptance criteria.

Stories are loaded from the workflow's committed revision, just like the
Flipper Context skill. Uncommitted and untracked files cannot enter a run.
The report records each source path, commit and content SHA-256.

To add a story, create a `.md` file using this structure:

~~~markdown
# A concrete user-visible behavior

## User story
As a ..., I want ..., so that ....

## Prerequisites
List the DUT profile, reserved equipment and management path required.
Refer to environment variable names; never store credentials or lab addresses.

## Scenarios
List the variants and bounded actions the agent must exercise.

## Acceptance criteria
List observable outcomes. Configuration alone is not proof of working behavior.

## Cleanup
Describe the state to restore, including after a failed check.

## Evidence
Require an outcome and actual observations for each scenario and criterion.
~~~

Keep the story and its generated instructions within the 8,000-character prompt
budget. Selection is validated before firmware preparation. `passed` requires
every criterion and cleanup to be verified; observed defects are `failed`;
missing equipment or unchecked criteria are `inconclusive`. All selected stories
must pass for the job to succeed. A failed story does not suppress later stories;
cancellation stops the selection and marks remaining stories as cancelled.

See [the workflow guide](../automation/hermes-fone02.md) for deployment,
equipment configuration, custom prompts and the branch pilot entry point.
