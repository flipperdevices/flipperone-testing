# Development Environment

Use Linux and Python 3.11 or newer for framework validation and managed runs.
Windows also supports the local device baseline.
Run commands from the repository root.

## Python environment

Install into an isolated environment so pytest, subprocesses, and command-line
tools use the same source revision.

Linux:

~~~sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -r requirements-test.txt
~~~

Windows PowerShell:

~~~powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-test.txt
~~~

## Framework validation

On Linux:

~~~sh
python3 -m pytest
python3 -m pytest tests/framework/transport
python3 -m pytest tests/framework/execution tests/framework/reporting
python3 -m pytest --collect-only tests/mcu tests/linux tests/flipctl tests/e2e
~~~

Default execution selects `tests/framework`: transport, execution, reporting,
artifacts and resource lifetimes, using local processes and protocol fixtures.
Collect the affected product suite after changing its cases. Adding a product
case does not require a companion framework test or an update to a catalog check.
Run focused framework checks when changing shared transport, execution or reporting.
Product collection does not prepare or access hardware.
Keep test bodies, assertions, and metadata in `tests/mcu`, `tests/linux`, `tests/flipctl` and `tests/e2e`;
see [architecture](../reference/architecture.md).

## Device access

The [local baseline](runs.md#local-device-baseline) uses the device's current
Linux runtime over SSH and checks USB enumeration on the same host.
Key authentication uses OpenSSH.
Password authentication additionally needs `sshpass` on Linux,
or PuTTY `plink` on Windows.
The DUT needs Python 3, `ip`, `systemctl`, `udevadm`,
and noninteractive `sudo`.
The profile instructions define credentials and execution limits.

Managed runs consume an existing
[fo-lab](https://github.com/flipperdevices/flipperone-github-runner) lease
and its prepared environment. They use the leased resources;
fo-lab manages preparation and restoration.
For Wi-Fi, configure the [restricted router identity](wifi.md#ci-identity).

## Report runtime

HTML rendering needs Node and the locked npm dependencies.
See [local report execution](reports.md#local-execution) for installation
and commands. Native results can be collected without rendering HTML.
