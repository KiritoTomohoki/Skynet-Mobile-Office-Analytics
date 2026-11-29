import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFile, stat} from 'node:fs/promises';
import {createHash} from 'node:crypto';
import {DataClient} from './client.js';

async function example(name) {
  return JSON.parse(await readFile(new URL('./examples/' + name + '.json', import.meta.url)));
}

function demoEnvironment(t) {
  const originalStorage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  const values = new Map();
  Object.defineProperty(globalThis, 'localStorage', {configurable: true, value: {
    get length() { return values.size; },
    key: i => Array.from(values.keys())[i],
    getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, String(value)),
  }});
  t.after(() => {
    if (originalStorage) Object.defineProperty(globalThis, 'localStorage', originalStorage);
    else delete globalThis.localStorage;
  });
  t.mock.method(globalThis, 'fetch', async url => {
    assert.match(url.pathname, /\/web\/examples\/[a-z-]+\.json$/);
    return new Response(await readFile(url));
  });
}

const period = {date_from: '2026-11-29', date_to: '2026-11-29'};
const live = {mode: 'api', token: 'unit-test-only', baseUrl: 'http://localhost:8181/prefix'};

test('six web fixtures match the available contract examples byte for byte', async () => {
  const objects = {
    'analysis-ready': 'ffcb57e08d28ba2416bb5716a58d569ef5eac68a',
    'error-conflict': 'f9fcb664436585ac3d2b0961f01f717deb1977c2',
    'visit-accepted': '961a8b10a73573befc5dbcaac71007b1cf5e614d',
    'visit-processing': '464b2e88d8db9b4fd0394915885e9a72cf9e1c2b',
    'visit-duplicate': '464b2e88d8db9b4fd0394915885e9a72cf9e1c2b',
    'visit-request': 'dfd05f0785e6ba5396d155a72e3dc6591579f0d4',
  };
  const contractDirectory = new URL('../contracts/examples/', import.meta.url);
  const contractAvailable = await stat(contractDirectory).then(stats => stats.isDirectory(), error => {
    if (error.code === 'ENOENT') return false;
    throw error;
  });
  for (const [name, hash] of Object.entries(objects)) {
    const file = name + '.json';
    const bytes = await readFile(new URL('./examples/' + file, import.meta.url));
    if (contractAvailable) assert.deepEqual(bytes, await readFile(new URL(file, contractDirectory)), file);
    // The frontend worktree contains only the pinned web copy of each published contract example.
    else assert.equal(createHash('sha1').update('blob ' + bytes.length + '\0').update(bytes).digest('hex'), hash, file);
  }
});

test('seller and point isolation also applies to direct links, replay, analysis and questions', async t => {
  demoEnvironment(t);
  const first = new DataClient();
  const request = await example('visit-request');
  const other = new DataClient({sellerId: 'another-seller'});
  const elsewhere = new DataClient({role: 'manager', pointId: 'another-point'});
  const id = request.visit_id;
  assert.equal((await first.listVisits()).length, 1);
  assert.deepEqual(await other.listVisits(), []);
  await assert.rejects(other.getVisit(id), {status: 404});
  await assert.rejects(other.getAnalysis(id), {status: 404});
  await assert.rejects(other.askQuestion(id, 'Цена?'), {status: 404});
  await assert.rejects(other.submitVisit({...request, seller_id: other.sellerId}), {status: 404});
  await assert.rejects(elsewhere.getAnalysis(id), {status: 404});
  await assert.rejects(first.getReport(period), {status: 403});
  await assert.rejects(first.putReview(id, {turn_id: 't2', decision: 'confirmed'}), {status: 403});
});

test('saved transcript and its answer point to the original turns', async t => {
  demoEnvironment(t);
  const seller = new DataClient();
  const request = await example('visit-request');
  assert.equal((await seller.submitVisit(request)).status, 'ready');
  const ready = await seller.getAnalysis(request.visit_id);
  assert.deepEqual(ready, await example('analysis-ready'));
  const result = await seller.askQuestion(request.visit_id, 'Где я назвал неверную цену?');
  assert.equal(result.insufficient_data, false);
  assert.equal(result.evidence.length, 1);
  assert.equal(result.evidence[0].quote, ready.transcript.find(turn => turn.turn_id === result.evidence[0].turn_id).text);
  assert.equal((await seller.askQuestion(request.visit_id, 'Погода завтра?')).insufficient_data, true);
  const manager = new DataClient({role: 'manager'});
  const review = await manager.putReview(request.visit_id, {turn_id: 't2', decision: 'confirmed'});
  assert.equal(review.turn_id, 't2');
  await assert.rejects(manager.putReview(request.visit_id, {turn_id: 't1', decision: 'confirmed'}), {status: 422});
});

