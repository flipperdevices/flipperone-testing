# Hermes · F1 02

This manual workflow runs a prompt in a Hermes session in CT 103. The
session's SSH terminal and file tools operate inside the job container
created by fo-lab. The job must hold exactly one lease for `fone02`.
The job environment includes the workspace, the lease paths and the
DUT resources granted by fo-lab.

## Select the full Nightly bundle

Pass the Nightly bundle build number in `build_number`, or leave it empty
to select the latest successful Nightly. Both Linux and MCU are pinned by
that one bundle. fo-lab installs both components, boots Linux, and verifies
their write receipts and runtime identities before starting Hermes.
Installing the Linux bundle uses `data_policy=reset`, which resets the DUT's
shared `/home` and settings. The managed lease records both components for
baseline recovery. The artifact includes the manifest, provenance and
preparation report in `firmware/`.

As a first prompt, ask Hermes to check whether the Linux and MCU consoles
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

The launcher holds one CI profile lock while the one-shot process is
active. A successful process and a final verdict and report complete the
investigation. A failed or inconclusive verdict makes the hardware job
red while preserving the report. An agent error, timeout, or interrupted
transport has its own execution status. A follow-up summary identifies
runs which ended before a report was available, including lease failures.

The workflow writes the available Markdown report to the run Summary
and uploads it with `result.json` and any captured tool outputs. On
normal completion or a session timeout the connector closes before
report publication. On cancellation the connection and session are
terminated. fo-lab removes the job container and returns the lease.

The dedicated workflow becomes available for direct dispatch once it is
on the default branch. For a branch pilot, dispatch the registered
`framework-validation.yml` workflow on the pilot branch and supply
`fone02_prompt`. Supply `fone02_build_number` to select a specific Nightly
bundle. The branch workflow calls the same F1 02 job. Leaving the prompt
blank runs framework validation.

For a local transport check, install the test requirements and
`asyncssh==2.24.2`, then run
`python3 -m pytest -q tests/framework/integration/test_hermes_ci.py`.
The integration test uses a mock Hermes process and a simulated lease.
