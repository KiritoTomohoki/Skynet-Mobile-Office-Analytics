import {caseAnalysis, caseReport, normalizeShift} from './case-demo.js';

// Shared visit contract for both transports, pinned to cf50434d7c3650dc8092be1affd9731dd682d791.
const fixtureNames = ['visit-request', 'visit-accepted', 'visit-processing', 'visit-duplicate', 'analysis-ready', 'error-conflict'];
const mockVisits = 'skynet:mock:v1:visit:';
const mockReviews = 'skynet:mock:v1:review:';
const mockImports = 'skynet:mock:case:imports:';
const statuses = new Set(['queued', 'processing', 'awaiting_transcript', 'ready', 'failed']);
const decisions = new Set(['confirmed', 'dismissed', 'needs_follow_up']);
const metadataFields = ['visit_id', 'seller_id', 'point_id', 'trip_id', 'shift_date', 'captured_at', 'timezone', 'region'];
const uuid = /^[\da-f]{8}-[\da-f]{4}-[\da-f]{4}-[\da-f]{4}-[\da-f]{12}$/i;

export class ClientError extends Error {
  constructor(status, code, message, retryable = false) {
    super(message);
    Object.assign(this, {status, code, retryable});
  }
}

function badInput(message) {
  return new ClientError(422, 'INVALID_INPUT', message);
}

function unavailable() {
  return new ClientError(404, 'VISIT_NOT_FOUND', 'Визит недоступен.');
}

function badResponse() {
  return new ClientError(502, 'INVALID_RESPONSE', 'Ответ сервера не соответствует контракту визита.', true);
}

function checkVisitId(id) {
  if (!uuid.test(id)) throw badInput('Некорректный идентификатор визита.');
}

function sortedVisits(visits) {
  return visits.sort((a, b) => Date.parse(b.captured_at) - Date.parse(a.captured_at));
}

function stableJson(value) {
  if (Array.isArray(value)) return '[' + value.map(stableJson).join(',') + ']';
  if (value && typeof value === 'object') {
    return '{' + Object.keys(value).sort().filter(key => value[key] !== undefined)
      .map(key => JSON.stringify(key) + ':' + stableJson(value[key])).join(',') + '}';
  }
  return JSON.stringify(value);
}

async function fingerprint(input, audio) {
  // Only a digest and display metadata go into the simulated server. Audio stays in the device queue.
  const parts = [stableJson(input)];
  if (audio) parts.push('\n' + audio.type + '\n', audio);
  const bytes = await new Blob(parts).arrayBuffer();
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
  return Array.from(digest, byte => byte.toString(16).padStart(2, '0')).join('');
}

function validateVisit(visit) {
  if (!visit || !uuid.test(visit.visit_id) || !statuses.has(visit.status)
      || !['audio', 'transcript'].includes(visit.source_kind)
      || !metadataFields.every(field => field === 'region'
        ? visit.region === null || typeof visit.region === 'string'
        : typeof visit[field] === 'string' && visit[field].length)
      || !Number.isFinite(Date.parse(visit.captured_at)) || !('error' in visit)) throw badResponse();
  return visit;
}

function verifyAcknowledgment(visit, input, audio) {
  validateVisit(visit);
  const matches = metadataFields.every(key => key === 'captured_at'
    ? Date.parse(visit.captured_at) === Date.parse(input.captured_at)
    : (visit[key] ?? null) === (input[key] ?? null));
  if (!matches || visit.source_kind !== (audio ? 'audio' : 'transcript')) throw badResponse();
  return visit;
}

function visitOf(input, status = 'ready', sourceKind = 'transcript') {
  const metadata = Object.fromEntries(metadataFields.map(field => [field, input[field] ?? null]));
  return validateVisit({...metadata, status, source_kind: sourceKind, error: null});
}

function calendarDate(value) {
  return typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value)
    && Number.isFinite(Date.parse(value)) && new Date(value).toISOString().slice(0, 10) === value;
}

function checkPeriod(filters) {
  if (!calendarDate(filters?.date_from) || !calendarDate(filters.date_to) || filters.date_to < filters.date_from) {
    throw badInput('Укажите начало и конец периода.');
  }
}

