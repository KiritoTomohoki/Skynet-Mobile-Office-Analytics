// The public example uses fictional visits with conditions quoted from the case's public catalog.
const tariffs = {
  'Кантри': {
    source: 'https://skynet.ru/internet-v-chastnyj-dom/tarif-internet-country/',
    subscription: { 30: 2800, 90: 4800, 180: 9000, 365: 16800 },
    equivalent: { 90: 1600, 180: 1500, 365: 1400 },
  },
  'Кантри Pro': {
    source: 'https://skynet.ru/internet-v-chastnyj-dom/tarif-internet-country-pro/',
    subscription: { 30: 3800, 90: 6300, 180: 12000, 365: 22800 },
    equivalent: { 90: 2100, 180: 2000, 365: 1900 },
  },
};
const catalogVersion = 'skynet-private-house-2026-11-29';
const viewedOn = '2026-11-29';
const connectionSource = 'https://skynet.ru/internet-v-chastnyj-dom/';
const scopeNote = 'Учебная точка. Доступность по конкретному адресу требует проверки.';
const tariffPattern = /Кантри(?:\s+Pro)?/iu;
const pricePattern = /\d{1,3}(?:[ \u00a0\u202f]\d{3})+\s*₽|\d+\s*₽/gu;
const termPattern = /(?:на|за|от)\s+(30|90|180|365)\s+(?:дней|дня|день)/iu;
const equivalentPeriod = /(?:в пересч[её]те|в среднем|из расч[её]та)\s+(?:на|за)\s+30\s+(?:дней|дня|суток)/giu;
const reasons = [
  ['price', 'Цена', /дорог|бюджет|цен[ауые]|стоимост|плат[аиеёж]/iu],
  ['seasonality', 'Сезонность', /зим|сезон|замороз|консерваци/iu],
  ['equipment', 'Оборудование', /оборудован|роутер|маршрутизатор|терминал/iu],
  ['coverage', 'Доступность по адресу', /адрес|покрыти|техвозможност|доступност/iu],
  ['timing', 'Сроки подключения', /срок|когда подключ|срочно|поздно/iu],
  ['terms', 'Условия', /договор|услови|акци|предоплат|скидк/iu],
];
const topics = [...reasons, ['speed', 'Скорость', /скорост|мбит|гигабит/iu]];
const question = /\?|^(?:сколько|когда|какие|какой|можно ли|могу ли|подойдёт ли)\s/iu;
const refused = /не (?:буду оформлять|оставлю заявку|оформлю заявку|подходит)|откажусь|отказываюсь/iu;
const pondering = /подумаю|подумаем|сравню|возьму паузу|дождусь ответа|вернусь после/iu;
const application = /оформите заявку|оформляйте заявку|давайте оформим заявку|оставлю заявку/iu;
const idPattern = /^[\da-f]{8}-[\da-f]{4}-[\da-f]{4}-[\da-f]{4}-[\da-f]{12}$/i;
const labelPattern = /^[A-Za-z0-9_.-]{1,80}$/;
const roles = new Set(['seller', 'customer', 'unknown']);
const metadataFields = ['visit_id', 'seller_id', 'point_id', 'trip_id', 'shift_date', 'captured_at', 'timezone', 'region'];
const visitFields = [...metadataFields, 'raw_transcript', 'transcript'];
const turnFields = ['turn_id', 'role', 'text', 'start_ms', 'end_ms'];
const record = value => value && typeof value === 'object' && !Array.isArray(value);
const validFields = (value, fields) => record(value) && Object.keys(value).every(key => fields.includes(key));
const validLabel = value => typeof value === 'string' && labelPattern.test(value);

