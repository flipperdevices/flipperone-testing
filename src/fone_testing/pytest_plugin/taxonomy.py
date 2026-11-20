"""Product metadata, translated to Allure labels by the pytest adapter."""

FIELD_LABELS = {
    'test_type': 'test_type',
    'component': 'component',
    'suite': 'suite',
    'level': 'test_level',
    'intent': 'test_intent',
    'primary_system': 'primary_system',
    'systems': 'systems_involved',
    'interfaces': 'interface',
    'release_lanes': 'release_lane',
    'criticality': 'release_criticality',
}
MULTIPLE = {'systems', 'interfaces', 'release_lanes'}
CHOICES = {
    'test_type': {'Functional', 'Non-functional'},
    'level': {'Component', 'Integration', 'E2E'},
    'intent': {'Business', 'Technical', 'Hybrid'},
    'release_lanes': {'Smoke', 'RC', 'Regression', 'Nightly', 'Soak'},
    'criticality': {'Core', 'High', 'Medium', 'Low'},
}


def case_metadata(item):
    """Merge module/class/method declarations; the closest value replaces a field."""
    markers = list(item.iter_markers('fone_metadata'))
    if not markers:
        return None
    metadata = {}
    for marker in reversed(markers):
        if marker.args:
            raise ValueError('fone_metadata accepts named fields only')
        unknown = set(marker.kwargs) - FIELD_LABELS.keys()
        if unknown:
            raise ValueError('Unknown fone_metadata fields: ' + ', '.join(sorted(unknown)))
        metadata.update(marker.kwargs)
    missing = {'component', 'suite', 'level'} - metadata.keys()
    if missing:
        raise ValueError('fone_metadata requires: ' + ', '.join(sorted(missing)))
    for field, value in metadata.items():
        if field in MULTIPLE:
            if not isinstance(value, (tuple, list)) or not value:
                raise ValueError(field + ' must be a nonempty tuple or list of strings')
            values = value
        else:
            values = (value,)
        for text in values:
            if not isinstance(text, str) or not text or text != text.strip():
                raise ValueError(field + ' must contain nonempty strings without surrounding whitespace')
            if field in CHOICES and text not in CHOICES[field]:
                raise ValueError('Unknown ' + field + ': ' + text)
        if len(set(values)) != len(values):
            raise ValueError('Duplicate values in ' + field)
    if ('primary_system' in metadata
            and metadata['primary_system'] not in metadata.get('systems', ())):
        raise ValueError('primary_system must also appear in systems')
    return metadata


def case_labels(metadata):
    """Yield one label per value; automatic execution needs no per-test setting."""
    for field, value in metadata.items():
        for text in value if field in MULTIPLE else (value,):
            yield FIELD_LABELS[field], text
    yield 'execution', 'Automated'