function readMock(key) {
  const entry = localStorage.getItem(key);
  return entry === null ? null : JSON.parse(entry);
}

function writeMock(key, value) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    throw new ClientError(507, 'MOCK_STORAGE_FULL', 'Не удалось сохранить данные учебной смены на этом устройстве.');
  }
}

function matchesFilter(visit, filters) {
  return visit.shift_date >= filters.date_from && visit.shift_date <= filters.date_to
    && ['seller_id', 'point_id', 'trip_id'].every(key => !filters[key] || visit[key] === filters[key]);
}

function audioFilename(blob) {
  const extensions = {'audio/webm': 'webm', 'audio/ogg': 'ogg', 'audio/wav': 'wav', 'audio/x-wav': 'wav',
    'audio/mp4': 'm4a', 'audio/x-m4a': 'm4a', 'audio/mpeg': 'mp3'};
  return 'visit.' + (extensions[blob.type.split(';')[0].trim().toLowerCase()] || 'bin');
}

export class DataClient {
  constructor({mode = 'mock', role = 'seller', sellerId = 'seller-demo', pointId = 'snt-demo', token = '', baseUrl = '/', caseDemo = false} = {}) {
    if (!['mock', 'api'].includes(mode) || !['seller', 'manager'].includes(role)) throw badInput('Неизвестный режим или роль.');
    Object.assign(this, {mode, role, sellerId, pointId, token, baseUrl, caseDemo: mode === 'mock' && caseDemo});
  }

  async fixtures() {
    if (this.mode !== 'mock') throw new Error('Примеры доступны в учебной смене.');
    if (!this.fixtureLoad) {
      this.fixtureLoad = Promise.all(fixtureNames.map(async name => {
        const response = await fetch(new URL('./examples/' + name + '.json', import.meta.url));
        if (!response.ok) throw new Error('Не удалось загрузить пример контракта.');
        return [name, await response.json()];
      })).then(Object.fromEntries).catch(error => {
        this.fixtureLoad = null;
        throw error;
      });
    }
    return this.fixtureLoad;
  }

  async demoShiftInput() {
    if (this.mode !== 'mock') throw badInput('Учебная смена доступна в демонстрационном режиме.');
    if (!this.caseLoad) {
      this.caseLoad = fetch(new URL('./examples/mobile-office-shift.json', import.meta.url))
        .then(async response => {
          if (!response.ok) throw new Error('Не удалось загрузить учебную смену.');
          return normalizeShift(await response.json());
        }).catch(error => {
          this.caseLoad = null;
          throw error;
        });
    }
    return {visits: structuredClone(await this.caseLoad)};
  }

  caseImportKey() {
    return mockImports + this.pointId;
  }

  caseImports() {
    return readMock(this.caseImportKey()) ?? {};
  }

  async caseInputs() {
    const {visits} = await this.demoShiftInput();
    return new Map(visits.concat(Object.values(this.caseImports())).map(input => [input.visit_id, input]));
  }

