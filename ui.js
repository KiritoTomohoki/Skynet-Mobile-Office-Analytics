const paths = {
  mic: '<rect x="9" y="2.5" width="6" height="12" rx="3"/><path d="M5.5 10.5v1a6.5 6.5 0 0 0 13 0v-1M12 18v3m-3 0h6"/>',
  shift: '<path d="M3 10.5 12 3l9 7.5M5.5 9v11h13V9M10 20v-6h4v6"/>',
  visits: '<rect x="5" y="4.5" width="14" height="16" rx="2"/><path d="M9 3h6v3H9zM8.5 11h7m-7 4h5"/>',
  report: '<path d="M4 20h16M6 16v-5m5 5V4m5 12V8"/>',
  settings: '<path d="M3 7h8m5 0h5M3 17h3m5 0h10"/><circle cx="13.5" cy="7" r="2.5"/><circle cx="8.5" cy="17" r="2.5"/>',
  wifi: '<path d="M2.5 8.5a15 15 0 0 1 19 0M6 12a10 10 0 0 1 12 0m-9 3.5a5 5 0 0 1 6 0"/><circle cx="12" cy="19" r="1"/>',
  offline: '<path d="m3 3 18 18M3 8.5l2.5-1.7M10 5.6a15 15 0 0 1 11.5 2.9M6 12a10 10 0 0 1 3.4-1.7m4.6.3 4 1.4m-9 3.5a5 5 0 0 1 6 0"/><circle cx="12" cy="19" r="1"/>',
  pin: '<path d="M19 9c0 5-7 12-7 12S5 14 5 9a7 7 0 0 1 14 0Z"/><circle cx="12" cy="9" r="2.4"/>',
  calendar: '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M7 3v4m10-4v4M3 10h18"/>',
  arrow: '<path d="M5 12h14m-5-5 5 5-5 5"/>',
  chevron: '<path d="m9 6 6 6-6 6"/>', down: '<path d="m7 10 5 5 5-5"/>',
  stop: '<rect x="5" y="5" width="14" height="14" rx="2" fill="currentColor" stroke="none"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.5 2"/>',
  audio: '<path d="M3 10v4m4-9v14m5-17v20m5-15v10m4-7v4"/>',
  disk: '<path d="M4 4h12l4 4v12H4zM8 4v6h8V4M8 20v-7h8v7"/>',
  check: '<path d="m4 12 5 5L20 6"/>', back: '<path d="M20 12H4m6-6-6 6 6 6"/>',
  sync: '<path d="M20 5v5h-5M4 19v-5h5"/><path d="M19 9a7.5 7.5 0 0 0-13-3m-1 9a7.5 7.5 0 0 0 13 3"/>',
  layers: '<path d="m12 3 9 5-9 5-9-5 9-5Zm-9 9 9 5 9-5M3 16l9 5 9-5"/>',
  x: '<path d="m6 6 12 12M18 6 6 18"/>',
  quote: '<path d="M10 6H4v7h5c0 2-2 4-4 5m15-12h-6v7h5c0 2-2 4-4 5"/>',
  search: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4.5 4.5"/>',
  sliders: '<path d="M4 7h8m4 0h4M4 17h3m4 0h9"/><circle cx="14" cy="7" r="2"/><circle cx="9" cy="17" r="2"/>'
};
export function icon(name, size = 20) {
  return '<svg aria-hidden="true" width="'+ size +'" height="'+ size +'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">'+ (paths[name] || '') +'</svg>';
}
export const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
export const statusLabel = s => ({
  recording:'Идёт запись', local:'На устройстве', sending:'Загружается', sync_failed:'Ошибка отправки',
  queued:'Принято в очередь', processing:'Расшифровывается', awaiting_transcript:'Ждёт расшифровки',
  ready:'Готово', failed:'Ошибка обработки'
}[s] || s);
export const pointLabel = id => id === 'snt-demo' ? 'Выездная точка СНТ' : (id || 'Точка не указана');
export const regionLabel = id => ({'snt-leningrad':'Ленинградская область', 'snt-vyborg':'Выборгский район'}[id] || id || 'Регион не указан');
export const sellerLabel = id => ({'seller-demo':'Алина Морозова', 'seller-other':'Илья Лебедев'}[id] || id);
export const formatTime = (iso, timeZone) => new Date(iso).toLocaleTimeString('ru-RU', {hour:'2-digit',minute:'2-digit',timeZone:timeZone || undefined});
export const formatDate = date => new Date(date.slice(0,10)+'T12:00:00Z').toLocaleDateString('ru-RU',{day:'numeric',month:'long',timeZone:'UTC'});
export const outcomeLabel = o => ({application:'Заявка',refused:'Отказ',no_application:'Без заявки',unknown:'Исход неизвестен'}[o] || 'Исход неизвестен');
export const priceLabel = s => ({confirmed:'Цена подтверждена',mismatch:'Расхождение с прайсом',corrected:'Цена исправлена',insufficient_data:'Недостаточно сведений'}[s] || s);
export function priceSource(source) {
  try {
    const url = new URL(source);
    if (url.origin === 'https://skynet.ru' && !url.username && !url.password) {
      return `<a href="${esc(url.href)}" target="_blank" rel="noopener noreferrer">Прайс SkyNet</a>`;
    }
  } catch { /* The older experimental catalog is a repository path. */ }
  return esc(source || 'Не указан');
}
export function badge(s) {
  const tone = s === 'ready' ? ' good' : ['failed','sync_failed'].includes(s) ? ' bad' : ['processing','sending','awaiting_transcript','queued'].includes(s) ? ' pending' : '';
  return '<span class="status'+tone+'"><i></i>'+esc(statusLabel(s))+'</span>';
}
export function duration(ms) {
  const seconds = Math.max(0,Math.floor((ms || 0)/1000));
  return [Math.floor(seconds/3600),Math.floor(seconds/60)%60,seconds%60].map(n => String(n).padStart(2,'0')).join(':');
}
