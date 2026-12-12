(() => {
  const root = document.querySelector('[data-wb-order]');
  if (!root) return;
  const shipment = root.dataset.wbOrder;
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const code = root.querySelector('[data-wb-code]');
  const contact = root.querySelector('[data-wb-contact]');
  const notice = root.querySelector('[data-wb-notice]');
  const resume = root.querySelector('[data-wb-resume]');
  const actions = [...root.querySelectorAll('[data-wb-action]')];
  const key = 'pack-v2:wb-operation:' + document.body.dataset.downloadUser + ':' + shipment;
  let pending;
  try { pending = JSON.parse(sessionStorage.getItem(key)); } catch (_) {}
  resume.hidden = !pending;

  function message(value, failed = false) {
    notice.hidden = false;
    notice.classList.toggle('error', failed);
    notice.textContent = value;
  }

  async function request(path, payload) {
    const response = await fetch('/api/v2/order-operations' + path, {
      method: 'POST', signal: AbortSignal.timeout(15000),
      headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf},
      body: JSON.stringify(payload),
    });
    const data = await response.json();
    if (!response.ok) {
      const failure = new Error(typeof data.detail === 'string' ? data.detail : 'Не удалось выполнить действие');
      failure.status = response.status;
      throw failure;
    }
    return data;
  }

  function commandId() {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = bytes[6] & 15 | 64;
    bytes[8] = bytes[8] & 63 | 128;
    const hex = Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('');
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  }

  function remember(value) {
    pending = value;
    if (value) sessionStorage.setItem(key, JSON.stringify(value));
    else sessionStorage.removeItem(key);
    resume.hidden = !value;
  }

  async function execute(action) {
    if (pending && action && action !== pending.action) {
      message('Сначала проверьте результат предыдущего действия', true);
      return;
    }
    const selected = pending?.action || action;
    const buyerCode = code?.value.trim() || '';
    if (!pending?.ids && selected !== 'dispatch' && !/^[0-9]{1,16}$/.test(buyerCode)) {
      message('Введите код подтверждения из приложения покупателя', true);
      code?.focus();
      return;
    }
    [...actions, resume].forEach(button => button.disabled = true);
    try {
      if (!pending) remember({action: selected, command_id: commandId()});
      if (!pending.ids) {
        const data = await request('', {
          ...pending, shipment_ids: [shipment],
          ...(selected === 'dispatch' ? {} : {confirmation_code: buyerCode}),
        });
        remember({...pending, ids: data.operation_ids});
        if (code) code.value = '';
      } else {
        await request('/recheck', {ids: pending.ids});
      }
      for (let i = 0; i < 20; i++) {
        const [row] = await request('/status', {ids: pending.ids});
        if (row.status === 'succeeded') {
          remember(null);
          location.reload();
          return;
        }
        const done = ['failed', 'stale'].includes(row.status);
        message(row.message, done || row.status === 'uncertain');
        if (done) {
          remember(null);
          return;
        }
        if (row.status === 'uncertain') return;
        await new Promise(resolve => setTimeout(resolve, 1250));
      }
      message('Wildberries обрабатывает запрос. Проверьте результат позже.');
    } catch (error) {
      if (!pending?.ids && [400, 403, 404, 409, 422].includes(error.status)) remember(null);
      message(error.message, true);
    } finally {
      [...actions, resume].forEach(button => button.disabled = false);
    }
  }

  actions.forEach(button => button.addEventListener('click', () => execute(button.dataset.wbAction)));
  resume.addEventListener('click', () => execute());
  contact?.addEventListener('click', async () => {
    const result = root.querySelector('[data-wb-contact-result]');
    contact.disabled = true;
    result.hidden = false;
    result.textContent = 'Запрашиваем контакт…';
    try {
      const response = await fetch(`/api/v2/orders/${shipment}/wildberries-contact`, {
        signal: AbortSignal.timeout(15000), cache: 'no-store',
      });
      const data = await response.json();
      if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Не удалось получить контакт');
      result.textContent = data.phone
        ? [data.name, data.phone, data.extension && 'доб. ' + data.extension].filter(Boolean).join(' · ')
        : 'Wildberries ещё не предоставил телефон покупателя';
    } catch (error) {
      result.textContent = error.message;
    } finally {
      contact.disabled = false;
    }
  });
})();