export function normalizeShift(input) {
  const bad = (message) => { throw new Error(message); };
  if (!record(input) || Object.keys(input).length !== 1)
    bad('Файл должен содержать visits или segments.');
  let { visits, segments } = input;
  if (segments !== undefined) {
    if (!Array.isArray(segments) || !segments.length)
      bad('В segments нужны границы визитов и размеченные реплики.');
    visits = [];
    for (const segment of segments) {
      if (Object.keys(segment ?? {}).length === 1 && validFields(segment?.visit, metadataFields))
        visits.push({ ...segment.visit, transcript: [] });
      else if (segment?.turn && Object.keys(segment).length === 1 && visits.length)
        visits.at(-1).transcript.push(segment.turn);
      else bad('Каждый визит в segments должен начинаться с объекта visit, после которого идут turn.');
    }
  }
  if (!Array.isArray(visits) || !visits.length) bad('В файле должен быть хотя бы один визит.');
  for (const visit of visits) {
    if (!validFields(visit, visitFields) || typeof visit.visit_id !== 'string' || !idPattern.test(visit.visit_id)
      || !['seller_id', 'point_id', 'trip_id'].every(k => validLabel(visit[k]))
      || (visit.region != null && !validLabel(visit.region)) || !validateShiftDate(visit)
      || (visit.raw_transcript != null && (typeof visit.raw_transcript !== 'string' || visit.raw_transcript.length > 300000)))
      bad('Укажите корректный UUID, дату смены, часовой пояс и идентификаторы продавца, точки и выезда.');
    if (!Array.isArray(visit.transcript) || visit.transcript.length < 1 || visit.transcript.length > 1500)
      bad('В каждом визите должно быть от 1 до 1 500 размеченных реплик.');
    const seen = new Set();
    for (const turn of visit.transcript) {
      if (!validFields(turn, turnFields) || !validLabel(turn.turn_id) || seen.has(turn.turn_id) || !roles.has(turn.role)
        || typeof turn.text !== 'string' || !turn.text.trim() || turn.text.length > 6000 || !validTurnTimes(turn))
        bad('У каждой реплики нужны уникальный turn_id, роль seller/customer/unknown и текст.');
      seen.add(turn.turn_id);
    }
  }
  return visits.map(visit => ({ ...visit, visit_id: visit.visit_id.toLowerCase(), region: visit.region ?? null }));
}

function validTurnTimes({start_ms, end_ms}) {
  return (start_ms == null && end_ms == null)
    || (Number.isSafeInteger(start_ms) && start_ms >= 0 && Number.isSafeInteger(end_ms) && end_ms >= start_ms);
}

function validateShiftDate(visit) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(visit.shift_date) || typeof visit.timezone !== 'string'
    || typeof visit.captured_at !== 'string' || !/(?:Z|[+-]\d{2}:\d{2})$/i.test(visit.captured_at) || !Number.isFinite(Date.parse(visit.captured_at))) return false;
  try {
    const date = new Intl.DateTimeFormat('sv-SE', {timeZone: visit.timezone, year: 'numeric', month: '2-digit', day: '2-digit'});
    return date.format(new Date(visit.captured_at)) === visit.shift_date;
  } catch {
    return false;
  }
}

function priceChecks(visit) {
  const checks = [];
  let tariff = null;
  let term = null;
  for (const turn of visit.transcript) {
    if (turn.role !== 'seller') continue;
    for (const sentence of turn.text.split(/[.;!?]\s+|,\s+/u)) {
      const mentioned = sentence.match(tariffPattern)?.[0];
      if (mentioned) {
        const name = /pro$/i.test(mentioned) ? 'Кантри Pro' : 'Кантри';
        if (name !== tariff) term = null;
        tariff = name;
      }
      const termInClause = Number(sentence.replace(equivalentPeriod, '').match(termPattern)?.[1]);
      if (termInClause) term = termInClause;
      if (!tariff) continue;
      const amounts = [...sentence.matchAll(pricePattern)];
      if (amounts.length !== 1) continue;
      const amount = Number(amounts[0][0].replace(/\D/g, ''));
      let charge = 'subscription';
      if (/подключени[еяю]|монтаж/iu.test(sentence)) charge = 'install';
      else if (/в среднем|в пересч[её]те|в месяц|за месяц/iu.test(sentence) && term !== 30) charge = 'monthly_equivalent';
      const amountContext = charge === 'install' ? sentence.replace(/от\s+(?:90|180|365)\s+дней/giu, '') : sentence;
      const tentative = /возможно|около|примерно|вместе с (?:монтажом|подключением)|не стоит/iu.test(sentence)
        || /(?:^|\s)от\s+(?=\d)/iu.test(amountContext);
      const known = visit.region === 'snt-leningrad' && visit.shift_date === viewedOn && !tentative;
      let expected = null;
      if (known && term) {
        if (charge === 'install') expected = term === 30 ? 3000 : 1000;
        else if (charge === 'monthly_equivalent') expected = tariffs[tariff].equivalent[term] ?? null;
        else expected = tariffs[tariff].subscription[term] ?? null;
      }
      const check = {
        status: expected == null ? 'insufficient_data' : expected === amount ? 'confirmed' : 'mismatch',
        turn_id: turn.turn_id, quote: turn.text, region: visit.region ?? null, tariff,
        source: charge === 'install' ? connectionSource : tariffs[tariff].source,
        catalog_version: catalogVersion, viewed_on: viewedOn,
        payment_type: charge === 'install' || (charge === 'subscription' && term > 30) ? 'one_time' : 'monthly',
        stated_rub: amount, expected_rub: expected, term_days: term, charge, condition: scopeNote,
      };
      if (check.status === 'confirmed' && /поправлюсь|исправлюсь|уточню цену/iu.test(turn.text)) {
        const previous = checks.findLast(item => item.status === 'mismatch' && item.tariff === tariff
          && item.charge === charge && item.term_days === term);
        if (previous) previous.status = 'corrected';
      }
      checks.push(check);
    }
  }
  return checks;
}

