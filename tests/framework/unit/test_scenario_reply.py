"""The one parser of scenario reply envelopes, without a device.

Every scenario reply goes through ``scenario_reply`` and ``scenario_failure``, so the
exact exception types the result-contract pins expect hold for every caller: an ordinary
failure is exactly ``Failure``, never a subclass, and a caller's typed exception comes only
from its own ``errors`` and only at exit 1. A reply that breaks the schema or contradicts
its exit code is a protocol error, raised even for a caller that collects failures.
"""
import json
from types import SimpleNamespace

import pytest

from fone_testing.platforms.linux.scenarios import ENVELOPE_KEYS, Scenarios, scenario_failure, scenario_reply
from fone_testing.platforms.linux.tools import Iperf3, Memtester, StressNg
from fone_testing.platforms.linux.workloads import command_plan
from fone_testing.reporting.evidence.redaction import SENSITIVE_KEY
from fone_testing.reporting.evidence.sanitize import Sanitizer
from fone_testing.runtime.errors import Failure
from tests.framework.fakes.local_dut import RecordingReporting, reported_text
from tests.framework.fakes.scenario_shell import ScenarioShell

LABEL = 'scenario-reply'
PASSED = {'status': 'passed', 'value': {'seen': True}, 'error': None, 'diagnostics': {}, 'steps': []}
FAILED = {'status': 'failed', 'value': None, 'error': 'RuntimeError: it broke', 'diagnostics': {'unit': 'x'},
          'steps': []}
CODED = {**FAILED, 'error_code': 'missing_card'}
REFUSED = {**FAILED, 'error_code': 'refused'}


class Typed(Failure):
    """A caller's own exception for one error code."""


def line(reply):
    # The deployed SSH shell prints its banner first; only the last line is the reply.
    return ('banner\n' + json.dumps(reply) + '\n').encode()


def context(tmp_path, shell=None):
    return SimpleNamespace(remote='/var/tmp/fone-unit', shell=shell, reporting=RecordingReporting(Sanitizer()),
                           output=tmp_path, secrets=[])


def without(reply, key):
    return {name: value for name, value in reply.items() if name != key}


@pytest.mark.parametrize(('reply', 'code'), [(PASSED, 0), (FAILED, 1), (CODED, 1), (REFUSED, 2)])
def test_a_valid_envelope_is_returned_unchanged(reply, code):
    assert scenario_reply(line(reply), code, LABEL) == reply


@pytest.mark.parametrize(('reply', 'code', 'budget'), [
    (FAILED, 2, None), (CODED, 2, None), ({**FAILED, 'error_code': 'interrupted'}, 2, None), (REFUSED, 1, None),
    (REFUSED, 124, 30),
], ids=['no code at exit 2', 'other code at exit 2', 'interrupted at exit 2', 'refused at exit 1',
        'refused at exit 124 with budget'])
def test_exit_2_goes_with_refused_and_refused_with_exit_2(tmp_path, reply, code, budget):
    # A refusal started nothing; a failure that exits 2 would skip the caller's errors= mapping.
    message = f'{LABEL}: exit {code} contradicts the reply error_code {reply.get("error_code", "(none)")}'
    with pytest.raises(Failure) as failure:
        scenario_reply(line(reply), code, LABEL, budget=budget)
    assert type(failure.value) is Failure and str(failure.value) == message
    with pytest.raises(Failure) as failure:
        Scenarios(context(tmp_path)).reply(line(reply), code, LABEL, budget=budget, check=False)
    assert type(failure.value) is Failure and str(failure.value) == message


MALFORMED = {
    'extra key': {**PASSED, 'observation': {}},
    **{f'missing {key}': without(PASSED, key) for key in ENVELOPE_KEYS},
    'missing error on failed': without(FAILED, 'error'),
    'status held': {**PASSED, 'status': 'held'},
    'status ok': {**PASSED, 'status': True},
    'error empty on failed': {**FAILED, 'error': ''},
    'error null on failed': {**FAILED, 'error': None},
    'error not text on failed': {**FAILED, 'error': {'text': 'it broke'}},
    'error set on passed': {**PASSED, 'error': 'it broke'},
    'error_code on passed': {**PASSED, 'error_code': 'refused'},
    'error_code upper case': {**FAILED, 'error_code': 'Refused'},
    'error_code leading digit': {**FAILED, 'error_code': '1refused'},
    'error_code empty': {**FAILED, 'error_code': ''},
    'error_code not text': {**FAILED, 'error_code': 7},
    'diagnostics a list': {**PASSED, 'diagnostics': []},
    'diagnostics null': {**PASSED, 'diagnostics': None},
    'steps an object': {**PASSED, 'steps': {}},
    'steps null': {**PASSED, 'steps': None},
}


