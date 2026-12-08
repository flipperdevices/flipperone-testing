"""Export product results for TestOps while retaining the complete local report."""
import argparse
import json
from pathlib import Path
import shutil
import tempfile

from fone_testing.reporting.evidence.files import parse_json, read_file, safe_attachment_path
from fone_testing.reporting.evidence.sanitize import Sanitizer


def export_results(source, output):
    source, output = Path(source).absolute(), Path(output).absolute()
    if output.exists() or output.is_relative_to(source):
        raise ValueError('Choose a new TestOps results directory outside the input')
    selected = {}
    for path in source.glob('*-result.json'):
        record = parse_json(read_file(path, root=source))
        labels = {(label['name'], label['value']) for label in record.get('labels', [])}
        if ('test_scope', 'product') in labels:
            if not all(any(name == field for name, value in labels) for field in ('component', 'suite', 'test_level')):
                raise ValueError('Product result is missing its Engineering View metadata')
            selected[path.name] = record
    if not selected:
        raise ValueError('No product results to upload to TestOps')
    identities = {record['uuid'] for record in selected.values()}
    for path in source.glob('*-container.json'):
        container = parse_json(read_file(path, root=source))
        children = [child for child in container.get('children', []) if child in identities]
        if children:
            selected[path.name] = {**container, 'children': children}

    sanitizer = Sanitizer()

    def attachments(value):
        if isinstance(value, dict):
            for attachment in value.get('attachments', []):
                yield sanitizer.validate_attachment(attachment)
            for key, child in value.items():
                if key != 'attachments':
                    yield from attachments(child)
        elif isinstance(value, list):
            for child in value:
                yield from attachments(child)

    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix='.testops-results-', dir=output.parent))
    try:
        for name, record in selected.items():
            (temporary / name).write_text(json.dumps(record, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        for name in {name for record in selected.values() for name in attachments(record)}:
            path = safe_attachment_path(source / name, root=source)
            shutil.copyfile(path, temporary / name)
        temporary.rename(output)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return len(identities)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    print('Product results exported:', export_results(args.input, args.output))


if __name__ == '__main__':
    main()
