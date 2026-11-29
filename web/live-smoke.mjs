// Run against a local backend started with RUN_APPROVED=0 and the default local analyzer.
// Inputs: SKYNET_API_URL, SKYNET_SELLER_TOKEN, SKYNET_MANAGER_TOKEN; optional SKYNET_VISIT_ID.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { randomUUID } from 'node:crypto';
import { setTimeout as delay } from 'node:timers/promises';
import { DataClient } from './client.js';

const usage =
  'SKYNET_API_URL=http://127.0.0.1:8765 SKYNET_SELLER_TOKEN=… SKYNET_MANAGER_TOKEN=… node web/live-smoke.mjs';
function required(name) {
  if (!process.env[name]?.trim()) throw Error('Задайте ' + name + '. ' + usage);
  return process.env[name].trim();
}

async function run() {
  const url = new URL(required('SKYNET_API_URL'));
  if (
    !['http:', 'https:'].includes(url.protocol) ||
    !['localhost', '127.0.0.1', '[::1]'].includes(url.hostname) ||
    url.username ||
    url.password ||
    url.search ||
    url.hash
  ) {
    throw Error('Укажите адрес локального backend, запущенного с RUN_APPROVED=0.');
  }
  const token = required('SKYNET_SELLER_TOKEN');
  const managerToken = required('SKYNET_MANAGER_TOKEN');
  const sample = JSON.parse(await readFile(new URL('./examples/visit-request.json', import.meta.url)));
  const input = { ...sample, visit_id: process.env.SKYNET_VISIT_ID || randomUUID() };
  const config = { mode: 'api', baseUrl: url.href, sellerId: input.seller_id, pointId: input.point_id };
  const seller = new DataClient({ ...config, role: 'seller', token });
  const manager = new DataClient({ ...config, role: 'manager', token: managerToken });
  console.log('Для повтора используйте SKYNET_VISIT_ID=' + input.visit_id);

  // Observe actual network responses, including the replay's required HTTP 200.
  const transport = globalThis.fetch;
  let lastStatus;
  globalThis.fetch = async (target, options) => {
    const response = await transport(target, options);
    lastStatus = response.status;
    console.log(options.method, new URL(target).pathname, response.status);
    return response;
  };
  try {
    await seller.submitVisit(input);
    if (!process.env.SKYNET_VISIT_ID) assert.equal(lastStatus, 202, 'Новый UUID должен получить HTTP 202.');
    await seller.submitVisit(input);
    assert.equal(lastStatus, 200, 'Повтор идентичного запроса должен получить HTTP 200.');
    const matches = (await seller.listVisits()).filter((row) => row.visit_id === input.visit_id);
    assert.equal(matches.length, 1, 'В списке продавца должен остаться ровно один визит с этим UUID.');

    const deadline = Date.now() + 60_000;
    let visit = await seller.getVisit(input.visit_id);
    while (['processing', 'queued'].includes(visit.status) && Date.now() < deadline) {
      await delay(1000);
      visit = await seller.getVisit(input.visit_id);
    }
    console.log('Состояние визита', visit.status);
    assert.equal(visit.status, 'ready', 'Размеченный учебный визит ожидает готового локального разбора.');
    const analysis = await seller.getAnalysis(input.visit_id);
    assert.equal(analysis.source, 'local_baseline', 'Проверка ожидает локальный источник результата.');
    assert.equal(analysis.outcome, 'application');
    const quote = analysis.coaching || analysis.strengths[0];
    assert.ok(
      quote?.quote && input.transcript.find((turn) => turn.turn_id === quote.turn_id)?.text.includes(quote.quote),
      'У рекомендации или сильной стороны должна быть цитата из исходного визита.',
    );
    const answer = await seller.askQuestion(input.visit_id, 'Где я назвал неверную цену?');
    assert.ok(
      answer.evidence.some(
        ({ turn_id, quote }) =>
          quote && input.transcript.find((turn) => turn.turn_id === turn_id)?.text.includes(quote),
      ),
      'Ожидалась ссылка ответа на реплику исходного визита.',
    );

    const report = await manager.getReport({
      date_from: input.shift_date,
      date_to: input.shift_date,
      seller_id: input.seller_id,
      point_id: input.point_id,
      trip_id: input.trip_id,
    });
    const listed = report.visits.filter((row) => row.visit_id === input.visit_id);
    assert.equal(listed.length, 1, 'Учебный визит должен входить в отфильтрованный отчёт один раз.');
    assert.equal(listed[0].outcome, 'application');
    assert.ok(report.applications >= 1 && report.applications <= report.conversion_denominator);
    console.log(
      JSON.stringify({
        visit_id: input.visit_id,
        status: visit.status,
        source: analysis.source,
        evidence_turn: quote.turn_id,
        question_turn: answer.evidence[0].turn_id,
        seller_matches: matches.length,
        report_matches: listed.length,
        applications: report.applications,
        denominator: report.conversion_denominator,
      }),
    );
  } finally {
    globalThis.fetch = transport;
  }
}

if (process.argv.includes('--help')) console.log(usage + '\nДля повтора передайте тот же SKYNET_VISIT_ID.');
else
  run().catch((error) => {
    console.error([error.code, error.message].filter(Boolean).join(' '));
    process.exitCode = 1;
  });
