import assert from 'node:assert/strict';
import { once } from 'node:events';
import { createServer } from 'node:http';
import { readFile } from 'node:fs/promises';
import { extname } from 'node:path';
import { randomUUID } from 'node:crypto';
import { after, before, test } from 'node:test';

let browser, server, url;
const media = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.svg': 'image/svg+xml', '.webp': 'image/webp', '.woff2': 'font/woff2' };
const seller = 'Алина Сергеевна Морозова';
const manager = 'Дмитрий Андреевич Соколов';

before(async () => {
  const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright');
  server = createServer(async (request, response) => {
    const pathname = new URL(request.url, 'http://localhost').pathname;
    if (pathname === '/visits') {
      response.setHeader('Content-Type', 'application/json');
      response.end(JSON.stringify({ visits: [] }));
      return;
    }
    const name = pathname === '/' ? 'index.html' : pathname.slice(1);
    const contentType = media[extname(name)];
    if (!contentType || !/^[a-zA-Z0-9/_.-]+$/.test(name) || name.includes('..')) {
      response.writeHead(404).end();
      return;
    }
    try {
      response.setHeader('Content-Type', contentType);
      response.end(await readFile(new URL(name, import.meta.url)));
    } catch { response.writeHead(404).end(); }
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  url = `http://127.0.0.1:${server.address().port}/`;
  browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE,
    args: ['--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream'] });
});

after(async () => {
  await browser?.close();
  if (server) await new Promise((resolve) => server.close(resolve));
});

async function profile(page, name, position) {
  await page.locator('#account-name').filter({ hasText: name }).waitFor();
  assert.match(await page.locator('#account-position').textContent(), position);
}

const switcher = (page, name) => page.getByRole('group', { name: 'Учебный аккаунт' }).getByRole('button', { name, exact: true });

test('switches fictional accounts, restores the active role after refresh, and opens cited manager evidence', async () => {
  const page = await browser.newPage();
  try {
    await page.goto(url);
    await profile(page, seller, /Продавец мобильного офиса/);
    assert.equal(await switcher(page, 'Продавец').getAttribute('aria-pressed'), 'true');
    await page.getByRole('heading', { name: 'Моя смена' }).waitFor();
    await switcher(page, 'Менеджер').click();
    await profile(page, manager, /Руководитель выездных продаж/);
    await page.getByRole('heading', { name: 'Причины отказов' }).waitFor();
    await page.getByRole('heading', { name: 'Частые вопросы' }).waitFor();
    assert.equal(await switcher(page, 'Менеджер').getAttribute('aria-pressed'), 'true');
    await page.reload();
    await profile(page, manager, /Руководитель выездных продаж/);
    const reasons = page.locator('section').filter({ has: page.getByRole('heading', { name: 'Причины отказов', exact: true }) });
    await reasons.locator('summary').first().click();
    await reasons.getByRole('button', { name: 'Открыть реплику' }).first().click();
    await page.locator('.transcript[open] [data-turn-id]:focus').waitFor();
    await page.getByRole('button', {name:'Чем закончился визит?'}).click();
    const answer = page.locator('#answer');
    await answer.getByRole('button', {name:'К реплике'}).click();
    const citedTurn = page.locator('.transcript[open] [data-turn-id]:focus');
    assert.equal(await answer.locator('blockquote').textContent(), await citedTurn.locator('p').textContent());
    await page.getByRole('textbox', {name:'Ваш вопрос'}).fill('Какой серийный номер роутера?');
    await page.getByRole('button', {name:'Спросить'}).click();
    await answer.getByText(/не назван|недостаточно|нет данных|не указан/i).waitFor();
    assert.equal(await answer.locator('blockquote').count(),0);
    await switcher(page, 'Продавец').click();
    await profile(page, seller, /Продавец мобильного офиса/);
    assert.match(page.url(), /#shift$/);
  } finally { await page.close(); }
});

test('account controls fit a small phone viewport and work by keyboard', async () => {
  const page = await browser.newPage({ viewport: { width: 320, height: 780 }, isMobile: true, hasTouch: true });
  try {
    await page.goto(url + '#report');
    await profile(page, manager, /Руководитель выездных продаж/);
    await page.getByRole('heading', { name: 'Причины отказов' }).waitFor();
    const sizes = await page.evaluate(() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]);
    assert.ok(sizes[0] <= sizes[1], `document width ${sizes[0]}, viewport width ${sizes[1]}`);
    await switcher(page, 'Продавец').focus();
    await page.keyboard.press('Enter');
    await profile(page, seller, /Продавец мобильного офиса/);
    assert.equal(await switcher(page, 'Продавец').getAttribute('aria-pressed'), 'true');
  } finally { await page.close(); }
});

