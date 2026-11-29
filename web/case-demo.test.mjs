import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {test} from 'node:test';
import {DataClient} from './client.js';

const day = '2026-11-29';
const period = {date_from: day, date_to: day};
const smallShift = new URL('./testdata/small-shift.json', import.meta.url);
const demoShift = new URL('./examples/mobile-office-shift.json', import.meta.url);
const input = async () => JSON.parse(await readFile(smallShift));

function mockEnvironment(t, seed = smallShift) {
  const original = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  const contents = new Map();
  Object.defineProperty(globalThis, 'localStorage', {configurable: true, value: {
    get length() {return contents.size;},
    key: index => [...contents.keys()][index],
    getItem: key => contents.get(key) ?? null,
    setItem: (key, value) => contents.set(key, String(value)),
  }});
  t.after(() => {
    if (original) Object.defineProperty(globalThis, 'localStorage', original);
    else delete globalThis.localStorage;
  });
  t.mock.method(globalThis, 'fetch', async url => new Response(await readFile(url.href === demoShift.href ? seed : url)));
}

function sighted() {
  return new DataClient({caseDemo: true, role: 'manager'});
}

test('official prices distinguish 30 days, prepayment, average cost and connection', async t => {
  mockEnvironment(t);
  const {visits} = await input();
  const manager = sighted();
  const first = await manager.getAnalysis(visits[0].visit_id);
  assert.deepEqual(first.price_checks.map(row => [row.stated_rub, row.expected_rub, row.charge, row.term_days]),
    [[2800, 2800, 'subscription', 30], [3000, 3000, 'install', 30]]);
  const prepayed = await manager.getAnalysis(visits[2].visit_id);
  assert.deepEqual(prepayed.price_checks.map(row => [row.stated_rub, row.expected_rub, row.charge, row.term_days]),
    [[6300, 6300, 'subscription', 90], [2100, 2100, 'monthly_equivalent', 90], [1000, 1000, 'install', 90]]);
  for (const analysis of [first, prepayed]) {
    for (const check of analysis.price_checks) {
      assert.match(check.source, /^https:\/\/skynet\.ru\/internet-v-chastnyj-dom\//);
      assert.equal(check.viewed_on, day);
      assert.match(check.condition, /по конкретному адресу/);
      assert.equal(check.quote, analysis.transcript.find(turn => turn.turn_id === check.turn_id).text);
    }
  }
  const corrected = await manager.getAnalysis(visits[6].visit_id);
  assert.deepEqual(corrected.price_checks.map(check => check.status), ['corrected', 'confirmed']);
  const answer = await manager.askQuestion(visits[1].visit_id, 'Где ошибка в цене?');
  assert.match(answer.answer, /2\s800 ₽/);
  assert.equal(answer.evidence[0].quote, visits[1].transcript.find(turn => turn.turn_id === answer.evidence[0].turn_id).text);
});

test('independent seller scopes and the manager rollup preserve actual counts and quotes', async t => {
  mockEnvironment(t);
  const {visits} = await input();
  const seller = new DataClient({caseDemo: true});
  const other = new DataClient({caseDemo: true, sellerId: 'seller-other'});
  assert.equal((await seller.listVisits()).length, 5);
  assert.equal((await other.listVisits()).length, 4);
  await assert.rejects(seller.getAnalysis(visits[2].visit_id), {status: 404});
  const manager = sighted();
  const report = await manager.getReport(period);
  assert.equal(report.visits.length, 9);
  assert.equal(report.applications, 3);
  assert.equal(report.conversion_denominator, 9);
  assert.equal(report.conversion_rate, 1/3);
  assert.equal(report.refusal_reasons.find(topic => topic.kind === 'price').visit_count, 2);
  assert.equal(report.frequent_questions.find(topic => topic.kind === 'seasonality').visit_count, 3);
  assert.equal(report.price_patterns[0].mismatched_visits, 2);
  for (const topic of [...report.refusal_reasons, ...report.frequent_questions]) {
    assert.equal(new Set(topic.examples.map(example => example.visit_id)).size, topic.visit_count);
    for (const example of topic.examples) {
      const turns = visits.find(visit => visit.visit_id === example.visit_id).transcript;
      assert.equal(example.quote, turns.find(turn => turn.turn_id === example.turn_id).text);
    }
  }
  await manager.putReview(visits[1].visit_id, {turn_id:'t2', decision:'confirmed'});
  const review = (await manager.getReport(period)).price_patterns[0].examples.find(item => item.visit_id === visits[1].visit_id).review;
  assert.equal(review.decision, 'confirmed');
});

test('a segmented import is manager-only, idempotent and atomic on conflict', async t => {
  mockEnvironment(t);
  const {visits: [sample]} = await input();
  const manager = sighted();
  const seller = new DataClient({caseDemo: true});
  const copy = {...sample, visit_id:crypto.randomUUID()};
  const {transcript, ...metadata} = copy;
  const file = {segments:[{visit:metadata}, ...transcript.map(turn => ({turn}))]};
  await assert.rejects(seller.importShift(file), {status:403});
  assert.deepEqual(await manager.importShift(file), {accepted:1,duplicates:0,visits:[{visit_id:copy.visit_id,status:'ready',created:true}]});
  assert.equal((await sighted().importShift({visits:[copy]})).duplicates, 1);
  assert.deepEqual((await manager.getAnalysis(copy.visit_id)).transcript, copy.transcript);
  const newId = crypto.randomUUID();
  await assert.rejects(manager.importShift({visits:[{...copy,visit_id:newId}, {...copy,trip_id:'another-trip'}]}), {status:409});
  await assert.rejects(manager.getVisit(newId), {status:404});
  await assert.rejects(manager.importShift({visits:[{...copy,point_id:'other-point'}]}), {status:404});
  await assert.rejects(manager.importShift({segments:[{turn:transcript[0]}]}), {status:422});
});

test('unrecognized audio and unassigned speakers do not imply a finding', async t => {
  mockEnvironment(t);
  const {visits:[sample]} = await input();
  const seller = new DataClient({caseDemo: true});
  const manager = sighted();
  const {transcript, ...original} = sample;
  const audio = {...original,visit_id:crypto.randomUUID()};
  await seller.submitVisit(audio,new Blob(['sample bytes'], {type:'audio/webm'}));
  assert.equal((await seller.getVisit(audio.visit_id)).status, 'awaiting_transcript');
  await assert.rejects(seller.getAnalysis(audio.visit_id), {status:409});
  const unknown = {...sample,visit_id:crypto.randomUUID(),transcript:transcript.map(turn=>({...turn,role:'unknown'}))};
  await manager.importShift({visits:[unknown]});
  const analysis = await manager.getAnalysis(unknown.visit_id);
  assert.equal(analysis.outcome,'unknown');
  assert.equal(analysis.rubric.score,null);
  assert.equal(analysis.price_checks.length,0);
  const report = await manager.getReport(period);
  assert.equal(report.visits.length,11);
  assert.equal(report.pending,1);
  assert.equal(report.conversion_denominator,9);
});

test('live import uses the scoped JSON endpoint and its real queued acknowledgement', async t => {
  const {visits:[sample]} = await input();
  const result = {accepted:1,duplicates:0,visits:[{visit_id:sample.visit_id,status:'queued',created:true}]};
  const fetch = t.mock.method(globalThis,'fetch', async (url, options) => {
    assert.equal(url.href, 'https://example.invalid/api/shifts/import');
    assert.equal(options.method, 'POST');
    assert.equal(options.headers.Authorization,'Bearer synthetic-key-for-test');
    assert.deepEqual(JSON.parse(options.body),{visits:[sample]});
    return Response.json(result,{status:202});
  });
  const config = {mode:'api',baseUrl:'https://example.invalid/api',token:'synthetic-key-for-test'};
  assert.deepEqual(await new DataClient({...config,role:'manager'}).importShift({visits:[sample]}),result);
  await assert.rejects(new DataClient(config).importShift({visits:[sample]}),{status:403});
  assert.equal(fetch.mock.callCount(),1);
});

test('the published shift preserves outcomes, price evidence and full conversations', async t => {
  mockEnvironment(t, demoShift);
  const manager = sighted();
  const {visits} = JSON.parse(await readFile(demoShift));
  const report = await manager.getReport(period);
  assert.equal(visits.length, 72);
  assert.equal(report.visits.length, 72);
  assert.equal(report.applications, 50);
  assert.equal(report.conversion_rate, 50/72);
  const outcomes = {};
  let turns = 0;
  let confirmed = 0;
  for (const visit of visits) {
    const analysis = await manager.getAnalysis(visit.visit_id);
    outcomes[analysis.outcome] = (outcomes[analysis.outcome] ?? 0) + 1;
    turns += analysis.transcript.length;
    assert.deepEqual(analysis.transcript, visit.transcript);
    assert.ok(analysis.transcript.length >= 7);
    assert.match(analysis.transcript[0].text, /^(Здравствуйте|Добрый день|Доброе утро|Добрый вечер)/iu);
    assert.ok(!analysis.price_checks.some(check => check.status === 'mismatch'), JSON.stringify(analysis.price_checks));
    confirmed += analysis.price_checks.filter(check => check.status === 'confirmed').length;
    const answer = await manager.askQuestion(visit.visit_id, 'Чем закончился визит?');
    assert.equal(answer.insufficient_data, false);
    assert.ok(answer.evidence.length);
    for (const citation of answer.evidence) {
      const original = analysis.transcript.find(turn => turn.turn_id === citation.turn_id);
      assert.equal(original.text, citation.quote);
      assert.equal(original.role, 'customer');
    }
  }
  assert.deepEqual(outcomes, {application: 50, refused: 11, no_application: 11});
  assert.equal(turns, 598);
  assert.ok(confirmed >= 100);
});
