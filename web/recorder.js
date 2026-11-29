// Each (API endpoint or demo mode, seller) has its own durable outbox.
const MAX_AUDIO = 25 * 1024 * 1024;
const SERVER_STATES = new Set(['queued', 'processing', 'awaiting_transcript', 'ready', 'failed']);
const MIME_TYPES = ['audio/webm;codecs=opus', 'audio/mp4', 'audio/ogg;codecs=opus', 'audio/webm'];

function request(operation) {
  return new Promise((resolve, reject) => {
    operation.onsuccess = () => resolve(operation.result);
    operation.onerror = () => reject(operation.error);
  });
}

function database(name) {
  const opening = indexedDB.open(name, 1);
  opening.onupgradeneeded = () => {
    opening.result.createObjectStore('visits', {keyPath: 'metadata.visit_id'});
    opening.result.createObjectStore('chunks', {keyPath: ['visit_id', 'seq']});
  };
  return request(opening);
}

// The result of put() alone is not a durable write. Wait for the entire
// transaction (including chunk and visit metadata) before acknowledging it.
async function transact(db, stores, mode, work) {
  const tx = db.transaction(stores, mode, {durability: 'strict'});
  const finished = new Promise((resolve, reject) => {
    tx.oncomplete = resolve;
    tx.onabort = () => reject(tx.error || new Error('Хранилище прервало сохранение.'));
  });
  const result = Promise.resolve().then(() => work(tx));
  result.catch(() => { try { tx.abort(); } catch { /* already aborted */ } });
  return (await Promise.all([result, finished]))[0];
}

function chunkRange(id) {
  return IDBKeyRange.bound([id, 0], [id, Infinity]);
}

function display(row) {
  return {...row.metadata, source_kind: 'audio', status: row.state,
    error: row.error ?? null, duration_ms: row.duration, capture_warning: row.warning ?? null};
}

function makeMetadata(sellerId, {point_id, trip_id, timezone, region = null}, date) {
  if (![sellerId, point_id, trip_id].every(id => typeof id === 'string' && /^[\w.-]{1,80}$/.test(id))) {
    throw new Error('Укажите продавца, точку и выезд в настройках подключения.');
  }
  timezone ||= Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: timezone, day: '2-digit', month: '2-digit', year: 'numeric'
  }).formatToParts(date);
  const value = name => parts.find(part => part.type === name).value;
  return {visit_id: crypto.randomUUID(), seller_id: sellerId, point_id, trip_id, region,
    timezone, shift_date: [value('year'), value('month'), value('day')].join('-'), captured_at: date.toISOString()};
}

function storageError(error) {
  if (error?.name === 'QuotaExceededError') {
    return new Error('На устройстве закончилось место. Освободите место для записи.');
  }
  return error;
}

function microphoneError(error) {
  if (['NotAllowedError', 'SecurityError'].includes(error?.name)) {
    return new Error('Браузер не разрешил запись. Разрешите доступ к микрофону в настройках сайта.');
  }
  if (['NotFoundError', 'NotReadableError'].includes(error?.name)) {
    return new Error('Микрофон недоступен. Проверьте подключение и доступ к нему.');
  }
  return error;
}

function stopTracks(stream) {
  stream?.getTracks().forEach(track => track.stop());
}

function finishRow(row, warning) {
  row.warning = warning || null;
  row.state = 'local';
  if (!row.bytes || row.bytes > MAX_AUDIO) {
    row.state = 'sync_failed';
    row.blocked = true;
    row.error = row.bytes ? 'Запись превышает 25 МиБ. Аудио сохранено на устройстве.'
      : 'Не удалось сохранить звук. Начните новый визит.';
  }
  return row;
}

