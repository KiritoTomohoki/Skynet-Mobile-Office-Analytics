import copy
import json
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, FormatChecker
import pytest
import yaml

from server.app import create_app
from server.store import VisitStore
from server.worker import process_one


ROOT = Path(__file__).resolve().parents[1]
CONTRACT = yaml.safe_load((ROOT / 'contracts/openapi.yaml').read_text())
SELLER = {'Authorization': 'Bearer demo-seller-token'}
OTHER = {'Authorization': 'Bearer demo-other-seller-token'}
MANAGER = {'Authorization': 'Bearer demo-manager-token'}


def fixture():
    return json.loads((ROOT / 'contracts/examples/visit-request.json').read_text())


def check(body, schema):
    root = {'components': CONTRACT['components'], '$ref': f'#/components/schemas/{schema}'}
    Draft202012Validator(root, format_checker=FormatChecker()).validate(body)


@pytest.fixture
def environment(tmp_path, monkeypatch):
    monkeypatch.delenv('SKYNET_IDENTITIES_FILE', raising=False)
    monkeypatch.setenv('SKYNET_DEMO_AUTH', '1')
    database = tmp_path / 'visits.sqlite3'
    application = create_app(database, start_worker=False)
    return database, application


def test_full_visit_persists_and_respects_contract(environment):
    database, application = environment
    payload = fixture()
    path = '/visits/' + payload['visit_id']
    day = payload['shift_date']
    report_query = {'date_from': day, 'date_to': day, 'point_id': payload['point_id']}
    with TestClient(application) as client:
        assert client.get('/openapi.json').json() == CONTRACT
        assert client.post('/visits', json=payload).status_code == 401
        accepted = client.post('/visits', headers=SELLER, json=payload)
        assert accepted.status_code == 202
        assert accepted.json()['status'] == 'queued'
        check(accepted.json(), 'Visit')
        assert client.get(path, headers=OTHER).status_code == 404
        assert client.get('/visits', headers=OTHER).json() == {'visits': []}
        assert client.get(path + '/analysis', headers=SELLER).status_code == 409
        partial = client.get('/reports', headers=MANAGER, params=report_query).json()
        check(partial, 'Report')
        assert partial['pending'] == 1 and partial['conversion_rate'] is None

    restarted = VisitStore(database)
    assert process_one(restarted)
    assert not process_one(restarted)
    with TestClient(create_app(database, start_worker=False)) as client:
        duplicate = client.post('/visits', headers=SELLER, json=payload)
        assert duplicate.status_code == 200
        assert duplicate.json()['status'] == 'ready'
        changed = copy.deepcopy(payload)
        changed['transcript'][0]['text'] += ' Спасибо.'
        conflict = client.post('/visits', headers=SELLER, json=changed)
        assert conflict.status_code == 409
        assert conflict.json()['error']['code'] == 'VISIT_CONFLICT'
        check(conflict.json(), 'Error')
        assert len(client.get('/visits', headers=SELLER).json()['visits']) == 1
        analysis = client.get(path + '/analysis', headers=SELLER).json()
        check(analysis, 'Analysis')
        assert analysis['outcome'] == 'application'
        assert {check['stated_rub'] for check in analysis['price_checks']} == {650, 1500}
        turns = {turn['turn_id']: turn['text'] for turn in payload['transcript']}
        assert all(turns[item['turn_id']] == item['quote'] for item in analysis['price_checks'])
        response = client.post(path + '/questions', headers=SELLER, json={'question': 'Какая стоимость подключения?'})
        assert response.status_code == 200
        question = response.json()
        check(question, 'QuestionResult')
        assert not question['insufficient_data'] and '1500' in question['answer']
        assert question['evidence'][0]['quote'] == turns['t2']
        assert client.post(path + '/questions', headers=OTHER, json={'question': 'Какая стоимость?' }).status_code == 404
        response = client.put(path + '/reviews', headers=MANAGER, json={'turn_id': 't2', 'decision': 'confirmed'})
        assert response.status_code == 200
        check(response.json(), 'Review')
        report = client.get('/reports', headers=MANAGER, params=report_query).json()
        check(report, 'Report')
        assert report['applications'] == report['conversion_denominator'] == 1
        assert report['conversion_rate'] == 1 and report['pending'] == 0
        assert client.get('/reports', headers=SELLER, params=report_query).status_code == 403
        assert client.get('/reports', headers=MANAGER, params={**report_query,'point_id':'other'}).status_code == 403


