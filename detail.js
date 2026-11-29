import {badge, esc, formatDate, formatTime, icon, outcomeLabel, pointLabel, priceLabel, priceSource, regionLabel, statusLabel} from './ui.js';

const roleName = {seller:'Продавец', customer:'Клиент', unknown:'Роль неизвестна'};
const rubricName = {met:'Выполнено', unmet:'Не выполнено', unknown:'Мало данных', not_applicable:'Неприменимо'};
const money = n => n == null ? 'не указана' : n.toLocaleString('ru-RU')+' ₽';

export function mountDetail(root,{client,id,turn,queue,back,manager}) {
  let alive = true, playerUrl, poll;
  root.innerHTML = '<p role="status">Открываем визит…</p>';
  const jump = target => {
    const node = [...root.querySelectorAll('[data-turn-id]')].find(x => x.dataset.turnId === target);
    if (node) { node.closest('details').open = true; node.focus(); node.scrollIntoView({block:'center'}); }
  };
  const evidence = (ref,label='К реплике') => ref ? '<button class="text-btn" data-turn="'+esc(ref)+'">'+label+' '+icon('arrow',16)+'</button>' : '';
  const backButton = '<button class="text-btn back" id="back-detail">'+icon('back',16)+(manager?'К отчёту':'Мои визиты')+'</button>';
  function renderAnalysis(a) {
    const incomplete = !a.transcript.length || a.transcript.every(t => t.role === 'unknown') || a.unknown_fields.some(k => /transcript|asr|speaker/.test(k));
    const score = a.rubric.observed ? a.rubric.completed+' из '+a.rubric.observed : 'Недостаточно данных';
    return `<div class="detail-grid"><section class="panel"><h2>Разбор консультации</h2><p class="source">Источник · ${a.source === 'routerai'?'RouterAI':'Локальный анализ'}</p>
      <div class="metric-pair"><div><span>Исход визита</span><strong>${esc(outcomeLabel(a.outcome))}</strong></div><div><span>Пункты чек-листа</span><strong>${esc(score)}</strong></div></div>
      ${a.outcome==='refused'?'<h3>Причина отказа</h3>'+(!a.objections.length?'<p>Причина не установлена.</p>':''):''}
      ${a.objections.map(o => '<p>'+esc(o.text)+' '+o.evidence_turn_ids.map(t=>evidence(t)).join(' ')+'</p>').join('')}
      <h3>Сильная сторона</h3><p>${esc(a.strengths[0]?.text || 'Пока недостаточно сведений.')}</p>${evidence(a.strengths[0]?.turn_id)}
      <details><summary>Рекомендация продавцу</summary><p>${esc(a.coaching?.text || 'Пока недостаточно сведений.')}</p>${evidence(a.coaching?.turn_id)}</details>
      <details><summary>Чек-лист консультации</summary>${a.rubric.items.map(i=>'<p class="rule"><span>'+esc(i.label)+'</span><strong>'+esc(rubricName[i.status])+'</strong></p>').join('')}</details>
    </section><section class="panel"><h2>Проверка цен</h2>${a.price_checks.length?'':'<p>Подтверждённых сведений о цене пока нет.</p>'}
      ${a.price_checks.map(p=>`<article class="price"><h3>${esc(priceLabel(p.status))}</h3><p>${esc(p.tariff || 'Тариф неизвестен')} · ${esc(regionLabel(p.region))} · ${p.payment_type==='monthly'?'в пересчёте на месяц':p.payment_type==='one_time'?'разово':'условия неизвестны'}</p>${p.condition?`<p class="source">${esc(p.condition)}</p>`:''}<p>Названо ${money(p.stated_rub)} · по прайсу ${money(p.expected_rub)}</p><blockquote>${esc(p.quote)}</blockquote>${evidence(p.turn_id)}<p class="source">${priceSource(p.source)} ${p.viewed_on ? '· проверено ' + esc(p.viewed_on) : ''}</p></article>`).join('')}
    </section></div>
    ${manager && a.price_checks.length?`<section class="panel"><h2>Решение руководителя</h2><form id="review-form" class="inline-form"><label>Реплика<select name="turn_id">${[...new Set(a.price_checks.map(p=>p.turn_id))].map(t=>'<option>'+esc(t)+'</option>').join('')}</select></label><label>Решение<select name="decision"><option value="confirmed">Подтверждено</option><option value="dismissed">Отклонено</option><option value="needs_follow_up">Уточнить</option></select></label><button class="secondary">Сохранить</button></form><p id="review-result" role="status"></p></section>`:''}
    <section class="panel"><h2>Вопрос по визиту</h2><form id="question-form" class="inline-form"><label>Ваш вопрос<input name="question" maxlength="1000" required placeholder="Например, почему клиент отказался?"></label><button class="primary">Спросить</button></form><div class="question-suggestions" aria-label="Примеры вопросов" role="group"><button type="button" class="secondary" data-question>Чем закончился визит?</button><button type="button" class="secondary" data-question>Сколько стоит подключение?</button></div><div id="answer" aria-live="polite"></div></section>
    <details class="panel transcript" id="transcript"><summary>Расшифровка <small>${a.transcript.length} репл.</small></summary>
    ${incomplete?'<p class="warning">Качество расшифровки ограничено. Часть слов или ролей не определена.</p>':''}
    ${a.transcript.map(t=>`<article tabindex="-1" data-turn-id="${esc(t.turn_id)}"><strong>${esc(roleName[t.role] || 'Роль неизвестна')}</strong><small>${esc(t.turn_id)}</small><p>${esc(t.text)}</p></article>`).join('')}</details>`;
  }
  async function load() {
    try {
      const local = (await queue?.list())?.find(v=>v.visit_id===id);
      const useLocal = local && (!navigator.onLine || ['local','sending','sync_failed','recording'].includes(local.status));
      const visit = useLocal ? local : await client.getVisit(id);
      if (!manager && visit.seller_id !== client.sellerId) throw Error('Этот визит недоступен.');
      const analysis = visit.status === 'ready' ? await client.getAnalysis(id) : null;
      const audio = local && await queue.audio(id);
      if (!alive) return;
      if (playerUrl) URL.revokeObjectURL(playerUrl);
      playerUrl = audio && URL.createObjectURL(audio);
      root.innerHTML = backButton + `<header class="page-heading"><div><h1>Визит в ${esc(formatTime(visit.captured_at,visit.timezone))}</h1><p>${esc(formatDate(visit.shift_date))} · ${esc(pointLabel(visit.point_id))}</p></div>${badge(visit.status)}</header>
      ${playerUrl?'<section class="panel"><h2>Запись на устройстве</h2><audio controls src="'+esc(playerUrl)+'"></audio></section>':''}
      ${analysis?renderAnalysis(analysis):'<section class="panel"><h2>'+esc(statusLabel(visit.status))+'</h2><p>'+esc(visit.capture_warning || visit.error?.message || (typeof visit.error==='string'?visit.error:'') || (visit.status==='awaiting_transcript'?'Аудио сохранено. Расшифровка пока недоступна.':visit.status==='local'?'Запись сохранена. Отправка продолжится при появлении сети.':'Разбор появится после завершения обработки.'))+'</p></section>'}`;
      if (turn && analysis) jump(turn);
      if (['sending','local','processing','queued','awaiting_transcript'].includes(visit.status)) poll = setTimeout(load, 5000);
    } catch (e) {
      if (alive) root.innerHTML = backButton+'<section class="panel"><h1>Не удалось открыть визит</h1><p role="alert">'+esc(e.message)+'</p><button class="secondary" id="reload-detail">Повторить</button></section>';
    }
  }
  function click(e) {
    if (e.target.closest('#back-detail')) back();
    if (e.target.closest('#reload-detail')) load();
    const suggestion = e.target.closest('[data-question]');
    if (suggestion) {
      const form = root.querySelector('#question-form');
      if (form.querySelector('button').disabled) return;
      form.elements.namedItem('question').value = suggestion.textContent;
      form.requestSubmit();
    }
    const b=e.target.closest('[data-turn]');
    if(b) jump(b.dataset.turn);
  }
  async function submit(e) {
    e.preventDefault();
    const f=e.target, data=new FormData(f), question=f.id==='question-form', output=root.querySelector(question?'#answer':'#review-result');
    if (!output) return;
    const submitButton = f.querySelector('button');
    if (submitButton.disabled) return;
    submitButton.disabled = true;
    output.textContent=question?'Ищем ответ в диалоге…':'Сохраняем…';
    try {
      if (question) {
        const q=String(data.get('question')).trim();
        if (!q) throw Error('Введите вопрос.');
        const a=await client.askQuestion(id,q);
        if (alive) output.innerHTML='<p>'+esc(a.answer)+'</p>'+a.evidence.map(v=>'<blockquote>'+esc(v.quote)+'</blockquote>'+evidence(v.turn_id)).join('');
      } else {
        await client.putReview(id,Object.fromEntries(data));
        if (alive) output.textContent='Решение сохранено.';
      }
    } catch(e) { if(alive) output.textContent=e.message; }
    finally { if(alive) submitButton.disabled=false; }
  }
  root.addEventListener('click',click); root.addEventListener('submit',submit);
  load();
  return () => {alive=false; clearTimeout(poll); if(playerUrl) URL.revokeObjectURL(playerUrl); root.removeEventListener('click',click);root.removeEventListener('submit',submit);};
}
