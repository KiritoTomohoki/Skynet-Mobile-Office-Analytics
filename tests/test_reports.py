from email import policy
from email.parser import BytesParser
import os
from pathlib import Path
import smtplib
from socketserver import StreamRequestHandler, TCPServer
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from server.notifications import DailyDelivery
from server.reports import build_report, late_visit_ids


DAY = '2026-11-28'
CHECK = {
    'status': 'mismatch', 'turn_id': 'T2', 'quote': '750 рублей в месяц',
    'region': 'demo', 'tariff': 'base', 'payment_type': 'monthly',
    'expected_rub': 600, 'stated_rub': 750, 'source': 'catalog/demo.json',
    'catalog_version': 'demo-v1', 'viewed_on': DAY,
}


def visit(visit_id, *, point_id='p1', status='ready', outcome='no_application', checks=(), turns=()):
    return {
        'visit_id': visit_id, 'seller_id': 's1', 'point_id': point_id, 'trip_id': 'trip1',
        'shift_date': DAY, 'captured_at': f'{DAY}T06:00:00Z', 'timezone': 'Europe/Moscow',
        'status': status, 'region': 'demo',
        'analysis': {
            'outcome': outcome, 'strengths': [], 'price_checks': list(checks), 'coaching': None,
            'transcript': [{'turn_id': f't{number}', 'role': role, 'text': text}
                           for number, (role, text) in enumerate(turns, 1)],
        } if status == 'ready' else None,
    }


