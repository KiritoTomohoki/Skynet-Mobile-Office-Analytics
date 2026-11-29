"""Import an annotated shift with explicit visit boundaries into the server queue."""

import argparse
import json
from pathlib import Path

from pydantic import Field, TypeAdapter, ValidationError

from server.models import Input, Turn, VisitInput, VisitMetadata
from server.store import VisitConflict, VisitHidden, VisitStore


class AnnotatedShift(Input):
    visits: list[VisitInput] = Field(min_length=1)


class VisitBoundary(Input):
    visit: VisitMetadata


class TurnSegment(Input):
    turn: Turn


class SegmentedShift(Input):
    segments: list[VisitBoundary | TurnSegment] = Field(min_length=1)

    def split_visits(self) -> list[VisitInput]:
        groups: list[tuple[VisitMetadata, list[Turn]]] = []
        for index, segment in enumerate(self.segments):
            if isinstance(segment, VisitBoundary):
                groups.append((segment.visit, []))
            elif groups:
                groups[-1][1].append(segment.turn)
            else:
                raise ValueError(f'Segment {index + 1} contains a turn before the first visit boundary.')

        grouped = {'visits': [
            {**metadata.model_dump(), 'transcript': turns} for metadata, turns in groups
        ]}
        return AnnotatedShift.model_validate(grouped).visits


SHIFT_PAYLOAD = TypeAdapter(AnnotatedShift | SegmentedShift)


def parse_shift(body: bytes) -> list[VisitInput]:
    shift = SHIFT_PAYLOAD.validate_json(body)
    return shift.split_visits() if isinstance(shift, SegmentedShift) else shift.visits


def store_shift(store: VisitStore, inputs: list[VisitInput]) -> dict:
    stored = store.import_transcripts([visit.intake() for visit in inputs])
    visits = [
        {'visit_id': visit['visit_id'], 'status': visit['status'], 'created': created}
        for visit, created in stored
    ]
    inserted = sum(visit['created'] for visit in visits)
    return {'accepted': inserted, 'duplicates': len(visits) - inserted, 'visits': visits}


def import_shift(source: Path, db_path: Path) -> dict:
    inputs = parse_shift(source.read_bytes())
    return store_shift(VisitStore(db_path), inputs)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog='Supply a visits array or a segments array with explicit visit and turn entries.',
    )
    parser.add_argument('source', metavar='SOURCE.json', type=Path)
    parser.add_argument('--db', required=True, type=Path, help='Server SQLite database')
    args = parser.parse_args()
    try:
        summary = import_shift(args.source, args.db)
    except ValidationError as error:
        violations = error.errors(include_url=False, include_input=False, include_context=False)
        details = [f"{'.'.join(map(str, item['loc'])) or 'file'}: {item['msg']}" for item in violations]
        parser.error('\n'.join(details))
    except (VisitConflict, VisitHidden) as error:
        parser.error(f'Visit UUID {error.args[0]} is already used by a different submission. Batch rolled back.')
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