export function createRecorder({scope, sellerId, upload, onChange = () => {}, onError = () => {}}) {
  if (!scope || !sellerId) throw new Error('Для очереди нужен режим подключения и продавец.');
  const name = 'skynet-visits-v1:' + JSON.stringify([scope, sellerId]);
  let db, channel, timer, active, opening, captureLock, syncing;
  let closed = false;

  function changed() {
    onChange();
    channel?.postMessage('change');
  }

  function all() {
    return transact(db, ['visits'], 'readonly', tx => request(tx.objectStore('visits').getAll()));
  }

  function write(row) {
    return transact(db, ['visits'], 'readwrite', tx => request(tx.objectStore('visits').put(row)));
  }

  async function getAudio(id, mime) {
    const chunks = await transact(db, ['chunks'], 'readonly', tx =>
      request(tx.objectStore('chunks').getAll(chunkRange(id))));
    return chunks.length ? new Blob(chunks.map(chunk => chunk.data), {type: mime.split(';')[0]}) : null;
  }

  function cleanRecording() {
    // A live recorder in another tab holds this same lock for its lifetime.
    return navigator.locks.request(name + ':recording', {ifAvailable: true}, async lock => {
      if (!lock) return;
      let recovered = false;
      for (const row of await all()) {
        if (row.state !== 'recording') continue;
        await write(finishRow(row, 'Запись прервалась. Восстановлены сохранённые фрагменты.'));
        recovered = true;
      }
      if (recovered) changed();
    });
  }

  function scheduleSync(event) {
    if (!closed) synchronize(false, event?.type === 'online').catch(onError);
  }

  async function open() {
    if (closed) throw new Error('Очередь закрыта.');
    if (!opening) opening = (async () => {
      if (!globalThis.indexedDB || !navigator.locks) {
        throw new Error('Для офлайн-записи нужен современный браузер и защищённое подключение HTTPS или localhost.');
      }
      db = await database(name);
      if (closed) return;
      if (typeof BroadcastChannel !== 'undefined') {
        channel = new BroadcastChannel(name);
        channel.onmessage = () => onChange();
      }
      await cleanRecording();
      if (closed) return;
      window.addEventListener('online', scheduleSync);
      timer = setInterval(scheduleSync, 15000);
      scheduleSync();
    })();
    return opening;
  }

  async function saveChunk(session, data) {
    const row = session.row;
    const seq = session.seq;
    const update = {...row, duration: Math.max(0, Date.now() - session.startedAt), bytes: row.bytes + data.size};
    await transact(db, ['visits', 'chunks'], 'readwrite', async tx => {
      await request(tx.objectStore('chunks').add({visit_id: row.metadata.visit_id, seq, data}));
      await request(tx.objectStore('visits').put(update));
    });
    session.row = update;
    session.seq++;
  }

  function beginStream(row, stream, recorder, release) {
    let resolveDone, rejectDone;
    const done = new Promise((resolve, reject) => { resolveDone = resolve; rejectDone = reject; });
    // Also report failures when the browser ends capture independently of the Stop button.
    done.catch(onError);
    const session = {row, stream, recorder, startedAt: Date.parse(row.metadata.captured_at),
      done, writes: Promise.resolve(), seq: 0, failure: null, warning: null};
    active = session;
    function stopRecorder() {
      if (recorder.state !== 'inactive') recorder.stop();
    }
    recorder.ondataavailable = ({data}) => {
      if (!data.size) return;
      session.writes = session.writes.then(async () => {
        if (session.failure) return;
        await saveChunk(session, data);
        // Leave space for the final packet so a normal recording fits the server limit.
        if (session.row.bytes >= MAX_AUDIO - 256 * 1024 && recorder.state !== 'inactive') {
          session.warning = 'Запись завершена по лимиту размера файла.';
          stopRecorder();
        }
      }).catch(error => {
        session.failure = storageError(error);
        stopRecorder();
      });
    };
    recorder.onerror = event => {
      session.warning = 'Микрофон прервал запись. Сохранён доступный фрагмент.';
      if (event.error) onError(microphoneError(event.error));
      stopRecorder();
    };
    for (const track of stream.getAudioTracks()) track.addEventListener('ended', () => {
      session.warning = 'Микрофон отключён. Сохранён доступный фрагмент.';
      stopRecorder();
    }, {once: true});
    recorder.onstop = async () => {
      stopTracks(stream);
      try {
        await session.writes; // onstop follows the final dataavailable event
        const result = finishRow(session.row, session.failure?.message || session.warning);
        result.duration = Math.max(result.duration, Date.now() - session.startedAt);
        if (session.failure && result.bytes) {
          // A hole in the stream must not be represented as a full visit.
          result.state = 'sync_failed';
          result.blocked = true;
          result.error = 'Сохранилась только часть записи. ' + session.failure.message;
        }
        await write(result);
        if (session.failure || result.blocked) throw session.failure || new Error(result.error);
        resolveDone(display(result));
      } catch (error) {
        rejectDone(storageError(error));
      } finally {
        active = null;
        release();
        changed();
        scheduleSync();
      }
    };
    try {
      recorder.start(1000);
    } catch (error) {
      active = null;
      throw microphoneError(error);
    }
    changed();
    return {visit_id: row.metadata.visit_id, startedAt: session.startedAt};
  }

  async function start(settings) {
    await open();
    if (captureLock) throw new Error('Запись уже начата.');
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
      throw new Error('Микрофон недоступен. Откройте сайт по HTTPS в браузере с поддержкой записи.');
    }
    let started, failed;
    const ready = new Promise((resolve, reject) => { started = resolve; failed = reject; });
    captureLock = navigator.locks.request(name + ':recording', {ifAvailable: true}, async lock => {
      if (!lock) throw new Error('Запись уже открыта в другой вкладке.');
      let stream, row;
      try {
        stream = await navigator.mediaDevices.getUserMedia({audio: true});
        if (closed) throw new Error('Запись отменена.');
        const mimeType = MIME_TYPES.find(type => MediaRecorder.isTypeSupported(type));
        if (!mimeType) throw new Error('Браузер не поддерживает доступные форматы записи.');
        const recorder = new MediaRecorder(stream, {mimeType, audioBitsPerSecond: 48000});
        row = {metadata: makeMetadata(sellerId, settings, new Date()), state: 'recording',
          duration: 0, bytes: 0, mime: recorder.mimeType || mimeType};
        await write(row);
        let release;
        const stopped = new Promise(resolve => { release = resolve; });
        if (closed) throw new Error('Запись отменена.');
        started(beginStream(row, stream, recorder, release));
        await stopped;
      } catch (error) {
        stopTracks(stream);
        if (row) {
          // Capture never started. No persisted audio is removed.
          await transact(db, ['visits'], 'readwrite', tx => request(tx.objectStore('visits').delete(row.metadata.visit_id)));
        }
        throw storageError(microphoneError(error));
      }
    }).catch(failed).finally(() => { captureLock = null; });
    return ready;
  }

  async function stop() {
    if (!active) throw new Error('Нет активной записи.');
    const {recorder, done} = active;
    if (recorder.state !== 'inactive') recorder.stop();
    return done;
  }

  async function deliver(row) {
    const id = row.metadata.visit_id;
    row.state = 'sending';
    row.error = null;
    await write(row);
    changed();
    try {
      const blob = await getAudio(id, row.mime);
      if (!blob || row.bytes !== blob.size) {
        throw Object.assign(new Error('Аудиофайл на устройстве неполон.'), {code: 'INCOMPLETE_AUDIO', retryable: false});
      }
      const visit = await upload({...row.metadata}, blob);
      if (visit?.visit_id !== id || visit.seller_id !== sellerId ||
          visit.point_id !== row.metadata.point_id || !SERVER_STATES.has(visit.status)) {
        throw new Error('Сервер не подтвердил сохранение этого визита.');
      }
      row.state = visit.status;
      row.error = visit.error?.message ?? null;
      await transact(db, ['chunks', 'visits'], 'readwrite', async tx => {
        await request(tx.objectStore('visits').put(row));
        if (scope !== 'mock') await request(tx.objectStore('chunks').delete(chunkRange(id)));
      });
    } catch (error) {
      row.state = 'sync_failed';
      row.error = error.message || 'Не удалось отправить запись.';
      row.blocked = error.code === 'INCOMPLETE_AUDIO' || [409, 413, 415, 422].includes(error.status);
      row.retryable = error.retryable ?? (!error.status || error.status >= 500 || [408, 429].includes(error.status));
      row.attempts = (row.attempts || 0) + 1;
      row.nextTry = Date.now() + Math.min(300000, 2000 * 2 ** Math.min(8, row.attempts));
      await write(row);
    }
    changed();
  }

  async function synchronize(manual, reconnected = false) {
    if (closed || !db || navigator.onLine === false) return;
    if (syncing) {
      await syncing;
      if (!manual || closed) return;
    }
    syncing = navigator.locks.request(name + ':upload', {ifAvailable: true}, async lock => {
      if (!lock) return;
      for (const row of await all()) {
        if (closed || navigator.onLine === false) break;
        if (!['local', 'sending', 'sync_failed'].includes(row.state) || row.blocked) continue;
        if (!manual && (row.retryable === false || (!reconnected && row.nextTry > Date.now()))) continue;
        await deliver(row);
      }
    }).finally(() => { syncing = null; });
    await syncing;
  }

  return {
    open, start, stop,
    get active() { return active ? {visit_id: active.row.metadata.visit_id, startedAt: active.startedAt} : null; },
    get stream() { return active?.stream ?? null; },
    async list() {
      await open();
      return (await all()).map(display).sort((a, b) => b.captured_at.localeCompare(a.captured_at));
    },
    async audio(id) {
      await open();
      const row = await transact(db, ['visits'], 'readonly', tx => request(tx.objectStore('visits').get(id)));
      return row ? getAudio(id, row.mime) : null;
    },
    async sync() { await open(); await synchronize(true); },
    async close() {
      closed = true;
      if (active) await stop().catch(() => {});
      await Promise.allSettled([opening, captureLock, syncing]);
      clearInterval(timer);
      window.removeEventListener('online', scheduleSync);
      channel?.close();
      db?.close();
    }
  };
}