class ReportTests(unittest.TestCase):
    def test_uses_known_outcomes_and_applicable_visits_with_auditable_examples(self):
        application = visit('application', outcome='application', checks=[CHECK, CHECK])
        application['reviews'] = [{
            'turn_id': 'T2', 'decision': 'needs_follow_up', 'reviewed_at': f'{DAY}T10:00:00Z',
            'note': 'Уточнить источник', 'manager_id': 'm1',
        }]
        visits = [
            application,
            visit('refused', outcome='refused', checks=[{**CHECK, 'status': 'corrected'}]),
            visit('unknown', outcome='unknown', checks=[{**CHECK, 'status': 'insufficient_data'}]),
            visit('pending', status='processing'),
            visit('failed', status='failed'),
            visit('different-point', point_id='p2', outcome='application'),
        ]
        pending = late_visit_ids(visits, {('p1', DAY): {'application', 'refused', 'unknown', 'failed'}})
        report = build_report(visits, date_from=DAY, date_to=DAY, point_id='p1', late_visit_ids=pending)
        self.assertEqual(len(report['visits']), 5)
        self.assertEqual(report['applications'], 1)
        self.assertEqual(report['conversion_denominator'], 2)
        self.assertEqual(report['conversion_rate'], 0.5)
        self.assertEqual(report['pending'], 1)
        self.assertEqual(report['failed'], 1)
        self.assertEqual(report['late_visit_ids'], ['pending'])
        [pattern] = report['price_patterns']
        self.assertEqual(pattern['mismatched_visits'], 1)
        self.assertEqual(pattern['applicable_visits'], 2)
        [example] = pattern['examples']
        self.assertEqual(example['price_check']['turn_id'], 'T2')
        self.assertEqual(example['review']['decision'], 'needs_follow_up')

    def test_missing_known_outcomes_leave_conversion_unavailable(self):
        report = build_report([visit('unknown', outcome='unknown')], date_from=DAY, date_to=DAY)
        self.assertEqual(report['conversion_denominator'], 0)
        self.assertIsNone(report['conversion_rate'])

    def test_coaching_for_repeated_mismatch_references_newest_turn(self):
        older = visit('older', checks=[CHECK])
        older['captured_at'] = f'{DAY}T09:00:00+03:00'
        newer = visit('newer', checks=[{**CHECK, 'turn_id': 'T3'}])
        newer['captured_at'] = f'{DAY}T07:00:00Z'
        report = build_report([older, newer], date_from=DAY, date_to=DAY)
        self.assertEqual(report['price_patterns'][0]['mismatched_visits'], 2)
        self.assertEqual(report['coaching']['visit_id'], 'newer')
        self.assertEqual(report['coaching']['turn_id'], 'T3')

    def test_conversation_topics_have_exact_evidence_and_count_each_visit_once(self):
        first = visit('first', turns=[('customer', 'Нужно ли платить зимой?'),
                                     ('customer', 'Можно ли оформить сезонную паузу?'),
                                     ('customer', 'Дорого, я подумаю.')])
        second = visit('second', outcome='refused', turns=[('customer', 'Не буду подключать.'),
                                                          ('seller', 'Почему?'),
                                                          ('customer', 'Потому что для нас дорого.')])
        no_reason = visit('no-reason', turns=[('seller', 'Дорого?'), ('customer', 'Я подумаю.')])
        unknown_speaker = visit('unknown-speaker', outcome='unknown', turns=[('unknown', 'Сколько стоит роутер?')])
        outside_scope = visit('outside', point_id='p2', outcome='refused', turns=[('customer', 'Не буду подключать, дорого.')])
        report = build_report([first, second, no_reason, unknown_speaker, outside_scope],
                              date_from=DAY, date_to=DAY, point_id='p1')

        [reason] = report['refusal_reasons']
        self.assertEqual((reason['kind'], reason['visit_count']), ('price', 2))
        self.assertEqual({(item['visit_id'], item['turn_id'], item['quote']) for item in reason['examples']}, {
            ('first', 't3', 'Дорого, я подумаю.'), ('second', 't3', 'Потому что для нас дорого.'),
        })
        [questions] = report['frequent_questions']
        self.assertEqual((questions['kind'], questions['visit_count']), ('seasonality', 1))
        self.assertEqual(questions['examples'][0]['quote'], 'Нужно ли платить зимой?')
        self.assertIn('абонплату', report['coaching']['text'])
        self.assertIn(report['coaching']['quote'], {item['quote'] for item in reason['examples']})

    def test_prepaid_tariff_and_installation_remain_separate_price_patterns(self):
        subscription = {**CHECK, 'payment_type': 'one_time', 'charge': 'subscription', 'term_days': 90}
        installation = {**CHECK, 'payment_type': 'one_time', 'charge': 'install', 'term_days': 90}
        report = build_report([visit('visit', checks=[subscription, installation])], date_from=DAY, date_to=DAY)
        self.assertEqual({(item['charge'], item['term_days']) for item in report['price_patterns']},
                         {('subscription', 90), ('install', 90)})


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.db = Path(temporary.name) / 'report.sqlite3'
        self.delivery = DailyDelivery(self.db)
        self.request = dict(
            manager_id='m1', point_id='p1', shift_date=DAY, visit_ids=['v1'], subject='Отчёт',
            body='Сводка с диалогами: http://localhost/reports', recipient='m1@example.test',
            sender='server@example.test', host='127.0.0.1', port=1025,
        )

    @patch('server.notifications.smtplib.SMTP')
    def test_deduplicates_after_restart_and_keeps_original_snapshot(self, smtp_factory):
        smtp = smtp_factory.return_value
        smtp.connect.return_value = (220, b'OK')
        self.assertEqual(self.delivery.send(**self.request), 'sent')
        restarted = DailyDelivery(self.db)
        self.assertEqual(restarted.send(**{**self.request, 'visit_ids': ['v1', 'late']}), 'sent')
        self.assertEqual(smtp.send_message.call_count, 1)
        snapshots = restarted.sent_visit_ids('m1', ['p1'], DAY, DAY)
        self.assertEqual(snapshots, {('p1', DAY): {'v1'}})
        self.assertEqual(late_visit_ids([visit('late')], snapshots), {'late'})
        self.assertEqual(restarted.sent_visit_ids('m2', ['p1'], DAY, DAY), {})

    @patch('server.notifications.smtplib.SMTP')
    def test_retries_connection_failure_and_preserves_uncertain_send(self, smtp_factory):
        smtp = smtp_factory.return_value
        smtp.connect.side_effect = [OSError, (220, b'OK')]
        smtp.send_message.side_effect = smtplib.SMTPServerDisconnected
        self.assertEqual(self.delivery.send(**self.request), 'failed')
        self.assertEqual(self.delivery.send(**self.request), 'unknown')
        self.assertEqual(self.delivery.send(**self.request), 'unknown')
        self.assertEqual(smtp.send_message.call_count, 1)

    @unittest.skipUnless(os.getenv('SKYNET_SMTP_LOOPBACK_TEST') == '1', 'requires local sockets')
    def test_delivery_cli_sends_one_report_and_marks_late_visit(self):
        from server.analysis import analyze_visit
        from server.models import VisitInput
        from server.store import VisitStore

        messages = []
        root = Path(__file__).resolve().parents[1]
        example = root / 'contracts' / 'examples' / 'visit-request.json'
        metadata, turns, raw = VisitInput.model_validate_json(example.read_bytes()).intake()
        store = VisitStore(self.db)
        store.submit(metadata, transcript=turns, raw_transcript=raw)
        claim = store.claim()
        store.finish(claim, 'ready', analysis=analyze_visit(claim, claim['transcript']))
        shift_date = metadata['shift_date']
        manager = 'manager-demo'
        point = metadata['point_id']
        new_visit = 'bccf207d-adf8-4960-a67b-6fdea8c72cf6'

        class Capture(StreamRequestHandler):
            def handle(self):
                self.wfile.write(b'220 smtp.test ready\r\n')
                data = None
                while line := self.rfile.readline():
                    if data is not None:
                        if line == b'.\r\n':
                            messages.append(b''.join(data))
                            self.wfile.write(b'250 queued\r\n')
                            data = None
                        else:
                            data.append(line)
                    elif line.upper().startswith((b'EHLO', b'HELO', b'MAIL FROM:', b'RCPT TO:')):
                        self.wfile.write(b'250 ok\r\n')
                    elif line.upper().startswith(b'DATA'):
                        data = []
                        self.wfile.write(b'354 send data\r\n')

        with TCPServer(('127.0.0.1', 0), Capture) as trap:
            thread = Thread(target=trap.serve_forever, daemon=True)
            thread.start()
            try:
                command = [
                    sys.executable, '-m', 'server.deliver_reports', '--db', str(self.db),
                    '--manager-id', manager, '--point-id', point, '--shift-date', shift_date,
                    '--recipient', self.request['recipient'], '--report-url', 'http://localhost/reports',
                    '--smtp-port', str(trap.server_address[1]),
                ]
                environment = {**os.environ, 'SKYNET_DEMO_AUTH': '1', 'SKYNET_IDENTITIES_FILE': ''}
                run = subprocess.run(command, cwd=root, env=environment, capture_output=True, text=True, timeout=15)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertEqual(run.stdout.strip(), f'{shift_date} sent')
                store.submit({**metadata, 'visit_id': new_visit}, transcript=turns, raw_transcript=raw)
                retry = subprocess.run(command, cwd=root, env=environment, capture_output=True, text=True, timeout=15)
                self.assertEqual(retry.returncode, 0, retry.stderr)
                [data] = messages
                message = BytesParser(policy=policy.default).parsebytes(data)
                self.assertEqual(message['To'], self.request['recipient'])
                body = message.get_content()
                self.assertIn('Заявки: 1 из 1', body)
                self.assertIn(f'http://localhost/reports?point_id={point}&date_from={shift_date}&date_to={shift_date}', body)
                snapshots = self.delivery.sent_visit_ids(manager, [point], shift_date, shift_date)
                self.assertEqual(snapshots, {(point, shift_date): {metadata['visit_id']}})
                self.assertEqual(late_visit_ids(store.list_visits(point_ids=[point]), snapshots), {new_visit})
            finally:
                trap.shutdown()
                thread.join()


if __name__ == '__main__':
    unittest.main()
