"""Send a point/day report to a configured test SMTP recipient."""

import argparse
from datetime import date, datetime, timedelta
from pathlib import Path
from time import sleep
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from server.auth import load_identities
from server.notifications import DailyDelivery
from server.reports import build_report
from server.store import VisitStore


def _report_url(base_url: str, point_id: str, shift_date: str) -> str:
    base = urlsplit(base_url)
    query = dict(parse_qsl(base.query))
    query.update({'point_id': point_id, 'date_from': shift_date, 'date_to': shift_date})
    return urlunsplit(base._replace(query=urlencode(query)))


def _send_day(args, store: VisitStore, delivery: DailyDelivery, shift_date: str) -> str:
    visits = store.list_visits(point_ids=[args.point_id])
    report = build_report(visits, date_from=shift_date, date_to=shift_date, point_id=args.point_id)
    link = _report_url(args.report_url, args.point_id, shift_date)
    body = (
        f"Точка {args.point_id}, смена {shift_date}.\n"
        f"Обращения: {len(report['visits'])}. Заявки: {report['applications']} "
        f"из {report['conversion_denominator']} обращений с известным исходом.\n"
        f"Обрабатываются: {report['pending']}. Ошибки обработки: {report['failed']}.\n\n"
        f"Сводка и диалоги смены: {link}\n"
        'Поздние выгрузки появятся в отчёте по той же ссылке с отметкой о пополнении.\n'
    )
    return delivery.send(
        manager_id=args.manager_id,
        point_id=args.point_id,
        shift_date=shift_date,
        visit_ids=[visit['visit_id'] for visit in report['visits']],
        subject=f'Учебный отчёт SkyNet за {shift_date}',
        body=body,
        recipient=args.recipient,
        sender=args.sender,
        host=args.smtp_host,
        port=args.smtp_port,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', required=True, type=Path)
    parser.add_argument('--manager-id', required=True)
    parser.add_argument('--point-id', required=True)
    parser.add_argument('--recipient', required=True)
    parser.add_argument('--sender', default='reports@skynet.invalid')
    parser.add_argument('--timezone', default='Europe/Moscow')
    parser.add_argument('--report-url', required=True, help='Base URL of the manager report page')
    parser.add_argument('--smtp-host', default='127.0.0.1')
    parser.add_argument('--smtp-port', type=int, default=1025)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--shift-date', type=date.fromisoformat, help='One local shift date, defaults to yesterday')
    mode.add_argument('--watch', action='store_true', help='Deliver yesterday after 09:00 local time each day')
    args = parser.parse_args()

    principals = load_identities().values()
    if not any(
        actor.user_id == args.manager_id and actor.role == 'manager' and args.point_id in actor.point_ids
        for actor in principals
    ):
        parser.error('manager must be configured and authorized for the point')
    try:
        zone = ZoneInfo(args.timezone)
    except ZoneInfoNotFoundError:
        parser.error('timezone must be an IANA timezone name')
    base = urlsplit(args.report_url)
    if base.scheme not in {'http', 'https'} or not base.netloc:
        parser.error('report URL must be an absolute HTTP or HTTPS URL')
    if not args.db.is_file():
        parser.error('database file does not exist')

    store = VisitStore(args.db)
    delivery = DailyDelivery(args.db)
    if not args.watch:
        yesterday = datetime.now(zone).date() - timedelta(days=1)
        shift_date = (args.shift_date or yesterday).isoformat()
        state = _send_day(args, store, delivery, shift_date)
        print(f'{shift_date} {state}', flush=True)
        return 0 if state == 'sent' else 1

    processed = None
    while True:
        now = datetime.now(zone)
        if now.hour >= 9:
            shift_date = (now.date() - timedelta(days=1)).isoformat()
            if shift_date != processed:
                state = _send_day(args, store, delivery, shift_date)
                print(f'{shift_date} {state}', flush=True)
                if state != 'failed':
                    processed = shift_date
        sleep(60)


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(0) from None