def test_audio_upload_waits_for_asr_with_no_fabricated_transcript(environment, monkeypatch):
    database, application = environment
    monkeypatch.delenv('WHISPER_MODEL', raising=False)
    payload = fixture()
    del payload['transcript']
    path = '/visits/' + payload['visit_id']
    with TestClient(application) as client:
        body = {'metadata': json.dumps(payload)}
        files = {'audio': ('visit.webm', b'synthetic test bytes', 'audio/webm')}
        accepted = client.post('/visits', headers=SELLER, data=body, files=files)
        assert accepted.status_code == 202
        assert accepted.json()['source_kind'] == 'audio'
        check(accepted.json(), 'Visit')
        assert process_one(VisitStore(database))
        status = client.get(path, headers=SELLER).json()
        assert status['status'] == 'awaiting_transcript' and status['error']['code'] == 'ASR_UNAVAILABLE'
        assert next((database.parent / 'audio').glob('*.webm')).read_bytes() == b'synthetic test bytes'
        assert client.get(path + '/analysis', headers=SELLER).status_code == 409
        assert client.post('/visits', headers=SELLER, data=body, files=files).status_code == 200
        assert client.post('/visits', headers=SELLER, data=body,
                           files={'audio': ('visit.webm', b'different', 'audio/webm')}).status_code == 409


def test_transcript_validation_and_scope(environment, monkeypatch):
    _, application = environment
    with TestClient(application) as client:
        payload = fixture()
        assert client.post('/visits', headers=OTHER, json=payload).status_code == 403
        assert client.post('/visits', headers=MANAGER, json=payload).status_code == 403
        payload['transcript'].append(payload['transcript'][0])
        assert client.post('/visits', headers=SELLER, json=payload).status_code == 422
        payload['transcript'].pop()
        payload['timezone'] = 'invalid/zone'
        assert client.post('/visits', headers=SELLER, json=payload).status_code == 422
        monkeypatch.setattr('server.app.JSON_LIMIT', 6)
        assert client.post('/visits', headers=SELLER, json=fixture()).status_code == 413


