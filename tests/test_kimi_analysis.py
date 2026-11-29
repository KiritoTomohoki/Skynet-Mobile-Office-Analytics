import json
from pathlib import Path
from unittest.mock import Mock

from server.analysis import analyze_visit
from server.kimi_analysis import enrich_analysis
from server.paid import PaidError, RouterAIClient


CONTRACT = Path(__file__).resolve().parents[1] / 'contracts' / 'examples' / 'visit-request.json'


def input_visit():
    visit = json.loads(CONTRACT.read_text())
    return visit, analyze_visit(visit, visit['transcript'])


def test_disabled_demo_does_not_construct_transport(monkeypatch):
    visit, baseline = input_visit()
    monkeypatch.setenv('SKYNET_ANALYSIS_SOURCE', 'routerai')
    monkeypatch.setenv('SKYNET_KIMI_RUN_ID', 'mock-run')
    monkeypatch.setenv('RUN_APPROVED', '0')
    client = Mock()
    monkeypatch.setattr(RouterAIClient, 'from_env', client)
    assert enrich_analysis(visit, baseline) is baseline
    client.assert_not_called()


def test_demo_accepts_only_observed_coaching_refs(monkeypatch):
    visit, baseline = input_visit()
    monkeypatch.setenv('SKYNET_ANALYSIS_SOURCE', 'routerai')
    monkeypatch.setenv('SKYNET_KIMI_RUN_ID', 'mock-run')
    monkeypatch.setenv('RUN_APPROVED', '1')
    client = Mock()
    monkeypatch.setattr(RouterAIClient, 'from_env', lambda: client)
    candidate = {'outcome': 'application', 'sale_stage': 'application_only',
                 'objections': [], 'price_claims': [], 'evidence': [{'turn_id': 't2', 'role': 'seller'}],
                 'coaching': {'item_id':'pricing','evidence_turn_ids':['t2'],'text':'Необоснованный вывод модели.'}}

    def run():
        client.complete.return_value = {'content': json.dumps(candidate), 'finish_reason': 'stop'}
        return enrich_analysis(visit, baseline)

    result = run()
    assert result['source'] == 'routerai'
    assert result['coaching']['quote'] == visit['transcript'][1]['text']
    assert result['coaching']['text'] != candidate['coaching']['text']
    assert result['price_checks'] == baseline['price_checks']
    assert client.complete.call_args.kwargs['stage'] == 'demo'
    assert client.complete.call_args.kwargs['run_id'] == 'mock-run'
    assert client.complete.call_args.kwargs['task_id'] == f"visit-{visit['visit_id']}"

    candidate['coaching']['evidence_turn_ids'] = ['t3']
    assert run() is baseline
    candidate['coaching']['evidence_turn_ids'] = ['t2']
    candidate['evidence'][0]['role'] = 'customer'
    assert run() is baseline
    client.complete.side_effect = PaidError('budget unavailable')
    assert run() is baseline
