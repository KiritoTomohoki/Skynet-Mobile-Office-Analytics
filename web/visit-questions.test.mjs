import assert from 'node:assert/strict';
import { test } from 'node:test';
import { answerVisitQuestion, caseAnalysis } from './case-demo.js';

function visit(...lines) {
  return caseAnalysis({visit_id:'visit', region:'snt-leningrad', shift_date:'2026-11-29',
    transcript:lines.map(([role,text], index) => ({role,text,turn_id:`t${index + 1}`}))});
}

function checkQuotes(answer, analysis, ...ids) {
  assert.deepEqual(answer.evidence.map(item => item.turn_id), ids);
  assert.ok(answer.evidence.every(item => item.quote === analysis.transcript.find(turn => turn.turn_id === item.turn_id)?.text));
}

test('responds to outcome and next-step questions with separate original quotes', () => {
  const analysis = visit(['seller','Здравствуйте. После заявки оставим контакт для согласования даты.'],
    ['customer','Да, оформите заявку. Спасибо.']);
  const outcome = answerVisitQuestion(analysis,'Чем закончился визит?');
  assert.equal(outcome.insufficient_data,false);
  assert.match(outcome.answer,/заявки/);
  checkQuotes(outcome,analysis,'t2');
  const step = answerVisitQuestion(analysis,'Какой следующий шаг по заявке?');
  assert.equal(step.insufficient_data,false);
  checkQuotes(step,analysis,'t1');
});

test('cites explicit verification instead of interpreting a goodbye as follow-through', () => {
  const analysis = visit(['seller','Записал заявку на проверку технической возможности. Ожидайте звонка.'],
    ['seller','Всего доброго!']);
  const step = answerVisitQuestion(analysis,'Какой следующий шаг предложил продавец?');
  assert.equal(step.insufficient_data,false);
  checkQuotes(step,analysis,'t1');
  const goodbye = visit(['seller','Давайте сопоставим цены. Спасибо за обращение.']);
  const unknown = answerVisitQuestion(goodbye,'Что делать после визита?');
  assert.equal(unknown.insufficient_data,true);
  checkQuotes(unknown,goodbye);
});

test('distinguishes stated and unstated refusal reasons', () => {
  const finished = visit(['customer','Не буду оформлять заявку, потому что интернет уже есть.']);
  const reason = answerVisitQuestion(finished,'Какова причина отказа?');
  assert.equal(reason.insufficient_data,false);
  checkQuotes(reason,finished,'t1');
  const unexplained = visit(['seller','Возможно это дорого.'],['customer','Не буду оформлять заявку.']);
  const unknown = answerVisitQuestion(unexplained,'Почему клиент отказался?');
  assert.equal(unknown.insufficient_data,true);
  checkQuotes(unknown,unexplained,'t2');
});

test('price question scopes the original price checks by name, term, and payment', () => {
  const analysis = visit(['seller','Кантри на 30 дней стоит 2800 ₽.'],
    ['seller','Кантри Pro на 90 дней стоит 6300 ₽ разово.'],
    ['seller','Кантри Pro при оплате на 90 дней в среднем 2100 ₽ в месяц.'],
    ['seller','Кантри Pro на 90 дней; подключение разово 1000 ₽.']);
  for (const [query, price, refs] of [
    ['Сколько стоит тариф Кантри Pro на 3 месяца?',/6\s300 ₽/,['t2','t3']],
    ['Сколько в месяц по Кантри Pro при оплате на 90 дней?',/2\s100 ₽/,['t3']],
    ['Сколько стоит подключение на 90 дней?',/1\s000 ₽/,['t4']],
  ]) {
    const result = answerVisitQuestion(analysis,query);
    assert.equal(result.insufficient_data,false);
    assert.match(result.answer,price);
    checkQuotes(result,analysis,...refs);
  }
  for (const query of ['Сколько стоит тариф Кантри Pro на год?', 'Сколько стоит тариф «Гигабит»?',
    'Сколько стоит Кантри 1600?', 'Какая была цена в соседнем визите?']) {
    const result = answerVisitQuestion(analysis,query);
    assert.equal(result.insufficient_data,true);
    checkQuotes(result,analysis);
  }
});

test('corrections cite both the original amount and the replacement', () => {
  const analysis = visit(['seller','Кантри на 90 дней стоит 4500 ₽.'],
    ['seller','Поправлюсь: Кантри на 90 дней стоит 4800 ₽.']);
  analysis.price_checks[0].quote = 'Не совпадает с репликой';
  const correction = answerVisitQuestion(analysis,'Где продавец исправил цену?');
  assert.match(correction.answer,/исправил/);
  checkQuotes(correction,analysis,'t1','t2');
});

test('seasonal and equipment answers never infer a precise missing price or identifier', () => {
  const analysis = visit(['customer','А можно заморозить тариф зимой?'],
    ['seller','Сезонные условия нужно проверить по адресу.'],
    ['seller','Можно использовать свой роутер, если он подходит.'],
    ['seller','Роутер обсудим позже, а подключение стоит 1000 ₽.']);
  const seasonal = answerVisitQuestion(analysis,'Какие условия заморозки обсуждались?');
  assert.equal(seasonal.insufficient_data,true);
  assert.match(seasonal.answer,/проверки по адресу/);
  checkQuotes(seasonal,analysis,'t1','t2');
  const equipment = answerVisitQuestion(analysis,'Можно ли использовать свой роутер?');
  assert.equal(equipment.insufficient_data,false);
  checkQuotes(equipment,analysis,'t3');
  for (const query of ['Какой серийный номер роутера?', 'Какую модель роутера назвали?', 'Сколько стоил роутер?']) {
    const result = answerVisitQuestion(analysis,query);
    assert.equal(result.insufficient_data,true);
    checkQuotes(result,analysis);
  }
  const priced = visit(['seller','Аренда роутера стоит 150 ₽ в месяц.']);
  const result = answerVisitQuestion(priced,'Сколько стоил роутер?');
  assert.equal(result.insufficient_data,false);
  checkQuotes(result,priced,'t1');
});
