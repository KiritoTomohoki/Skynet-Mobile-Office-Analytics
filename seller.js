import { badge, duration, esc, formatDate, formatTime, icon, pointLabel, statusLabel } from './ui.js';
import { mountMeter } from './meter.js';

const pendingUpload = (v) => ['local', 'sending', 'sync_failed'].includes(v.status);
export function mountSeller(root, { screen, queue, client, config, openVisit, notify, day, remember, ready }) {
  let alive = true,
    local = [],
    remote = [],
    listVersion = 0,
    remoteVersion = 0,
    busy = '',
    filter = 'all',
    remoteError = '',
    loaded = false,
    meterCleanup,
    currentStream,
    timer;
  const offline = () => !navigator.onLine;
  const active = () => queue?.active;
  const shift = screen === 'shift';
  root.innerHTML = `<header class="page-heading"><div><h1>${shift ? 'Моя смена' : 'Мои визиты'}</h1><p>${icon('calendar', 16)}${esc(formatDate(day))}<span class="sep">/</span>${icon('pin', 16)}${esc(pointLabel(config.pointId))}</p></div></header>
    ${
      shift
        ? `<div class="capture-grid"><section class="recorder-panel" aria-labelledby="capture-title">
      <div class="rec-head"><h2 id="capture-title">Запись визита</h2><span id="rec-state" class="rec-state"></span></div>
      <div class="timer-row"><span id="timer" aria-label="Длительность записи">00:00:00</span><span class="time-unit">ч : мин : сек</span></div>
      <div class="meter"><canvas aria-hidden="true"></canvas></div>
      <div class="rec-bottom"><button class="primary record-button" id="capture"></button><span class="mic-state" id="mic-state"></span></div>
      <div id="capture-note" role="status"></div></section>
      <aside class="panel sync-panel"><div class="section-line"><h2>Очередь отправки</h2>${icon('layers', 20)}</div>
      <div class="queue-count"><strong id="queue-count">—</strong><span>к отправке</span></div><div class="queue-bottom"><p id="queue-hint"></p><button class="text-btn" id="sync">${icon('sync', 16)}Синхронизировать</button></div></aside></div>`
        : ''
    }
    <section class="panel journal"><div class="section-line"><h2>${shift ? 'Последние визиты' : 'Журнал визитов'}</h2>${shift ? '<a class="text-btn" href="#visits">Все визиты ' + icon('arrow', 16) + '</a>' : '<select aria-label="Фильтр визитов" id="filter"><option value="all">Все статусы</option><option value="local">К отправке</option><option value="ready">Готовые</option><option value="pending">В обработке</option></select>'}</div><div id="list-error" role="status"></div><div id="visit-list"></div></section>`;
  const find = (id) => root.querySelector('#' + id);
  function visits() {
    const map = new Map(local.filter((v) => v.status !== 'recording').map((v) => [v.visit_id, v]));
    for (const v of remote) map.set(v.visit_id, { ...map.get(v.visit_id), ...v });
    return [...map.values()]
      .filter((v) => v.seller_id === config.sellerId)
      .sort((a, b) => Date.parse(b.captured_at) - Date.parse(a.captured_at));
  }
  function paintList() {
    if (!alive) return;
    const rows = visits().filter(
      (v) =>
        filter === 'all' ||
        (filter === 'local'
          ? pendingUpload(v)
          : filter === 'ready'
            ? v.status === 'ready'
            : ['queued', 'processing', 'awaiting_transcript'].includes(v.status)),
    );
    find('list-error').replaceChildren();
    if (remoteError) {
      const span = document.createElement('span');
      span.textContent = remoteError;
      const retry = document.createElement('button');
      retry.className = 'text-btn';
      retry.textContent = 'Повторить';
      retry.onclick = refreshRemote;
      find('list-error').append(span, retry);
    }
    find('visit-list').innerHTML = rows.length
      ? '<div class="visit-head"><span>Визит</span><span>Время</span><span>Статус</span><span></span></div>' +
        (shift ? rows.slice(0, 5) : rows)
          .map(
            (v) =>
              `<button class="visit-row" data-visit="${esc(v.visit_id)}"><span class="visit-name"><span class="visit-glyph">${icon(v.source_kind === 'audio' ? 'audio' : 'visits', 20)}</span><span><strong>${esc(pointLabel(v.point_id))}</strong><small>${v.source_kind === 'audio' ? 'Аудиозапись' : 'Расшифровка'}${v.capture_warning ? ' · фрагмент' : ''}</small></span></span><span class="visit-time">${esc(formatTime(v.captured_at, v.timezone))}<small>${esc(formatDate(v.shift_date))}</small></span>${badge(v.status)}${icon('chevron', 16)}${v.error ? '<small class="row-error">' + esc(v.error.message || v.error) + '</small>' : ''}</button>`,
          )
          .join('')
      : '<div class="empty">' +
        icon('visits', 24) +
        '<p>' +
        (!loaded && !offline()
          ? 'Загружаем визиты…'
          : filter !== 'all'
            ? 'Нет визитов с этим статусом.'
            : offline()
              ? 'На этом устройстве пока нет сохранённых визитов.'
              : 'Визитов пока нет. Завершённая запись появится здесь.') +
        '</p></div>';
    if (shift) {
      const waiting = local.filter(pendingUpload),
        errors = waiting.some((v) => v.status === 'sync_failed');
      find('queue-count').textContent = waiting.length;
      find('queue-hint').textContent = errors
        ? 'Есть записи с ошибкой отправки. Подробности в журнале.'
        : offline()
          ? 'Записи будут отправлены при возврате сети.'
          : waiting.length
            ? 'Записи сохранены на этом устройстве.'
            : 'Все сохранённые визиты учтены.';
      find('sync').disabled = !waiting.length || offline() || busy === 'sync';
    }
  }
  function paintRecorder() {
    if (!alive || !shift) return;
    const a = active(),
      capturing = !!a;
    const button = find('capture');
    button.disabled = !queue || !ready() || !!busy;
    button.innerHTML =
      icon(capturing ? 'stop' : 'mic', 19) +
      (busy === 'starting'
        ? 'Открываем микрофон…'
        : busy === 'stopping'
          ? 'Сохраняем…'
          : capturing
            ? 'Завершить запись'
            : 'Начать запись');
    find('rec-state').textContent = capturing ? 'Идёт запись' : 'Ожидание';
    root.querySelector('.recorder-panel').classList.toggle('live', capturing);
    find('mic-state').textContent = capturing ? 'Микрофон включён' : 'Микрофон выключен';
    find('timer').textContent = duration(a ? Date.now() - a.startedAt : 0);
    const saved = local.find((v) => v.visit_id === remember.visitId);
    const accepted = config.mode === 'api' && saved && !pendingUpload(saved) && saved.status !== 'recording';
    const message = accepted
      ? saved.capture_warning
        ? 'Фрагмент записи принят сервером.'
        : 'Запись принята сервером.'
      : remember.message;
    if (find('capture-note').textContent !== message) find('capture-note').textContent = message;
    const stream = queue?.stream || null;
    if (currentStream !== stream) {
      meterCleanup?.();
      currentStream = stream;
      meterCleanup = mountMeter(root.querySelector('canvas'), stream);
    }
  }
  async function refreshLocal() {
    if (!queue) return;
    const version = ++listVersion;
    try {
      const rows = await queue.list();
      if (alive && version === listVersion) {
        local = rows;
        paintList();
        paintRecorder();
      }
    } catch (e) {
      if (alive) notify(e.message);
    }
  }
  async function refreshRemote() {
    const version = ++remoteVersion;
    if (offline() && config.mode === 'api') {
      remote = [];
      remoteError = 'Без сети. Доступны визиты на устройстве.';
      paintList();
      return;
    }
    try {
      const rows = await client.listVisits();
      if (!alive || version !== remoteVersion) return;
      remote = rows;
      remoteError = '';
    } catch (e) {
      if (!alive || version !== remoteVersion) return;
      remoteError = e.message;
      remote = [];
    }
    loaded = true;
    paintList();
  }
  async function click(e) {
    const row = e.target.closest('[data-visit]');
    if (row) {
      openVisit(row.dataset.visit);
      return;
    }
    if (e.target.closest('#sync')) {
      busy = 'sync';
      paintList();
      try {
        await queue.sync();
        await refreshRemote();
      } catch (err) {
        notify(err.message);
      } finally {
        busy = '';
        await refreshLocal();
      }
      return;
    }
    if (!e.target.closest('#capture') || busy || !queue) return;
    const stopping = !!active();
    busy = stopping ? 'stopping' : 'starting';
    remember.message = '';
    remember.visitId = null;
    paintRecorder();
    try {
      if (stopping) {
        const visit = await queue.stop();
        remember.visitId = visit.visit_id;
        remember.message = visit.capture_warning || 'Запись сохранена на этом устройстве.';
      } else
        await queue.start({ point_id: config.pointId, trip_id: config.tripId, region: config.region || null });
    } catch (err) {
      remember.message = err.message;
    } finally {
      busy = '';
      paintRecorder();
      await refreshLocal();
      refreshRemote();
    }
  }
  const filterSelect = find('filter');
  if (filterSelect)
    filterSelect.onchange = () => {
      filter = filterSelect.value;
      paintList();
    };
  root.addEventListener('click', click);
  const network = () => {
    refreshLocal();
    refreshRemote();
  };
  window.addEventListener('online', network);
  window.addEventListener('offline', network);
  let pendingRefresh;
  const changed = () => {
    refreshLocal();
    clearTimeout(pendingRefresh);
    pendingRefresh = setTimeout(refreshRemote, 240);
  };
  window.addEventListener('skynet:queue', changed);
  timer = setInterval(() => {
    if (shift && active()) find('timer').textContent = duration(Date.now() - active().startedAt);
  }, 300);
  const poll = setInterval(() => {
    if (
      document.visibilityState === 'visible' &&
      (remote.some((v) => ['processing', 'queued', 'awaiting_transcript'].includes(v.status)) || remoteError)
    )
      refreshRemote();
  }, 8000);
  paintRecorder();
  paintList();
  refreshLocal();
  refreshRemote();
  return () => {
    alive = false;
    clearInterval(timer);
    clearInterval(poll);
    clearTimeout(pendingRefresh);
    meterCleanup?.();
    root.removeEventListener('click', click);
    window.removeEventListener('skynet:queue', changed);
    window.removeEventListener('online', network);
    window.removeEventListener('offline', network);
  };
}
