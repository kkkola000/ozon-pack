(() => {
  const root = document.querySelector('.rc-load');
  if (!root) return;
  const account = root.dataset.account;
  const load = root.querySelector('[data-load-orders]');
  const start = load.querySelector('button[type=submit]');
  const notice = document.querySelector('[data-rc-notice]');
  const summary = root.querySelector('[data-sync-summary]');
  const upload = document.querySelector('[data-import]');
  const clear = document.querySelector('[data-delete]');
  const clearOrders = document.querySelector('[data-clear-orders]');
  const openClearOrders = root.querySelector('[data-open-clear-orders]');
  const day = value => value.split('-').reverse().join('.');
  const clock = new Intl.DateTimeFormat('ru-RU', {timeZone:'Europe/Moscow', hour:'2-digit', minute:'2-digit', second:'2-digit'});
  let pending = root.dataset.pending === '1';
  let timer;
  function message(text, error = false) {
    notice.className = error ? 'notice error' : 'notice';
    notice.textContent = text;
  }
  async function request(url, form, reset = false) {
    const body = form ? new FormData(form) : null;
    if (reset) body.set("reset","true");
    const response = await fetch(url, form ? {method:'POST', body} : {cache:'no-store'});
    if (response.status === 413) throw new Error('Выберите файл XLSX до 5 МБ');
    const data = await response.json().catch(() => null);
    if (!response.ok || !data) {
      const error = new Error(data?.detail || 'Не удалось получить ответ панели');
      error.status = response.status;
      throw error;
    }
    return data;
  }
  const refresh = () => {
    const url = new URL(location.href);
    url.searchParams.set('account_id', account);
    location.replace(url.href);
  };
  async function poll() {
    if (!pending) return;
    try {
      const run = await request('/api/v2/reconciliation/sync?account_id=' + account);
      if (!['queued','running','retrying'].includes(run.status)) {
        if (!document.querySelector('.rc dialog[open]')) return refresh();
      } else {
        const title = {queued:'В очереди',running:'Загрузка',retrying:'Ожидает повтора'}[run.status];
        summary.textContent = title + ' · ' + day(run.since) + ' — ' + day(run.until) + ' · Отправлений ' + run.items;
        message((run.error || '') + (run.retry_at ? ' · Повтор в ' + clock.format(new Date(run.retry_at)) + ' МСК' : ''));
      }
    } catch (error) {
      message(error.message, true);
      if ([401,403,404].includes(error.status)) return;
    }
    timer = setTimeout(poll, document.hidden ? 8000 : 2200);
  }
  window.addEventListener('pagehide', () => clearTimeout(timer));
  window.addEventListener('pageshow', event => { if (event.persisted && pending) poll(); });
  if (pending) poll();

  const {since, until} = load.elements;
  const validate = () => until.setCustomValidity(since.value && until.value && since.value > until.value
    ? 'Дата окончания раньше даты начала' : '');
  load.addEventListener('input', validate);
  load.addEventListener('submit', async event => {
    event.preventDefault();
    validate();
    if (pending || !load.reportValidity()) return;
    const wasDisabled = openClearOrders.disabled;
    start.disabled = openClearOrders.disabled = true;
    try {
      await request(load.action, load);
      pending = true;
      poll();
    } catch (error) {
      start.disabled = false;
      openClearOrders.disabled = wasDisabled;
      message(error.message, true);
    }
  });

  document.querySelectorAll('[data-pick-day]').forEach(button => {
    button.addEventListener('click', () => {
      if (start.disabled) return;
      since.value = until.value = button.dataset.pickDay;
      validate();
      start.focus();
      root.scrollIntoView({block:'center'});
    });
  });
  function open(dialog) {
    dialog.querySelector('[role=alert]').textContent = '';
    dialog.showModal();
  }
  document.querySelector('[data-open-import]').addEventListener('click', () => open(upload));
  document.querySelectorAll('[data-clear]').forEach(button => {
    button.addEventListener('click', () => {
      const form = clear.querySelector('form');
      form.elements.number.value = button.dataset.clear;
      form.elements.digest.value = button.dataset.digest;
      clear.querySelector('[data-report-name]').textContent = '№ ' + button.dataset.clear + ' · ' + button.dataset.period;
      open(clear);
    });
  });
  const orderForm = clearOrders.querySelector('form');
  const orderSubmit = orderForm.querySelector('button[type=submit]');
  const periodOption = orderForm.querySelector('[value=period]');
  const allOption = orderForm.querySelector('[value=all]');
  function selectScope() {
    const selected = orderForm.querySelector('input[name=scope]:checked');
    orderForm.elements.digest.value = selected?.dataset.digest || '';
    orderForm.elements.since.disabled = orderForm.elements.until.disabled = selected !== periodOption;
    orderSubmit.disabled = !selected || selected.disabled;
    orderSubmit.textContent = selected ? 'Очистить заказы · ' + selected.dataset.count : 'Очистить заказы';
  }
  orderForm.addEventListener('change', selectScope);
  openClearOrders.addEventListener('click', async () => {
    validate();
    if (pending || ((since.value || until.value) && !load.reportValidity())) return;
    const from = since.value, to = until.value;
    const params = new URLSearchParams({account_id:account, since:from, until:to});
    openClearOrders.disabled = start.disabled = true;
    try {
      const data = await request('/api/v2/reconciliation/clear-orders/preview?' + params);
      orderForm.elements.since.value = from;
      orderForm.elements.until.value = to;
      clearOrders.querySelector('[data-order-dates]').textContent = data.period
        ? day(from) + ' — ' + day(to) : 'Укажите даты в поле «Период загрузки»';
      clearOrders.querySelector('[data-period-count]').textContent = data.period?.count ?? '—';
      clearOrders.querySelector('[data-total-count]').textContent = data.all.count;
      for (const option of [periodOption, allOption]) {
        const preview = data[option.value];
        option.disabled = !preview?.count;
        option.dataset.digest = preview?.digest || '';
        option.dataset.count = preview?.count || 0;
        option.checked = option === periodOption && !option.disabled;
      }
      selectScope();
      open(clearOrders);
    } catch (error) {
      message(error.message, true);
    } finally {
      openClearOrders.disabled = start.disabled = false;
    }
  });
  const editor = document.querySelector('[data-status-editor]');
  const restore = editor.querySelector('[data-default-status]');
  document.querySelectorAll('[data-edit-status]').forEach(button => {
    button.addEventListener('click', () => {
      const {editStatus, version, label, color, custom, line, posting, sku} = button.dataset;
      const fields = editor.querySelector('form').elements;
      fields.version.value = version;
      fields.version.disabled = !version;
      fields.posting.value = posting || '';
      fields.sku.value = sku || '';
      restore.textContent = posting ? 'Снять ручную отметку' : 'Вернуть статус из отчёта';
      fields.kind.value = editStatus;
      fields.label.value = label;
      fields.color.value = color;
      restore.hidden = custom !== '1';
      editor.querySelector('h2').textContent = editStatus === 'sale' ? 'Статус реализации' : 'Статус возврата';
      editor.querySelector('[data-status-line]').textContent = line;
      open(editor);
      fields.label.select();
    });
  });
  for (const dialog of [upload,clear,clearOrders,editor]) {
    const form = dialog.querySelector('form');
    const submit = form.querySelector('button[type=submit]');
    const cancel = dialog.querySelector('[data-dismiss]');
    cancel.addEventListener('click', () => dialog.close());
    dialog.addEventListener('cancel', event => { if (cancel.disabled) event.preventDefault(); });
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (submit.disabled || cancel.disabled) return;
      const error = form.querySelector('[role=alert]');
      error.textContent = '';
      submit.disabled = cancel.disabled = true;
      if (dialog === editor) restore.disabled = true;
      try {
        const response = request(form.action, form, event.submitter === restore);
        if (dialog === clearOrders) clearOrders.querySelector('fieldset').disabled = true;
        const data = await response;
        if (dialog === editor) return location.reload();
        if (data.duplicate) {
          dialog.close();
          message('Отчёт № ' + data.number + ' уже загружен. Отправлений ' + data.postings + '.');
          return;
        }
        const url = new URL(location.href);
        url.searchParams.set('account_id', account);
        if (dialog === clear && url.searchParams.get('report') === form.elements.number.value) {
          url.searchParams.delete('report');
        }
        url.searchParams.delete('page');
        location.assign(url.href);
      } catch (e) {
        error.textContent = e.message;
      } finally {
        submit.disabled = cancel.disabled = false;
        if (dialog === editor) restore.disabled = false;
        if (dialog === clearOrders) clearOrders.querySelector('fieldset').disabled = false;
      }
    });
  }
})();