function outcomeAndReason(transcript) {
  for (const turn of [...transcript].reverse()) {
    if (turn.role !== 'customer') continue;
    if (refused.test(turn.text)) return { outcome: 'refused', turn };
    if (application.test(turn.text)) return { outcome: 'application', turn };
    if (pondering.test(turn.text)) return { outcome: 'no_application', turn };
  }
  return { outcome: 'unknown', turn: null };
}

function remark(text, turn) {
  return {text, turn_id: turn.turn_id, quote: turn.text};
}

function checklist(id, label, metBy, explicitMiss = null) {
  const turn = metBy || explicitMiss;
  return { id, label, status: metBy ? 'met' : explicitMiss ? 'unmet' : 'unknown', evidence_turn_ids: turn ? [turn.turn_id] : [] };
}

export function caseAnalysis(visit) {
  const transcript = visit.transcript;
  const {outcome, turn: decision} = outcomeAndReason(transcript);
  const seller = transcript.filter(turn => turn.role === 'seller');
  const questions = transcript.filter(turn => turn.role === 'customer' && question.test(turn.text));
  const checks = priceChecks(visit);
  const mismatch = checks.find(check => check.status === 'mismatch');
  const needs = seller.find(turn => /для каких задач|сколько устройств|как пользуетесь/iu.test(turn.text));
  const fit = seller.find(turn => /для .*подойд|для .*обсудим|учитывая ваши/iu.test(turn.text) && tariffPattern.test(turn.text));
  const equipment = seller.find(turn => /свой роутер|ваш роутер|оборудован|роутер по/iu.test(turn.text)
    && /проверим|подходит|можно использовать|разово|руб|₽/iu.test(turn.text));
  const next = seller.find(turn => /запишу заявку|оставим заявку|оставим контакт|согласуем дату/iu.test(turn.text));
  const answer = seller.find(turn => /проверим.*роутер|роутер.*проверим|сезонные условия нужно проверить/iu.test(turn.text));
  const items = [
    checklist('needs', 'Выявил потребность', needs),
    checklist('fit', 'Предложил подходящий тариф', fit),
    checklist('pricing', 'Разъяснил платежи и оборудование', mismatch ? null : equipment, mismatch),
    checklist('answered', 'Отреагировал на вопрос клиента', questions.length ? answer : null),
    checklist('next_step', 'Предложил следующий шаг', next),
  ];
  const completed = items.filter(item => item.status === 'met').length;
  const observed = items.filter(item => item.status !== 'unknown').length;
  const objections = decision && outcome === 'refused' && reasons.some(([, , pattern]) => pattern.test(decision.text))
    ? [{text: decision.text, evidence_turn_ids: [decision.turn_id]}] : [];
  const method = fit || needs || next;
  const seasonal = questions.find(turn => reasons[1][2].test(turn.text));
  let coaching = null;
  if (mismatch) coaching = remark('Назовите срок и полный платёж по тарифу отдельно от подключения и оборудования.',
    transcript.find(turn => turn.turn_id === mismatch.turn_id));
  else if (seasonal) coaching = remark('Уточните сезонные условия по адресу и договоритесь, когда сообщите о них клиенту.', seasonal);
  else if (questions.length && !answer) coaching = remark('Дайте ответ на вопрос клиента и объясните, какие условия ещё предстоит проверить.', questions[0]);
  return {
    visit_id: visit.visit_id, status: 'ready', source: 'local_baseline', transcript, outcome, objections,
    evidence_turn_ids: [...new Set([
      ...items.flatMap(item => item.evidence_turn_ids), ...checks.map(check => check.turn_id),
      ...(decision ? [decision.turn_id] : []), ...(coaching ? [coaching.turn_id] : []),
    ])], price_checks: checks,
    strengths: method ? [remark(fit ? 'Связал предложение с задачами клиента.' : needs ? 'Уточнил, как семья пользуется интернетом.' : 'Предложил конкретный следующий шаг.', method)] : [],
    coaching, rubric: {score: observed ? completed / observed : null, completed, observed, items},
    unknown_fields: [
      'address_eligibility',
      ...(outcome === 'unknown' ? ['outcome'] : []),
      ...(outcome === 'refused' && !objections.length ? ['refusal_reason'] : []),
      ...(checks.some(check => check.status === 'insufficient_data') ? ['price_checks'] : []),
      ...(!observed ? ['rubric.score'] : []),
    ],
  };
}

