(() => {
  const button = document.querySelector('[data-preview]');
  if (!button) return;
  const form = button.form;
  const status = form.querySelector('[data-preview-status]');
  const box = form.querySelector('.supply-preview');
  const body = box.querySelector('tbody');
  const fields = Array.from(form.querySelectorAll('[data-supplier-field]'));
  let pending;
  let preview;

  function invalidate() {
    pending?.abort();
    preview = null;
    box.hidden = true;
    body.replaceChildren();
    status.textContent = '';
    button.disabled = false;
  }

  function mapped(field, col) {
    const value = field.value.trim();
    if (!value) return false;
    if (preview.xml || form.elements.positional.value === 'false') return value === col.name;
    return value.toUpperCase() === col.letter || (/^\d+$/.test(value) && Number(value) === col.number);
  }

  function update() {
    if (!preview) return;
    const matched = new Set();
    preview.columns.forEach((col, index) => {
      const labels = fields.filter(field => mapped(field, col));
      labels.forEach(field => matched.add(field));
      body.rows[index].cells[3].textContent = labels.map(field => field.dataset.supplierField).join(', ') || '—';
      body.rows[index].classList.toggle('mapped', labels.length > 0);
    });
    const missing = fields.filter(field => field.value.trim() && !matched.has(field));
    status.textContent = missing.length
      ? 'Не найдены поля: ' + missing.map(field => field.dataset.supplierField).join(', ')
      : 'Столбцов: ' + preview.columns.length + ' · Сопоставлено полей: ' + matched.size;
    status.classList.toggle('preview-error', missing.length > 0);
  }

  for (const key of ['header', 'link', 'file']) form.elements[key].addEventListener('input', invalidate);
  form.elements.positional.addEventListener('change', update);
  fields.forEach(field => field.addEventListener('input', update));
  button.addEventListener('click', async () => {
    if (!form.elements.header.reportValidity() || !form.elements.link.reportValidity()) return;
    invalidate();
    const controller = pending = new AbortController();
    button.disabled = true;
    status.classList.remove('preview-error');
    status.textContent = 'Читаем прайс…';
    try {
      const response = await fetch('/replenishment/preview', {
        method: 'POST', body: new FormData(form), signal: controller.signal
      });
      const data = await response.json();
      if (controller.signal.aborted) return;
      if (!response.ok) throw new Error(data.detail || 'Не удалось прочитать прайс');
      preview = data;
      const fragment = document.createDocumentFragment();
      for (const col of data.columns) {
        const tr = document.createElement('tr');
        tr.insertCell().textContent = col.letter + ' · ' + col.number;
        tr.insertCell().textContent = col.name || '—';
        tr.insertCell().textContent = col.samples.map(value => value || '—').join('  /  ');
        tr.insertCell();
        fragment.append(tr);
      }
      body.replaceChildren(fragment);
      box.hidden = false;
      update();
    } catch (err) {
      if (controller.signal.aborted) return;
      status.classList.add('preview-error');
      status.textContent = err instanceof SyntaxError || err instanceof TypeError
        ? 'Не удалось получить предпросмотр. Проверьте файл и обновите страницу.' : err.message;
    } finally {
      if (!controller.signal.aborted) button.disabled = false;
    }
  });
})();
