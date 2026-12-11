(() => {
  const root = document.querySelector('[data-economics]');
  if (!root) return;

  const period = root.querySelector('[data-economics-period]');
  const editor = root.querySelector('[data-economics-editor]');
  const formatter = new Intl.NumberFormat('ru-RU', {
    style: 'currency', currency: 'RUB', minimumFractionDigits: 0, maximumFractionDigits: 2,
  });
  const money = cents => Number.isFinite(cents) ? formatter.format(cents / 100) : '—';
  let dirty = false;

  period.addEventListener('change', () => period.requestSubmit());
  period.addEventListener('submit', event => {
    if (dirty && !window.confirm('Отменить несохранённые изменения и открыть другой месяц?')) {
      event.preventDefault();
      period.reset();
    } else {
      dirty = false;
    }
  });
  if (!editor) return;

  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const fieldset = editor.querySelector('fieldset');
  const edit = root.querySelector('[data-economics-edit]');
  const save = editor.querySelector('[data-economics-save]');
  const reset = editor.querySelector('[data-economics-reset]');
  const template = root.querySelector('[data-entry-template]');
  const groups = [...root.querySelectorAll('[data-economics-group]')];
  const maxRows = Number(root.dataset.maxRows);
  const maxAmount = Number(root.dataset.maxAmount);
  const amountInput = new Intl.NumberFormat('ru-RU', {minimumFractionDigits: 2, maximumFractionDigits: 2});
  const notice = root.querySelector('[data-economics-status]');

  function message(target, text, error = false) {
    target.textContent = text;
    target.classList.toggle('error', error);
    target.hidden = !text;
  }

  function setEditing(editing) {
    root.toggleAttribute('data-economics-editing', editing);
    fieldset.disabled = !editing;
    edit.setAttribute('aria-expanded', String(editing));
    if (editing) editor.querySelector('[data-entry-name], [data-add-entry]').focus();
    else edit.focus();
  }

  edit.addEventListener('click', () => {
    message(notice, '');
    setEditing(true);
  });

  async function request(path, method, body, json = false) {
    const response = await fetch(path, {
      method, body, signal: AbortSignal.timeout(20000),
      headers: json ? {'X-CSRF-Token': csrf, 'Content-Type': 'application/json'} : {'X-CSRF-Token': csrf},
    });
    const result = await response.json().catch(() => null);
    if (!response.ok || !result) {
      const fallback = response.status === 413 ? 'Файл или отчёт слишком большой' : 'Не удалось выполнить запрос';
      throw Error(typeof result?.detail === 'string' ? result.detail : fallback);
    }
    return result;
  }

  function cents(value) {
    const text = value.replace(/[\s₽]/g, '').replace(',', '.');
    if (!/^\d+(\.\d{1,2})?$/.test(text)) return NaN;
    const [whole, fraction = ''] = text.split('.');
    const amount = Number(whole) * 100 + Number(fraction.padEnd(2, '0'));
    return Number.isSafeInteger(amount) && amount <= maxAmount ? amount : NaN;
  }

  function read(group) {
    return [...group.querySelectorAll('[data-economics-row]')].map(row => ({
      type: group.dataset.economicsGroup,
      name: row.querySelector('[data-entry-name]').value.trim(),
      amount: cents(row.querySelector('[data-entry-amount]').value),
    }));
  }

  function totals() {
    let net = 0;
    for (const group of groups) {
      const rows = read(group);
      const sum = rows.reduce((total, row) => total + row.amount, 0);
      const signed = group.dataset.economicsGroup === 'expense' && sum ? -sum : sum;
      group.querySelector('[data-economics-total]').textContent = money(signed);
      group.querySelector('[data-economics-empty]').hidden = rows.length > 0;
      net += signed;
    }
    const balance = root.querySelector('[data-economics-net]');
    balance.textContent = money(net);
    balance.dataset.negative = String(net < 0);
  }

  function changed() {
    dirty = true;
    save.disabled = false;
    totals();
    message(notice, 'Есть несохранённые изменения');
  }

  function add(entries) {
    if (root.querySelectorAll('[data-economics-row]').length + entries.length > maxRows) {
      return false;
    }
    let firstInput;
    for (const entry of entries) {
      const row = template.content.firstElementChild.cloneNode(true);
      const input = row.querySelector('[data-entry-name]');
      firstInput ??= input;
      input.value = entry.name;
      row.querySelector('[data-entry-amount]').value = amountInput.format(entry.amount / 100);
      const group = groups.find(item => item.dataset.economicsGroup === entry.type);
      group.querySelector('[data-economics-entries]').append(row);
    }
    changed();
    firstInput?.focus();
    return true;
  }

  editor.addEventListener('input', changed);
  editor.addEventListener('click', event => {
    const button = event.target.closest('button');
    const group = button?.closest('[data-economics-group]');
    if (button?.matches('[data-add-entry]')) {
      if (!add([{type: group.dataset.economicsGroup, name: '', amount: 0}])) {
        message(notice, `В отчёте может быть до ${maxRows} строк`, true);
      }
    } else if (button?.matches('[data-remove-entry]')) {
      const row = button.closest('[data-economics-row]');
      const neighbour = row.nextElementSibling || row.previousElementSibling;
      row.remove();
      changed();
      (neighbour?.querySelector('[data-entry-name]') || group.querySelector('[data-add-entry]')).focus();
    }
  });

  editor.addEventListener('submit', async event => {
    event.preventDefault();
    if (fieldset.disabled) return;
    const rows = groups.flatMap(read);
    if (rows.some(row => !row.name || !Number.isFinite(row.amount))) {
      message(notice, 'Заполните названия и укажите суммы без минуса, с точностью до копеек', true);
      return;
    }
    fieldset.disabled = true;
    try {
      const result = await request(`/api/v2/economics/${root.dataset.year}/${root.dataset.month}`, 'PUT',
        JSON.stringify({revision: Number(root.dataset.revision), rows}), true);
      root.dataset.revision = result.revision;
      editor.querySelectorAll('[data-economics-row]').forEach((element, index) => {
        const row = result.rows[index];
        element.querySelector('[data-display-name]').textContent = row.name;
        const amount = row.type === 'expense' && row.amount ? -row.amount : row.amount;
        element.querySelector('[data-display-amount]').textContent = money(amount);
      });
      dirty = false;
      save.disabled = true;
      setEditing(false);
      message(notice, 'Отчёт сохранён');
    } catch (error) {
      message(notice, error.message || 'Отчёт не сохранён', true);
    } finally {
      fieldset.disabled = !root.hasAttribute('data-economics-editing');
    }
  });

  reset.addEventListener('click', () => {
    if (!dirty) {
      message(notice, '');
      setEditing(false);
    } else if (window.confirm('Отменить несохранённые изменения?')) {
      dirty = false;
      window.location.reload();
    }
  });
  window.addEventListener('beforeunload', event => {
    if (dirty) {
      event.preventDefault();
      event.returnValue = '';
    }
  });

  const dialog = root.querySelector('[data-economics-import]');
  const importer = dialog.querySelector('form');
  const importNotice = dialog.querySelector('[data-economics-import-status]');
  const list = dialog.querySelector('[data-economics-import-rows]');
  const sheet = importer.elements.sheet;
  const apply = dialog.querySelector('[data-apply-economics-import]');
  const check = importer.querySelector('button[type=submit]');
  let epoch = 0;
  let pending = [];

  function clearPreview() {
    epoch += 1;
    pending = [];
    list.replaceChildren();
    list.hidden = apply.disabled = true;
    message(importNotice, '');
  }

  function sheets(names, selected = '1') {
    sheet.replaceChildren(...names.map((name, index) => new Option(name, index + 1)));
    sheet.value = selected;
    sheet.disabled = sheet.closest('[data-import-sheet]').hidden = names.length === 0;
  }

  root.querySelector('[data-open-economics-import]').addEventListener('click', () => {
    importer.reset();
    sheets([]);
    clearPreview();
    dialog.showModal();
  });
  dialog.querySelector('[data-close-economics-import]').addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', clearPreview);
  importer.addEventListener('change', event => {
    if (event.target === importer.elements.file) sheets([]);
    clearPreview();
  });
  importer.addEventListener('submit', async event => {
    event.preventDefault();
    clearPreview();
    const version = epoch;
    const selected = sheet.value || '1';
    check.disabled = true;
    try {
      const result = await request('/api/v2/economics/import', 'POST', new FormData(importer));
      if (!dialog.open || epoch !== version) return;
      sheets(result.sheets, selected);
      if (result.error) {
        message(importNotice, result.error, true);
        return;
      }
      pending = result.rows;
      const invalid = result.invalid_rows;
      const invalidText = invalid.length ? ` Ошибки в строках (${invalid.length}): ${invalid.slice(0, 10).join(', ')}${invalid.length > 10 ? '…' : ''}.` : '';
      message(importNotice, `К добавлению: ${pending.length}.${pending.length > 20 ? ' Показаны первые 20.' : ''}${invalidText}`);
      for (const row of pending.slice(0, 20)) {
        const item = document.createElement('li');
        item.textContent = `${row.name} · ${money(row.type === 'expense' ? -row.amount : row.amount)}`;
        list.append(item);
      }
      list.hidden = apply.disabled = pending.length === 0;
    } catch (error) {
      if (dialog.open && epoch === version) message(importNotice, error.message || 'Не удалось прочитать таблицу', true);
    } finally {
      check.disabled = false;
    }
  });
  apply.addEventListener('click', () => {
    if (!add(pending)) {
      message(importNotice, `Вместе с новыми записями отчёт превысит ${maxRows} строк`, true);
      return;
    }
    dialog.close();
  });
})();
