import {
  esc,
  formatDate,
  formatTime,
  icon,
  outcomeLabel,
  pointLabel,
  priceLabel,
  priceSource,
  regionLabel,
  sellerLabel,
  statusLabel,
} from './ui.js';

const periods = new Map([
  [1, 'День'],
  [7, 'Неделя'],
  [14, 'Выезд · 14 дней'],
]);
const verdicts = { confirmed: 'Подтверждено', dismissed: 'Снято', needs_follow_up: 'Требует уточнения' };
const payments = { monthly: 'В месяц', one_time: 'Разово' };
const remembered = new WeakMap();
const shownNotices = new Set();
const percent = new Intl.NumberFormat('ru', { style: 'percent', maximumFractionDigits: 1 });
const currency = new Intl.NumberFormat('ru', { style: 'currency', currency: 'RUB', maximumFractionDigits: 2 });

function firstDate(last, days) {
  const utc = new Date(last + 'T12:00:00Z');
  utc.setUTCDate(utc.getUTCDate() - days + 1);
  return utc.toISOString().slice(0, 10);
}

function options(ids, label, current) {
  return [...ids]
    .map((id) => `<option value="${esc(id)}" ${id === current ? 'selected' : ''}>${esc(label(id))}</option>`)
    .join('');
}

function quoteLink(visitId, turnId) {
  return `<button class="report-link" type="button" data-visit="${esc(visitId)}" data-turn="${esc(turnId)}">Открыть реплику ${icon('arrow', 15)}</button>`;
}

function coaching(item) {
  return `<article class="report-advice">
    <p class="report-action-text">${esc(item.text)}</p>
    <blockquote>«${esc(item.quote)}»</blockquote>
    <div class="report-reference"><small>${esc(sellerLabel(item.seller_id))} · ${esc(pointLabel(item.point_id))}</small>
      ${quoteLink(item.visit_id, item.turn_id)}</div>
  </article>`;
}

function metrics(report) {
  const { applications, conversion_denominator: known, conversion_rate: rate, visits } = report;
  return `<dl class="report-metrics">
    <div><dt>Обращения</dt><dd>${visits.length}</dd></div>
    <div><dt>Заявки на подключение</dt><dd>${applications}</dd></div>
    <div><dt>Конверсия в заявку</dt><dd>${known > 0 && rate != null ? esc(percent.format(rate)) : '—'}
      <small>${known > 0 ? `${applications} из ${known} с известным исходом` : 'Нет визитов с известным исходом'}</small></dd></div>
  </dl>`;
}

function priceExample(example) {
  const check = example.price_check;
  const review = example.review;
  const amount = (v) => (v == null ? 'Не установлена' : currency.format(v));
  const fields = [
    ['Цена в беседе', amount(check.stated_rub)],
    ['По прайсу', amount(check.expected_rub)],
    ['Регион', regionLabel(check.region)],
    ['Тариф', check.tariff || 'Не установлен'],
    ['Платёж', payments[check.payment_type] || 'Не установлен'],
    ['Условие', check.condition || 'Не указано'],
  ];
  return `<article class="report-price">
    <strong>${esc(priceLabel(check.status))}</strong>
    <blockquote>«${esc(check.quote)}»</blockquote>
    ${quoteLink(example.visit_id, check.turn_id)}
    <dl class="report-conditions">${fields.map(([key, value]) => `<div><dt>${key}</dt><dd>${esc(value)}</dd></div>`).join('')}</dl>
    <p class="source">${priceSource(check.source)}${check.viewed_on ? ' · проверено ' + esc(check.viewed_on) : ''}</p>
    <form class="report-review" data-review="${esc(example.visit_id)}" data-turn="${esc(check.turn_id)}">
      <label>Решение руководителя<select aria-label="Решение руководителя" name="decision" required><option value="">Выберите решение</option>
        ${Object.entries(verdicts)
          .map(
            ([value, label]) =>
              `<option value="${value}" ${review?.decision === value ? 'selected' : ''}>${label}</option>`,
          )
          .join('')}</select></label>
      <label>Комментарий<input name="note" value="${esc(review?.note || '')}" placeholder="Необязательно"></label>
      <button class="secondary" type="submit">Сохранить</button><small class="report-feedback" role="status">${review ? 'Сохранено' : ''}</small>
    </form></article>`;
}

