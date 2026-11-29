"""Optional paid coaching selection with local evidence and fallbacks."""

import logging
import os
from typing import Literal

from pydantic import ValidationError

from optimizer.cases import BASELINE, decode, messages
from server.analysis import _catalog
from server.models import Input
from server.paid import PaidError, RouterAIClient


LOG = logging.getLogger(__name__)
SUGGESTIONS = {
    'needs': 'Уточните, для чего клиенту нужен интернет, прежде чем выбирать тариф.',
    'fit': 'Объясните, как выбранный тариф отвечает потребности клиента.',
    'pricing': 'Сверьте стоимость в применимом прайсе, разделите платежи и уточните условия по оборудованию.',
    'answered': 'Уточните ответ на вопрос клиента и назовите проверенное условие.',
    'next_step': 'Согласуйте с клиентом конкретный следующий шаг.',
}


class Evidence(Input):
    turn_id: str
    role: Literal['seller', 'customer', 'unknown']


class Objection(Input):
    category: str
    evidence_turn_ids: list[str]


class PriceClaim(Input):
    turn_id: str
    region: str | None
    tariff: str | None
    payment_type: Literal['monthly', 'one_time'] | None
    stated_rub: float | None


class Coaching(Input):
    item_id: str
    text: str
    evidence_turn_ids: list[str]


class Candidate(Input):
    outcome: Literal['application', 'refused', 'no_application', 'unknown']
    sale_stage: Literal['completed_sale', 'application_only', 'none', 'unknown'] | None = None
    objections: list[Objection]
    evidence: list[Evidence]
    price_claims: list[PriceClaim]
    coaching: Coaching | None


def _grounded_turn(candidate, items, turns):
    evidence = {item.turn_id: item.role for item in candidate.evidence}
    if (len(evidence) != len(candidate.evidence)
            or any(turn_id not in turns or turns[turn_id]['role'] != role for turn_id, role in evidence.items())):
        return None
    if any(not objection.evidence_turn_ids or any(evidence.get(turn_id) != 'customer'
           for turn_id in objection.evidence_turn_ids) for objection in candidate.objections):
        return None
    if any(evidence.get(claim.turn_id) != 'seller' for claim in candidate.price_claims):
        return None
    coaching = candidate.coaching
    if coaching is None or coaching.item_id not in items or not coaching.evidence_turn_ids:
        return None
    cited = set(coaching.evidence_turn_ids)
    observed = set(items[coaching.item_id]['evidence_turn_ids'])
    if not cited <= observed or any(evidence.get(turn_id) not in {'seller', 'customer'} for turn_id in cited):
        return None
    return turns[coaching.evidence_turn_ids[0]]


def enrich_analysis(visit, baseline):
    run_id = os.getenv('SKYNET_KIMI_RUN_ID')
    if os.getenv('SKYNET_ANALYSIS_SOURCE') != 'routerai' or os.getenv('RUN_APPROVED') != '1' or not run_id:
        return baseline
    turns = {turn['turn_id']: turn for turn in baseline['transcript']}
    items = {item['id']: item for item in baseline['rubric']['items']
             if item['id'] in SUGGESTIONS and item['status'] in {'unmet', 'unknown'}
             and any(turns[turn_id]['role'] in {'seller', 'customer'} for turn_id in item['evidence_turn_ids'])}
    if not items:
        return baseline
    safe_input = {
        'transcript': baseline['transcript'],
        'context': {key: visit.get(key) for key in ('region', 'shift_date')},
        'catalog': _catalog(visit.get('region')),
        'rubric': list(items.values()),
    }
    instruction = BASELINE + '\nРекомендация относится только к пунктам переданного чек-листа и указанным в нём репликам.'
    try:
        client = RouterAIClient.from_env()
        response = client.complete(messages=messages(instruction, safe_input), run_id=run_id, stage='demo',
                                   task_id=f"visit-{visit['visit_id']}", max_tokens=1024, json_response=True)
        candidate = Candidate.model_validate(decode(response['content'], response['finish_reason']), strict=True)
    except (PaidError, ValidationError) as exc:
        LOG.info('Kimi coaching unavailable for visit %s (%s)', visit['visit_id'], type(exc).__name__)
        return baseline
    turn = _grounded_turn(candidate, items, turns)
    if turn is None:
        return baseline
    return {**baseline, 'source': 'routerai', 'coaching': {
        'text': SUGGESTIONS[candidate.coaching.item_id], 'turn_id': turn['turn_id'], 'quote': turn['text'],
    }}
