// Run with Node and Playwright (Chromium installed). The fake media source never opens a physical microphone.
import assert from 'node:assert/strict';
import {after, before, test} from 'node:test';
import {createServer} from 'node:http';
import {readFile} from 'node:fs/promises';

let browser, server, base;
before(async () => {
  const {chromium} = await import(process.env.PLAYWRIGHT_MODULE || 'playwright');
  const script = await readFile(new URL('./recorder.js', import.meta.url));
  server = createServer((req, res) => {
    if (req.url === '/recorder.js') {
      res.writeHead(200, {'Content-Type': 'application/javascript'}).end(script);
    } else {
      res.writeHead(200, {'Content-Type': 'text/html'}).end('<title>Recorder test</title>');
    }
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  base = 'http://127.0.0.1:' + server.address().port;
  browser = await chromium.launch({executablePath: process.env.CHROMIUM_EXECUTABLE,
    args: ['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream']});
});
after(async () => {
  await browser?.close();
  if (server) await new Promise(resolve => server.close(resolve));
});

async function prepare(page, scope = 'api:test', seller = 'test-seller') {
  await page.goto(base);
  await page.evaluate(async ({scope, seller}) => {
    const {createRecorder} = await import('/recorder.js');
    window.errors = [];
    window.settings = {point_id: 'point', trip_id: 'trip', timezone: 'Europe/Moscow'};
    window.q = createRecorder({scope, sellerId: seller, onError: e => errors.push(e.message),
      upload: async (metadata, blob) => {
        const bytes = new Uint8Array(await crypto.subtle.digest('SHA-256', await blob.arrayBuffer()));
        const calls = JSON.parse(localStorage.getItem('calls') || '[]');
        calls.push({metadata, sha: [...bytes].join('.'), size: blob.size});
        localStorage.setItem('calls', JSON.stringify(calls));
        const failure = localStorage.getItem('failure');
        if (failure === 'network') throw new TypeError('Соединение прервано');
        if (failure === 'conflict') throw Object.assign(new Error('Конфликт UUID'), {status: 409, retryable: false});
        return {...metadata, source_kind: 'audio', status: 'queued', error: null};
      }});
    await q.open();
  }, {scope, seller});
}

async function waitUntil(page, predicate, arg) {
  const deadline = Date.now() + 10000;
  while (Date.now() < deadline) {
    if (await page.evaluate(predicate, arg)) return;
    await new Promise(resolve => setTimeout(resolve, 50));
  }
  assert.fail('Timed out waiting for ' + predicate);
}

test('stop offline, reopen, replay identical bytes after an ambiguous response and keep one visit', async () => {
  const context = await browser.newContext({permissions: ['microphone']});
  try {
    const page = await context.newPage();
    await prepare(page);
    const other = await context.newPage();
    await prepare(other);
    const {visit_id: id} = await page.evaluate(() => q.start(settings));
    assert.match(await other.evaluate(() => q.start(settings).catch(e => e.message)), /другой вкладке/);
    await context.setOffline(true);
    await page.waitForTimeout(1150);
    const saved = await page.evaluate(() => q.stop());
    assert.equal(saved.status, 'local');
    assert.ok(saved.duration_ms >= 1000);
    assert.ok(await page.evaluate(async id => (await q.audio(id)).size > 0, id));
    await other.close();
    await page.evaluate(() => localStorage.setItem('failure', 'network'));
    await page.close();
    const reopened = await context.newPage();
    await context.setOffline(false);
    await prepare(reopened);
    await waitUntil(reopened, async () => (await q.list())[0]?.status === 'sync_failed');
    assert.ok(await reopened.evaluate(async id => (await q.audio(id)).size > 0, id));
    await reopened.evaluate(async () => { localStorage.removeItem('failure'); await q.sync(); });
    const [calls, visits, audio] = await reopened.evaluate(async id =>
      [JSON.parse(localStorage.getItem('calls')), await q.list(), await q.audio(id)], id);
    assert.equal(calls.length, 2);
    assert.deepEqual(calls[0], calls[1]);
    assert.equal(calls[1].metadata.visit_id, id);
    assert.equal(visits.length, 1);
    assert.equal(visits[0].status, 'queued');
    assert.equal(audio, null);
    await prepare(reopened, 'api:test', 'someone-else');
    assert.deepEqual(await reopened.evaluate(() => q.list()), []);
  } finally { await context.close(); }
});

test('recover saved chunks from a closed tab, keep demo audio, and preserve a UUID conflict', async () => {
  const context = await browser.newContext({permissions: ['microphone']});
  try {
    const page = await context.newPage();
    await prepare(page, 'mock');
    const {visit_id: id} = await page.evaluate(() => q.start(settings));
    await waitUntil(page, async id => (await q.audio(id))?.size > 0, id);
    await page.close();
    const reopened = await context.newPage();
    await prepare(reopened, 'mock');
    await waitUntil(reopened, async () => (await q.list())[0]?.status === 'queued');
    const [visit] = await reopened.evaluate(() => q.list());
    assert.match(visit.capture_warning, /прервалась|микрофон отключён/i);
    assert.ok(await reopened.evaluate(async id => (await q.audio(id)).size > 0, id));
    await prepare(reopened, 'api:test');
    assert.deepEqual(await reopened.evaluate(() => q.list()), []);
    await reopened.evaluate(() => localStorage.setItem('failure', 'conflict'));
    const fresh = await reopened.evaluate(() => q.start(settings));
    await reopened.waitForTimeout(300);
    await reopened.evaluate(() => q.stop());
    await waitUntil(reopened, async () => (await q.list())[0]?.status === 'sync_failed');
    await reopened.evaluate(() => q.sync());
    const count = await reopened.evaluate(() => JSON.parse(localStorage.getItem('calls')).length);
    assert.equal(count, 2);
    assert.ok(await reopened.evaluate(async id => (await q.audio(id)).size > 0, fresh.visit_id));
  } finally { await context.close(); }
});

test('microphone permission failure leaves no recording or queue item', async () => {
  const context = await browser.newContext();
  try {
    const page = await context.newPage();
    await prepare(page);
    await page.evaluate(() => {
      navigator.mediaDevices.getUserMedia = async () => { throw new DOMException('denied', 'NotAllowedError'); };
    });
    assert.match(await page.evaluate(() => q.start(settings).catch(e => e.message)), /разрешил запись/);
    assert.deepEqual(await page.evaluate(() => q.list()), []);
  } finally { await context.close(); }
});
