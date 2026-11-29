import { DataClient } from './client.js';
import { mountDetail } from './detail.js';
import { createRecorder } from './recorder.js';
import { mountReport } from './report.js';
import { mountSeller } from './seller.js';
import { configure, readSession, saveSession } from './settings.js';
import { esc, icon } from './ui.js';

const main = document.querySelector('#content');
const navigation = document.querySelector('#navigation');
const accountSwitch = document.querySelector('.account-switch');
const captureFeedback = { message: '', visitId: null };
let current = readSession();
let client, recorder, dispose, storageReady, toastTimer, switchingAccount;
const profiles = {
  seller: { name: 'Алина Сергеевна Морозова', position: 'Продавец мобильного офиса', initials: 'АМ' },
  manager: { name: 'Дмитрий Андреевич Соколов', position: 'Руководитель выездных продаж', initials: 'ДС' },
};
const reportPage = ['report', 'Отчёт', 'report'];
const sellerPages = [
  ['shift', 'Моя смена', 'shift'],
  ['visits', 'Мои визиты', 'visits'],
];

function notify(message) {
  const note = document.querySelector('#notice');
  note.textContent = message;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    note.textContent = '';
  }, 8000);
}

function updateNetwork() {
  const online = navigator.onLine;
  const connection = document.querySelector('#connection');
  connection.innerHTML = icon(online ? 'wifi' : 'offline', 16) + (online ? 'В сети' : 'Без сети');
  connection.classList.toggle('disconnected', !online);
}
window.addEventListener('online', updateNetwork);
window.addEventListener('offline', updateNetwork);

function navigate(route) {
  location.hash = route;
}

function openVisit(id, turn, manager = false) {
  const route = manager ? 'report/visit/' : 'visit/';
  navigate(route + encodeURIComponent(id) + (turn ? '/' + encodeURIComponent(turn) : ''));
}

function shiftDate() {
  if (current.mode === 'mock') return '2026-11-29';
  const parts = new Intl.DateTimeFormat('en-CA', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).formatToParts();
  const date = Object.fromEntries(parts.map((p) => [p.type, p.value]));
  return [date.year, date.month, date.day].join('-');
}

function demoRouteRole() {
  const route = location.hash.slice(1).split('/')[0];
  if (route === 'report') return 'manager';
  if (['shift', 'visits', 'visit'].includes(route)) return 'seller';
  return current.role;
}

function renderAccount() {
  const profile = profiles[current.role];
  const demo = current.mode === 'mock';
  document.querySelector('.account-initials').textContent = profile.initials;
  document.querySelector('.account-initials').hidden = !demo;
  document.querySelector('#account-name').textContent = demo ? profile.name : profile.position;
  document.querySelector('#account-position').textContent = demo ? `${profile.position} · Учебный профиль` : 'Подключён аккаунт API';
  accountSwitch.hidden = !demo;
  for (const button of accountSwitch.querySelectorAll('button')) {
    button.setAttribute('aria-pressed', String(button.dataset.accountRole === current.role));
  }
}

function render() {
  dispose?.();
  if (!client) return;
  const [route, ...path] = location.hash.slice(1).split('/');
  const manager = current.role === 'manager';
  const [id, turn] = manager
    ? route === 'report' && path[0] === 'visit'
      ? path.slice(1)
      : []
    : route === 'visit'
      ? path
      : [];
  const screen = manager ? 'report' : route === 'visits' ? 'visits' : 'shift';
  const activePage = manager ? 'report' : id || screen === 'visits' ? 'visits' : 'shift';
  const detail = /^[\da-f-]{36}$/i.test(id);
  const title = detail
    ? 'Визит'
    : screen === 'report'
      ? 'Отчёт руководителя'
      : screen === 'visits'
        ? 'Мои визиты'
        : 'Моя смена';
  document.title = title + ' · SkyNet';
  document.querySelector('#crumb').textContent = title;
  document.querySelector('.brand').href = current.role === 'manager' ? '#report' : '#shift';
  renderAccount();
  const pages = manager ? [reportPage] : sellerPages;
  navigation.innerHTML = pages
    .map(
      ([key, label, symbol]) =>
        `<a href="#${key}" ${key === activePage ? 'aria-current="page"' : ''}>${icon(symbol, 19)}<span>${label}</span></a>`,
    )
    .join('');
  if (detail) {
    let target = '';
    try {
      target = turn && decodeURIComponent(turn);
    } catch {}
    dispose = mountDetail(main, {
      client,
      id,
      turn: target,
      queue: manager ? null : recorder,
      back: () => navigate(manager ? 'report' : 'visits'),
      manager,
    });
  } else if (manager) {
    dispose = mountReport(main, {
      client,
      openVisit: (visit, turnId) => openVisit(visit, turnId, true),
      date: shiftDate(),
    });
  } else {
    dispose = mountSeller(main, {
      screen,
      queue: recorder,
      client,
      config: current,
      openVisit,
      notify,
      day: shiftDate(),
      remember: captureFeedback,
      ready: () => storageReady,
    });
  }
}

