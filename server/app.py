from contextlib import asynccontextmanager
from datetime import date
import os
from pathlib import Path
import threading
from typing import Annotated
from uuid import UUID

import yaml
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.middleware.cors import CORSMiddleware

from server.analysis import answer_question
from server.auth import Principal, load_identities
from server.import_shift import parse_shift, store_shift
from server.models import Identifier, QuestionInput, ReviewInput, VisitInput, VisitMetadata
from server.notifications import DailyDelivery
from server.reports import build_report, late_visit_ids
from server.store import AUDIO_SUFFIX, VisitConflict, VisitHidden, VisitStore, public_visit
from server.worker import issue, run_worker


AUDIO_LIMIT = 25 * 1024**2
JSON_LIMIT = 2 * 1024**2


class APIError(Exception):
    def __init__(self, status, code, message, retryable=False):
        self.status = status
        self.detail = issue(code, message, retryable)


class BodyTooLarge(MultiPartException):
    pass


async def bounded_body(request, limit):
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise BodyTooLarge('Request too large')
        yield chunk


async def parse_upload(request):
    media_type = request.headers.get('content-type', '').split(';', 1)[0].strip().lower()
    try:
        if media_type == 'application/json':
            body = b''.join([chunk async for chunk in bounded_body(request, JSON_LIMIT)])
            payload = VisitInput.model_validate_json(body)
            meta, turns, raw = payload.intake()
            return meta, {'transcript': turns, 'raw_transcript': raw}
        if media_type != 'multipart/form-data':
            raise APIError(415, 'UNSUPPORTED_MEDIA', 'Отправьте JSON или multipart/form-data.')
        parser = MultiPartParser(request.headers, bounded_body(request, AUDIO_LIMIT + 64 * 1024),
                                 max_files=1, max_fields=1, max_part_size=16 * 1024)
        form: FormData = await parser.parse()
        try:
            metadata, audio = form.get('metadata'), form.get('audio')
            if not isinstance(metadata, str) or not isinstance(audio, UploadFile):
                raise APIError(422, 'INVALID_INPUT', 'Требуются поля metadata и audio.')
            payload = VisitMetadata.model_validate_json(metadata)
            audio_type = (audio.content_type or '').split(';', 1)[0].strip().lower()
            if audio_type not in AUDIO_SUFFIX:
                raise APIError(415, 'UNSUPPORTED_AUDIO', 'Отправьте аудио WebM, Ogg, WAV, MP4/M4A или MPEG.')
            data = await audio.read(AUDIO_LIMIT + 1)
            if len(data) > AUDIO_LIMIT:
                raise BodyTooLarge('Audio too large')
            if not data:
                raise APIError(422, 'INVALID_INPUT', 'Аудиофайл пуст.')
            return payload.model_dump(mode='json'), {'audio': data, 'media_type': audio_type}
        finally:
            await form.close()
    except BodyTooLarge as exc:
        raise APIError(413, 'PAYLOAD_TOO_LARGE', 'Размер файла или запроса превышает лимит.') from exc
    except (MultiPartException, ValidationError) as exc:
        raise APIError(422, 'INVALID_INPUT', 'Проверьте поля визита и формат запроса.') from exc