def test_real_sample_and_transcript_over_http(environment, monkeypatch):
    import os
    import socket
    from threading import Thread
    from time import monotonic, sleep

    import httpx
    import uvicorn

    if os.getenv('SKYNET_HTTP_LOOPBACK_TEST') != '1':
        pytest.skip('Set SKYNET_HTTP_LOOPBACK_TEST=1 with .local/asr assets to run the HTTP smoke.')
    assets = Path(os.getenv('SKYNET_ASR_SMOKE_DIR', ROOT / '.local/asr')).resolve()
    executable, model, audio = (assets / name for name in ('whisper-cli', 'ggml-tiny-q5_1.bin', 'milena.webm'))
    assert all(path.is_file() for path in (executable, model, audio)), assets
    monkeypatch.setenv('WHISPER_CLI', str(executable))
    monkeypatch.setenv('WHISPER_MODEL', str(model))
    monkeypatch.setenv('RUN_APPROVED', '0')
    database, _ = environment
    application = create_app(database)

    def poll(client, path, accept, *, headers=None, seconds=30):
        deadline = monotonic() + seconds
        while monotonic() < deadline:
            try:
                result = client.get(path, headers=headers)
            except httpx.TransportError:
                sleep(0.05)
                continue
            if result.is_success and accept(result.json()):
                return result.json()
            sleep(0.05)
        pytest.fail(f'Timed out polling {path}')

    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        listener.listen()
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(application, log_level='warning', lifespan='on'))
        serving = Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
        serving.start()
        try:
            with httpx.Client(base_url=f'http://127.0.0.1:{port}') as client:
                poll(client, '/health', lambda body: body['status'] == 'ok', seconds=5)
                payload = fixture()
                assert client.post('/visits', json=payload, headers=SELLER).status_code == 202
                transcript_path = '/visits/' + payload['visit_id']
                poll(client, transcript_path, lambda body: body['status'] == 'ready', headers=SELLER)
                result = client.get(transcript_path + '/analysis', headers=SELLER).json()
                check(result, 'Analysis')
                assert result['outcome'] == 'application' and result['price_checks'][0]['quote']

                metadata = {key: value for key, value in payload.items() if key != 'transcript'}
                metadata['visit_id'] = str(uuid4())
                clip = audio.read_bytes()
                response = client.post('/visits', headers=SELLER, data={'metadata': json.dumps(metadata)},
                                       files={'audio': ('milena.webm', clip, 'audio/webm')})
                assert response.status_code == 202
                audio_path = '/visits/' + metadata['visit_id']
                finished = poll(client, audio_path, lambda body: body['status'] in {'ready', 'failed'}, headers=SELLER)
                assert finished['status'] == 'ready', finished
                recognized = client.get(audio_path + '/analysis', headers=SELLER).json()
                check(recognized, 'Analysis')
                assert recognized['transcript'] and all(turn['role'] == 'unknown' for turn in recognized['transcript'])
                assert recognized['transcript'][0]['end_ms'] > recognized['transcript'][0]['start_ms']
                assert recognized['outcome'] == 'unknown' and not recognized['price_checks']
                response = client.post('/visits', headers=SELLER, data={'metadata': json.dumps(metadata)},
                                       files={'audio': ('milena.webm', clip, 'audio/webm')})
                assert response.status_code == 200
                day = payload['shift_date']
                report = client.get('/reports', headers=MANAGER,
                                    params={'date_from': day, 'date_to': day, 'point_id': payload['point_id']}).json()
                check(report, 'Report')
                assert len(report['visits']) == 2 and report['pending'] == 0
                assert report['applications'] == report['conversion_denominator'] == 1
        finally:
            server.should_exit = True
            serving.join(timeout=5)


def test_fractional_price_follows_contract(environment):
    database, application = environment
    payload = fixture()
    payload['transcript'][1]['text'] = payload['transcript'][1]['text'].replace('650 ₽', '650,50 ₽')
    with TestClient(application) as client:
        assert client.post('/visits', headers=SELLER, json=payload).status_code == 202
        assert process_one(VisitStore(database))
        parsed = client.get(f"/visits/{payload['visit_id']}/analysis", headers=SELLER).json()
        check(parsed, 'Analysis')
        monthly = next(item for item in parsed['price_checks'] if item['payment_type'] == 'monthly')
        assert monthly['stated_rub'] == 650.5 and monthly['status'] == 'mismatch'


def test_manager_imports_annotated_shift_with_durable_visits_and_replay(environment):
    database, application = environment
    first = fixture()
    second = {**fixture(), 'visit_id': str(uuid4()), 'seller_id': 'seller-other'}
    payload = {'segments': [part for visit in (first, second) for part in [
        {'visit': {key: value for key, value in visit.items() if key != 'transcript'}},
        *({'turn': turn} for turn in visit['transcript']),
    ]]}
    check(payload, 'ShiftInput')
    with TestClient(application) as client:
        path = '/shifts/import'
        assert client.post(path, json=payload).status_code == 401
        assert client.post(path, headers=SELLER, json=payload).status_code == 403
        unavailable = {**first, 'point_id': 'another-point'}
        assert client.post(path, headers=MANAGER, json={'visits': [second, unavailable]}).status_code == 403
        assert client.get('/visits', headers=MANAGER).json() == {'visits': []}

        response = client.post(path, headers=MANAGER, json=payload)
        assert response.status_code == 202
        result = response.json()
        check(result, 'ShiftImportResult')
        assert result['accepted'] == 2 and result['duplicates'] == 0
        assert [visit['status'] for visit in result['visits']] == ['queued', 'queued']

        replay = client.post(path, headers=MANAGER, json={'visits': [first, second]})
        assert replay.status_code == 200
        assert replay.json()['accepted'] == 0 and replay.json()['duplicates'] == 2
        assert [visit['visit_id'] for visit in client.get('/visits', headers=OTHER).json()['visits']] == [second['visit_id']]

        changed = copy.deepcopy(second)
        changed['transcript'][0]['text'] += ' Уточнение.'
        third = {**fixture(), 'visit_id': str(uuid4())}
        conflict = client.post(path, headers=MANAGER, json={'visits': [third, changed]})
        assert conflict.status_code == 409 and conflict.json()['error']['code'] == 'VISIT_CONFLICT'
    stored = VisitStore(database).list_visits({'snt-demo'})
    assert {visit['visit_id'] for visit in stored} == {first['visit_id'], second['visit_id']}