@pytest.mark.parametrize('reply', MALFORMED.values(), ids=MALFORMED.keys())
def test_a_schema_violation_is_a_plain_failure_also_without_check(tmp_path, reply):
    code = 0 if reply.get('status') == 'passed' else 1
    with pytest.raises(Failure) as failure:
        scenario_reply(line(reply), code, LABEL)
    assert type(failure.value) is Failure
    assert str(failure.value) == LABEL + ': the reply is not a scenario envelope'
    # A protocol error is never collected: check=False does not turn it into a returned reply.
    scenarios = Scenarios(context(tmp_path))
    with pytest.raises(Failure, match='^scenario-reply: the reply is not a scenario envelope$'):
        scenarios.reply(line(reply), code, LABEL, check=False, attach='Reply')
    assert reported_text(scenarios.context) == []


@pytest.mark.parametrize('stdout', [b'', b'RuntimeError: it broke\n', b'{"status": "passed"\n', b'[1, 2]\n'],
                         ids=['empty', 'traceback tail', 'cut line', 'json list'])
def test_a_last_line_that_is_no_json_object_is_a_plain_failure(tmp_path, stdout):
    with pytest.raises(Failure) as failure:
        Scenarios(context(tmp_path)).reply(stdout, 1, LABEL, check=False)
    assert type(failure.value) is Failure
    assert str(failure.value) == LABEL + ': the last line of output is not a JSON object'


@pytest.mark.parametrize(('reply', 'code', 'budget'), [
    (PASSED, 1, None), (PASSED, 2, None), (PASSED, 124, 30), (FAILED, 0, None), (FAILED, 124, None),
    (FAILED, 3, None), (FAILED, 137, 30), (CODED, 0, None),
], ids=['passed exit 1', 'passed exit 2', 'passed exit 124 with budget', 'failed exit 0',
        'failed exit 124 without budget', 'failed exit 3', 'failed exit 137 with budget', 'coded exit 0'])
def test_an_exit_code_that_contradicts_the_status_is_a_plain_failure(tmp_path, reply, code, budget):
    with pytest.raises(Failure) as failure:
        scenario_reply(line(reply), code, LABEL, budget=budget)
    assert type(failure.value) is Failure
    assert str(failure.value) == f'{LABEL}: exit {code} contradicts the reply status {reply["status"]}'
    with pytest.raises(Failure, match=f'^{LABEL}: exit {code} contradicts'):
        Scenarios(context(tmp_path)).reply(line(reply), code, LABEL, budget=budget, check=False)


def test_exit_124_with_an_outer_budget_is_a_plain_timeout_failure(tmp_path):
    # GNU timeout exits 124 even when the scenario printed its failed envelope on SIGTERM.
    assert scenario_reply(line(CODED), 124, LABEL, budget=30) == CODED
    with pytest.raises(Failure) as failure:
        Scenarios(context(tmp_path)).reply(line(CODED), 124, LABEL, budget=30, errors={'missing_card': Typed})
    assert type(failure.value) is Failure
    assert str(failure.value) == f'{LABEL}: timed out after 30 s on the DUT: RuntimeError: it broke'
    assert failure.value.reply == CODED


def test_a_mapped_error_code_raises_the_callers_type_only_at_exit_1():
    error = scenario_failure(CODED, 1, LABEL, errors={'missing_card': Typed})
    assert type(error) is Typed
    assert str(error) == 'RuntimeError: it broke' and error.reply == CODED
    # A callable that builds the instance is a mapping too.
    built = scenario_failure(CODED, 1, LABEL, errors={'missing_card': lambda text: Typed('built: ' + text)})
    assert type(built) is Typed and str(built) == 'built: RuntimeError: it broke'


@pytest.mark.parametrize(('reply', 'code', 'errors'), [
    (CODED, 2, {'missing_card': Typed}),
    (CODED, 1, {'other_code': Typed}),
    (CODED, 1, None),
    (FAILED, 1, {'missing_card': Typed}),
], ids=['mapped code at exit 2', 'unmapped code at exit 1', 'no mapping', 'no code at exit 1'])
def test_every_other_failure_is_exactly_failure(reply, code, errors):
    error = scenario_failure(reply, code, LABEL, errors=errors)
    assert type(error) is Failure
    assert str(error) == f'{LABEL}: RuntimeError: it broke'
    assert error.reply == reply


def test_the_callers_failure_template_sets_the_plain_message(tmp_path):
    with pytest.raises(Failure) as failure:
        # A refusal (exit 2) is never mapped, even when the caller names its code.
        Scenarios(context(tmp_path)).reply(line(REFUSED), 2, LABEL, failure='Pre {label}: {error}',
                                           errors={'refused': Typed})
    assert type(failure.value) is Failure
    assert str(failure.value) == f'Pre {LABEL}: RuntimeError: it broke'
    assert failure.value.reply == REFUSED
    # A brace in the device's error text is text, not a template field.
    braced = {**FAILED, 'error': 'KeyError: {label}'}
    assert str(scenario_failure(braced, 1, LABEL)) == LABEL + ': KeyError: {label}'


def test_the_typed_exception_carries_the_reply_through_reply(tmp_path):
    with pytest.raises(Typed) as failure:
        Scenarios(context(tmp_path)).reply(line(CODED), 1, LABEL, errors={'missing_card': Typed})
    assert failure.value.reply == CODED


