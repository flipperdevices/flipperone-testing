"""Product upload must not turn framework or preparation checks into coverage."""
import json
import pytest

from fone_testing.reporting.testops.results import export_results


def result(root, name, scope):
    record = {'uuid': name, 'name': name, 'labels': [
        {'name': 'test_scope', 'value': scope}, {'name': 'component', 'value': 'Wi-Fi'},
        {'name': 'suite', 'value': 'Connectivity'}, {'name': 'test_level', 'value': 'Integration'}]}
    (root / (name + '-result.json')).write_text(json.dumps(record))
    return record


def test_upload_preserves_product_steps_and_fixtures_but_excludes_other_scopes(tmp_path):
    source = tmp_path / 'allure-results'
    source.mkdir()
    product = result(source, 'product', 'product')
    product['steps'] = [{'name': 'Observe connection', 'attachments': [
        {'source': 'connection-attachment.json', 'name': 'Connection', 'type': 'application/json'}]}]
    (source / 'product-result.json').write_text(json.dumps(product))
    result(source, 'support', 'support')
    result(source, 'framework', 'framework')
    container = {'uuid': 'fixture', 'children': ['product', 'support'], 'befores': [
        {'name': 'Prepare AP', 'attachments': [{'source': 'ap-attachment.txt', 'name': 'AP', 'type': 'text/plain'}]}]}
    (source / 'fixture-container.json').write_text(json.dumps(container))
    (source / 'connection-attachment.json').write_text('{}')
    (source / 'ap-attachment.txt').write_text('prepared')
    (source / 'unused-attachment.txt').write_text('not part of product evidence')
    output = tmp_path / 'upload'
    assert export_results(source, output) == 1
    assert {path.name for path in output.iterdir()} == {
        'product-result.json', 'fixture-container.json', 'connection-attachment.json', 'ap-attachment.txt'}
    assert json.loads((output / 'fixture-container.json').read_text())['children'] == ['product']
    assert json.loads((source / 'fixture-container.json').read_text())['children'] == ['product', 'support']
    assert json.loads((output / 'product-result.json').read_text()) == product


def test_empty_product_upload_is_explicit_and_does_not_create_output(tmp_path):
    source = tmp_path / 'allure-results'
    source.mkdir()
    result(source, 'framework', 'framework')
    output = tmp_path / 'upload'
    with pytest.raises(ValueError, match='No product results'):
        export_results(source, output)
    assert not output.exists()
