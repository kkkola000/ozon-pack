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
  const columns = editor.querySelector('[data-economics-blocks]');
  const groups = () => [...columns.querySelectorAll('[data-economics-group]')];
  const addBlockButton = editor.querySelector('[data-add-block]');
  const blockTemplate = root.querySelector('[data-block-template]');
  const maxRows = Number(root.dataset.maxRows);
  const maxAmount = Number(root.dataset.maxAmount);
  const amountInput = new Intl.NumberFormat('ru-RU', {minimumFractionDigits: 2, maximumFractionDigits: 2});
  const notice = root.querySelector('[data-economics-status]');
  const existingIds = new Set([
    ...groups().map(group => group.dataset.blockId),
    ...[...columns.querySelectorAll('[data-cell-id]')].map(row => row.dataset.cellId),
  ]);
  const availableIds = [...root.dataset.cellLetters].flatMap(first =>
    [...root.dataset.cellSuffix].map(last => first + last)).filter(id => !existingIds.has(id));
  let nextId = 0;
  let calculationTimer;
  let calculation = null;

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

  async function request(path, method, body, {json = false, signal} = {}) {
    const timeout = AbortSignal.timeout(20000);
    const response = await fetch(path, {
      method, body, signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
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
    return [...group.querySelectorAll('[data-economics-row]')].map(row => {
      const name = row.querySelector('[data-entry-name]').value.trim();
      const linked = name.startsWith('=');
      const value = row.querySelector('[data-entry-amount]').value.trim();
      const formula = !linked && value.startsWith('=') ? value : null;
      const amount = linked || formula ? NaN : cents(value);
      return {
        id: row.dataset.cellId,
        block_id: group.dataset.blockId,
        type: group.dataset.economicsGroup,
        name,
        amount: Number.isFinite(amount) ? amount : null,
        formula,
      };
    });
  }

  function readBlocks() {
    return groups().map(group => ({
      id: group.dataset.blockId,
      kind: group.dataset.economicsGroup,
      title: group.querySelector('[data-block-title]').value.trim(),
      formula: group.querySelector('[data-block-formula]').value.trim() || null,
    }));
  }

  const signed = (amount, kind) => kind === 'expense' && amount ? -amount : amount;
  const calculated = row => row.formula || row.name.startsWith('=');

  function displayTotals(rows, blocks, {amounts = {}, names = {}, errors = {}} = {}, pending = false) {
    const cells = new Map(rows.map(row => [row.id, row]));
    const sums = new Map(blocks.map(block => [block.id, 0]));
    columns.querySelectorAll('[data-economics-row]').forEach(element => {
      const row = cells.get(element.dataset.cellId);
      const linked = row.name.startsWith('=');
      const derived = calculated(row);
      const amount = derived ? amounts[row.id] : row.amount;
      const error = errors[row.id];
      const input = element.querySelector('[data-entry-amount]');
      const nameResult = element.querySelector('[data-entry-name-result]');
      input.readOnly = linked;
      if (linked) input.value = Number.isFinite(amount) ? amountInput.format(amount / 100) : '';
      nameResult.textContent = linked ? names[row.id] || '' : '';
      nameResult.hidden = !nameResult.textContent;
      const output = element.querySelector('[data-entry-result]');
      output.hidden = !row.formula && !error && !(linked && pending);
      output.textContent = error || (derived && pending ? 'Расчёт…' : money(amount));
      output.toggleAttribute('data-error', Boolean(error));
      input.setAttribute('aria-invalid', String(Boolean(error) && !linked));
      element.querySelector('[data-entry-name]').setAttribute('aria-invalid', String(Boolean(error) && linked));
      sums.set(row.block_id, sums.get(row.block_id) + (Number.isFinite(amount) && !error ? amount : NaN));
    });
    const totalsByKind = {};
    for (const [index, group] of groups().entries()) {
      const block = blocks[index];
      const error = errors[block.id];
      const sum = error ? NaN : amounts[block.id] ?? (block.formula ? NaN : sums.get(block.id));
      totalsByKind[block.kind] = sum;
      group.querySelector('[data-economics-total]').textContent = money(signed(sum, block.kind));
      group.querySelector('[data-economics-empty]').hidden = Boolean(group.querySelector('[data-economics-row]'));
      const output = group.querySelector('[data-block-error]');
      output.hidden = !error;
      output.textContent = error || '';
      output.toggleAttribute('data-error', Boolean(error));
      group.querySelector('[data-block-formula]').setAttribute('aria-invalid', String(Boolean(error)));
    }
    const net = totalsByKind.income - totalsByKind.expense;
    const balance = root.querySelector('[data-economics-net]');
    balance.textContent = money(net);
    balance.dataset.negative = String(net < 0);
  }

  function cancelCalculation() {
    clearTimeout(calculationTimer);
    calculation?.abort();
    calculation = null;
  }

  function totals() {
    cancelCalculation();
    const rows = groups().flatMap(read);
    const blocks = readBlocks();
    const derived = [...rows.filter(calculated), ...blocks.filter(block => block.formula)];
    displayTotals(rows, blocks, {}, derived.length > 0);
    if (!derived.length) return;
    const pending = new AbortController();
    calculation = pending;
    calculationTimer = setTimeout(async () => {
      try {
        const body = JSON.stringify({
          rows: rows.map(({id, block_id, name, amount, formula}) => ({id, block_id, name, amount, formula})),
          blocks: blocks.map(block => ({...block, title: block.title || 'Без названия'})),
        });
        const result = await request('/api/v2/economics/calculate', 'POST', body, {json: true, signal: pending.signal});
        if (calculation === pending) displayTotals(rows, blocks, result);
      } catch (error) {
        if (calculation === pending) {
          const errors = Object.fromEntries(derived.map(cell => [cell.id, error.message]));
          displayTotals(rows, blocks, {errors});
        }
      }
    }, 250);
  }

  function changed() {
    dirty = true;
    save.disabled = false;
    totals();
    message(notice, 'Есть несохранённые изменения');
  }

  function add(entries, group) {
    if (root.querySelectorAll('[data-economics-row]').length + entries.length > maxRows) {
      return `В отчёте может быть до ${maxRows} строк`;
    }
    if (entries.length > availableIds.length - nextId) {
      return 'Закройте и откройте отчёт заново, чтобы добавить строки';
    }
    let firstInput;
    for (const entry of entries) {
      const row = template.content.firstElementChild.cloneNode(true);
      row.dataset.cellId = availableIds[nextId++];
      row.querySelector('[data-entry-id]').textContent = row.dataset.cellId;
      const input = row.querySelector('[data-entry-name]');
      firstInput ??= input;
      input.value = entry.name;
      row.querySelector('[data-entry-amount]').value = amountInput.format(entry.amount / 100);
      group.querySelector('[data-economics-entries]').append(row);
    }
    changed();
    firstInput?.focus();
    return '';
  }

  function addBlock() {
    if (groups().length >= maxRows) {
      message(notice, `В отчёте может быть до ${maxRows} блоков`, true);
      return;
    }
    if (nextId === availableIds.length) {
      message(notice, 'Нет свободных ID. Сохраните и откройте отчёт заново', true);
      return;
    }
    const group = blockTemplate.content.firstElementChild.cloneNode(true);
    group.dataset.blockId = availableIds[nextId++];
    group.querySelector('[data-block-id-label]').textContent = group.dataset.blockId;
    columns.append(group);
    changed();
    group.querySelector('[data-block-title]').focus();
  }

  editor.addEventListener('input', changed);
  editor.addEventListener('click', event => {
    const button = event.target.closest('button');
    const group = button?.closest('[data-economics-group]');
    if (button?.matches('[data-add-block]')) {
      addBlock();
    } else if (button?.matches('[data-remove-block]')) {
      if (group.querySelector('[data-economics-row]') && !window.confirm('Удалить блок и все его строки?')) return;
      group.remove();
      changed();
      addBlockButton.focus();
    } else if (button?.matches('[data-add-entry]')) {
      const problem = add([{name: '', amount: 0}], group);
      if (problem) message(notice, problem, true);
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
    const rows = groups().flatMap(read);
    const blocks = readBlocks();
    if (blocks.some(block => !block.title)) {
      message(notice, 'Укажите заголовок каждого блока', true);
      return;
    }
    if (rows.some(row => !row.name || !calculated(row) && row.amount === null)) {
      message(notice, 'Заполните названия и укажите суммы без минуса, с точностью до копеек', true);
      return;
    }
    cancelCalculation();
    fieldset.disabled = true;
    try {
      const payload = rows.map(row => ({...row, amount: row.amount ?? 0}));
      const result = await request(`/api/v2/economics/${root.dataset.year}/${root.dataset.month}`, 'PUT',
        JSON.stringify({revision: Number(root.dataset.revision), rows: payload, blocks}), {json: true});
      root.dataset.revision = result.revision;
      const savedRows = new Map(result.rows.map(row => [row.id, row]));
      columns.querySelectorAll('[data-economics-row]').forEach(element => {
        const row = savedRows.get(element.dataset.cellId);
        element.querySelector('[data-display-name]').textContent = row.display_name;
        element.querySelector('[data-display-amount]').textContent = money(signed(row.amount, row.type));
        element.querySelector('[data-entry-name]').value = row.name;
        element.querySelector('[data-entry-amount]').value = row.formula || amountInput.format(row.amount / 100);
      });
      for (const [index, group] of groups().entries()) {
        const block = result.blocks[index];
        group.querySelector('[data-block-title-display]').textContent = block.title;
        group.querySelector('[data-block-title]').value = block.title;
        group.querySelector('[data-block-formula]').value = block.formula || '';
      }
      displayTotals(result.rows, result.blocks, {
        amounts: Object.fromEntries([...result.rows, ...result.blocks].map(cell => [cell.id, cell.amount])),
        names: Object.fromEntries(result.rows.map(row => [row.id, row.display_name])),
      });
      dirty = false;
      save.disabled = true;
      setEditing(false);
      message(notice, 'Отчёт сохранён');
      root.dispatchEvent(new CustomEvent('economics:saved', {detail: result}));
    } catch (error) {
      totals();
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
  const importBlock = importer.elements.block_id;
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
    importBlock.replaceChildren(...readBlocks().map(block => new Option(block.title || 'Без названия', block.id)));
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
      const data = new FormData(importer);
      const group = groups().find(group => group.dataset.blockId === importBlock.value);
      data.set('kind', group.dataset.economicsGroup);
      data.delete('block_id');
      const result = await request('/api/v2/economics/import', 'POST', data);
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
    const group = groups().find(group => group.dataset.blockId === importBlock.value);
    const problem = add(pending, group);
    if (problem) {
      message(importNotice, problem, true);
      return;
    }
    dialog.close();
  });
})();
