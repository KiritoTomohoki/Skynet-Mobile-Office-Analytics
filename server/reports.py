"""Aggregate a manager's scoped visits into a period report."""

from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime
import re

from server.analysis import _outcome


_VISIT_FIELDS = (
    'visit_id', 'seller_id', 'point_id', 'trip_id', 'shift_date', 'captured_at',
    'timezone', 'region', 'status',
)
_KNOWN_OUTCOMES = {'application', 'refused', 'no_application'}
_APPLICABLE_PRICE_STATUSES = {'confirmed', 'mismatch', 'corrected'}
_QUESTION = re.compile(
    r'\?|(?:^|[.!]\s*)\s*(?:подскажите[, ]+|скажите[, ]+)?'
    r'(?:сколько|как|когда|како[йея]|каки[ех]|что|где|почему|зачем|можно ли|есть ли|будет ли|нужно ли)\b',
    re.I,
)
_EXPLICIT_REASON = re.compile(r'(?:^|[.!]\s*)\s*(?:потому что|из-за|так как|дело в том, что)\b', re.I)
_REASON_LINK = re.compile(r'\b(?:потому что|из-за|так как)\b', re.I)
_TOPICS = (
    ('seasonality', 'Сезонность', r'\b(?:сезон\w*|зим\w*|замороз\w*|приостанов\w*|блокиров\w*)\b'),
    ('equipment', 'Оборудование', r'\b(?:оборудовани\w*|роутер\w*|терминал\w*|маршрутизатор\w*)\b'),
    ('coverage', 'Доступность по адресу', r'\b(?:адрес\w*|покрыти\w*|доступн\w*|техвозможност\w*)\b'),
    ('timing', 'Сроки подключения', r'\b(?:срок\w*|монтажник\w*|когда подключ\w*|как долго\w*)\b'),
    ('speed', 'Скорость', r'\b(?:скорост\w*|мбит\w*|мегабит\w*)\b'),
    ('price', 'Цена', r'\b(?:цен[аыеу]|дорог\w*|дешев\w*|стоит|стоимост\w*|плат\w*|бюджет\w*|тариф\w*)\b'),
    ('terms', 'Условия', r'\b(?:услови\w*|договор\w*|акци\w*|скидк\w*|рассроч\w*)\b'),
)
_PRICE_REASON = re.compile(
    r'(?<!не )(?<!не очень )(?<!не так )\b(?:дорого|дороговато|слишком дорог\w*)\b|'
    r'\b(?:не по (?:бюджету|карману)|не хватает средств|выше бюджета|не устраивает цена)\b', re.I,
)
_TERMS_REASON = re.compile(r'\b(?:не подошл\w*|не устраива\w*|не готовы|не подходят|нет|не могу|не можем)\b', re.I)
_REPORT_TIPS = {
    'price': 'Покажите клиенту абонплату, подключение и оборудование отдельными суммами и сравните сроки оплаты.',
    'seasonality': 'Уточните, когда жильцы пользуются домом, и проверьте условия сезонной приостановки для их адреса.',
    'equipment': 'Уточните модель оборудования клиента и объясните, что совместимо и за что нужно платить отдельно.',
    'coverage': 'Проверьте возможность подключения по адресу и согласуйте следующий шаг, если покрытие неизвестно.',
    'timing': 'Назовите подтверждённый срок подключения или договоритесь, когда уточните график монтажа.',
    'speed': 'Свяжите скорость тарифа с тем, сколько устройств и какие задачи есть у клиента.',
    'terms': 'Объясните срок действия условий, размер платежа и следующий шаг до оформления заявки.',
}


def _topic(text):
    return next(((kind, label) for kind, label, pattern in _TOPICS if re.search(pattern, text, re.I)), None)


def _refusal_topics(analysis, turns):
    if analysis['outcome'] not in {'refused', 'no_application'}:
        return
    outcome, decision = _outcome(turns)
    if decision is None or outcome != analysis['outcome']:
        return

    following = False
    for turn in turns:
        if turn is decision:
            following = True
        elif not following or turn['role'] != 'customer' or not _EXPLICIT_REASON.search(turn['text']):
            continue
        text = turn['text']
        topic = _topic(text)
        if _PRICE_REASON.search(text):
            yield (topic if topic and topic[0] == 'equipment' else ('price', 'Цена')), turn
        elif topic and (_TERMS_REASON.search(text) or _REASON_LINK.search(text)):
            yield topic, turn


def _add_topic(groups, topic, reference, turn):
    kind, label = topic
    group = groups.setdefault(kind, (label, {}))
    group[1].setdefault(reference['visit_id'], {**reference, 'turn_id': turn['turn_id'], 'quote': turn['text']})


def _topic_groups(groups):
    return sorted((
        {'kind': kind, 'label': label, 'visit_count': len(examples), 'examples': list(examples.values())}
        for kind, (label, examples) in groups.items()
    ), key=lambda item: (-item['visit_count'], item['kind']))