function themes(title, items, empty) {
  return `<section class="report-block"><h2>${title}</h2>${items.length ? items.map((item) => `<details class="report-theme">
    <summary>${esc(item.label)} <span class="report-count">${item.visit_count}</span></summary>
    ${item.examples.map((example) => `<blockquote>«${esc(example.quote)}»</blockquote>${quoteLink(example.visit_id, example.turn_id)}`).join('')}
    </details>`).join('') : `<p class="report-sub">${empty}</p>`}</section>`;
}

function saveText(name, content, type) {
  const url = URL.createObjectURL(new Blob([content], { type }));
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function briefing(report, demo) {
  const lines = ['Памятка для мобильного офиса', `Период ${report.date_from} — ${report.date_to}`];
  if (demo) lines.push('Учебные консультации и вымышленные профили.');
  lines.push(`Заявки: ${report.applications} из ${report.conversion_denominator} визитов с известным исходом.`);
  for (const [title, items] of [['Причины отказов', report.refusal_reasons], ['Частые вопросы', report.frequent_questions]]) {
    if (!items?.length) continue;
    lines.push('', title);
    for (const item of items) {
      lines.push(`${item.label} — ${item.visit_count} визитов.`);
      const example = item.examples[0];
      if (example) lines.push(`«${example.quote}» (${example.visit_id}, ${example.turn_id})`);
    }
  }
  if (report.coaching) lines.push('', 'Рекомендация на следующую смену', report.coaching.text);
  return lines.join('\n') + '\n';
}

function patterns(items, ready) {
  const repeated = items.filter((item) => item.mismatched_visits > 1);
  return `<section class="report-block"><h2>Проверка цен</h2>
    <p class="report-summary">${repeated.length ? `Повторяющиеся расхождения · ${repeated.length}` : ready ? 'Повторяющихся расхождений не найдено.' : 'Для проверки нужны готовые разборы.'}</p>
    ${items
      .map(
        (
          item,
        ) => `<section class="report-pattern"><h3>${esc(sellerLabel(item.seller_id))} · ${esc(item.tariff || 'Тариф не установлен')}</h3>
      <p class="report-sub">${item.mismatched_visits} из ${item.applicable_visits} применимых визитов с расхождением</p>
      ${item.examples.map(priceExample).join('')}</section>`,
      )
      .join('')}
  </section>`;
}

function dialogues(visits, lateIds) {
  const late = new Set(lateIds);
  const sorted = [...visits].sort((a, b) => Date.parse(b.captured_at) - Date.parse(a.captured_at));
  return `<section class="report-block report-dialogues"><h2>Диалоги периода <span class="report-count">${visits.length}</span></h2>
    <table><thead><tr><th scope="col">Визит</th><th scope="col">Продавец и точка</th><th scope="col">Исход</th><th scope="col">Обработка</th></tr></thead>
    <tbody>${sorted
      .map(
        (v) => `<tr><th scope="row"><button type="button" class="report-link" data-visit="${esc(v.visit_id)}">
        ${esc(formatTime(v.captured_at, v.timezone))} ${icon('arrow', 15)}</button>
        <small>${esc(formatDate(v.shift_date))}</small></th><td>${esc(sellerLabel(v.seller_id))}<small>${esc(pointLabel(v.point_id))}</small></td>
      <td>${esc(v.outcome ? outcomeLabel(v.outcome) : 'Пока неизвестен')}</td><td>${esc(statusLabel(v.status))}
      ${late.has(v.visit_id) ? '<small>Получен позже смены</small>' : ''}</td></tr>`,
      )
      .join('')}</tbody></table>
  </section>`;
}

function dailyNotice(report, key) {
  if (shownNotices.has(key)) return '';
  try {
    if (localStorage.getItem(key)) return '';
    localStorage.setItem(key, '1');
  } catch {
    /* Memory still deduplicates notices when browser storage is disabled. */
  }
  shownNotices.add(key);
  return `<div class="report-notice" role="status"><span>Дневная сводка за ${esc(formatDate(report.date_to))} готова.</span>
    <button type="button" class="report-link" data-dismiss>Закрыть</button></div>`;
}

function snapshot(report) {
  if (!report.visits.length)
    return `<section class="report-block"><h2>За этот период визитов нет</h2>
    <p class="report-sub">Выберите другую дату или измените фильтры.</p></section>`;
  const waiting = [];
  if (report.pending) waiting.push('Ещё обрабатывается: ' + report.pending);
  if (report.failed) waiting.push('Ошибок обработки: ' + report.failed);
  return `${metrics(report)}
    ${waiting.length ? `<p class="report-partial" role="status">${waiting.join(' · ')}</p>` : ''}
    <div class="report-advice-grid">
      ${themes('Причины отказов', report.refusal_reasons ?? [], 'В этом периоде подтверждённых причин пока нет.')}
      ${themes('Частые вопросы', report.frequent_questions ?? [], 'В готовых расшифровках пока нет распознанных вопросов.')}
    </div>
    <div class="report-advice-grid">
      <section class="report-block"><h2>Рекомендация на завтра</h2>${report.coaching ? coaching(report.coaching) : '<p class="report-sub">Подтверждённой рекомендации пока нет.</p>'}</section>
      <section class="report-block"><h2>Удачная практика</h2>${report.strengths.length ? report.strengths.map(coaching).join('') : '<p class="report-sub">В разборах пока нет примеров.</p>'}</section>
    </div>
    <div class="report-review-grid${report.price_patterns.length ? ' has-patterns' : ''}">
      ${patterns(
        report.price_patterns,
        report.visits.some((v) => v.status === 'ready'),
      )}
      ${dialogues(report.visits, report.late_visit_ids)}
    </div>`;
}

// The active filters survive a visit drill-down for the lifetime of this authenticated client.
export function mountReport(root, { client, openVisit, date }) {
  const today = date || new Intl.DateTimeFormat('sv-SE').format(new Date());
  const state = remembered.get(client) || { days: 1, end: today, seller_id: '', point_id: '', trip_id: '' };
  remembered.set(client, state);
  let request = 0;
  let disposed = false;
  let report;
  let refreshTimer;
  const fields = { seller_id: sellerLabel, point_id: pointLabel, trip_id: (id) => id };
  root.innerHTML = `<div class="report-view">
    <div class="report-heading"><div><h1>Отчёт руководителя</h1><p class="report-sub" data-range></p></div>
      <div class="report-actions"><button class="secondary" data-brief type="button" disabled>Скачать памятку</button>
      <button class="secondary report-refresh" data-refresh type="button" aria-label="Обновить отчёт">${icon('sync', 17)}<span>Обновить</span></button></div></div>
    <details class="report-block report-import"><summary>Загрузить расшифровки смены</summary>
      ${client.mode === 'api' ? '<p class="source">Для проверки разбора скачайте учебный визит с размеченными ролями и загрузите этот файл.</p>' : ''}
      <form data-import><label>Файл смены (.json)<input name="shift" type="file" accept=".json,application/json" required></label>
      <button class="primary" type="submit">Загрузить</button>
      <button class="text-btn" type="button" data-sample>${client.mode === 'mock' ? 'Скачать пример JSON' : 'Скачать учебный визит'}</button>
      <p class="source" role="status" data-import-feedback></p></form></details>
    <div class="report-controls">
      <div class="report-periods" role="group" aria-label="Период отчёта">${[...periods].map(([days, name]) => `<button type="button" data-days="${days}">${name}</button>`).join('')}</div>
      <label><span data-date-label>Дата</span><input type="date" name="end" required value="${esc(state.end)}"></label>
      <label>Продавец<select aria-label="Продавец" name="seller_id"><option value="">Все продавцы</option></select></label>
      <label>Точка<select aria-label="Точка" name="point_id"><option value="">Все точки</option></select></label>
      <label data-trip hidden>Выезд<select aria-label="Выезд" name="trip_id"><option value="">Все выезды</option></select></label>
    </div>
    <div data-notice></div><div class="report-content" data-content></div>
  </div>`;
  const content = root.querySelector('[data-content]');
  const notice = root.querySelector('[data-notice]');
  const choices = {};
  for (const field of Object.keys(fields)) choices[field] = new Set(state[field] ? [state[field]] : []);
  const controls = root.querySelector('.report-controls');
  const brief = root.querySelector('[data-brief]');
  const importFeedback = root.querySelector('[data-import-feedback]');

  function datesAndControls() {
    const start = firstDate(state.end, state.days);
    const text = start === state.end ? formatDate(state.end) : `${formatDate(start)} — ${formatDate(state.end)}`;
    root.querySelector('[data-range]').textContent = text;
    controls.querySelector('[data-date-label]').textContent = state.days === 1 ? 'Дата' : 'По дату включительно';
    controls.querySelector('[data-trip]').hidden = state.days !== 14;
    for (const b of controls.querySelectorAll('[data-days]'))
      b.setAttribute('aria-pressed', String(Number(b.dataset.days) === state.days));
    return { date_from: start, date_to: state.end };
  }

  function fillChoices(visits) {
    for (const [field, label] of Object.entries(fields)) {
      for (const visit of visits) choices[field].add(visit[field]);
      const select = controls.querySelector(`[name="${field}"]`);
      const all = select.options[0].outerHTML;
      select.innerHTML = all + options([...choices[field]].sort(), label, state[field]);
      select.value = state[field];
    }
  }

  async function load() {
    clearTimeout(refreshTimer);
    const id = ++request;
    const query = datesAndControls();
    for (const key of Object.keys(fields)) if (state[key]) query[key] = state[key];
    report = null;
    brief.disabled = true;
    notice.replaceChildren();
    content.innerHTML = '<p class="report-loading" role="status">Загружаем отчёт…</p>';
    content.setAttribute('aria-busy', 'true');
    try {
      const result = await client.getReport(query);
      if (disposed || request !== id) return;
      report = result;
      brief.disabled = !result.visits.length;
      fillChoices(result.visits);
      content.innerHTML = snapshot(result);
      const daily = state.days === 1 && state.end === today && !state.seller_id && !state.point_id;
      if (daily && result.visits.length && !result.pending && !result.failed) {
        const noticeKey = JSON.stringify([
          'skynet.daily-report',
          client.mode,
          client.baseUrl,
          client.sellerId,
          client.pointId,
          today,
        ]);
        notice.innerHTML = dailyNotice(result, noticeKey);
      }
      if (result.visits.some((visit) => ['queued', 'processing'].includes(visit.status))) {
        refreshTimer = setTimeout(load, 3000);
      }
    } catch (error) {
      if (disposed || request !== id) return;
      content.innerHTML = `<div class="report-block" role="alert"><h2>Отчёт не загрузился</h2><p>${esc(error.message)}</p>
        <button type="button" class="secondary" data-refresh>Повторить</button></div>`;
    } finally {
      if (!disposed && request === id) content.removeAttribute('aria-busy');
    }
  }

  async function onClick(event) {
    const button = event.target.closest('button');
    if (!button) return;
    if (button.hasAttribute('data-visit')) openVisit(button.dataset.visit, button.dataset.turn);
    else if (button.hasAttribute('data-brief') && report) {
      saveText(`pamyatka-${report.date_to}.txt`, briefing(report, client.mode === 'mock'), 'text/plain;charset=utf-8');
    } else if (button.hasAttribute('data-sample')) {
      const demo = client.mode === 'mock';
      button.disabled = true;
      try {
        const input = await (demo ? client.demoShiftInput() : client.guideVisitInput());
        if (!disposed) saveText(demo ? 'skynet-uchebnaya-smena.json' : 'skynet-uchebnyy-vizit.json', JSON.stringify(input, null, 2), 'application/json');
      } catch (error) {
        if (!disposed) importFeedback.textContent = error.message;
      } finally {
        button.disabled = false;
      }
    }
    else if (button.hasAttribute('data-days')) {
      const days = Number(button.dataset.days);
      if (state.days === days) return;
      state.days = days;
      if (days !== 14) state.trip_id = '';
      load();
    } else if (button.hasAttribute('data-refresh')) load();
    else if (button.hasAttribute('data-dismiss')) {
      notice.replaceChildren();
      root.querySelector('[data-refresh]').focus();
    }
  }

  function onChange({ target }) {
    if (!controls.contains(target)) return;
    if (target.name === 'end') {
      if (!target.value || !target.validity.valid) return;
      state.end = target.value;
    } else if (Object.hasOwn(fields, target.name)) state[target.name] = target.value;
    else return;
    load();
  }

  async function onSubmit(event) {
    const importForm = event.target.closest('[data-import]');
    if (importForm) {
      event.preventDefault();
      const file = importForm.elements.shift.files[0];
      const button = importForm.querySelector('button[type=submit]');
      if (!file || button.disabled) return;
      button.disabled = true;
      importFeedback.textContent = 'Загружаем смену…';
      try {
        if (file.size > 2 * 1024 * 1024) throw Error('Выберите файл размером до 2 МБ.');
        let input;
        try { input = JSON.parse(await file.text()); } catch { throw Error('В файле некорректный JSON. Скачайте пример формата.'); }
        const imported = await client.importShift(input);
        if (disposed) return;
        const date = [...(input.visits || []), ...(input.segments || []).map((segment) => segment.visit)]
          .map((visit) => visit?.shift_date).filter(Boolean).sort().at(-1);
        if (date) controls.querySelector('input[name=end]').value = state.end = date;
        importFeedback.textContent = `Добавлено визитов: ${imported.accepted}. Уже учтено: ${imported.duplicates}.`;
        importForm.reset();
        await load();
      } catch (error) {
        if (!disposed) importFeedback.textContent = error.message;
      } finally {
        button.disabled = false;
      }
      return;
    }
    const form = event.target.closest('[data-review]');
    if (!form || !report) return;
    event.preventDefault();
    if (form.querySelector('button').disabled) return;
    const feedback = form.querySelector('[role=status]');
    const current = request;
    const visit = form.dataset.review;
    const turn = form.dataset.turn;
    const body = { turn_id: turn, decision: form.elements.decision.value, note: form.elements.note.value };
    const peers = [...content.querySelectorAll('form[data-review]')].filter(
      (peer) => peer.dataset.review === visit && peer.dataset.turn === turn,
    );
    for (const peer of peers) {
      for (const control of peer.elements) control.disabled = true;
    }
    feedback.textContent = 'Сохраняем…';
    try {
      const saved = await client.putReview(visit, body);
      if (disposed || current !== request) return;
      // Reviews belong to a turn, which can support more than one price check.
      for (const peer of peers) {
        peer.elements.decision.value = saved.decision;
        peer.elements.note.value = saved.note;
        peer.querySelector('[role=status]').textContent = 'Сохранено';
      }
    } catch (error) {
      if (!disposed && current === request) feedback.textContent = 'Не удалось сохранить. ' + error.message;
    } finally {
      for (const peer of peers) {
        for (const control of peer.elements) control.disabled = false;
      }
    }
  }
  root.addEventListener('click', onClick);
  root.addEventListener('change', onChange);
  root.addEventListener('submit', onSubmit);
  load();
  return () => {
    disposed = true;
    clearTimeout(refreshTimer);
    root.removeEventListener('click', onClick);
    root.removeEventListener('change', onChange);
    root.removeEventListener('submit', onSubmit);
  };
}