test('keeps a recording in progress on the seller profile and preserves the saved visit after switching', async () => {
  const context = await browser.newContext({ permissions: ['microphone'] });
  try {
    const page = await context.newPage();
    await page.goto(url);
    const record = page.locator('#capture');
    await record.click();
    await page.locator('.recorder-panel.live').waitFor();
    await switcher(page, 'Менеджер').click();
    assert.match(await page.locator('#notice').textContent(), /завершите запись/);
    await profile(page, seller, /Продавец/);
    await page.waitForTimeout(1100);
    await record.click();
    await page.locator('#capture-note').filter({ hasText: /Сохранён|сохранена/i }).waitFor();
    await page.getByRole('link', { name: 'Мои визиты', exact: true }).click();
    await page.getByText(/^Аудиозапись/).first().waitFor();
    await switcher(page, 'Менеджер').click();
    await profile(page, manager, /Руководитель/);
    await switcher(page, 'Продавец').click();
    await page.getByRole('link', { name: 'Мои визиты', exact: true }).click();
    await page.getByText(/^Аудиозапись/).first().waitFor();
  } finally { await context.close(); }
});

test('manager downloads a briefing, imports a transcript, and sees an idempotent replay', async () => {
  const page = await browser.newPage({ acceptDownloads: true });
  try {
    await page.goto(url + '#report');
    await page.getByRole('heading', { name: 'Причины отказов' }).waitFor();
    const briefingClick = page.waitForEvent('download');
    await page.getByRole('button', { name: 'Скачать памятку' }).click();
    const briefing = await briefingClick;
    const text = await readFile(await briefing.path(), 'utf8');
    assert.match(text, /Причины отказов/);
    assert.match(text, /Учебные консультации/);

    await page.locator('.report-import summary').click();
    const downloadClick = page.waitForEvent('download');
    await page.getByRole('button', { name: 'Скачать пример JSON' }).click();
    const sample = JSON.parse(await readFile(await (await downloadClick).path(), 'utf8'));
    assert.ok(sample.visits.length >= 8);
    const input = { visits: [{ ...sample.visits[0], visit_id: randomUUID() }] };
    const upload = (value) => page.locator('[data-import] input').setInputFiles({ name: 'shift.json', mimeType: 'application/json', buffer: Buffer.from(value) });
    await upload('{');
    await page.getByRole('button', { name: 'Загрузить', exact: true }).click();
    await page.locator('[data-import-feedback]').filter({ hasText: 'некорректный JSON' }).waitFor();
    for (const result of ['Добавлено визитов: 1. Уже учтено: 0.', 'Добавлено визитов: 0. Уже учтено: 1.']) {
      await upload(JSON.stringify(input));
      await page.getByRole('button', { name: 'Загрузить', exact: true }).click();
      await page.locator('[data-import-feedback]').filter({ hasText: result }).waitFor();
    }
  } finally { await page.close(); }
});

test('an API account stays scoped and changing its role requires entering a different token', async () => {
  const page = await browser.newPage();
  try {
    await page.goto(url);
    await page.getByRole('button', { name: 'Подключение', exact: true }).click();
    const dialog = page.getByRole('dialog');
    await dialog.getByLabel('Источник данных').selectOption('api');
    await dialog.getByLabel('Адрес API').fill(url);
    await dialog.getByLabel('ID продавца').fill('seller-test');
    await dialog.getByLabel('ID точки').fill('point-test');
    await dialog.getByLabel('ID выезда').fill('trip-test');
    await dialog.getByLabel('Токен доступа').fill('fixture-seller-token');
    await dialog.getByRole('button', { name: 'Применить' }).click();
    await page.locator('#account-position').filter({ hasText: 'Подключён аккаунт API' }).waitFor();
    assert.equal(await switcher(page, 'Менеджер').count(), 0);
    await page.evaluate(() => { location.hash = '#report'; });
    await page.getByRole('heading', { name: 'Моя смена' }).waitFor();
    await page.getByRole('button', { name: 'Подключение', exact: true }).click();
    await dialog.getByLabel('Роль', { exact: true }).selectOption('manager');
    assert.equal(await dialog.getByLabel('Токен доступа').inputValue(), '');
  } finally { await page.close(); }
});

