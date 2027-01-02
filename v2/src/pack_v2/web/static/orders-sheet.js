/* A fresh local snapshot in a dialog; printing keeps the existing one-use dispatch. */
(() => {
  const trigger = document.querySelector('[data-orders-sheet]');
  const dialog = document.querySelector('[data-orders-sheet-dialog]');
  if (!trigger || !dialog) return;
  const content = dialog.querySelector('[data-orders-sheet-content]');
  const returns = trigger.dataset.ordersSheet === 'returns';
  const sheet = returns ? 'лист возвратов' : 'лист заказов';
  const section = returns ? 'Возвраты' : 'Сборка';
  let pending;

  function message(text, error = false) {
    const note = document.createElement('p');
    note.className = 'notice orders-sheet-loading' + (error ? ' error' : ' is-loading');
    note.setAttribute('role', 'status'); note.textContent = text;
    content.replaceChildren(note);
  }
  trigger.addEventListener('click', async event => {
    event.preventDefault();
    if (dialog.open) return;
    const controller = new AbortController(); pending = controller;
    message(`Готовим ${sheet}…`);
    dialog.showModal(); document.body.classList.add('orders-sheet-is-open');
    const url = new URL(trigger.href); url.searchParams.set('preview', 'true');
    const timer = setTimeout(() => controller.abort(), 30000);
    try {
      const response = await fetch(url, {signal:controller.signal});
      if (response.redirected || [401, 403].includes(response.status)) throw new Error(`Проверьте вход и доступ к разделу «${section}»`);
      if (!response.ok) throw new Error(`Не удалось загрузить ${sheet}. Закройте окно и попробуйте снова`);
      const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
      const preview = doc.querySelector('[data-a4-print]');
      if (!preview) throw new Error(`Не удалось получить ${sheet}. Обновите страницу и попробуйте снова`);
      if (!dialog.open || pending !== controller) return;
      content.replaceChildren(preview);
      window.PackA4.attach(preview);
    } catch (error) {
      if (dialog.open && pending === controller) message(controller.signal.aborted ? `Слишком долго загружается ${sheet}. Закройте окно и попробуйте снова` : error.message, true);
    } finally { clearTimeout(timer); if (pending === controller) pending = null; }
  });
  dialog.querySelector('[data-orders-sheet-close]').addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => {
    pending?.abort(); pending = null; content.replaceChildren();
    document.body.classList.remove('orders-sheet-is-open');
    document.querySelector('[data-assembly]')?.dispatchEvent(new Event('assembly-focus-scanner'));
  });
})();
