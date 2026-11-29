import argparse
import logging
import os
from pathlib import Path
import threading

from server.analysis import analyze_visit
from server.asr import ASRFailed, ASRUnavailable, transcribe_audio
from server.kimi_analysis import enrich_analysis
from server.store import VisitStore


LOG = logging.getLogger(__name__)


def issue(code, message, retryable):
    return {'code': code, 'message': message, 'retryable': retryable}


def process_one(store):
    visit = store.claim()
    if visit is None:
        return False
    transcript = visit['transcript']
    raw_transcript = visit['raw_transcript']
    try:
        if transcript is None:
            transcript = transcribe_audio(visit['audio_path'])
            raw_transcript = '\n'.join(turn['text'] for turn in transcript)
        result = enrich_analysis(visit, analyze_visit(visit, transcript))
    except ASRUnavailable as exc:
        store.finish(visit, 'awaiting_transcript', error=issue('ASR_UNAVAILABLE', str(exc), True))
    except ASRFailed as exc:
        store.finish(visit, 'failed', error=issue('ASR_FAILED', str(exc), False))
    except Exception as exc:
        LOG.error('Failed to process visit %s (%s)', visit['visit_id'], type(exc).__name__)
        store.finish(visit, 'failed', transcript=transcript, raw_transcript=raw_transcript,
                     error=issue('PROCESSING_FAILED', 'Не удалось обработать визит.', False))
    else:
        store.finish(visit, 'ready', transcript=transcript, raw_transcript=raw_transcript, analysis=result)
    return True


def run_worker(store, stop):
    while not stop.is_set():
        try:
            did_work = process_one(store)
        except Exception as exc:
            LOG.error('Worker temporarily unavailable (%s)', type(exc).__name__)
            did_work = False
        if not did_work:
            stop.wait(0.5)


def main():
    parser = argparse.ArgumentParser(description='Process durable visit jobs.')
    parser.add_argument('--db', type=Path, default=Path(os.getenv('SKYNET_DB', '.local/visits.sqlite3')))
    parser.add_argument('--retry-asr', action='store_true', help='Requeue visits waiting for local ASR.')
    parser.add_argument('--once', action='store_true', help='Process queued visits and exit.')
    args = parser.parse_args()
    store = VisitStore(args.db)
    if args.retry_asr:
        print(f'Requeued visits: {store.retry_asr()}')
    if args.once:
        while process_one(store):
            pass
    else:
        try:
            run_worker(store, threading.Event())
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
