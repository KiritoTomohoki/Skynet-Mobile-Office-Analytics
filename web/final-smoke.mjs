import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { setTimeout as delay } from 'node:timers/promises';
import { DataClient } from './client.js';

// Use a fresh loopback server with demo auth and RUN_APPROVED=0.
const usage = 'SKYNET_API_URL=http://127.0.0.1:8000 SKYNET_MANAGER_TOKEN=… SKYNET_SELLER_TOKEN=… node web/final-smoke.mjs';
function required(name) {
  const value = process.env[name]?.trim();
  if (!value) throw Error(`Задайте ${name}. ${usage}`);
  return value;
}

function assertEvidence(answer, transcript) {
  assert.equal(answer.insufficient_data, false);
  assert.ok(answer.answer.trim() && answer.evidence.length);
  for (const {turn_id, quote} of answer.evidence) {
    assert.equal(quote, transcript.get(turn_id), `Цитата ${turn_id} должна совпадать с репликой текущего визита`);
  }
}

async function checkOne(manager, input) {
  const id = input.visit_id;
  const analysis = await manager.getAnalysis(id);
  const transcript = new Map(input.transcript.map(({turn_id, text}) => [turn_id, text]));
  assert.equal(analysis.source, 'local_baseline');
  assert.deepEqual(analysis.transcript, input.transcript);
  const outcome = await manager.askQuestion(id, 'Чем закончился визит?');
  assertEvidence(outcome, transcript);
  assert.equal(input.transcript.find(turn => turn.turn_id === outcome.evidence[0].turn_id).role, 'customer');
  const unknown = await manager.askQuestion(id, 'Какой серийный номер роутера?');
  assert.equal(unknown.insufficient_data, true);
  assert.deepEqual(unknown.evidence, []);

  let questions = 2;
  if (analysis.price_checks.some(check => check.charge === 'install' && ['confirmed','mismatch'].includes(check.status))) {
    assertEvidence(await manager.askQuestion(id, 'Сколько стоит подключение?'), transcript);
    questions++;
  }
  return {outcome: analysis.outcome, questions, price_checks: analysis.price_checks.length};
}

async function run() {
  const url = new URL(required('SKYNET_API_URL'));
  if (url.protocol !== 'http:' || !['localhost', '127.0.0.1', '[::1]'].includes(url.hostname) ||
      url.username || url.password || url.search || url.hash) throw Error('Используйте локальный HTTP-сервер для этого теста.');
  const manager = new DataClient({mode:'api', role:'manager', token:required('SKYNET_MANAGER_TOKEN'), baseUrl:url.href});
  const sellerToken = required('SKYNET_SELLER_TOKEN');
  const input = JSON.parse(await readFile(new URL('./examples/mobile-office-shift.json', import.meta.url)));
  const visits = input.visits;
  assert.ok(visits.length >= 50);
  assert.equal(new Set(visits.map(v => v.visit_id)).size, visits.length);
  assert.ok(visits.every(v => v.transcript.length >= 7 && /^(здравствуйте|добрый день|доброе утро|добрый вечер)/iu.test(v.transcript[0].text.trim())));
  const shiftDates = visits.map(v => v.shift_date).sort();
  const range = {date_from:shiftDates[0], date_to:shiftDates.at(-1), point_id:visits[0].point_id};
  const importPath = new URL('/shifts/import', url);
  const rejected = await fetch(importPath, {
    method:'POST', headers:{Authorization:`Bearer ${sellerToken}`,'Content-Type':'application/json'}, body:JSON.stringify(input),
  });
  assert.equal(rejected.status, 403, 'Продавец не может импортировать смену руководителя');
  const accepted = await manager.importShift(input);
  assert.equal(accepted.accepted, visits.length, 'Начните тест с пустой тестовой базы');
  assert.equal(accepted.duplicates, 0);
  const replay = await manager.importShift(input);
  assert.equal(replay.accepted, 0);
  assert.equal(replay.duplicates, visits.length);

  const deadline = Date.now() + 60_000;
  let report;
  do {
    report = await manager.getReport(range);
    if (report.pending === 0) break;
    await delay(300);
  } while (Date.now() < deadline);
  assert.equal(report.pending, 0);
  assert.equal(report.failed, 0);
  assert.equal(report.visits.length, visits.length);
  assert.equal(report.conversion_denominator, visits.length);
  assert.ok(report.applications >= 50);
  assert.ok(report.refusal_reasons.length && report.frequent_questions.length);

  const outcomes = {};
  let questions = 0, priceChecks = 0;
  for (let i = 0; i < visits.length; i += 6) {
    const results = await Promise.all(visits.slice(i, i + 6).map(visit => checkOne(manager, visit)));
    for (const result of results) {
      outcomes[result.outcome] = (outcomes[result.outcome] ?? 0) + 1;
      questions += result.questions;
      priceChecks += result.price_checks;
    }
  }
  assert.equal(outcomes.application, report.applications);
  assert.equal(outcomes.unknown ?? 0, 0);
  assert.equal(report.conversion_rate, report.applications / visits.length);
  console.log(JSON.stringify({visits:visits.length,outcomes,questions,price_checks:priceChecks,duplicates:replay.duplicates,
    refusal_topics:report.refusal_reasons.length,question_topics:report.frequent_questions.length,source:'local_baseline'}));
}

if (process.argv.includes('--help')) console.log(usage);
else run().catch(error => { console.error(error); process.exitCode = 1; });