STEPS = [{'title': 'Open the clip', 'status': 'passed', 'seconds': 0.2},
         {'title': 'Close the clip', 'status': 'failed', 'error': 'it broke'}]
WITH_OUTPUT = {**FAILED, 'value': {'status': 'fail', 'output': 'raw tool output\n'}, 'steps': STEPS}


def attached(recorded, title):
    """The JSON attached under ``title``, which must appear exactly once."""
    assert recorded.count(json.dumps(title)) == 1
    return json.loads(recorded[recorded.index(json.dumps(title)) + 1])


def test_reply_replays_the_steps_then_attaches_once_without_the_output(tmp_path):
    scenarios = Scenarios(context(tmp_path))
    with pytest.raises(Failure) as failure:
        scenarios.reply(line(WITH_OUTPUT), 1, LABEL, attach='Stage reply')
    assert type(failure.value) is Failure
    # The exception and the caller keep the output; the report never shows it.
    assert failure.value.reply['value']['output'] == 'raw tool output\n'
    recorded = reported_text(scenarios.context)
    shown = attached(recorded, 'Stage reply')
    assert shown == {**WITH_OUTPUT, 'value': {'status': 'fail'}}
    titles = [json.dumps(row['title']) for row in STEPS]
    assert [recorded.count(title) for title in titles] == [1, 1]
    assert max(recorded.index(title) for title in titles) < recorded.index(json.dumps('Stage reply'))


def test_check_false_returns_a_failed_envelope_attached_and_unraised(tmp_path):
    scenarios = Scenarios(context(tmp_path))
    reply = scenarios.reply(line(WITH_OUTPUT), 1, LABEL, check=False, attach='Wi-Fi join')
    assert reply == WITH_OUTPUT
    assert attached(reported_text(scenarios.context), 'Wi-Fi join')['status'] == 'failed'


def test_without_attach_nothing_is_attached(tmp_path):
    scenarios = Scenarios(context(tmp_path))
    assert scenarios.reply(line(PASSED), 0, LABEL) == PASSED
    assert reported_text(scenarios.context) == []


def media_run(tmp_path, reply, code, **options):
    shell = ScenarioShell(reply=lambda launch, input, label: (code, line(reply)))
    ctx = context(tmp_path, shell)
    return ctx, Scenarios(ctx).run('media_playback', 'state', label=LABEL, timeout=35, sudo=False,
                                   **options)


def test_run_with_envelope_returns_it_and_attaches_it_once(tmp_path):
    ctx, reply = media_run(tmp_path, {**PASSED, 'value': {'output': 'raw', 'speed': 1}}, 0, attach='Kodi state')
    assert reply['value'] == {'output': 'raw', 'speed': 1}
    assert attached(reported_text(ctx), 'Kodi state')['value'] == {'speed': 1}


def test_run_with_envelope_raises_by_default_and_collects_with_check_false(tmp_path):
    with pytest.raises(Failure) as failure:
        media_run(tmp_path, FAILED, 1, attach='Kodi state')
    assert type(failure.value) is Failure and str(failure.value) == LABEL + ': RuntimeError: it broke'
    ctx, reply = media_run(tmp_path, FAILED, 1, check=False, attach='Kodi state')
    assert reply == FAILED
    assert attached(reported_text(ctx), 'Kodi state') == FAILED


def test_run_hands_its_outer_budget_to_the_parser(tmp_path):
    shell = ScenarioShell(reply=lambda launch, input, label: (124, line(FAILED)))
    with pytest.raises(Failure, match=f'^{LABEL}: timed out after 30 s on the DUT: RuntimeError: it broke$'):
        Scenarios(context(tmp_path, shell)).run('mediabox_service', 'run', {}, label=LABEL,
                                                timeout=60, budget=30, kill_after=5)


@pytest.mark.parametrize('options', [{}, {'attach': 'Reply'}, {'failure': '{label}: {error}'},
                                     {'errors': {'missing_card': Typed}}],
                         ids=['plain', 'attach', 'failure', 'errors'])
def test_run_returns_the_envelope_of_a_passed_reply(tmp_path, options):
    # One reply shape: no (exit code, reply) pair, whatever options the caller gives.
    ctx, reply = media_run(tmp_path, PASSED, 0, **options)
    assert reply == PASSED
    assert [call.kind for call in ctx.shell.calls] == ['run', 'upload', 'run']


def test_no_envelope_or_plan_key_reads_as_a_credential():
    # A key matching SENSITIVE_KEY has its value masked in the published report.
    plan = {**command_plan([StressNg().cpu(120), StressNg().vm(), Memtester().check(), Iperf3().server('10.0.2.10')],
                           budget=60, host_verdict='memtester'), 'output': '/var/tmp/fone-unit/results'}
    keys = {*ENVELOPE_KEYS, 'error_code', *plan, *(key for command in plan['commands'] for key in command)}
    assert len(plan['commands']) == 4 and 'argv' in keys
    assert [key for key in sorted(keys) if SENSITIVE_KEY.search(key)] == []
    # The control: the rule does catch a credential-like key.
    assert SENSITIVE_KEY.search('token')
