/* A4 previews share the same durable dispatch mechanism as labels. */
(() => {
  function setup() {
    const root = document.querySelector('[data-a4-print]');
    if (!root || !window.PackPrinting) return;
    const spec = JSON.parse(root.dataset.a4Print);
    const button = root.querySelector('[data-a4-button], [data-print-sheet]');
    const status = root.querySelector('[data-a4-status]');
    const key = 'pack-v2:a4:' + location.pathname + ':' + JSON.stringify(spec);
    let busy = false, requestId, storageReady = true;
    try { requestId = sessionStorage.getItem(key); } catch (_) { storageReady = false; }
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
        try { sessionStorage.setItem(key, requestId); } catch (_) {
          storageReady = false;
          if (!manual) { busy = false; button.disabled = false; report('Не удалось сохранить защиту от повторов. Нажмите «Печать А4» вручную.'); return; }
        }
      }
      try { await window.PackPrinting.document(spec, requestId, report); }
      finally { busy = false; button.disabled = false; }
    }
    button.addEventListener('click', () => print(true));
    if (root.dataset.a4Auto === 'true' && (spec.kind !== 'pack:sheet' || root.querySelector('tbody tr'))) print(false);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', setup, {once:true});
  else queueMicrotask(setup);
})();