test('the jury shortcut validates a private HTTPS token and exports an idempotent labeled visit', async () => {
  const page = await browser.newPage({viewport: {width:390,height:844}, isMobile:true, hasTouch:true});
  let attempts = 0;
  let uploaded;
  const api = 'https://skynet-test.invalid';
  await page.route(api + '/**', async route => {
    const request = route.request();
    const {pathname} = new URL(request.url());
    const headers = {'access-control-allow-origin': new URL(url).origin,
      'access-control-allow-headers': 'authorization,content-type','access-control-allow-methods':'GET,POST'};
    if (request.method() === 'OPTIONS') return route.fulfill({status:204, headers});
    if (pathname === '/visits') {
      attempts++;
      if (request.headers().authorization !== 'Bearer fixture-jury-manager')
        return route.fulfill({status:401, json:{error:{message:'Требуется действующий токен.'}}, headers});
    }
    assert.equal(request.headers().authorization, 'Bearer fixture-jury-manager');
    if (pathname === '/shifts/import') {
      uploaded = request.postDataJSON();
      return route.fulfill({status:202, json:{accepted:1,duplicates:0,visits:[]}, headers});
    }
    return route.fulfill({json:{visits:[]}, headers});
  });
  try {
    await page.goto(url + '#connect');
    const dialog = page.getByRole('dialog');
    assert.equal(await dialog.getByLabel('Источник данных').inputValue(), 'api');
    assert.equal(await dialog.getByLabel('Адрес API').inputValue(), '');
    assert.equal(await dialog.getByLabel('Токен доступа').inputValue(), '');
    assert.equal(await dialog.getByLabel('ID продавца').isVisible(), false);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), true);
    await dialog.getByLabel('Роль', {exact:true}).selectOption('manager');
    await dialog.getByLabel('Адрес API').fill(api.replace('https', 'http'));
    await dialog.getByLabel('Токен доступа').fill('fixture-jury-invalid');
    const connect = dialog.getByRole('button', {name:'Подключиться'});
    await connect.click();
    await dialog.getByRole('alert').filter({hasText:'Укажите адрес HTTPS'}).waitFor();
    assert.equal(attempts, 0);
    await dialog.getByLabel('Адрес API').fill(api);
    await connect.click();
    await dialog.getByRole('alert').filter({hasText:'Сервер отклонил токен'}).waitFor();
    await dialog.getByLabel('Токен доступа').fill('fixture-jury-manager');
    await connect.click();
    await page.getByRole('heading',{name:'За этот период визитов нет'}).waitFor();
    assert.equal(attempts, 2);
    assert.equal(new URL(page.url()).hash, '#report');
    assert.equal(new URL(page.url()).origin, new URL(url).origin);
    assert.equal(new URL(page.url()).search, '');
    assert.equal(await page.evaluate(() => JSON.stringify(localStorage).includes('fixture-jury-manager')), false);

    await page.locator('.report-import summary').click();
    async function getSample() {
      const download = page.waitForEvent('download');
      await page.getByRole('button',{name:'Скачать учебный визит'}).click();
      return readFile(await (await download).path());
    }
    const sample = await getSample();
    assert.deepEqual(await getSample(), sample);
    const input = JSON.parse(sample);
    const corpus = JSON.parse(await readFile(new URL('./examples/mobile-office-shift.json',import.meta.url)));
    const day = new Intl.DateTimeFormat('sv-SE', {timeZone:'Europe/Moscow'}).format(new Date());
    assert.deepEqual(input.visits, [{...corpus.visits[0], shift_date:day, captured_at:day + 'T12:00:00+03:00'}]);
    await page.locator('[data-import] input').setInputFiles({name:'visit.json', mimeType:'application/json', buffer:sample});
    await page.getByRole('button',{name:'Загрузить',exact:true}).click();
    await page.locator('[data-import-feedback]').filter({hasText:'Добавлено визитов: 1.'}).waitFor();
    assert.deepEqual(uploaded, input);
  } finally { await page.close(); }
});