def test_manager_import_rejects_malformed_unbounded_and_non_json_input(environment, monkeypatch):
    _, application = environment
    with TestClient(application) as client:
        path = '/shifts/import'
        assert client.post(path, headers=MANAGER, files={'audio': ('shift.webm', b'test')}).status_code == 415
        turn_without_boundary = {'segments': [{'turn': fixture()['transcript'][0]}]}
        assert client.post(path, headers=MANAGER, json=turn_without_boundary).status_code == 422
        monkeypatch.setattr('server.app.JSON_LIMIT', 8)
        too_large = client.post(path, headers=MANAGER, json={'visits': [fixture()]})
        assert too_large.status_code == 413 and too_large.json()['error']['code'] == 'PAYLOAD_TOO_LARGE'
        assert client.get('/visits', headers=MANAGER).json() == {'visits': []}


def test_manager_shift_reports_official_price_and_customer_evidence(environment):
    database, application = environment
    transcript = [
        {'turn_id': 't1', 'role': 'customer', 'text': 'Можно ли не платить зимой?'},
        {'turn_id': 't2', 'role': 'seller', 'text': 'Тариф Кантри на 90 дней. За 90 дней 4800 ₽ разово. Подключение 1000 ₽ разово.'},
        {'turn_id': 't3', 'role': 'customer', 'text': 'Дорого, я подумаю.'},
    ]
    first = {**fixture(), 'region': 'snt-leningrad', 'transcript': transcript}
    second = {**first, 'visit_id': str(uuid4()), 'seller_id': 'seller-other'}
    day = first['shift_date']
    period = {'date_from': day, 'date_to': day, 'point_id': first['point_id']}
    with TestClient(application) as client:
        assert client.post('/shifts/import', headers=MANAGER, json={'visits': [first, second]}).status_code == 202
        pending = client.get('/reports', headers=MANAGER, params=period).json()
        assert pending['pending'] == 2 and pending['refusal_reasons'] == []
        store = VisitStore(database)
        assert process_one(store) and process_one(store) and not process_one(store)

        analysis = client.get(f"/visits/{first['visit_id']}/analysis", headers=MANAGER).json()
        check(analysis, 'Analysis')
        assert {(row['charge'], row['expected_rub']) for row in analysis['price_checks']} == {
            ('subscription', 4800), ('install', 1000),
        }
        assert all(row['status'] == 'confirmed' and row['source'].startswith('https://skynet.ru/')
                   for row in analysis['price_checks'])

        report = client.get('/reports', headers=MANAGER, params=period).json()
        check(report, 'Report')
        assert report['conversion_denominator'] == 2 and report['applications'] == 0
        [reason] = report['refusal_reasons']
        [question] = report['frequent_questions']
        assert reason['kind'] == 'price' and reason['visit_count'] == 2
        assert all(item['quote'] == transcript[2]['text'] for item in reason['examples'])
        assert question['kind'] == 'seasonality' and question['visit_count'] == 2
        assert report['coaching']['quote'] == transcript[2]['text']
