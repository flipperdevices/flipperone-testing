"""Repository-wide pytest reporting; hardware access belongs to test fixtures."""
pytest_plugins = ("reporting.pytest_plugin", "system_tests.fixtures")