const quoteGap = 'В этом визите недостаточно данных для ответа.';
const outsideVisit = /(?:друг|предыдущ|остальн|соседн|прошл)[а-яё]*\s+(?:визит|консультац|разговор|продавц|продавец|клиент)[а-яё]*|по всем визитам|за всю смену|на других точках/iu;
const followThrough = /(?:заявк|запрос)[а-яё]* на проверку технической возможности|с вами свяж[а-яё]*|свяж[а-яё]* с вами|ожидайте звонка|оставим контакт|проверим (?:ваш(?:у)? )?(?:адрес|участ|техническую возможность)/iu;
const proposedAction = /(?<![а-яё])(?:могу|можем|предлагаю|давайте|готов)(?![а-яё]).*?(?<![а-яё])(?:оформ|остав|пров|подключ|позвон|подбер|запиш)[а-яё]*|оформлю заявку|позвоню|проверю адрес/iu;
const equipmentPrice = /(?:(?:роутер|маршрутизатор|терминал|оборудован)[а-яё]*\s+(?:стоит|обойд[её]тся|по|за|[-—:])|(?:стоимость|цена|аренда|выкуп)\s+(?:роутер|маршрутизатор|терминал|оборудован)[а-яё]*\s*[-—:]?)\s+\d+(?:[\s,.]\d+)*\s*(?:тыс[а-яё]*\.?\s*)?(?:₽|руб)/iu;
const priceAmount = new Intl.NumberFormat('ru-RU');
const rubles = value => `${priceAmount.format(value)} ₽`;
const priceKey = check => JSON.stringify([check.region, check.tariff, check.payment_type, check.charge, check.term_days]);

