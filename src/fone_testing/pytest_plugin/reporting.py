"""Native Allure pytest integration, with explicit sanitized attachments only."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import time

import pytest

from fone_testing.platforms.linux.remote.profiles import Profile
from fone_testing.pytest_plugin.taxonomy import case_labels, case_metadata
from fone_testing.reporting.evidence.files import MAX_FILE, SanitizationError, parse_json, read_file, write_json
from fone_testing.reporting.evidence.sanitize import MIME, RAW_CAPTURE, Sanitizer


class Reporting:
    def __init__(self, sanitizer, enabled):
        self.sanitizer, self.enabled = sanitizer, enabled
        self.interrupted = False

    def register_secret(self, value):
        self.sanitizer.register_secret(value)

    @contextmanager
    def step(self, title, *, timing: tuple[int, int] | None = None):
        title = self.sanitizer.clean_text(title)
        if self.enabled:
            from allure_commons import plugin_manager
            from allure_commons._allure import StepContext
            context = StepContext(title, {})
            recorded = None
            try:
                with context:
                    if timing is not None:
                        for plugin in plugin_manager.get_plugins():
                            logger = getattr(plugin, 'allure_logger', None)
                            recorded = logger.get_item(context.uuid) if logger is not None else None
                            if recorded is not None:
                                recorded.start = timing[0]
                                break
                    yield
            finally:
                if recorded is not None:
                    # The listener stamps stop when the context closes. Keep its
                    # status/parent, replacing only the replay clock with DUT timing.
                    recorded.stop = timing[1]
        else:
            yield

    @contextmanager
    def command_step(self, title, parameters):
        """A step whose bounded facts are parameters, not attachment files.

        Two JSON attachments per command made a full Nightly exceed the evidence
        archive's file limit. Yields ``add(name, value)`` for facts known only at
        the end, such as the exit code; they join the step before it closes.
        """
        title = self.sanitizer.clean_text(title)
        shown = {self.sanitizer.clean_text(str(name)): self.sanitizer.clean_text(str(value))
                 for name, value in parameters.items()}
        late = {}

        def add(name, value):
            late[self.sanitizer.clean_text(str(name))] = self.sanitizer.clean_text(str(value))

        if not self.enabled:
            yield add
            return
        from allure_commons import plugin_manager
        from allure_commons._allure import StepContext
        from allure_commons.model2 import Parameter
        context = StepContext(title, shown)
        with context:
            try:
                yield add
            finally:
                # The official listener keeps the open step; a step outside a
                # test or fixture has none, and its late facts are dropped.
                for plugin in plugin_manager.get_plugins():
                    logger = getattr(plugin, 'allure_logger', None)
                    step = logger.get_item(context.uuid) if logger is not None else None
                    if step is not None:
                        step.parameters.extend(Parameter(name=name, value=value) for name, value in late.items())
                        break

    def attach_json(self, name, value):
        name = self.sanitizer.clean_text(name)
        self.sanitizer.validate_attachment({'name': name, 'source': 'safe-attachment.json', 'type': 'application/json'})
        self.sanitizer.discover(value)
        body = json.dumps(self.sanitizer.clean_json(value), ensure_ascii=False, allow_nan=False, indent=2)
        if self.enabled:
            import allure
            allure.attach(body, name=name, attachment_type=allure.attachment_type.JSON)

    def attach_text(self, name, text):
        name = self.sanitizer.clean_text(name)
        self.sanitizer.validate_attachment({'name': name, 'source': 'safe-attachment.txt', 'type': 'text/plain'})
        body = self.sanitizer.clean_text(text)
        if self.enabled:
            import allure
            allure.attach(body, name=name, attachment_type=allure.attachment_type.TEXT)

    def attach(self, name, content, mime='text/plain'):
        """Attach bounded JSON/text/CSV or a generated, inactive SVG chart."""
        if mime not in MIME:
            raise SanitizationError('Unsupported attachment type')
        name = self.sanitizer.clean_text(name)
        self.sanitizer.validate_attachment({'name': name, 'source': 'safe-attachment' + MIME[mime], 'type': mime})
        if isinstance(content, bytes):
            if len(content) > MAX_FILE:
                raise SanitizationError('Attachment exceeds its size limit')
            try:
                content = content.decode('utf-8')
            except UnicodeError:
                raise SanitizationError('Attachments must be UTF-8 text') from None
        if mime == 'application/json':
            value = parse_json(content) if isinstance(content, str) else content
            self.sanitizer.discover(value)
            body = json.dumps(self.sanitizer.clean_json(value), ensure_ascii=False, allow_nan=False, indent=2)
        else:
            body = self.sanitizer.clean_svg(content) if mime == 'image/svg+xml' else self.sanitizer.clean_text(content)
        if self.enabled:
            import allure
            allure.attach(body, name=name, attachment_type=mime, extension=MIME[mime][1:])


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_teardown(item):
    yield
    if 'after_teardown' not in (item.funcargs or {}) or not item.config._fone_reporting.enabled:
        return
    # Deferred assertions are part of this native case, including their time.
    from allure_commons import plugin_manager
    for plugin in plugin_manager.get_plugins():
        logger = getattr(plugin, 'allure_logger', None)
        result = logger.get_test(None) if logger is not None else None
        if result is not None:
            result.stop = round(time.time() * 1000)
            break


def pytest_make_parametrize_id(val):
    """Keep case IDs independent of shipped Linux profile names."""
    if isinstance(val, Profile):
        return val.name


def pytest_addoption(parser):
    group = parser.getgroup('fone-reporting')
    group.addoption('--fone-checkpoint', default='default', help='Stable checkpoint identity for repeated device checks')
    group.addoption('--fone-workload-profile', default='default', help='Stable workload configuration identity')


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    config.addinivalue_line('markers', 'functional: observable product behavior or readiness contract')
    config.addinivalue_line('markers', 'nonfunctional: resource usage, reliability, integrity or sustained load')
    config.addinivalue_line('markers', 'fone_checkpoint(name): stable reporting checkpoint identity')
    config.addinivalue_line('markers', 'fone_metadata(**fields): product classification for Engineering View')
    config.addinivalue_line('markers', 'fone_support: preparation/evidence check excluded from product coverage')
    config.addinivalue_line('markers', 'fone_identity(key, testops_id=None, legacy_full_name=None): stable Allure case key, existing TestOps ID and pre-migration history name')
    enabled = bool(getattr(config.option, 'allure_report_dir', None))
    # Allure's automatic streams may contain UART output or credential-bearing exceptions.
    if enabled and hasattr(config.option, 'attach_capture'):
        config.option.attach_capture = False
    if enabled:
        config.option.showlocals = False
    try:
        sanitizer = Sanitizer.from_environment() if enabled else Sanitizer()
    except SanitizationError as error:
        raise pytest.UsageError(str(error)) from None
    config._fone_reporting = Reporting(sanitizer, enabled)
    config._fone_history_names = {}
    config._fone_started = round(time.time() * 1000)
    config._fone_counts = dict(passed=0, failed=0, skipped=0, errors=0)
    if enabled:
        import allure_commons
        from attrs import asdict, fields

        class SerializationBoundary:
            def scrub(self, item, result=False):
                value = asdict(item)
                sanitizer.discover(value)
                if result:
                    history_name = config._fone_history_names.get(value.get('testCaseId'), value.get('fullName'))
                    cleaned = sanitizer.clean_result(value, history_name=history_name)
                else:
                    cleaned = sanitizer.clean_json(value)
                # Preserve the attrs model expected by the official serializer.
                def apply(target, source):
                    for field in fields(type(target)):
                        old, new = getattr(target, field.name), source[field.name]
                        if hasattr(type(old), '__attrs_attrs__'):
                            apply(old, new)
                        elif isinstance(old, list) and old and hasattr(type(old[0]), '__attrs_attrs__'):
                            for child, replacement in zip(old, new):
                                apply(child, replacement)
                            del old[len(new):]
                        else:
                            setattr(target, field.name, new)
                apply(item, cleaned)

            @allure_commons.hookimpl(hookwrapper=True, tryfirst=True)
            def report_result(self, result):
                if config._fone_reporting.interrupted:
                    from allure_commons.model2 import Status, StatusDetails
                    result.status = Status.BROKEN
                    result.statusDetails = StatusDetails(message='Test interrupted before completion (KeyboardInterrupt).')
                    result.stop = round(time.time() * 1000)
                    config._fone_reporting.interrupted = False
                self.scrub(result, True)
                yield

            @allure_commons.hookimpl(hookwrapper=True, tryfirst=True)
            def report_container(self, container):
                self.scrub(container)
                yield

            @allure_commons.hookimpl(hookwrapper=True, tryfirst=True)
            def report_attached_file(self, source, file_name):
                if RAW_CAPTURE.search(Path(source).name):
                    raise SanitizationError('Raw console captures are not report attachments')
                read_file(source)
                yield

            @allure_commons.hookimpl(hookwrapper=True, tryfirst=True)
            def report_attached_data(self, body, file_name):
                body = body.encode('utf-8') if isinstance(body, str) else body
                if not isinstance(body, bytes) or len(body) > MAX_FILE:
                    raise SanitizationError('Attachment exceeds its size limit')
                try:
                    body.decode('utf-8')
                except UnicodeError:
                    raise SanitizationError('Attachments must be UTF-8 text') from None
                yield

        boundary = SerializationBoundary()
        allure_commons.plugin_manager.register(boundary)
        config.add_cleanup(lambda: allure_commons.plugin_manager.unregister(boundary))


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items):
    for item in items:
        try:
            key, testops_id, legacy_full_name = case_identity(item)
            if key is not None:
                name = legacy_full_name or key
                names = item.config._fone_history_names
                if names.setdefault(key, name) != name:
                    raise ValueError('One fone_identity key must keep the same history name')
            if testops_id is not None:
                import allure
                # The native label must exist before Allure filters a TestOps plan.
                item.add_marker(allure.id(testops_id))
            metadata = case_metadata(item)
            if item.get_closest_marker('fone_support') and metadata is not None:
                raise ValueError('Preparation checks must not declare product metadata')
            if metadata is not None and 'test_type' in metadata:
                item.add_marker('functional' if metadata['test_type'] == 'Functional' else 'nonfunctional')
        except ValueError as error:
            raise pytest.UsageError(f'{item.nodeid}: {error}') from None


def case_identity(item):
    marker = item.get_closest_marker('fone_identity')
    if marker is None:
        return None, None, None
    if (len(marker.args) != 1 or not isinstance(marker.args[0], str)
            or not marker.args[0] or marker.args[0] != marker.args[0].strip()
            or marker.kwargs.keys() - {'testops_id', 'legacy_full_name'}):
        raise ValueError('fone_identity requires a nonempty stable key and optional testops_id/legacy_full_name')
    legacy_full_name = marker.kwargs.get('legacy_full_name')
    if legacy_full_name is not None and (not isinstance(legacy_full_name, str)
            or not legacy_full_name or legacy_full_name != legacy_full_name.strip()):
        raise ValueError('legacy_full_name must be a nonempty recorded fullName')
    testops_id = marker.kwargs.get('testops_id')
    if testops_id is not None and (not str(testops_id).isascii()
            or not str(testops_id).isdecimal() or int(testops_id) <= 0):
        raise ValueError('testops_id must be an existing positive numeric TestOps case ID')
    return marker.args[0], str(testops_id) if testops_id is not None else None, legacy_full_name


def checkpoint(item):
    marker = item.get_closest_marker('fone_checkpoint')
    if marker:
        return str(marker.args[0])
    params = getattr(getattr(item, 'callspec', None), 'params', {})
    return str(params.get('checkpoint', item.config.getoption('--fone-checkpoint')))


def report_suite():
    return os.getenv('FONE_REPORT_SUITE') or os.getenv('FO_SUITE', 'pytest')


@pytest.hookimpl(hookwrapper=True, trylast=True)
def pytest_runtest_protocol(item, nextitem):
    # KeyboardInterrupt bypasses makereport. Run inside the official listener's
    # protocol wrapper so its next serialization closes this actual item broken.
    counts = dict(item.config._fone_counts)
    outcome = yield
    if outcome.excinfo and issubclass(outcome.excinfo[0], KeyboardInterrupt):
        facade = item.config._fone_reporting
        if facade.enabled:
            facade.interrupted = True
            item.config._fone_counts = {**counts, 'errors': counts['errors'] + 1}


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_setup(item):
    facade = item.config._fone_reporting
    if facade.enabled:
        import allure
        allure.dynamic.parameter('checkpoint', facade.sanitizer.clean_text(checkpoint(item)))
        allure.dynamic.parameter('workload_profile', facade.sanitizer.clean_text(item.config.getoption('--fone-workload-profile')))
        allure.dynamic.parameter('suite', facade.sanitizer.clean_text(report_suite()))
        callspec = getattr(item, 'callspec', None)
        if callspec is not None:
            # Allure represents distinct bytes values as the same type string.
            # Pytest's stable collection ID keeps those actual cases separate.
            allure.dynamic.parameter('case_id', facade.sanitizer.clean_text(callspec.id))
            # The role is already in case_id. Keep the shipped name for display only.
            for name, value in callspec.params.items():
                if isinstance(value, Profile):
                    allure.dynamic.parameter(name, value, excluded=True)
        allure.dynamic.parameter('run_id', facade.sanitizer.clean_text(os.getenv('GITHUB_RUN_ID', 'local')), excluded=True)
        metadata = case_metadata(item)
        scope = 'support' if item.get_closest_marker('fone_support') else 'product' if metadata else 'framework'
        allure.dynamic.label('test_scope', scope)
        if metadata is None:
            suite = 'Preparation' if scope == 'support' else report_suite()
            allure.dynamic.label('suite', facade.sanitizer.clean_text(suite))
        else:
            if 'test_type' in metadata:
                allure.dynamic.parent_suite(metadata['test_type'])
                allure.dynamic.sub_suite(facade.sanitizer.clean_text(metadata['component']))
            for name, value in case_labels(metadata):
                allure.dynamic.label(name, facade.sanitizer.clean_text(value))
        allure.dynamic.label('run_profile', facade.sanitizer.clean_text(report_suite()))
    yield
    key, _, _ = case_identity(item)
    if facade.enabled and key is not None:
        from allure_commons import plugin_manager
        # The official setup wrapper has filled its path-derived case ID.
        # Replace it before serialization, including for setup failures/skips.
        for plugin in plugin_manager.get_plugins():
            logger = getattr(plugin, 'allure_logger', None)
            result = logger.get_test(None) if logger is not None else None
            if result is not None:
                result.testCaseId = key
                break


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    result = outcome.get_result()
    # Pytest includes function arguments in tracebacks even with showlocals off.
    # Scrub before terminal/JUnit consume the report, not only at Allure serialization.
    facade = item.config._fone_reporting
    if isinstance(result.longrepr, tuple):
        # JUnit and pytest -rs unpack a skip as (path, line, reason).
        path, line, reason = result.longrepr
        result.longrepr = (facade.sanitizer.clean_text(path), line, facade.sanitizer.clean_text(reason))
    elif result.longrepr:
        text = str(result.longrepr)
        cleaned = facade.sanitizer.clean_text(text)
        if cleaned != text:
            result.longrepr = cleaned
    counts = item.config._fone_counts
    if result.when == 'call':
        counts[result.outcome if result.outcome in counts else 'errors'] += 1
    elif result.failed:
        counts['errors'] += 1
    elif result.skipped:
        counts['skipped'] += 1


@pytest.fixture(scope='session')
def reporting(pytestconfig):
    return pytestconfig._fone_reporting


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    config = session.config
    facade = config._fone_reporting
    if not facade.enabled:
        return
    directory = Path(config.option.allure_report_dir)
    metadata = {'schema': 1, 'source': 'pytest', 'suite': report_suite(),
                'run_id': os.getenv('GITHUB_RUN_ID', 'local'), 'started_at': config._fone_started,
                'finished_at': round(time.time() * 1000), 'checkpoint': config.getoption('--fone-checkpoint'),
                'workload_profile': config.getoption('--fone-workload-profile'),
                'pytest_exit_code': int(exitstatus), 'counts': config._fone_counts}
    try:
        metadata['sanitization'] = facade.sanitizer.sanitize_results(directory)
        records = [parse_json(read_file(path, root=directory)) for path in directory.glob('*-result.json')]
        result_ids = [record.get('uuid') for record in records]
        if any(not isinstance(value, str) or not value for value in result_ids) or len(set(result_ids)) != len(result_ids):
            raise SanitizationError('Native results require distinct nonempty identities')
        metadata['result_ids'] = sorted(result_ids)
        metadata['result_count'] = len(result_ids)
    except SanitizationError as error:
        metadata['sanitization'] = {'status': 'failed', 'error': str(error)}
        session.exitstatus = pytest.ExitCode.INTERNAL_ERROR
    metadata['pytest_exit_code'] = int(session.exitstatus)
    write_json(directory / 'fone-run.json', facade.sanitizer.clean_json(metadata))