def build_report(
    visits: Iterable[dict],
    *,
    date_from: str,
    date_to: str,
    point_id: str | None = None,
    seller_id: str | None = None,
    trip_id: str | None = None,
    late_visit_ids: Iterable[str] = (),
) -> dict:
    """Build a report from visits already authorized for the current manager."""
    selected = sorted(
        (
            visit for visit in visits
            if date_from <= visit['shift_date'] <= date_to
            and (point_id is None or visit['point_id'] == point_id)
            and (seller_id is None or visit['seller_id'] == seller_id)
            and (trip_id is None or visit['trip_id'] == trip_id)
        ),
        key=lambda visit: (datetime.fromisoformat(visit['captured_at']), visit['visit_id']),
        reverse=True,
    )
    summaries = []
    pending = failed = applications = conversion_denominator = 0
    applicable = defaultdict(set)
    mismatches = defaultdict(dict)
    reasons = {}
    questions = {}
    strengths = []
    coaching = None
    for visit in selected:
        status = visit['status']
        analysis = visit.get('analysis') if status == 'ready' else None
        outcome = analysis['outcome'] if analysis is not None else None
        summaries.append({**{field: visit[field] for field in _VISIT_FIELDS}, 'outcome': outcome})
        pending += status not in {'ready', 'failed'}
        failed += status == 'failed'
        if analysis is None:
            continue

        applications += outcome == 'application'
        conversion_denominator += outcome in _KNOWN_OUTCOMES
        reference = {
            'visit_id': visit['visit_id'], 'seller_id': visit['seller_id'],
            'point_id': visit['point_id'],
        }
        strengths.extend({**reference, **item} for item in analysis['strengths'])
        if coaching is None and analysis['coaching'] is not None:
            coaching = {**reference, **analysis['coaching']}

        turns = analysis.get('transcript') or ()
        for topic, turn in _refusal_topics(analysis, turns):
            _add_topic(reasons, topic, reference, turn)
        for turn in turns:
            if turn['role'] == 'customer' and _QUESTION.search(turn['text']):
                _add_topic(questions, _topic(turn['text']) or ('other', 'Другие вопросы'), reference, turn)

        reviews = {
            review['turn_id']: review
            for review in sorted(visit.get('reviews', ()), key=lambda review: review['reviewed_at'])
        }
        for check in analysis['price_checks']:
            if check['status'] not in _APPLICABLE_PRICE_STATUSES:
                continue
            key = (visit['seller_id'], check['region'], check['tariff'], check['payment_type'],
                   check.get('charge'), check.get('term_days'))
            applicable[key].add(visit['visit_id'])
            if check['status'] == 'mismatch':
                mismatches[key].setdefault(
                    visit['visit_id'],
                    {**reference, 'price_check': check, 'review': reviews.get(check['turn_id'])},
                )

    price_patterns = [
        {
            'seller_id': seller,
            'region': region,
            'tariff': tariff,
            'payment_type': payment_type,
            **({'charge': charge, 'term_days': term_days} if charge is not None or term_days is not None else {}),
            'mismatched_visits': len(examples),
            'applicable_visits': len(applicable[seller, region, tariff, payment_type, charge, term_days]),
            'examples': list(examples.values()),
        }
        for (seller, region, tariff, payment_type, charge, term_days), examples in mismatches.items()
    ]
    price_patterns.sort(key=lambda pattern: -pattern['mismatched_visits'])
    refusal_reasons = _topic_groups(reasons)
    frequent_questions = _topic_groups(questions)
    if price_patterns and price_patterns[0]['mismatched_visits'] >= 2:
        example = price_patterns[0]['examples'][0]
        check = example['price_check']
        coaching = {
            'visit_id': example['visit_id'],
            'seller_id': example['seller_id'],
            'point_id': example['point_id'],
            'text': f"Сверьте с действующим прайсом условия тарифа «{check['tariff']}» перед объявлением цены.",
            'turn_id': check['turn_id'],
            'quote': check['quote'],
        }
    else:
        repeated = next((group for group in [*refusal_reasons, *frequent_questions]
                         if group['visit_count'] >= 2 and group['kind'] in _REPORT_TIPS), None)
        if repeated:
            coaching = {**repeated['examples'][0], 'text': _REPORT_TIPS[repeated['kind']]}

    return {
        'date_from': date_from,
        'date_to': date_to,
        'visits': summaries,
        'pending': pending,
        'failed': failed,
        'applications': applications,
        'conversion_denominator': conversion_denominator,
        'conversion_rate': applications / conversion_denominator if conversion_denominator else None,
        'price_patterns': price_patterns,
        'refusal_reasons': refusal_reasons,
        'frequent_questions': frequent_questions,
        'strengths': strengths,
        'coaching': coaching,
        'late_visit_ids': sorted({visit['visit_id'] for visit in selected}.intersection(late_visit_ids)),
    }


def late_visit_ids(visits: Iterable[dict], snapshots: dict[tuple[str, str], set[str]]) -> set[str]:
    """Find visits added since the manager's daily snapshot was sent."""
    late = set()
    for visit in visits:
        snapshot = snapshots.get((visit['point_id'], visit['shift_date']))
        if snapshot is not None and visit['visit_id'] not in snapshot:
            late.add(visit['visit_id'])
    return late
