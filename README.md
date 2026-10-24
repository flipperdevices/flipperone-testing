# fo-system-testing

Product tests for Flipper One Linux and MCU, with shared fixtures and native Allure reports.

| Suite | Path | Cases |
| --- | --- | --- |
| Linux smoke | `tests/linux` | 22 |
| Wi-Fi connectivity | `tests/wifi` | 8 |
| MCU smoke | `tests/mcu` | 6 per mode |
| Linux + MCU integration | `tests/integration` | 101 |

Hardware preparation and restoration belong to [fo-lab](https://github.com/flipperdevices/flipperone-github-runner).
Product suites require an existing lease. The combined nightly remains in
[nightly-linux.yml](.github/workflows/nightly-linux.yml) and runs every day at
03:00 UTC from `main`, selecting the latest successful coherent nightly bundle.
Manual and reusable workflow triggers remain available.

Local checks, without hardware:

```sh
python3 -m pip install -r requirements-test.txt
python3 -m pytest
```

- [Suite boundaries and commands](docs/SUITES.md)
- [Product components and report steps](docs/COMPONENTS.md)
- [Wi-Fi fixtures and MikroTik preparation](docs/WIFI.md)
- [Runtime and tool preparation](nightly/TOOLS.md)
- [Allure usage](nightly/ALLURE.md)
- [Results and publication contract](nightly/REPORTING.md)
