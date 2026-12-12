/* Only marked list filters submit automatically; scanners and editors stay explicit. */
(() => {
  const textField = field => field instanceof HTMLInputElement && ['text', 'search'].includes(field.type);
  document.querySelectorAll('form[data-auto-filters]').forEach((form, index) => {
    const since = form.elements.namedItem('since'), until = form.elements.namedItem('until');
    const values = () => new URLSearchParams(new FormData(form)).toString();
    const applied = values();
    const key = 'pack-v2:filter-focus:' + document.body.dataset.downloadUser + ':' + location.pathname + ':' + index;
    let timer = null, submitting = false, composing = false, automatic = false;
    const clear = () => { clearTimeout(timer); timer = null; };
    const validate = () => {
      if (since && until) until.setCustomValidity(since.value && until.value && since.value > until.value
        ? 'Дата окончания периода не может быть раньше даты начала.' : '');
    };
    const control = event => {
      const field = event.target;
      return field?.form === form && field.name && !field.disabled && !field.readOnly
        && (textField(field) || field.matches('select, input[type="date"], input[type="checkbox"], input[type="radio"]'))
        ? field : null;
    };
    function apply() {
      clear(); validate();
      if (submitting || composing || values() === applied || !form.checkValidity()) return;
      automatic = true;
      try { form.requestSubmit(); } finally { automatic = false; }
    }
    const schedule = () => { clear(); timer = setTimeout(apply, 500); };
    form.addEventListener('input', event => {
      const field = control(event); if (!field) return;
      validate();
      if (textField(field) && !event.isComposing && !composing) schedule();
    });
    form.addEventListener('change', event => {
      const field = control(event); if (!field) return;
      validate();
      if (textField(field)) { if (!composing) schedule(); }
      else apply();
    });
    form.addEventListener('compositionstart', event => {
      if (control(event)) { composing = true; clear(); }
    });
    form.addEventListener('compositionend', event => {
      if (control(event)) { composing = false; schedule(); }
    });
    form.addEventListener('submit', event => {
      clear(); validate();
      if (submitting || !form.checkValidity()) { event.preventDefault(); return; }
      submitting = true;
      form.setAttribute('aria-busy', 'true');
      const focused = document.activeElement;
      if (automatic && textField(focused) && focused.form === form) {
        try {
          sessionStorage.setItem(key, JSON.stringify({name: focused.name, start: focused.selectionStart,
            end: focused.selectionEnd, at: Date.now()}));
        } catch (_) { /* Filtering works when browser storage is unavailable. */ }
      }
    });
    window.addEventListener('pagehide', clear);
    window.addEventListener('pageshow', () => { submitting = false; form.removeAttribute('aria-busy'); });
    validate();
    try {
      const saved = JSON.parse(sessionStorage.getItem(key));
      sessionStorage.removeItem(key);
      const field = saved && form.elements.namedItem(saved.name);
      if (saved && Date.now() - saved.at < 15000 && textField(field) && !field.disabled) {
        field.focus({preventScroll: true});
        field.setSelectionRange(saved.start, saved.end);
      }
    } catch (_) { /* No focus restoration is needed on the first visit. */ }
  });
})();
