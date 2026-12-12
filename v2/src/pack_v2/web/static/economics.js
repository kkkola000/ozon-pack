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
  function expandState(group) {
    const button = group.querySelector('[data-expand-details]');
    if (!button) return;
    const lists = [...group.querySelectorAll('.economics-details:not([hidden])')];
    const all = lists.every(list => list.open);
    button.hidden = !lists.length;
    button.setAttribute('aria-expanded', String(all));
    button.querySelector('span').textContent = all ? 'Свернуть все' : 'Раскрыть все';
  }

  root.querySelectorAll('[data-expand-details]').forEach(button => {
    const group = button.closest('[data-economics-group]');
    expandState(group);
    let scheduled = false;
    group.addEventListener('toggle', () => {
      if (scheduled) return;
      scheduled = true;
      requestAnimationFrame(() => {
        scheduled = false;
        expandState(group);
      });
    }, true);
    button.addEventListener('click', () => {
      const expand = button.getAttribute('aria-expanded') !== 'true';
      group.querySelectorAll('.economics-details:not([hidden])').forEach(list => list.open = expand);
      expandState(group);
    });
  });

  if (!editor) return;

  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const fieldset = editor.querySelector('fieldset');
  const edit = root.querySelector('[data-economics-edit]');
  const save = editor.querySelector('[data-economics-save]');
  const reset = editor.querySelector('[data-economics-reset]');
  const template = root.querySelector('[data-entry-template]');
  const customTemplate = root.querySelector('[data-custom-entry-template]');
  const detailTemplate = root.querySelector('[data-detail-template]');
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

  function readCell(element) {
    const name = element.querySelector('[data-entry-name]').value.trim();
    const value = element.querySelector('[data-entry-amount]').value.trim();
    const formula = !name.startsWith('=') && value.startsWith('=') ? value : null;
    const amount = name.startsWith('=') || formula ? NaN : cents(value);
    return {id: element.dataset.cellId, name, amount: Number.isFinite(amount) ? amount : null, formula};
  }

  function read(group) {
    return [...group.querySelectorAll('[data-economics-row]')].map(element => {
      const row = {...readCell(element), block_id: group.dataset.blockId, type: group.dataset.economicsGroup};
      const details = [...element.querySelectorAll('[data-economics-detail]')].map(readCell);
      if (details.length) {
        row.details = details;
        row.formula = null;
        row.amount = 0; // The server derives the parent from its children.
      }
      return row;
    });
  }

  const allCells = rows => rows.flatMap(row => [row, ...(row.details || [])]);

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
    const cells = new Map(allCells(rows).map(row => [row.id, row]));
    const valueOf = row => calculated(row) ? amounts[row.id] : row.amount;
    const sums = new Map(blocks.map(block => [block.id, 0]));
    columns.querySelectorAll('[data-cell-id]').forEach(element => {
      const row = cells.get(element.dataset.cellId);
      const linked = row.name.startsWith('=');
      const derived = calculated(row);
      const amount = row.details
        ? amounts[row.id] ?? row.details.reduce((sum, part) => sum + (valueOf(part) ?? NaN), 0)
        : valueOf(row);
      const error = errors[row.id];
      const input = element.querySelector('[data-entry-amount]');
      const nameResult = element.querySelector('[data-entry-name-result]');
      input.readOnly = linked || Boolean(row.details);
      if (input.readOnly) input.value = Number.isFinite(amount) ? amountInput.format(amount / 100) : '';
      nameResult.textContent = linked ? names[row.id] || '' : '';
      nameResult.hidden = !nameResult.textContent;
      const output = element.querySelector('[data-entry-result]');
      output.hidden = !row.formula && !error && !(linked && pending);
      output.textContent = error || (derived && pending ? 'Расчёт…' : money(amount));
      output.toggleAttribute('data-error', Boolean(error));
      input.setAttribute('aria-invalid', String(Boolean(error) && !linked));
      element.querySelector('[data-entry-name]').setAttribute('aria-invalid', String(Boolean(error) && linked));
      if (error) element.closest('.economics-details')?.setAttribute('open', '');
      if (row.block_id) {
        sums.set(row.block_id, sums.get(row.block_id) + (Number.isFinite(amount) && !error ? amount : NaN));
      }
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
    const derived = [...allCells(rows).filter(calculated), ...blocks.filter(block => block.formula)];
    displayTotals(rows, blocks, {}, derived.length > 0);
    if (!derived.length) return;
    const pending = new AbortController();
    calculation = pending;
    calculationTimer = setTimeout(async () => {
      try {
        const body = JSON.stringify({
          rows: rows.map(({type, ...cell}) => cell),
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

  function syncDetails(parent) {
    const count = parent.querySelectorAll('[data-economics-detail]').length;
    const list = parent.querySelector('details');
    list.hidden = !count;
    list.open = Boolean(count);
    parent.querySelector('[data-detail-count]').textContent = count;
    expandState(parent.closest('[data-economics-group]'));
  }

  function add(entries, group, parent = null) {
    if (columns.querySelectorAll('[data-cell-id]').length + entries.length > maxRows) {
      return `В отчёте может быть до ${maxRows} строк с учётом детализации`;
    }
    if (entries.length > availableIds.length - nextId) {
      return 'Закройте и откройте отчёт заново, чтобы добавить строки';
    }
    const source = parent ? detailTemplate : group.dataset.economicsGroup === 'custom' ? customTemplate : template;
    const container = parent ? parent.querySelector('[data-detail-items]') : group.querySelector('[data-economics-entries]');
    let firstInput;
    for (const entry of entries) {
      const row = source.content.firstElementChild.cloneNode(true);
      row.dataset.cellId = availableIds[nextId++];
      row.querySelector('[data-entry-id]').textContent = row.dataset.cellId;
      const input = row.querySelector('[data-entry-name]');
      firstInput ??= input;
      input.value = entry.name;
      row.querySelector('[data-entry-amount]').value = entry.value ?? amountInput.format(entry.amount / 100);
      container.append(row);
    }
    if (parent) syncDetails(parent);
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
  editor.addEventListener('invalid', event => {
    event.target.closest('.economics-details')?.setAttribute('open', '');
  }, true);
  editor.addEventListener('click', event => {
    if (!root.hasAttribute('data-economics-editing')) return;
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
    } else if (button?.matches('[data-start-details], [data-add-detail]')) {
      const parent = button.closest('[data-economics-row]');
      const name = parent.querySelector('[data-entry-name]');
      if (name.value.trim().startsWith('=')) {
        message(notice, 'Для детализации введите своё название вместо ссылки на другое поле', true);
        name.focus();
        return;
      }
      const value = button.hasAttribute('data-start-details') ? parent.querySelector('[data-entry-amount]').value : '';
      const problem = add([{name: '', value: cents(value) === 0 ? '' : value}], group, parent);
      if (problem) message(notice, problem, true);
    } else if (button?.matches('[data-remove-entry]')) {
      const row = button.closest('[data-cell-id]');
      const parent = row.parentElement.closest('[data-economics-row]');
      if (!parent && row.querySelector('[data-economics-detail]') &&
          !window.confirm('Удалить строку вместе с детализацией?')) return;
      const neighbour = row.nextElementSibling || row.previousElementSibling;
      row.remove();
      if (parent) {
        syncDetails(parent);
        if (!neighbour) parent.querySelector('[data-entry-amount]').value = amountInput.format(0);
      } else expandState(group);
      changed();
      (neighbour?.querySelector('[data-entry-name]') || parent?.querySelector('[data-entry-amount]') ||
        group.querySelector('[data-add-entry]')).focus();
    }
  });

  editor.addEventListener('submit', async event => {
    event.preventDefault();
    if (fieldset.disabled || !root.hasAttribute('data-economics-editing')) return;
    const rows = groups().flatMap(read);
    const blocks = readBlocks();
    if (blocks.some(block => !block.title)) {
      message(notice, 'Укажите заголовок каждого блока', true);
      return;
    }
    if (rows.some(row => row.details && row.name.startsWith('='))) {
      message(notice, 'Укажите своё название для строки с детализацией', true);
      return;
    }
    if (allCells(rows).some(row => !row.name || !calculated(row) && row.amount === null)) {
      message(notice, 'Заполните названия и укажите суммы без минуса, с точностью до копеек', true);
      return;
    }
    cancelCalculation();
    fieldset.disabled = true;
    try {
      const serialize = cell => ({...cell, amount: cell.amount ?? 0});
      const payload = rows.map(row => ({...serialize(row), details: row.details?.map(serialize) ?? []}));
      const result = await request(`/api/v2/economics/${root.dataset.year}/${root.dataset.month}`, 'PUT',
        JSON.stringify({revision: Number(root.dataset.revision), rows: payload, blocks}), {json: true});
      root.dataset.revision = result.revision;
      const savedCells = allCells(result.rows);
      const savedRows = new Map(savedCells.map(row => [row.id, row]));
      columns.querySelectorAll('[data-cell-id]').forEach(element => {
        const row = savedRows.get(element.dataset.cellId);
        element.querySelector('[data-display-name]').textContent = row.details ? '' : row.display_name;
        const kind = element.closest('[data-economics-group]').dataset.economicsGroup;
        const amount = money(signed(row.amount, kind));
        element.querySelector('[data-display-amount]').textContent = amount;
        if (element.querySelector('[data-detail-title]')) {
          element.querySelector('[data-detail-title]').textContent = row.details ? row.display_name : '';
          element.querySelector('[data-detail-sum]').textContent = amount;
        }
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
        amounts: Object.fromEntries([...savedCells, ...result.blocks].map(cell => [cell.id, cell.amount])),
        names: Object.fromEntries(savedCells.map(row => [row.id, row.display_name])),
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
      fieldset.disabled = false;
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