test('mock audio: no invented transcript, same bytes replay once, changed bytes conflict, report uses exact scope', async t => {
  demoEnvironment(t);
  const seller = new DataClient();
  const manager = new DataClient({role: 'manager'});
  const {transcript, ...metadata} = await example('visit-request');
  metadata.visit_id = crypto.randomUUID();
  const blob = new Blob(['recording 1'], {type: 'audio/webm;codecs=opus'});
  assert.equal((await seller.submitVisit(metadata, blob)).status, 'queued');
  assert.equal((await seller.getVisit(metadata.visit_id)).status, 'awaiting_transcript');
  assert.equal((await new DataClient().submitVisit(metadata, blob)).status, 'awaiting_transcript');
  const changed = new Blob(['recording 2'], {type: blob.type});
  await assert.rejects(seller.submitVisit(metadata, changed), {status: 409, code: 'VISIT_CONFLICT', retryable: false});
  assert.equal((await seller.listVisits()).length, 2);
  await assert.rejects(seller.getAnalysis(metadata.visit_id), {status: 409, code: 'ANALYSIS_NOT_READY'});
  const report = await manager.getReport({...period, seller_id: metadata.seller_id, point_id: metadata.point_id, trip_id: metadata.trip_id});
  assert.equal(report.visits.length, 2);
  assert.equal(report.pending, 1);
  assert.equal(report.applications, 1);
  assert.equal(report.conversion_denominator, 1);
  assert.equal(report.conversion_rate, 1);
  assert.equal(report.price_patterns.length, 0);
  assert.equal(report.coaching.turn_id, 't2');
  const empty = await manager.getReport({...period, seller_id: 'not-on-duty'});
  assert.equal(empty.conversion_rate, null);
  assert.equal(empty.coaching, null);
  assert.equal((await manager.getReport({date_from: '2026-11-27', date_to: '2026-11-28'})).visits.length, 0);
});

test('live uploads send actual multipart bytes with Bearer auth and only accept the matching visit', async t => {
  const client = new DataClient(live);
  const {transcript, ...metadata} = await example('visit-request');
  const ack = {...await example('visit-accepted'), source_kind: 'audio'};
  const blob = new Blob(['voice'], {type: 'audio/mp4'});
  const fetch = t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(url.href, 'http://localhost:8181/prefix/visits');
    assert.equal(options.method, 'POST');
    assert.equal(options.headers.Authorization, 'Bearer unit-test-only');
    assert.equal(options.headers['Content-Type'], undefined);
    assert.deepEqual(JSON.parse(options.body.get('metadata')), metadata);
    assert.equal(options.body.get('audio').name, 'visit.m4a');
    assert.equal(await options.body.get('audio').text(), 'voice');
    return Response.json(ack, {status: 202});
  });
  assert.deepEqual(await client.submitVisit(metadata, blob), ack);
  fetch.mock.mockImplementation(async () => Response.json({...ack, visit_id: crypto.randomUUID()}, {status: 200}));
  await assert.rejects(client.submitVisit(metadata, blob), {code: 'INVALID_RESPONSE'});
  fetch.mock.mockImplementation(async () => Response.json(ack, {status: 201}));
  await assert.rejects(client.submitVisit(metadata, blob), {code: 'INVALID_RESPONSE'});
});

test('live client serializes JSON requests, report filters, and never substitutes demo fixtures', async t => {
  const seller = new DataClient(live);
  const manager = new DataClient({...live, role: 'manager'});
  const input = await example('visit-request');
  const ack = await example('visit-accepted');
  const ready = await example('analysis-ready');
  const conflict = await example('error-conflict');
  const seen = [];
  const fetch = t.mock.method(globalThis, 'fetch', async (url, options) => {
    seen.push([url.pathname, options.method, options.body && JSON.parse(options.body), url.search]);
    if (options.method === 'POST' && url.pathname.endsWith('/visits')) return Response.json(ack, {status: 202});
    if (url.pathname.endsWith('/visits')) return Response.json({visits: [ack]});
    if (url.pathname.endsWith('/analysis')) return Response.json(ready);
    if (url.pathname.endsWith('/questions')) return Response.json({answer: 'Сведения отсутствуют.', evidence: [], insufficient_data: true});
    if (url.pathname.endsWith('/reports')) return Response.json({...period, visits: []});
    if (url.pathname.endsWith('/reviews')) return Response.json({turn_id: 't2', decision: 'confirmed'});
    return Response.json(ack);
  });
  assert.deepEqual(await seller.submitVisit(input), ack);
  assert.deepEqual(await seller.listVisits(), [ack]);
  assert.deepEqual(await seller.getVisit(input.visit_id), ack);
  assert.deepEqual(await seller.getAnalysis(input.visit_id), ready);
  await seller.askQuestion(input.visit_id, 'Что уточнить?');
  await manager.getReport({...period, point_id: 'snt-demo', seller_id: '', ignored: 'skip'});
  await manager.putReview(input.visit_id, {turn_id: 't2', decision: 'confirmed'});
  assert.deepEqual(seen[0].slice(0, 3), ['/prefix/visits', 'POST', input]);
  assert.deepEqual(seen[4].slice(1, 3), ['POST', {question: 'Что уточнить?'}]);
  assert.equal(seen[5][3], '?date_from=2026-11-29&date_to=2026-11-29&point_id=snt-demo');
  assert.equal(seen[6][1], 'PUT');
  fetch.mock.mockImplementation(async () => Response.json(conflict, {status: 409}));
  await assert.rejects(seller.submitVisit(input), {status: 409, code: 'VISIT_CONFLICT', retryable: false});
  fetch.mock.mockImplementation(async () => { throw new TypeError('network down'); });
  await assert.rejects(seller.listVisits(), {status: 0, code: 'CONNECTION_ERROR', retryable: true});
  const calls = fetch.mock.callCount();
  await assert.rejects(new DataClient({...live, token: ''}).listVisits(), {status: 401});
  assert.equal(fetch.mock.callCount(), calls);
});
