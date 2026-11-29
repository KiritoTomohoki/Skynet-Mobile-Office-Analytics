import { icon } from './ui.js';
export const demo = {
  mode: 'mock',
  role: 'seller',
  sellerId: 'seller-demo',
  pointId: 'snt-demo',
  tripId: 'trip-demo-nov',
  region: 'snt-leningrad',
  baseUrl: '/',
  token: '',
};
const key = 'skynet-session-v1';
export function readSession() {
  try {
    const saved = JSON.parse(sessionStorage.getItem(key));
    return saved?.mode === 'api' ? saved : { ...demo, role: saved?.role === 'manager' ? 'manager' : 'seller' };
  } catch {
    return { ...demo };
  }
}
export function saveSession(session) {
  try { sessionStorage.setItem(key, JSON.stringify(session)); } catch { /* Current tab still works. */ }
}
export function configure(current, onSave) {
  const dialog = document.querySelector('#settings'),
    form = dialog.querySelector('form');
  form.innerHTML = `<div class="dialog-head"><h2 id="settings-title">Подключение</h2><button type="button" id="cancel" aria-label="Закрыть">${icon('x')}</button></div>
    <label>Источник данных<select name="mode"><option value="mock">Учебная смена</option><option value="api">Сервер SkyNet</option></select></label>
    <fieldset id="api-fields"><label>Адрес API<input name="baseUrl" placeholder="https://… или /api"></label>
    <label>Роль<select name="role" aria-label="Роль"><option value="seller">Продавец</option><option value="manager">Руководитель</option></select></label>
    <label>Токен доступа<input name="token" type="password" autocomplete="off" required></label>
    <div id="seller-fields"><label>ID продавца<input name="sellerId" required></label><label>ID точки<input name="pointId" required></label><label>ID выезда<input name="tripId" required></label><label>Регион<input name="region"></label></div></fieldset>
    <p class="source" id="settings-note"></p><p role="alert" id="settings-error"></p><button class="primary">Применить</button>`;
  form.elements.mode.value = current.mode;
  for (const k of ['baseUrl', 'token', 'sellerId', 'pointId', 'tripId', 'region', 'role'])
    form.elements[k].value =
      current.mode === 'api' ? (current[k] ?? '') : k === 'baseUrl' ? '/' : k === 'role' ? 'seller' : '';
  for (const k of ['sellerId', 'pointId', 'tripId', 'region']) {
    form.elements[k].pattern = '[a-zA-Z0-9_.\\-]{1,80}';
    form.elements[k].title = 'Латинские буквы, цифры, точка, дефис и подчёркивание. До 80 символов.';
  }
  const update = () => {
    const api = form.elements.mode.value === 'api',
      seller = form.elements.role.value === 'seller';
    const fields = form.querySelector('#api-fields');
    fields.hidden = !api;
    fields.disabled = !api;
    form.querySelector('#seller-fields').hidden = !seller;
    for (const k of ['sellerId', 'pointId', 'tripId', 'region']) form.elements[k].disabled = !seller;
    form.querySelector('#settings-note').textContent = api
      ? 'Токен хранится до закрытия этой вкладки.'
      : 'Учебная смена с примером консультации. Новые записи хранятся только на этом устройстве.';
  };
  form.onchange = (event) => {
    if (event.target.name === 'role') form.elements.token.value = '';
    update();
  };
  update();
  form.querySelector('#cancel').onclick = () => dialog.close();
  form.onsubmit = async (e) => {
    e.preventDefault();
    try {
      let next = { ...demo, role: current.role };
      if (form.elements.mode.value === 'api') {
        next = { ...Object.fromEntries(new FormData(form)), mode: 'api' };
        const url = new URL(next.baseUrl || '/', location.origin);
        if (
          url.username ||
          url.password ||
          url.search ||
          url.hash ||
          (url.protocol !== 'https:' &&
            !(url.protocol === 'http:' && ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname)))
        )
          throw Error('Укажите HTTPS-адрес API или локальный сервер.');
        next.baseUrl = url.href.replace(/\/$/, '');
        next.token = next.token.trim();
        if (!next.token) throw Error('Введите токен доступа.');
      }
      saveSession(next);
      dialog.close();
      await onSave(next);
    } catch (error) {
      form.querySelector('#settings-error').textContent = error.message;
    }
  };
  dialog.showModal();
}
