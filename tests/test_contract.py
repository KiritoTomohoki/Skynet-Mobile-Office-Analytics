import json
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator, FormatChecker

CONTRACT = Path(__file__).resolve().parents[1] / 'contracts'


@pytest.mark.parametrize(('name', 'schema'), [
    ('visit-request', 'VisitInput'),
    ('visit-accepted', 'Visit'),
    ('visit-processing', 'Visit'),
    ('visit-duplicate', 'Visit'),
    ('analysis-ready', 'Analysis'),
    ('error-conflict', 'Error'),
])
def test_contract_example(name, schema):
    document = yaml.safe_load((CONTRACT / 'openapi.yaml').read_text())
    root_schema = {'components': document['components'], '$ref': f'#/components/schemas/{schema}'}
    fixture = json.loads((CONTRACT / 'examples' / f'{name}.json').read_text())
    Draft202012Validator(root_schema, format_checker=FormatChecker()).validate(fixture)