  async request(path, {method = 'GET', json, form, expected = [200]} = {}) {
    if (!this.token.trim()) throw new ClientError(401, 'NO_TOKEN', 'Введите токен доступа к серверу.');
    const base = new URL(this.baseUrl, globalThis.location?.href);
    if (!['https:', 'http:'].includes(base.protocol) || base.username || base.password || base.search || base.hash) {
      throw badInput('Укажите адрес API без параметров и данных для входа.');
    }
    const url = new URL(base.href.replace(/\/$/, '') + path);
    const headers = {Authorization: 'Bearer ' + this.token, Accept: 'application/json'};
    if (json !== undefined) headers['Content-Type'] = 'application/json';
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 60000);
    try {
      const response = await fetch(url, {
        method, headers, body: form ?? (json === undefined ? undefined : JSON.stringify(json)),
        cache: 'no-store', credentials: 'omit', redirect: 'error', signal: controller.signal,
      });
      const data = await response.json().catch(() => null);
      if (!response.ok) {
        const error = data?.error;
        throw new ClientError(response.status, error?.code || 'HTTP_' + response.status,
          error?.message || 'Сервер вернул ошибку ' + response.status + '.',
          error?.retryable ?? (response.status === 408 || response.status === 429 || response.status >= 500));
      }
      if (!expected.includes(response.status) || !data || typeof data !== 'object') throw badResponse();
      return data;
    } catch (error) {
      if (error instanceof ClientError) throw error;
      throw new ClientError(0, 'CONNECTION_ERROR', 'Нет ответа от сервера. Проверьте подключение и адрес API.', true);
    } finally {
      clearTimeout(timeout);
    }
  }

  mockVisible(visit) {
    return visit.point_id === this.pointId && (this.role === 'manager' || visit.seller_id === this.sellerId);
  }

  requireRole(role) {
    if (this.role !== role) throw new ClientError(403, 'FORBIDDEN', 'Недостаточно прав для этой операции.');
  }

  async listVisits() {
    if (this.mode === 'api') {
      const {visits} = await this.request('/visits');
      if (!Array.isArray(visits)) throw badResponse();
      visits.forEach(validateVisit);
      return sortedVisits(visits.filter(visit => this.role === 'manager' || visit.seller_id === this.sellerId));
    }
    let list;
    if (this.caseDemo) list = [...(await this.caseInputs()).values()].map(input => visitOf(input));
    else {
      const fixtures = await this.fixtures();
      list = [{...fixtures['visit-processing'], status: fixtures['analysis-ready'].status}];
    }
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i);
      if (key?.startsWith(mockVisits)) list.push(readMock(key).visit);
    }
    return sortedVisits(list.filter(visit => this.mockVisible(visit)));
  }

  async getVisit(id) {
    checkVisitId(id);
    if (this.mode === 'api') {
      const visit = validateVisit(await this.request('/visits/' + id));
      if (visit.visit_id !== id) throw badResponse();
      if (this.role !== 'manager' && visit.seller_id !== this.sellerId) throw unavailable();
      return visit;
    }
    const visit = (await this.listVisits()).find(row => row.visit_id === id);
    if (!visit) throw unavailable();
    return visit;
  }

  async submitVisit(input, audio) {
    this.requireRole('seller');
    checkVisitId(input.visit_id);
    if (input.seller_id !== this.sellerId) throw unavailable();
    if (audio && (!(audio instanceof Blob) || !audio.size)) throw badInput('Запись не содержит звука.');
    if (audio?.size > 25 * 1024 * 1024) throw new ClientError(413, 'AUDIO_TOO_LARGE', 'Запись превышает лимит 25 МиБ.');
    if (this.mode === 'api') {
      let form;
      if (audio) {
        form = new FormData();
        form.append('metadata', JSON.stringify(input));
        form.append('audio', audio, audioFilename(audio));
      }
      const visit = await this.request('/visits', {method: 'POST', form, json: audio ? undefined : input, expected: [200, 202]});
      return verifyAcknowledgment(visit, input, audio);
    }

    if (!this.mockVisible(input)) throw unavailable();
    if (!audio && !input.transcript?.length) throw badInput('Добавьте реплики беседы.');
    const fixtures = await this.fixtures();
    const digest = await fingerprint(input, audio);
    const key = mockVisits + input.visit_id;
    const original = this.caseDemo
      ? (await this.demoShiftInput()).visits.find(visit => visit.visit_id === input.visit_id)
      : fixtures['visit-request'];
    // No awaits from lookup to insert. Web Locks serialize different tabs when available.
    const submit = async () => {
      const existing = readMock(key);
      const seed = this.caseDemo ? this.caseImports()[input.visit_id] ?? original : original;
      if (input.visit_id === seed?.visit_id || existing) {
        if (!this.mockVisible(existing?.visit ?? seed)) throw unavailable();
        const identical = existing ? existing.digest === digest : !audio && stableJson(seed) === stableJson(input);
        if (!identical) {
          const {code, message, retryable} = fixtures['error-conflict'].error;
          throw new ClientError(409, code, message, retryable);
        }
        if (existing) return existing.visit;
        return this.caseDemo ? visitOf(seed) : {...fixtures['visit-duplicate'], status: fixtures['analysis-ready'].status};
      }
      const accepted = visitOf(input, fixtures['visit-accepted'].status, audio ? 'audio' : 'transcript');
      const status = audio ? 'awaiting_transcript' : this.caseDemo ? 'ready' : 'queued';
      writeMock(key, {digest, visit: {...accepted, status}, ...(this.caseDemo && !audio ? {input} : {})});
      return accepted;
    };
    const lock = this.caseDemo ? this.caseImportKey() : key;
    return globalThis.navigator?.locks ? navigator.locks.request(lock, submit) : submit();
  }

  async importShift(input) {
    this.requireRole('manager');
    let visits;
    try {
      visits = normalizeShift(input);
    } catch (error) {
      throw badInput(error.message);
    }
    if (this.mode === 'api') {
      return this.request('/shifts/import', {method: 'POST', json: input, expected: [200, 202]});
    }
    if (!this.caseDemo) throw badInput('Импорт доступен для учебной смены мобильного офиса.');
    if (!visits.every(visit => this.mockVisible(visit))) throw unavailable();
    const seeded = new Map((await this.demoShiftInput()).visits.map(visit => [visit.visit_id, visit]));
    const run = async () => {
      const stored = this.caseImports();
      const added = [];
      for (const visit of visits) {
        const entry = readMock(mockVisits + visit.visit_id);
        const previous = stored[visit.visit_id] ?? seeded.get(visit.visit_id) ?? entry?.input;
        if (previous || entry) {
          if (!this.mockVisible(previous ?? entry.visit)) throw unavailable();
          if (!previous || stableJson(previous) !== stableJson(visit))
            throw new ClientError(409, 'VISIT_CONFLICT', 'Такой идентификатор визита уже сохранён с другими данными.');
        } else stored[visit.visit_id] = visit;
        added.push({visit_id: visit.visit_id, status: entry?.visit.status ?? 'ready', created: !previous && !entry});
      }
      const accepted = added.filter(row => row.created).length;
      if (accepted) writeMock(this.caseImportKey(), stored);
      return {accepted, duplicates: added.length - accepted, visits: added};
    };
    return globalThis.navigator?.locks ? navigator.locks.request(this.caseImportKey(), run) : run();
  }

  async getAnalysis(id) {
    checkVisitId(id);
    if (this.mode === 'api') {
      const result = await this.request('/visits/' + id + '/analysis');
      if (result.visit_id !== id || result.status !== 'ready' || !Array.isArray(result.transcript)) throw badResponse();
      return result;
    }
    const visit = await this.getVisit(id);
    if (visit.status !== 'ready') throw new ClientError(409, 'ANALYSIS_NOT_READY', 'Разбор визита ещё не готов.');
    if (this.caseDemo) {
      const input = (await this.caseInputs()).get(id) ?? readMock(mockVisits + id)?.input;
      if (!input) throw unavailable();
      return caseAnalysis(input);
    }
    const fixtures = await this.fixtures();
    return structuredClone(fixtures['analysis-ready']);
  }

  async askQuestion(id, question) {
    checkVisitId(id);
    if (!question?.trim() || question.length > 1000) throw badInput('Введите вопрос длиной до 1000 символов.');
    if (this.mode === 'api') return this.request('/visits/' + id + '/questions', {method: 'POST', json: {question}});
    const analysis = await this.getAnalysis(id);
    if (/цен|стоимост|плат|тариф/iu.test(question)) {
      const checks = analysis.price_checks;
      if (this.caseDemo) {
        const check = checks.find(item => item.status === 'mismatch') ?? checks.find(item => item.status === 'corrected')
          ?? checks.find(item => item.status === 'confirmed');
        if (check) {
          const amount = value => `${new Intl.NumberFormat('ru-RU').format(value)} ₽`;
          const answer = check.status === 'mismatch'
            ? `В реплике названо ${amount(check.stated_rub)}. Для указанных условий источник даёт ${amount(check.expected_rub)}.`
            : check.status === 'corrected'
              ? 'Названную сумму продавец исправил позже в том же визите.'
              : `Названная сумма ${amount(check.stated_rub)} совпадает с публичными условиями. Доступность по адресу требует проверки.`;
          return {answer, evidence: [{turn_id: check.turn_id, quote: check.quote}], insufficient_data: false};
        }
        return {answer: 'В этой консультации недостаточно сведений, чтобы подтвердить цену.', evidence: [], insufficient_data: true};
      }
      const evidence = [...new Map(checks.map(({turn_id, quote}) => [turn_id, {turn_id, quote}])).values()];
      return {answer: 'В этой консультации обе названные суммы совпали с учебным прайсом.', evidence, insufficient_data: false};
    }
    if (/рекомендац|улучш|совет|сильн/iu.test(question)) {
      const item = /сильн/iu.test(question) ? analysis.strengths[0] : analysis.coaching;
      if (item) return {answer: item.text, evidence: [{turn_id: item.turn_id, quote: item.quote}], insufficient_data: false};
    }
    return {answer: 'В сохранённом разборе недостаточно сведений для ответа на этот вопрос.', evidence: [], insufficient_data: true};
  }

  async getReport(filters) {
    this.requireRole('manager');
    checkPeriod(filters);
    if (this.mode === 'api') {
      const query = new URLSearchParams();
      for (const key of ['date_from', 'date_to', 'seller_id', 'point_id', 'trip_id']) {
        if (filters[key]) query.set(key, filters[key]);
      }
      return this.request('/reports?' + query);
    }
    const rows = (await this.listVisits()).filter(visit => matchesFilter(visit, filters));
    if (this.caseDemo) {
      const inputs = await this.caseInputs();
      const analyses = new Map();
      for (const visit of rows) {
        if (visit.status !== 'ready') continue;
        const input = inputs.get(visit.visit_id) ?? readMock(mockVisits + visit.visit_id)?.input;
        if (input) analyses.set(visit.visit_id, caseAnalysis(input));
      }
      return caseReport(rows, analyses, filters, (id, turn) => readMock(mockReviews + id + ':' + turn));
    }
    const fixtures = await this.fixtures();
    const analysis = fixtures['analysis-ready'];
    const visits = rows.map(({error, source_kind, ...row}) =>
      ({...row, outcome: row.visit_id === analysis.visit_id ? analysis.outcome : null}));
    const seed = visits.find(visit => visit.visit_id === analysis.visit_id);
    const reference = seed && {visit_id: seed.visit_id, seller_id: seed.seller_id, point_id: seed.point_id};
    const applications = visits.filter(visit => visit.outcome === 'application').length;
    const known = visits.filter(visit => visit.outcome && visit.outcome !== 'unknown').length;
    return {
      date_from: filters.date_from, date_to: filters.date_to, visits,
      pending: visits.filter(visit => !['ready', 'failed'].includes(visit.status)).length,
      failed: visits.filter(visit => visit.status === 'failed').length,
      applications, conversion_denominator: known, conversion_rate: known ? applications / known : null,
      price_patterns: [], late_visit_ids: [],
      strengths: seed ? analysis.strengths.map(item => ({...reference, ...item})) : [],
      coaching: seed && analysis.coaching ? {...reference, ...analysis.coaching} : null,
    };
  }

  async putReview(id, input) {
    this.requireRole('manager');
    checkVisitId(id);
    if (!input?.turn_id || !decisions.has(input.decision)) throw badInput('Выберите реплику и решение.');
    if (this.mode === 'api') return this.request('/visits/' + id + '/reviews', {method: 'PUT', json: input});
    const analysis = await this.getAnalysis(id);
    if (!analysis.price_checks.some(check => check.turn_id === input.turn_id)) throw badInput('Для этой реплики нет проверки цены.');
    const review = {turn_id: input.turn_id, decision: input.decision, note: input.note ?? '',
      reviewed_at: new Date().toISOString(), manager_id: 'manager-demo'};
    writeMock(mockReviews + id + ':' + input.turn_id, review);
    return review;
  }
}
