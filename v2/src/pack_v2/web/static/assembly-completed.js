(() => {
  const root = document.querySelector('[data-assembly]');
  const trigger = root?.querySelector('[data-completed-open]');
  const dialog = document.querySelector('[data-completed-dialog]');
  if (!trigger || !dialog) return;

  const close = dialog.querySelector('[data-completed-close]');
  const content = dialog.querySelector('[data-completed-content]');
  const footer = dialog.querySelector('[data-completed-footer]');
  const message = dialog.querySelector('[data-completed-message]');
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const url = new URL('/pack/completed-today', location.origin);
  if (root.dataset.account) url.searchParams.set('account_id', root.dataset.account);
  let loading, resetting = false;

  function notice(text, error = false) {
    footer.hidden = !text;
    message.textContent = text;
    message.classList.toggle('error', error);
  }

  async function load() {
    loading?.abort();
    const request = new AbortController();
    loading = request;
    const timer = setTimeout(() => request.abort(), 15000);
    content.setAttribute('aria-busy', 'true');
    content.textContent = 'Загружаем собранные заказы…';
    try {
      const response = await fetch(url, {signal: request.signal});
      if (!response.ok || response.redirected) throw Error('Не удалось загрузить собранные заказы');
      const parsed = new DOMParser().parseFromString(await response.text(), 'text/html');
      const list = parsed.querySelector('[data-completed-list]');
      if (!list) throw Error('Не удалось загрузить собранные заказы');
      if (dialog.open && loading === request) content.replaceChildren(list);
    } catch {
      if (dialog.open && loading === request) {
        content.textContent = 'Не удалось загрузить список. Закройте окно и попробуйте снова.';
      }
    } finally {
      clearTimeout(timer);
      if (loading === request) {
        loading = null;
        content.removeAttribute('aria-busy');
      }
    }
  }

  trigger.addEventListener('click', () => {
    notice('');
    dialog.showModal();
    document.body.classList.add('orders-sheet-is-open');
    load();
  });

  content.addEventListener('click', async event => {
    const button = event.target.closest('[data-reset-completed]');
    if (!button || resetting) return;
    const posting = button.dataset.postingNumber;
    if (!window.confirm(`Снять отметку о сборке отправления ${posting} в панели?`)) return;
    resetting = true;
    button.disabled = true;
    notice('Снимаем отметку…');
    try {
      const response = await fetch('/api/v2/assembly/completed/' + button.dataset.resetCompleted + '/reset', {
        method: 'POST',
        signal: AbortSignal.timeout(15000),
        headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf},
        body: JSON.stringify({account_id: root.dataset.account || null}),
      });
      if (!response.ok || response.redirected) {
        const result = await response.json().catch(() => null);
        throw Error(typeof result?.detail === 'string' ? result.detail : 'Не удалось снять отметку');
      }
      root.dispatchEvent(new Event('assembly-board-change'));
      window.PackNavigation?.refresh();
      if (dialog.open) {
        notice(`Отметка снята у отправления ${posting}`);
        close.focus();
        await load();
      }
    } catch (error) {
      if (dialog.open) notice(error.message || 'Не удалось снять отметку', true);
    } finally {
      resetting = false;
      button.disabled = false;
    }
  });

  close.addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => {
    loading?.abort();
    content.replaceChildren();
    document.body.classList.remove('orders-sheet-is-open');
    root.dispatchEvent(new Event('assembly-focus-scanner'));
  });
})();
