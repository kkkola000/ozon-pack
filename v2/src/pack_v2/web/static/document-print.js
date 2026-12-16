/* A4 previews share the same durable dispatch mechanism as labels. */
(() => {
  const mounted = new WeakSet();
  function setup(root) {
    if (!root || mounted.has(root) || !window.PackPrinting) return;
    mounted.add(root);
    const spec = JSON.parse(root.dataset.a4Print);
    const button = root.querySelector('[data-a4-button], [data-print-sheet]');
    const status = root.querySelector('[data-a4-status]');
    const storageKey = () => 'pack-v2:a4:' + location.pathname + ':' + JSON.stringify(spec);
    if (spec.kind === 'returns:act') {
      root.addEventListener('return-act-updated', ({detail}) => { spec.basis = detail.print_basis; });
    }
    let busy = false, requestId, storageReady = true;
    try { requestId = sessionStorage.getItem(storageKey()); } catch (_) { storageReady = false; }
    if (requestId && !/^[a-f0-9-]{36}$/i.test(requestId)) requestId = null;
    const report = (message, state='') => {
      status.hidden = false; status.textContent = message; status.className = 'notice no-print ' + state;
    };
    async function print(manual) {
      if (busy) return;
      if (!manual && !storageReady) { report('Хранилище браузера недоступно. Нажмите «Печать А4» вручную.'); return; }
      busy = true; button.disabled = true;
      if (manual || !requestId) {
        requestId = window.PackPrinting.uuid();
        try { sessionStorage.setItem(storageKey(), requestId); } catch (_) {
          storageReady = false;
          if (!manual) { busy = false; button.disabled = false; report('Не удалось сохранить защиту от повторов. Нажмите «Печать А4» вручную.'); return; }
        }
      }
      try { await window.PackPrinting.document(spec, requestId, report); }
      finally { busy = false; button.disabled = false; }
    }
    button.addEventListener('click', () => print(true));
    const download = root.querySelector('[data-a4-download]');
    download?.addEventListener('click', async () => {
      if (download.disabled) return;
      download.disabled = true;
      try {
        const response = await fetch(download.dataset.a4Download, {signal:AbortSignal.timeout(30000)});
        if (!response.ok) {
          let message = response.status === 409 ? 'Лист заказов изменился. Обновите страницу перед сохранением' : [401, 403].includes(response.status) ? 'Проверьте вход и доступ к разделу «Сборка»' : 'Не удалось сохранить PDF';
          try { const data = await response.json(); if (typeof data.detail === 'string') message = data.detail; } catch (_) {}
          throw new Error(message);
        }
        if (!response.headers.get('content-type')?.startsWith('application/pdf')) throw new Error('Не удалось получить PDF. Проверьте вход в панель');
        const url = URL.createObjectURL(await response.blob());
        const link = document.createElement('a'); link.href = url; link.download = 'orders-sheet.pdf'; link.click();
        setTimeout(() => URL.revokeObjectURL(url), 60000);
        report('PDF сохранён');
      } catch (error) { report(error.message || 'Не удалось сохранить PDF', 'error'); }
      finally { download.disabled = false; }
    });
    if (root.dataset.a4Auto === 'true' && (spec.kind !== 'pack:sheet' || root.querySelector('tbody tr'))) print(false);
  }
  window.PackA4 = Object.freeze({attach: setup});
  const start = () => document.querySelectorAll('[data-a4-print]').forEach(setup);
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, {once:true});
  else queueMicrotask(start);
})();