async function selectSession(next) {
  if (recorder) await recorder.close();
  current = next;
  client = new DataClient({ ...current, caseDemo: current.mode === 'mock' });
  recorder = null;
  storageReady = false;
  captureFeedback.message = '';
  captureFeedback.visitId = null;
  if (current.role === 'manager') {
    if (location.hash !== '#report' && !location.hash.startsWith('#report/visit/'))
      history.replaceState(null, '', '#report');
    render();
    return;
  }
  if (location.hash.startsWith('#report')) history.replaceState(null, '', '#shift');
  const sellerClient = client;
  recorder = createRecorder({
    scope: current.mode === 'mock' ? 'mock' : 'api:' + new URL(current.baseUrl || '/', location.origin).href,
    sellerId: current.sellerId,
    upload: (meta, audio) => sellerClient.submitVisit(meta, audio),
    onChange: () => window.dispatchEvent(new Event('skynet:queue')),
    onError: (error) => {
      captureFeedback.message = error.message;
      notify(error.message);
    },
  });
  const opening = recorder;
  render();
  try {
    await opening.open();
    if (opening === recorder) {
      storageReady = true;
      window.dispatchEvent(new Event('skynet:queue'));
    }
  } catch (error) {
    if (opening === recorder) {
      captureFeedback.message = error.message;
      window.dispatchEvent(new Event('skynet:queue'));
      notify(error.message);
    }
  }
}

async function switchDemoRole(role, preserveRoute = false) {
  if (current.mode !== 'mock' || role === current.role || switchingAccount) return;
  if (recorder?.active) {
    if (preserveRoute) history.replaceState(null, '', '#shift');
    notify('Сначала завершите запись.');
    return;
  }
  switchingAccount = true;
  try {
    const next = { ...current, role };
    if (!preserveRoute) history.replaceState(null, '', role === 'manager' ? '#report' : '#shift');
    await selectSession(next);
    saveSession(next);
  } catch (error) {
    notify(error.message);
  } finally {
    switchingAccount = false;
  }
}

accountSwitch.addEventListener('click', (event) => {
  const button = event.target.closest('button[data-account-role]');
  if (button) switchDemoRole(button.dataset.accountRole);
});

function openSettings(guided = false) {
  if (recorder?.active) {
    notify('Сначала завершите запись.');
    return;
  }
  configure(current, selectSession, { guided });
}

function takeConnectRoute() {
  if (location.hash !== '#connect') return false;
  history.replaceState(null, '', current.role === 'manager' ? '#report' : '#shift');
  return true;
}

for (const button of document.querySelectorAll('[data-settings]')) {
  button.innerHTML = icon('settings', 19) + (button.classList.contains('settings-link') ? ' Подключение' : '');
  button.onclick = () => openSettings();
}
window.addEventListener('hashchange', () => {
  if (location.hash === '#content') return;
  if (takeConnectRoute()) {
    render();
    openSettings(true);
    return;
  }
  if (current.mode === 'mock' && demoRouteRole() !== current.role) {
    switchDemoRole(demoRouteRole(), true);
    return;
  }
  render();
  main.focus({ preventScroll: true });
  window.scrollTo(0, 0);
});
updateNetwork();
const connectRequested = takeConnectRoute();
if (current.mode === 'mock') current = { ...current, role: demoRouteRole() };
selectSession(current).catch((error) => notify(error.message));
if (connectRequested) openSettings(true);
if ('serviceWorker' in navigator) {
  navigator.serviceWorker
    .register('./sw.js')
    .catch(() => notify('Оболочку для запуска без сети закешировать не удалось.'));
}