function visitPriceAnswer(analysis, query, answer) {
  const install = /подключени|монтаж/iu.test(query);
  const total = /всего|итого|общ[а-яё]+ сумм/iu.test(query);
  const monthly = /(?:в|за) месяц(?![а-яё])|ежемесяч|помесяч|абонентск|в среднем|в пересч[её]те/iu.test(query);
  const oneTime = /разов|предоплат|полн[а-яё]+ плат[её]ж/iu.test(query) || (install && !total);
  const names = new Set([...query.matchAll(/кантри(?:\s+(?:pro|про))?|дом\s*\d+/giu)]
    .map(([value]) => /^дом/iu.test(value) ? `Дом ${value.match(/\d+/u)[0]}` : /(?:pro|про)$/iu.test(value) ? 'Кантри Pro' : 'Кантри'));
  const unsupportedName = /кантри\s*[»"]?\s*(?:1200|1450|1600|2024|[-–]\s*(?:bci|фартел|восток))(?!\d)|промо\s+кантри/iu;
  if (unsupportedName.test(query) || (!names.size && /тариф[а-яё]*\s*[«"]/iu.test(query))) return answer(quoteGap, []);
  const terms = new Set([...query.matchAll(/(\d+)\s*(день|дня|дней|суток|месяц[а-яё]*)/giu)].map(([, value, unit]) => {
    const number = Number(value);
    return /месяц/iu.test(unit) ? (number === 12 ? 365 : number * 30) : number;
  }));
  if (/(?:за|на) год(?![а-яё])/iu.test(query)) terms.add(365);
  if (/полгода/iu.test(query)) terms.add(180);
  if (/квартал/iu.test(query)) terms.add(90);
  if (/помесячно|месячн[а-яё]+ (?:тариф|оплат)/iu.test(query)) terms.add(30);
  const region = /выборг/iu.test(query) ? 'snt-vyborg' : /ленинградск/iu.test(query) ? 'snt-leningrad' : null;
  const checks = analysis.price_checks.filter(check =>
    ((!monthly && !oneTime) || (monthly && oneTime) || check.payment_type === (monthly ? 'monthly' : 'one_time'))
    && (!names.size || names.has(check.tariff))
    && (!terms.size || terms.has(check.term_days))
    && (!region || region === check.region)
    && (!install || total || !check.charge || check.charge === 'install')
    && (install || !(names.size || terms.size || /тариф/iu.test(query)) || !['install', 'equipment'].includes(check.charge)));
  const verified = checks.filter(check => check.status !== 'insufficient_data');
  if (!verified.length) return answer('Цена для этих условий в данном визите не подтверждена.', checks, true);
  let selected = verified;
  if (/неверн|ошиб|расхожд|неправильн|неточн|исправ/iu.test(query)) {
    selected = verified.filter(check => ['mismatch', 'corrected'].includes(check.status));
    if (!selected.length) return checks.length === verified.length
      ? answer('Расхождений по проверенным суммам не обнаружено.', verified)
      : answer('Часть названных сумм не удалось проверить по каталогу.', checks, true);
  } else {
    selected = verified.filter(check => check.status !== 'corrected');
  }
  const summaries = new Set();
  const refs = [];
  for (const check of selected) {
    const label = ({ install: 'Подключение', monthly_equivalent: 'Эквивалент за 30 дней', subscription: 'Платёж за тариф', equipment: 'Оборудование' })[check.charge]
      ?? (check.payment_type === 'monthly' ? 'Ежемесячный платёж' : 'Разовый платёж');
    const name = check.tariff ? ` «${check.tariff}»` : '';
    const term = check.term_days ? ` при сроке ${check.term_days} дней` : '';
    const basis = check.charge ? ' по опубликованным условиям SkyNet' : ' по прайсу';
    let summary = `${label}${name}${term}${basis} составляет ${rubles(check.expected_rub)}.`;
    refs.push(check);
    if (check.condition) summary += ` ${check.condition}`;
    if (['mismatch', 'corrected'].includes(check.status)) summary += ` В реплике продавец назвал ${rubles(check.stated_rub)}.`;
    if (check.status === 'corrected') {
      const later = checks.slice(checks.indexOf(check) + 1).find(item => item.status === 'confirmed' && priceKey(item) === priceKey(check));
      if (later) {
        summary += ' Продавец исправил цену позже в этом визите.';
        refs.push(later);
      }
    }
    summaries.add(summary);
  }
  if (total && refs.length) summaries.add('Полная сумма зависит от набора услуг и условий подключения по адресу.');
  return answer([...summaries].join(' '), refs);
}

export function answerVisitQuestion(analysis, questionText) {
  const query = questionText.toLowerCase();
  const { transcript } = analysis;
  const byId = new Map(transcript.map(turn => [turn.turn_id, turn]));
  const sellers = transcript.filter(turn => turn.role === 'seller');
  const customers = transcript.filter(turn => turn.role === 'customer');
  const answer = (text, refs, insufficient = false) => {
    const evidence = [...new Set(refs.map(ref => ref.turn_id))]
      .filter(id => byId.has(id)).map(id => ({turn_id:id, quote:byId.get(id).text}));
    return evidence.length ? {answer:text, evidence, insufficient_data:insufficient}
      : {answer:quoteGap, evidence:[], insufficient_data:true};
  };
  const fromRubric = item => (item?.evidence_turn_ids ?? []).map(id => byId.get(id)).filter(Boolean);

  if (outsideVisit.test(query) || /серийн|заводск[а-яё]* номер|imei|mac[- ]адрес|артикул/iu.test(query)) return answer(quoteGap, []);
  if (/следующ[а-яё]+ шаг|что дальше|что предложил[а-яё]* (?:сделать|дальше)|что делать после/iu.test(query)) {
    const step = sellers.findLast(turn => followThrough.test(turn.text)) ?? sellers.findLast(turn => proposedAction.test(turn.text));
    return answer('Продавец описал следующий шаг в этой реплике.', step ? [step] : []);
  }
  if (/рекомендац|улучш|совет|сильн|что получилось хорошо|удалос/iu.test(query)) {
    const item = /сильн|хорошо|удалос/iu.test(query) ? analysis.strengths[0] : analysis.coaching;
    return item ? answer(item.text, [item]) : answer(quoteGap, []);
  }
  if (/возраж|сомнен/iu.test(query)) {
    return answer('В этих репликах клиент высказал возражения или сомнения.', analysis.objections.flatMap(fromRubric));
  }
  if (/отказ|заявк|исход|согласил|отложил|закончил|завершил/iu.test(query)) {
    const decision = outcomeAndReason(transcript);
    if (!decision.turn) return answer(quoteGap, []);
    if (/почему|причин|из-за чего/iu.test(query)) {
      const reason = /потому что|из-за|так как|дорого|не по бюджету/iu.test(decision.turn.text);
      if (decision.outcome === 'refused' && reason) return answer('Клиент назвал причину отказа в этой реплике.', [decision.turn]);
      if (decision.outcome === 'no_application' && reason) return answer('Клиент объяснил, почему отложил решение, в этой реплике.', [decision.turn]);
      return answer('Причина решения клиента в этой реплике не установлена.', [decision.turn], true);
    }
    return answer({ application:'Клиент явно согласился на оформление заявки.', refused:'Клиент явно отказался от подключения или заявки.',
      no_application:'Клиент сообщил, что отложил решение.' }[decision.outcome], [decision.turn]);
  }
  if (reasons[1][2].test(query)) {
    return answer('Сезонные условия требуют проверки по адресу. В визите об этом говорили в этих репликах.',
      transcript.filter(turn => turn.role !== 'unknown' && reasons[1][2].test(turn.text)), true);
  }
  if (reasons[2][2].test(query)) {
    if (/модел/iu.test(query)) return answer(quoteGap, []);
    const equipment = sellers.filter(turn => reasons[2][2].test(turn.text) && !turn.text.includes('?'));
    if (/цен|стоимост|стоит|сколько|плат/iu.test(query)) {
      return answer('Продавец назвал стоимость оборудования в этой реплике.',
        equipment.filter(turn => equipmentPrice.test(turn.text)));
    }
    return answer('В этих репликах продавец обсудил условия использования оборудования.',
      equipment.filter(turn => equipmentPrice.test(turn.text)
        || /входит|включ[её]н|провер|свой|своим|подойд|подходит|использу|нуж|аренд|выкуп|привез[её]м/iu.test(turn.text)));
  }
  if (/цен|стоимост|стои[лт]|плат|тариф|(?:сколько.+(?:подключени|монтаж|кантри|дом\s*\d+))/iu.test(query)) return visitPriceAnswer(analysis, query, answer);
  if (/потребност|что (?:нужно|хотел[а-яё]*) клиент/iu.test(query)) {
    return answer('Клиент описал потребность в этих репликах.', customers.filter(turn => /нуж|хоч|важн|для работы|для уч[её]бы/iu.test(turn.text)));
  }
  if (/оценк|балл|чек-лист/iu.test(query) && analysis.rubric.observed) {
    return answer(`Продавец выполнил ${analysis.rubric.completed} из ${analysis.rubric.observed} наблюдаемых пунктов.`,
      analysis.rubric.items.filter(item => ['met','unmet'].includes(item.status)).flatMap(fromRubric));
  }
  return answer(quoteGap, []);
}

function addTopic(groups, definitions, reference, turn) {
  for (const [kind, label] of definitions) {
    if (!groups.has(kind)) groups.set(kind, {kind, label, visits: new Map()});
    const {visits} = groups.get(kind);
    if (!visits.has(reference.visit_id)) visits.set(reference.visit_id, {...reference, turn_id: turn.turn_id, quote: turn.text});
  }
}

function finishTopics(groups) {
  return [...groups.values()].map(({kind, label, visits}) => ({kind, label, visit_count: visits.size, examples: [...visits.values()]}))
    .sort((a, b) => b.visit_count - a.visit_count || a.kind.localeCompare(b.kind));
}

export function caseReport(visits, analyses, filters, getReview) {
  const refusalReasons = new Map();
  const frequentQuestions = new Map();
  const prices = new Map();
  let coaching = null;
  const strengths = [];
  const summaries = visits.map(({error, source_kind, ...row}) => {
    const analysis = analyses.get(row.visit_id);
    if (analysis) {
      const reference = {visit_id: row.visit_id, seller_id: row.seller_id, point_id: row.point_id};
      strengths.push(...analysis.strengths.map(item => ({...reference, ...item})));
      if (!coaching && analysis.coaching) coaching = {...reference, ...analysis.coaching};
      for (const turn of analysis.transcript) {
        if (turn.role !== 'customer' || !question.test(turn.text)) continue;
        const matched = topics.filter(([, , pattern]) => pattern.test(turn.text));
        addTopic(frequentQuestions, matched.length ? matched : [['other', 'Другие вопросы']], reference, turn);
      }
      for (const objection of analysis.objections) {
        const turn = analysis.transcript.find(item => item.turn_id === objection.evidence_turn_ids[0]);
        addTopic(refusalReasons, reasons.filter(([, , pattern]) => pattern.test(turn.text)), reference, turn);
      }
      for (const check of analysis.price_checks) {
        if (check.status === 'insufficient_data') continue;
        const key = JSON.stringify([row.seller_id, check.region, check.tariff, check.payment_type]);
        if (!prices.has(key)) prices.set(key, {seller_id: row.seller_id, region: check.region, tariff: check.tariff,
          payment_type: check.payment_type, applicable: new Set(), mismatches: new Map()});
        const record = prices.get(key);
        record.applicable.add(row.visit_id);
        if (check.status === 'mismatch' && !record.mismatches.has(row.visit_id)) {
          record.mismatches.set(row.visit_id, {...reference, price_check: check, review: getReview(row.visit_id, check.turn_id)});
        }
      }
    }
    return {...row, outcome: analysis?.outcome ?? null};
  });
  const pricePatterns = [...prices.values()].filter(group => group.mismatches.size)
    .map(({applicable, mismatches, ...rest}) => ({...rest, applicable_visits: applicable.size,
      mismatched_visits: mismatches.size, examples: [...mismatches.values()]}))
    .sort((a, b) => b.mismatched_visits - a.mismatched_visits);
  if (pricePatterns[0]?.mismatched_visits >= 2) {
    const {price_check, review, ...reference} = pricePatterns[0].examples[0];
    coaching = {...reference, turn_id: price_check.turn_id, quote: price_check.quote,
      text: 'На инструктаже проговорите полный платёж за выбранный срок. Показывайте подключение и оборудование отдельными строками.'};
  }
  const applications = summaries.filter(visit => visit.outcome === 'application').length;
  const known = summaries.filter(visit => visit.outcome && visit.outcome !== 'unknown').length;
  return {
    date_from: filters.date_from, date_to: filters.date_to, visits: summaries,
    pending: summaries.filter(visit => !['ready', 'failed'].includes(visit.status)).length,
    failed: summaries.filter(visit => visit.status === 'failed').length,
    applications, conversion_denominator: known, conversion_rate: known ? applications / known : null,
    strengths: strengths.slice(0, 3), coaching, price_patterns: pricePatterns, late_visit_ids: [],
    refusal_reasons: finishTopics(refusalReasons), frequent_questions: finishTopics(frequentQuestions),
  };
}
