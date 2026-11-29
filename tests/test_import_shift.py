import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pydantic import ValidationError

from server.analysis import analyze_visit
from server.import_shift import import_shift
from server.models import VisitInput
from server.store import VisitConflict, VisitStore


EXAMPLE = Path(__file__).resolve().parents[1] / 'contracts' / 'examples' / 'visit-request.json'
NEW_VISIT_ID = 'bccf207d-adf8-4960-a67b-6fdea8c72cf6'


class ShiftImportTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.source = root / 'shift.json'
        self.db = root / 'visits.sqlite3'
        self.first = json.loads(EXAMPLE.read_text(encoding='utf-8'))
        self.second = {**self.first, 'visit_id': NEW_VISIT_ID, 'raw_transcript': 'Второй учебный визит'}

    def write_shift(self, *visits):
        self.source.write_text(json.dumps({'visits': visits}, ensure_ascii=False), encoding='utf-8')

    def write_segments(self, *segments):
        self.source.write_text(json.dumps({'segments': segments}, ensure_ascii=False), encoding='utf-8')

    def test_explicit_boundaries_keep_turns_in_their_visit(self):
        first = {key: value for key, value in self.first.items() if key != 'transcript'}
        second = {**first, 'visit_id': NEW_VISIT_ID}
        first_turn, second_turn = self.first['transcript'][:2]
        self.write_segments({'visit': first}, {'turn': first_turn}, {'visit': second}, {'turn': second_turn})

        initial = import_shift(self.source, self.db)
        self.assertEqual((initial['accepted'], initial['duplicates']), (2, 0))
        store = VisitStore(self.db)
        self.assertEqual(store.get_visit(first['visit_id'])['transcript'], [first_turn])
        self.assertEqual(store.get_visit(second['visit_id'])['transcript'], [second_turn])

        self.write_shift({**first, 'transcript': [first_turn]}, {**second, 'transcript': [second_turn]})
        resumed = import_shift(self.source, self.db)
        self.assertEqual((resumed['accepted'], resumed['duplicates']), (0, 2))

    def test_invalid_segment_boundaries_do_not_open_database(self):
        first = {key: value for key, value in self.first.items() if key != 'transcript'}
        second = {**first, 'visit_id': NEW_VISIT_ID}
        turn = {'turn': self.first['transcript'][0]}
        cases = [
            ([turn, {'visit': first}, turn], ValueError, 'before the first visit boundary'),
            ([{'visit': first}, {'visit': second}, turn], ValidationError, 'at least 1 item'),
            ([{'visit': first}, turn, {'visit': second}], ValidationError, 'at least 1 item'),
        ]
        for segments, exception, message in cases:
            with self.subTest(segments=segments):
                self.write_segments(*segments)
                with self.assertRaisesRegex(exception, message):
                    import_shift(self.source, self.db)
                self.assertFalse(self.db.exists())

    def test_reimport_keeps_existing_status_and_source(self):
        self.write_shift(self.first, self.second)
        initial = import_shift(self.source, self.db)
        self.assertEqual((initial['accepted'], initial['duplicates']), (2, 0))
        store = VisitStore(self.db)
        claim = store.claim()
        analysis = analyze_visit(claim, claim['transcript'])
        self.assertTrue(store.finish(claim, 'ready', analysis=analysis))

        resumed = import_shift(self.source, self.db)
        self.assertEqual((resumed['accepted'], resumed['duplicates']), (0, 2))
        self.assertEqual(resumed['visits'][0]['status'], 'ready')
        self.assertEqual(len(store.list_visits()), 2)
        self.assertEqual(store.get_visit(claim['visit_id'])['analysis'], analysis)
        self.assertEqual(store.get_visit(NEW_VISIT_ID)['raw_transcript'], self.second['raw_transcript'])

    def test_conflicting_second_visit_rolls_back_first(self):
        store = VisitStore(self.db)
        metadata, turns, raw = VisitInput.model_validate(self.second).intake()
        store.submit(metadata, transcript=turns, raw_transcript=raw)
        self.write_shift(self.first, {**self.second, 'raw_transcript': 'Другая версия второго визита'})

        with self.assertRaises(VisitConflict):
            import_shift(self.source, self.db)

        self.assertIsNone(store.get_visit(self.first['visit_id']))
        self.assertEqual(store.get_visit(NEW_VISIT_ID)['raw_transcript'], self.second['raw_transcript'])

    def test_invalid_visit_is_detected_before_opening_database(self):
        self.write_shift(self.first, {**self.second, 'transcript': []})

        with self.assertRaises(ValidationError):
            import_shift(self.source, self.db)

        self.assertFalse(self.db.exists())


if __name__ == '__main__':
    unittest.main()
