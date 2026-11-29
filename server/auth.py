from dataclasses import dataclass
import json
import os
from pathlib import Path
import re


DEMO_IDENTITIES = {
    'demo-seller-token': {'user_id': 'seller-demo', 'role': 'seller', 'point_ids': ['snt-demo']},
    'demo-other-seller-token': {'user_id': 'seller-other', 'role': 'seller', 'point_ids': ['snt-demo']},
    'demo-manager-token': {'user_id': 'manager-demo', 'role': 'manager', 'point_ids': ['snt-demo']},
}


@dataclass(frozen=True)
class Principal:
    user_id: str
    role: str
    point_ids: frozenset[str]


def load_identities() -> dict[str, Principal]:
    filename = os.getenv('SKYNET_IDENTITIES_FILE')
    if filename:
        rows = json.loads(Path(filename).read_text())
    elif os.getenv('SKYNET_DEMO_AUTH') == '1':
        rows = DEMO_IDENTITIES
    else:
        return {}
    result = {}
    for token, row in rows.items():
        ids = [row['user_id'], *row['point_ids']]
        if (not isinstance(token, str) or not token or any(char.isspace() for char in token)
                or row['role'] not in {'seller', 'manager'} or not row['point_ids']
                or not isinstance(row['point_ids'], list)
                or not all(isinstance(value, str) and re.fullmatch(r'[a-zA-Z0-9_.-]{1,80}', value) for value in ids)):
            raise ValueError('Invalid server identity configuration')
        result[token] = Principal(row['user_id'], row['role'], frozenset(row['point_ids']))
    return result
