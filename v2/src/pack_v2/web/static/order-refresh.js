(() => {
  const form = document.querySelector('[data-orders-refresh]');
  const filters = document.querySelector('.orders-filters');
  if (!form || !filters) return;
  const button = form.querySelector('button[type="submit"]');
  const key = 'pack-v2:order-refresh:' + document.body.dataset.downloadUser;
  const read = name => { try { return JSON.parse(sessionStorage.getItem(name)); } catch (_) { return null; } };
  const save = (name, value) => { try { value ? sessionStorage.setItem(name, JSON.stringify(value)) : sessionStorage.removeItem(name); } catch (_) {} };
  const refreshButton = (state, detail) => {
    form.setAttribute('aria-busy', String(state === 'loading'));
    window.PackUI.orderRefresh(button, state, detail);
  };
  const clock = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Europe/Moscow', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23'
  });
  const moscow = value => {
    const parts = clock.formatToParts(new Date(value));
    const part = name => parts.find(p => p.type === name).value;
    return `${part('year')}-${part('month')}-${part('day')}T${part('hour')}:${part('minute')}:${part('second')}`;
  };
  const matchesPeriod = row => {
    const expected = pending.requested;
    if (!expected) return true;
    if (!expected.since && !expected.until) {
      return row.mode === 'recent' && Date.parse(row.until) - Date.parse(row.since) === 7 * 86400000;
    }
    return row.mode === 'period'
      && (!expected.since || moscow(row.since) === expected.since + 'T00:00:00')
      && (!expected.until || moscow(row.until) === expected.until + 'T23:59:59');
  };
  async function request(url, options = {}) {
    const response = await fetch(url, { ...options, signal: AbortSignal.timeout(20000) });
    const data = await response.json().catch(() => null);
    if (!response.ok) {
      const error = new Error(typeof data?.detail === 'string' ? data.detail : 'Ошибка запроса (HTTP ' + response.status + ')');
      error.status = response.status;
      throw error;
    }
    if (data === null) throw new Error('Сервер вернул нечитаемый ответ');
    return data;
  }
  let pending = read(key), timer = null, successTimer = null, paused = false;
  const finish = (error, reload = false) => {
    pending = null;
    save(key, null);
    refreshButton(error ? 'failed' : 'done', error);
    if (reload) {
      save(key + ':result', {text:error, error:Boolean(error)});
      window.location.reload();
    }
  };
  async function poll() {
    if (!pending || paused) return;
    try {
      const query = new URLSearchParams();
      pending.ids.forEach(id => query.append('ids', id));
      const rows = await request('/api/v2/orders/sync?' + query);
      if (paused) return;
      if (!Array.isArray(rows) || rows.length !== pending.ids.length
          || rows.some(row => !pending.ids.includes(row.id))) {
        finish('Не удалось найти все задания загрузки. Проверьте состояние синхронизации.');
        return;
      }
      if (rows.some(row => !matchesPeriod(row))) {
        finish('Период задания не совпадает с выбранными датами. Обновите и перезапустите web и worker v2.');
        return;
      }
      const done = rows.filter(row => row.status === 'succeeded');
      const failed = rows.filter(row => ['failed', 'stale'].includes(row.status));
      if (!rows.some(row => ['queued', 'running', 'retrying'].includes(row.status))) {
        if (failed.length) finish(failed.map(row => row.error || 'Загрузка не завершена').join('. '), done.length > 0);
        else if (done.length === rows.length) finish('', true);
        else finish('Сервер вернул неизвестное состояние загрузки.');
        return;
      }
      if (button.title) refreshButton('loading');
    } catch (error) {
      if (paused) return;
      if ([401, 403].includes(error.status)) {
        finish('Не удалось проверить загрузку: ' + error.message);
        return;
      }
      refreshButton('loading', 'Не удалось проверить загрузку. Проверяем повторно.');
    }
    timer = setTimeout(poll, document.hidden ? 5000 : 1000);
  }
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (button.disabled) return;
    const values = Object.fromEntries(new FormData(filters));
    filters.elements.until.setCustomValidity(values.since && values.until && values.since > values.until
      ? 'Дата окончания периода не может быть раньше даты начала.' : '');
    if (!filters.reportValidity()) return;
    clearTimeout(successTimer);
    refreshButton('loading');
    try {
      const data = await request('/api/v2/orders/sync', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': form.elements.csrf.value },
        body: JSON.stringify({ account_id: values.account_id || null, since: values.since || null, until: values.until || null })
      });
      if (!Array.isArray(data.run_ids) || !data.run_ids.length) {
        finish('Нет доступных кабинетов для загрузки заказов.');
        return;
      }
      if (data.run_ids.length > 100) throw new Error('Слишком много кабинетов. Выберите один кабинет');
      pending = {
        ids: [...new Set(data.run_ids)],
        requested: { since: values.since || null, until: values.until || null }
      };
      save(key, pending);
      const url = new URL(window.location.href);
      url.search = new URLSearchParams(values).toString();
      history.replaceState(null, '', url);
      poll();
    } catch (error) {
      finish('Не удалось подтвердить запуск загрузки: ' + error.message);
    }
  });
  window.addEventListener('pagehide', () => { paused = true; clearTimeout(timer); });
  window.addEventListener('pageshow', () => { if (paused) { paused = false; poll(); } });
  const result = read(key + ':result');
  if (result) {
    save(key + ':result', null);
    if (result.error) refreshButton('failed', result.text);
    else {
      refreshButton('done');
      successTimer = setTimeout(() => refreshButton('idle'), 2000);
    }
  }
  if (pending && Array.isArray(pending.ids) && pending.ids.length && pending.ids.length <= 100) {
    refreshButton('loading');
    poll();
  }
})();
