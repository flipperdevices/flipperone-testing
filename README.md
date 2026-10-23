# Flipper One system tests

Product tests for Flipper One Linux and MCU, with shared fixtures and native Allure reports.

| Suite | Path | Cases |
| --- | --- | --- |
| Linux smoke | `tests/linux` | 22 |
| MCU smoke | `tests/mcu` | 6 per mode |
| Linux + MCU integration | `tests/integration` | 93 |

Hardware preparation and restoration belong to [fo-lab](https://github.com/flipperdevices/flipperone-github-runner).
Product suites require an existing lease. The combined nightly remains in
[nightly-linux.yml](.github/workflows/nightly-linux.yml); scheduling is disabled.

Local checks, without hardware:

```sh
python3 -m pip install -r requirements-test.txt
python3 -m pytest
```

- [Suite boundaries and commands](docs/SUITES.md)
- [Runtime and tool preparation](nightly/TOOLS.md)
- [Allure usage](nightly/ALLURE.md)
- [Results and publication contract](nightly/REPORTING.md)
