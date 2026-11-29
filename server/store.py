from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile
import time
from uuid import uuid4


AUDIO_SUFFIX = {
    'audio/webm': '.webm', 'video/webm': '.webm', 'audio/ogg': '.ogg', 'application/ogg': '.ogg',
    'audio/wav': '.wav', 'audio/wave': '.wav', 'audio/x-wav': '.wav', 'audio/mp4': '.m4a',
    'video/mp4': '.mp4', 'audio/x-m4a': '.m4a', 'audio/mpeg': '.mp3',
}


class VisitConflict(Exception):
    """A visible visit already uses this UUID with a different payload."""


class VisitHidden(Exception):
    """The caller cannot read or claim this UUID."""


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def public_visit(visit):
    hidden = {'transcript', 'raw_transcript', 'analysis', 'reviews', 'audio_path', 'lease'}
    return {key: value for key, value in visit.items() if key not in hidden}


class VisitStore:
    def __init__(self, db_path):
        self.db_path = Path(db_path)
        self.audio_dir = self.db_path.parent / 'audio'
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS visits (
                    visit_id TEXT PRIMARY KEY, seller_id TEXT NOT NULL, point_id TEXT NOT NULL,
                    shift_date TEXT NOT NULL, metadata TEXT NOT NULL, hash TEXT NOT NULL,
                    source_kind TEXT NOT NULL, audio_name TEXT, transcript TEXT, raw_transcript TEXT,
                    status TEXT NOT NULL, analysis TEXT, error TEXT, lease TEXT, lease_until REAL
                );
                CREATE INDEX IF NOT EXISTS visits_scope ON visits(point_id, seller_id, shift_date);
                CREATE TABLE IF NOT EXISTS price_reviews (
                    visit_id TEXT NOT NULL REFERENCES visits(visit_id), turn_id TEXT NOT NULL,
                    decision TEXT NOT NULL, note TEXT NOT NULL, reviewed_at TEXT NOT NULL,
                    manager_id TEXT NOT NULL, PRIMARY KEY(visit_id, turn_id)
                );
            ''')

    def connect(self):
        db = sqlite3.connect(self.db_path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys = ON')
        return db

    def _write_audio(self, name, audio):
        self.audio_dir.mkdir(exist_ok=True)
        destination = self.audio_dir / name
        with NamedTemporaryFile(dir=self.audio_dir, delete=False) as temporary:
            tmp_path = Path(temporary.name)
            try:
                temporary.write(audio)
                temporary.flush()
                os.fsync(temporary.fileno())
                os.replace(tmp_path, destination)
                directory_fd = os.open(self.audio_dir, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            finally:
                tmp_path.unlink(missing_ok=True)

    def _submit(self, db, metadata, transcript, raw_transcript, audio, media_type):
        metadata = {**metadata, 'region': metadata.get('region')}
        identity = metadata['visit_id']
        source_kind = 'transcript' if transcript is not None else 'audio'
        audio_hash = sha256(audio).hexdigest() if audio is not None else None
        checksum = sha256(encode([metadata, transcript, raw_transcript, audio_hash]).encode()).hexdigest()
        existing = db.execute('SELECT * FROM visits WHERE visit_id = ?', (identity,)).fetchone()
        if existing is not None:
            if (existing['seller_id'], existing['point_id']) != (metadata['seller_id'], metadata['point_id']):
                raise VisitHidden(identity)
            if existing['hash'] != checksum:
                raise VisitConflict(identity)
            return self._record(existing), False
        if transcript is not None and raw_transcript is None:
            raw_transcript = '\n'.join(turn['text'] for turn in transcript)
        audio_name = None
        if audio is not None:
            audio_name = identity + '-' + audio_hash + AUDIO_SUFFIX[media_type]
            self._write_audio(audio_name, audio)
        db.execute('''INSERT INTO visits(visit_id,seller_id,point_id,shift_date,metadata,hash,source_kind,
                      audio_name,transcript,raw_transcript,status) VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
                   (identity, metadata['seller_id'], metadata['point_id'], metadata['shift_date'], encode(metadata),
                    checksum, source_kind, audio_name, encode(transcript) if transcript is not None else None,
                    raw_transcript, 'queued'))
        row = db.execute('SELECT * FROM visits WHERE visit_id = ?', (identity,)).fetchone()
        return self._record(row), True

    def submit(self, metadata, *, transcript=None, raw_transcript=None, audio=None, media_type=None):
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            return self._submit(db, metadata, transcript, raw_transcript, audio, media_type)

    def import_transcripts(self, payloads):
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            return [self._submit(db, meta, turns, raw, None, None) for meta, turns, raw in payloads]

    def _record(self, row, reviews=()):
        return {**json.loads(row['metadata']), 'status': row['status'], 'source_kind': row['source_kind'],
                'error': json.loads(row['error']) if row['error'] else None,
                'transcript': json.loads(row['transcript']) if row['transcript'] else None,
                'raw_transcript': row['raw_transcript'],
                'analysis': json.loads(row['analysis']) if row['analysis'] else None,
                'reviews': list(reviews), 'audio_path': self.audio_dir / row['audio_name'] if row['audio_name'] else None,
                'lease': row['lease']}

    def get_visit(self, visit_id):
        with closing(self.connect()) as db, db:
            row = db.execute('SELECT * FROM visits WHERE visit_id = ?', (visit_id,)).fetchone()
            if row is None:
                return None
            return self._record(row)

    def list_visits(self, point_ids=None, seller_id=None):
        clauses, arguments = [], []
        if point_ids is not None:
            if not point_ids:
                return []
            clauses.append('point_id IN (' + ','.join('?' for _ in point_ids) + ')')
            arguments.extend(point_ids)
        if seller_id is not None:
            clauses.append('seller_id = ?')
            arguments.append(seller_id)
        where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
        with closing(self.connect()) as db, db:
            db.execute('BEGIN')
            rows = db.execute('SELECT * FROM visits' + where + ' ORDER BY shift_date, visit_id', arguments).fetchall()
            reviews = {}
            for row in db.execute('SELECT r.* FROM price_reviews AS r JOIN visits USING(visit_id)' + where, arguments):
                review = dict(row)
                reviews.setdefault(review.pop('visit_id'), []).append(review)
            return [self._record(row, reviews.get(row['visit_id'], ())) for row in rows]

    def claim(self, *, lease_seconds=900):
        now = time.time()
        lease = str(uuid4())
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('''SELECT * FROM visits WHERE status='queued' OR
                                (status='processing' AND lease_until < ?) ORDER BY shift_date, rowid LIMIT 1''',
                             (now,)).fetchone()
            if row is None:
                return None
            db.execute("UPDATE visits SET status='processing', lease=?, lease_until=? WHERE visit_id=?",
                       (lease, now + lease_seconds, row['visit_id']))
            return {**self._record(row), 'status': 'processing', 'lease': lease}

    def finish(self, visit, status, *, transcript=None, raw_transcript=None, analysis=None, error=None):
        with closing(self.connect()) as db, db:
            updated = db.execute('''UPDATE visits SET status=?, analysis=?, error=?, lease=NULL, lease_until=NULL,
                                    transcript=COALESCE(?,transcript), raw_transcript=COALESCE(?,raw_transcript)
                                    WHERE visit_id=? AND status='processing' AND lease=?''',
                                 (status, encode(analysis) if analysis is not None else None,
                                  encode(error) if error is not None else None,
                                  encode(transcript) if transcript is not None else None, raw_transcript,
                                  visit['visit_id'], visit['lease']))
            return updated.rowcount == 1

    def retry_asr(self):
        with closing(self.connect()) as db, db:
            updated = db.execute("UPDATE visits SET status='queued',error=NULL WHERE status='awaiting_transcript'")
            return updated.rowcount

    def put_review(self, visit_id, turn_id, decision, note, manager_id):
        review = {'turn_id':turn_id, 'decision':decision, 'note':note, 'manager_id':manager_id,
                  'reviewed_at':datetime.now(timezone.utc).isoformat()}
        with closing(self.connect()) as db, db:
            db.execute('''INSERT INTO price_reviews(visit_id,turn_id,decision,note,reviewed_at,manager_id)
                          VALUES(:visit_id,:turn_id,:decision,:note,:reviewed_at,:manager_id)
                          ON CONFLICT(visit_id,turn_id) DO UPDATE SET decision=excluded.decision,
                          note=excluded.note, reviewed_at=excluded.reviewed_at, manager_id=excluded.manager_id''',
                       {**review, 'visit_id': visit_id})
        return review