def create_app(db_path=None, *, identities=None, start_worker=True):
    path = Path(db_path or os.getenv('SKYNET_DB', '.local/visits.sqlite3'))
    bearer = HTTPBearer(auto_error=False)

    @asynccontextmanager
    async def lifespan(app):
        app.state.store = VisitStore(path)
        app.state.delivery = DailyDelivery(path)
        app.state.identities = load_identities() if identities is None else identities
        stop = threading.Event()
        worker = None
        if start_worker:
            worker = threading.Thread(target=run_worker, args=(app.state.store, stop), daemon=True)
            worker.start()
        try:
            yield
        finally:
            stop.set()
            if worker:
                worker.join(timeout=1)

    app = FastAPI(title='Skynet visits', version='1.0.0', lifespan=lifespan)

    def published_schema():
        if app.openapi_schema is None:
            file = Path(__file__).resolve().parents[1] / 'contracts' / 'openapi.yaml'
            app.openapi_schema = yaml.safe_load(file.read_text(encoding='utf-8'))
        return app.openapi_schema

    app.openapi = published_schema
    origins = [origin.strip() for origin in os.getenv('SKYNET_CORS_ORIGINS', '').split(',') if origin.strip()]
    if origins:
        app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=['GET','POST','PUT'],
                           allow_headers=['Authorization','Content-Type'])

    @app.exception_handler(APIError)
    async def api_error(request, exc):
        headers = {'WWW-Authenticate':'Bearer'} if exc.status == 401 else None
        return JSONResponse({'error': exc.detail}, status_code=exc.status, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        return JSONResponse({'error': issue('INVALID_INPUT', 'Проверьте обязательные поля и формат.', False)},
                            status_code=422)

    def current_user(request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
        principal = request.app.state.identities.get(credentials.credentials) if credentials else None
        if principal is None:
            raise APIError(401, 'AUTH_REQUIRED', 'Требуется действующий токен.')
        return principal

    def manager(principal: Annotated[Principal, Depends(current_user)]):
        if principal.role != 'manager':
            raise APIError(403, 'ROLE_FORBIDDEN', 'Операция доступна руководителю.')
        return principal

    def visit_for(request, principal, visit_id):
        visit = request.app.state.store.get_visit(str(visit_id))
        if (visit is None or visit['point_id'] not in principal.point_ids
                or (principal.role == 'seller' and visit['seller_id'] != principal.user_id)):
            raise APIError(404, 'VISIT_NOT_FOUND', 'Визит не найден.')
        return visit

    def completed(visit):
        if visit['status'] != 'ready':
            raise APIError(409, 'ANALYSIS_NOT_READY', 'Разбор ещё не готов. Проверьте статус визита.',
                           visit['status'] != 'failed')
        return visit['analysis']

    @app.get('/health', include_in_schema=False)
    def health():
        return {'status': 'ok'}

    @app.post('/visits')
    async def submit(request: Request, principal: Annotated[Principal, Depends(current_user)]):
        if principal.role != 'seller':
            raise APIError(403, 'ROLE_FORBIDDEN', 'Отправка визита доступна продавцу.')
        metadata, payload = await parse_upload(request)
        if metadata['seller_id'] != principal.user_id or metadata['point_id'] not in principal.point_ids:
            raise APIError(403, 'VISIT_SCOPE_FORBIDDEN', 'Нельзя отправить визит для другого продавца или точки.')
        try:
            visit, created = await run_in_threadpool(request.app.state.store.submit, metadata, **payload)
        except VisitConflict as exc:
            raise APIError(409, 'VISIT_CONFLICT', 'Этот visit_id уже сохранён с другим содержимым.') from exc
        except VisitHidden as exc:
            raise APIError(404, 'VISIT_NOT_FOUND', 'Визит не найден.') from exc
        return JSONResponse(public_visit(visit), status_code=202 if created else 200)

    @app.get('/visits')
    def list_visits(request: Request, principal: Annotated[Principal, Depends(current_user)]):
        seller_id = principal.user_id if principal.role == 'seller' else None
        visits = request.app.state.store.list_visits(principal.point_ids, seller_id)
        return {'visits': [public_visit(visit) for visit in visits]}

    @app.post('/shifts/import')
    async def import_transcript(request: Request, principal: Annotated[Principal, Depends(manager)]):
        media_type = request.headers.get('content-type', '').split(';', 1)[0].strip().lower()
        if media_type != 'application/json':
            raise APIError(415, 'UNSUPPORTED_MEDIA', 'Отправьте размеченную смену в формате JSON.')
        try:
            body = b''.join([chunk async for chunk in bounded_body(request, JSON_LIMIT)])
            visits = parse_shift(body)
        except BodyTooLarge as exc:
            raise APIError(413, 'PAYLOAD_TOO_LARGE', 'Размер файла или запроса превышает лимит.') from exc
        except ValueError as exc:
            raise APIError(422, 'INVALID_SHIFT', 'Проверьте поля смены, роли и границы визитов в JSON.') from exc
        if any(visit.point_id not in principal.point_ids for visit in visits):
            raise APIError(403, 'POINT_FORBIDDEN', 'В смене есть визиты из недоступной точки.')
        try:
            summary = await run_in_threadpool(store_shift, request.app.state.store, visits)
        except VisitConflict as exc:
            raise APIError(409, 'VISIT_CONFLICT', 'Этот visit_id уже сохранён с другим содержимым.') from exc
        except VisitHidden as exc:
            raise APIError(404, 'VISIT_NOT_FOUND', 'Визит не найден.') from exc
        return JSONResponse(summary, status_code=202 if summary['accepted'] else 200)

    @app.get('/visits/{visit_id}')
    def get_visit(request: Request, visit_id: UUID, principal: Annotated[Principal, Depends(current_user)]):
        return public_visit(visit_for(request, principal, visit_id))

    @app.get('/visits/{visit_id}/analysis')
    def analysis(request: Request, visit_id: UUID, principal: Annotated[Principal, Depends(current_user)]):
        return completed(visit_for(request, principal, visit_id))

    @app.post('/visits/{visit_id}/questions')
    def question(request: Request, visit_id: UUID, payload: QuestionInput,
                 principal: Annotated[Principal, Depends(current_user)]):
        result = completed(visit_for(request, principal, visit_id))
        return answer_question(result, payload.question)

    @app.get('/reports')
    def report(request: Request, principal: Annotated[Principal, Depends(manager)], date_from: date, date_to: date,
               point_id: Identifier | None = None, seller_id: Identifier | None = None,
               trip_id: Identifier | None = None):
        if date_from > date_to:
            raise APIError(422, 'INVALID_PERIOD', 'Начало периода должно быть раньше его конца или совпадать с ним.')
        if point_id and point_id not in principal.point_ids:
            raise APIError(403, 'POINT_FORBIDDEN', 'Эта точка недоступна руководителю.')
        scope = {point_id} if point_id else principal.point_ids
        start, end = date_from.isoformat(), date_to.isoformat()
        visits = request.app.state.store.list_visits(scope, seller_id=seller_id)
        snapshots = request.app.state.delivery.sent_visit_ids(principal.user_id, scope, start, end)
        return build_report(visits, date_from=start, date_to=end, point_id=point_id, seller_id=seller_id,
                            trip_id=trip_id, late_visit_ids=late_visit_ids(visits, snapshots))

    @app.put('/visits/{visit_id}/reviews')
    def put_review(request: Request, visit_id: UUID, payload: ReviewInput,
                   principal: Annotated[Principal, Depends(manager)]):
        result = completed(visit_for(request, principal, visit_id))
        if not any(check['turn_id'] == payload.turn_id for check in result['price_checks']):
            raise APIError(422, 'PRICE_TURN_NOT_FOUND', 'В разборе нет проверки цены для этой реплики.')
        return request.app.state.store.put_review(str(visit_id), payload.turn_id, payload.decision, payload.note,
                                                  principal.user_id)

    return app


app = create_app(start_worker=os.getenv('SKYNET_WORKER', '1') == '1')
