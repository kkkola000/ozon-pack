(() => {
  const root = document.querySelector('[data-catalog-workspace], [data-catalog-editor]');
  if (!root) return;
  const csrf = document.querySelector('meta[name=csrf-token]').content;
  const item = root.dataset.item ? JSON.parse(root.dataset.item) : null;
  const message = root.querySelector('[data-catalog-message]');
  const dialog = root.querySelector('[data-catalog-picker]');
  const make = (tag, cls, text) => { const el = document.createElement(tag); if (cls) el.className = cls; if (text !== undefined) el.textContent = text; return el; };
  const uuid = () => {
    if (crypto.randomUUID) return crypto.randomUUID();
    const b = crypto.getRandomValues(new Uint8Array(16)); b[6] = (b[6] & 15) | 64; b[8] = (b[8] & 63) | 128;
    const h = [...b].map(v => v.toString(16).padStart(2, '0')).join('');
    return `${h.slice(0,8)}-${h.slice(8,12)}-${h.slice(12,16)}-${h.slice(16,20)}-${h.slice(20)}`;
  };
  let busy = false, unknown = null, activeWrite = null;
  let ownCodes = [...(item?.own_codes || [])];
  let parts = (item?.components || []).map(p => ({ ...p }));
  let dirty = false;
  function notice(text, error = false) { message.replaceChildren(document.createTextNode(text || '')); message.hidden = !text; message.className = `notice ${error ? 'error' : 'success'}`; }
  function buttons(disabled) { root.querySelectorAll('button').forEach(b => { if (disabled) b.dataset.wasDisabled = b.disabled ? '1' : ''; b.disabled = disabled || b.dataset.wasDisabled === '1'; }); }
  async function api(path, { method = 'GET', body } = {}) {
    if (method !== 'GET') { body = JSON.parse(JSON.stringify(body)); body.command_id ||= uuid(); activeWrite = { path, method, body }; }
    let response;
    try { response = await fetch(path, { method, credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf }, ...(body ? { body: JSON.stringify(body) } : {}) }); }
    catch (error) { if (method !== 'GET') unknown = activeWrite; throw new Error(method === 'GET' ? 'Не удалось загрузить данные. Повторите поиск.' : 'Ответ сервера потерян. Повторите прежний запрос или обновите страницу для сверки.'); }
    let result;
    try { result = await response.json(); } catch (_) { if (method !== 'GET') unknown = activeWrite; throw new Error('Не удалось прочитать ответ сервера. Обновите страницу для сверки.'); }
    if (!response.ok) {
      if (method !== 'GET' && response.status >= 500) unknown = activeWrite;
      if (response.status === 401) throw new Error('Сеанс завершён. Войдите в панель заново.');
      throw new Error(typeof result.detail === 'string' ? result.detail : 'Проверьте заполненные поля.');
    }
    if (method !== 'GET') { activeWrite = null; unknown = null; }
    return result;
  }
  async function run(operation) {
    if (busy || unknown) return;
    busy = true; buttons(true); syncSelection(); syncPickerSelection(); notice('');
    try { await operation(); }
    catch (error) {
      notice(error.message, true);
      if (dialog?.open) { const target = dialog.querySelector('[data-picker-error]'); target.textContent = error.message; target.hidden = false; }
      if (unknown) {
        const retry = make('button', 'btn small', 'Повторить прежний запрос'); retry.type = 'button';
        retry.addEventListener('click', async () => {
          if (busy) return;
          const original = unknown; unknown = null;
          await run(async () => { const result = await api(original.path, original); if (result.id) location.assign('/products/items/' + result.id); else location.reload(); });
        });
        message.append(document.createTextNode(' '), retry);
      }
    } finally { busy = false; buttons(false); syncSelection(); syncPickerSelection(); }
  }
  const entry = c => ({ id: c.id, revision: c.revision, product_id: c.product_id, product_revision: c.product_revision });
  const selections = () => [...root.querySelectorAll('[data-product-select], [data-match-select]')];
  const selectedCards = () => [...new Map(selections().filter(c => c.checked && c.hasAttribute('data-product-select'))
    .flatMap(c => JSON.parse(c.dataset.productSelect)).map(c => [c.id, c])).values()];
  function syncSelection() {
    const choices = selections().filter(c => !c.dataset.selectionDone);
    const selected = choices.filter(c => c.checked);
    const master = root.querySelector('[data-catalog-select-all]');
    if (master) {
      master.checked = choices.length > 0 && selected.length === choices.length;
      master.indeterminate = selected.length > 0 && selected.length < choices.length;
      master.disabled = busy || !!unknown || !choices.length;
    }
    for (const c of selections()) {
      c.disabled = busy || !!unknown || !!c.dataset.selectionDone;
      c.closest('[data-product-row], [data-match-group]')?.classList.toggle('is-selected', c.checked);
    }
    const count = root.querySelector('[data-catalog-selected-count]');
    if (count) count.textContent = `Выбрано: ${selected.length}`;
    const link = root.querySelector('[data-catalog-link-selected]');
    if (link) link.disabled = busy || !!unknown || selectedCards().length < 2;
    const confirmSelected = root.querySelector('[data-confirm-selected]');
    if (confirmSelected) confirmSelected.disabled = busy || !!unknown || !selected.length;
  }
  root.querySelector('[data-catalog-select-all]')?.addEventListener('change', event => {
    if (busy || unknown) return;
    selections().filter(c => !c.disabled).forEach(c => { c.checked = event.target.checked; });
    syncSelection();
  });
  root.addEventListener('change', event => {
    if (event.target.matches('[data-product-select], [data-match-select]')) syncSelection();
  });
  function saved(result, composition = false) { dirty = false; location.assign('/products/items/' + result.id + (composition ? '/composition' : '?saved=1')); }
  async function ensureProduct(row) {
    if (row.id && row.own_codes) return row;
    if (row.product_id) return api('/api/v2/catalog/items/' + row.product_id);
    const card = row.offer_id ? row.cards[0] : row;
    const result = await api('/api/v2/catalog/items', { method: 'POST', body: { offer_id: card.id, offer_revision: card.revision, name: '', use_source_name: true, use_source_article: true } });
    return api('/api/v2/catalog/items/' + result.id);
  }
  function ownRows() {
    const list = root.querySelector('[data-own-codes]'); if (!list) return;
    list.replaceChildren();
    ownCodes.forEach((code, index) => { const row = make('div', 'warehouse-own-row'); row.append(make('span', 'code-value', code));
      if (root.dataset.editable) { const button = make('button', 'btn small', 'Убрать'); button.type = 'button'; button.onclick = () => { if (busy) return; ownCodes.splice(index, 1); dirty = true; ownRows(); }; row.append(button); }
      list.append(row);
    });
  }
  root.querySelector('[data-own-add]')?.addEventListener('click', () => { const field = root.querySelector('[data-own-code]'); const value = field.value.trim(); if (!value) return; if (!ownCodes.includes(value)) { ownCodes.push(value); dirty = true; } field.value = ''; ownRows(); });
  root.querySelector('[data-product-form]')?.addEventListener('input', () => { dirty = true; });
  root.querySelector('[data-product-form]')?.addEventListener('submit', event => {
    event.preventDefault(); if (!root.dataset.editable) return;
    const f = event.currentTarget.elements;
    const primary = root.querySelector('[name=main_offer_id]:checked');
    const body = { name: f.name.value, article: f.article.value, use_source_name: f.use_source_name.checked, use_source_article: f.use_source_article.checked, archived: f.archived.checked, codes: ownCodes,
      revision: item.revision, main_offer_id: item.id ? primary?.value || null : null,
      offer_id: item.id ? null : item.offer_id || null, offer_revision: item.id ? null : item.offer_revision ?? null };
    run(async () => saved(await api('/api/v2/catalog/items' + (item.id ? '/' + item.id : ''), { method: item.id ? 'PATCH' : 'POST', body })));
  });
  root.querySelectorAll('[data-detach], [data-detach-all]').forEach(button => button.addEventListener('click', () => {
    if (dirty) return notice('Сначала сохраните изменения карточки.', true);
    if (!confirm('Отвязать выбранные карточки? Товар склада и состав останутся в панели. История сборки сохранится.')) return;
    run(async () => saved(await api(`/api/v2/catalog/items/${item.id}/detach`, { method: 'POST', body: { revision: item.revision, offer_id: button.dataset.detach || null } })));
  }));
  root.querySelector('[data-catalog-refresh]')?.addEventListener('submit', event => { event.preventDefault(); run(async () => {
    if(root.dataset.emptyScope==='true')throw new Error('Нет кабинетов выбранной площадки.');
    const ids = (root.dataset.cab || '').split(',').filter(Boolean);
    for (const account_id of ids.length ? ids : [null]) {
      const response = await fetch('/api/v2/catalog/sync', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf }, body: JSON.stringify({ account_id }) });
      if (!response.ok) throw new Error('Не удалось запустить обновление каталога. Проверьте права и кабинет.');
    }
    notice('Обновление каталога поставлено в очередь. Данные появятся после фоновой загрузки.');
  }); });
  async function confirmGroup(group) {
    const data = JSON.parse(group.dataset.matchGroup);
    const primary = group.querySelector('input[type=radio]:checked').value;
    return api('/api/v2/catalog/links', { method: 'POST', body: { entries: data.cards.map(entry), main_offer_id: primary } });
  }
  root.querySelectorAll('[data-match-confirm]').forEach(button => button.addEventListener('click', () => run(async () => { await confirmGroup(button.closest('[data-match-group]')); location.reload(); })));
  root.querySelectorAll('[data-match-skip], [data-match-undo]').forEach(button => button.addEventListener('click', () => run(async () => { const group = JSON.parse(button.closest('[data-match-group]').dataset.matchGroup); await api('/api/v2/catalog/matches/skip', { method: 'POST', body: { article: group.article, undo: button.hasAttribute('data-match-undo') } }); location.reload(); })));
  root.querySelector('[data-confirm-selected]')?.addEventListener('click', () => {
    const groups = [...root.querySelectorAll('[data-match-group]')].filter(g => g.querySelector('[data-match-select]')?.checked);
    if (!groups.length) return notice('Выберите предложения для подтверждения.', true);
    if (!confirm(`Подтвердить выбранные совпадения (${groups.length})? Проверьте модель, размер и цвет.`)) return;
    run(async () => { let count = 0; try { for (const group of groups) { await confirmGroup(group); count++; const checkbox=group.querySelector('[data-match-select]');checkbox.checked=false;checkbox.dataset.selectionDone='true';syncSelection(); } notice(`Подтверждено: ${count}. Обновите список.`); } catch (e) { throw new Error(`Подтверждено: ${count}. ${e.message}`); } });
  });
  let pickerMode = null, picked = new Map(), lookupRows = new Map(), lookupLoading = false;
  let lookupPage = 1, lookupSequence = 0, lookupTimer, lookupController;
  function syncPickerSelection() {
    if (!dialog) return;
    const toolbar = dialog.querySelector('[data-picker-selection]');
    toolbar.hidden = !['link', 'attach'].includes(pickerMode);
    const master = dialog.querySelector('[data-picker-select-all]');
    const selected = [...lookupRows.keys()].filter(id => picked.has(id)).length;
    master.checked = lookupRows.size > 0 && selected === lookupRows.size;
    master.indeterminate = selected > 0 && selected < lookupRows.size;
    master.disabled = busy || !!unknown || lookupLoading || !lookupRows.size;
    dialog.querySelector('[data-picker-selected-count]').textContent = `Выбрано: ${picked.size}`;
  }
  function pickCards(cards) {
    const next = new Map([...picked, ...cards.map(c => [c.id, c])]);
    if (next.size > 100) {
      const error = dialog.querySelector('[data-picker-error]');error.textContent='Для одного сопоставления выберите не больше 100 карточек.';error.hidden=false;
      syncPickerSelection(); return;
    }
    picked = next; selectedRows();
  }
  dialog?.querySelector('[data-picker-select-all]').addEventListener('change', event => {
    if (busy || unknown || lookupLoading) return;
    if (event.target.checked) pickCards([...lookupRows.values()]);
    else { for (const id of lookupRows.keys()) picked.delete(id); selectedRows(); }
  });
  function selectedRows() {
    const target = dialog.querySelector('[data-picker-selected]'); target.replaceChildren();
    const candidates = pickerMode === 'attach' ? [...item.cards, ...picked.values()] : [...picked.values()];
    const unique = [...new Map(candidates.map(c => [c.id, c])).values()];
    for (const c of unique) {
      const row = make('div', 'catalog-picker-row'); row.append(make('div', '', `${c.name} · ${c.account_title || ''}`));
      if (['link', 'attach'].includes(pickerMode)) { const label = make('label', ''); const radio = make('input'); radio.type = 'radio'; radio.name = 'picker-main'; radio.value = c.id; radio.checked = c.id === item?.main_offer_id || unique[0].id === c.id; label.append(radio, document.createTextNode(' Основная')); row.append(label); }
      if (picked.has(c.id)) { const remove = make('button', 'btn small', 'Убрать'); remove.type = 'button'; remove.onclick = () => { picked.delete(c.id); selectedRows(); }; row.append(remove); }
      target.append(row);
    }
    const recipeSources = new Map();
    if (pickerMode === 'attach' && item.components?.length) recipeSources.set(item.id, item.name);
    for (const c of picked.values()) if (c.product_id && ['set', 'kit'].includes(c.product_composition_kind)) recipeSources.set(c.product_id, c.name);
    const choice = dialog.querySelector('[data-recipe-choice]'); choice.hidden = recipeSources.size < 2;
    const select = dialog.querySelector('[data-recipe-source]'); select.replaceChildren(new Option('Выберите состав', ''));
    for (const [id, name] of recipeSources) select.add(new Option(name, id));
    syncPickerSelection();
  }
  async function lookup(append = false) {
    const sequence = ++lookupSequence;
    lookupController?.abort(); lookupController = new AbortController();
    lookupLoading = true; syncPickerSelection();
    const q = dialog.querySelector('[data-picker-search]').value;
    const cab = dialog.querySelector('[data-picker-cab]').value;
    const endpoint = pickerMode === 'component' ? 'warehouse' : 'offers';
    const params = new URLSearchParams({ q, cab, page: String(lookupPage) });
    try {
      const response = await fetch(`/api/v2/catalog/${endpoint}?${params}`, { credentials: 'same-origin', signal: lookupController.signal });
      if (!response.ok) throw new Error('Не удалось загрузить каталог.');
      const data = await response.json(); if (sequence !== lookupSequence) return;
      const list = dialog.querySelector('[data-picker-results]'); if (!append) { list.replaceChildren(); lookupRows.clear(); }
      for (const row of data.items) {
        lookupRows.set(row.id, row);
        const el = make('div', 'catalog-picker-row'); const info = make('div'); info.append(make('b', '', row.name), make('div', 'muted small', `${row.article || '—'}${row.account_title ? ' · ' + row.account_title : ''}`), make('div', 'code-value', row.codes.join(', ')));
        if (row.product_id) info.append(make('span', 'badge', 'В сопоставленном товаре'));
        const choose = make('button', 'btn small', 'Выбрать'); choose.type = 'button'; choose.addEventListener('click', () => {
          if (busy || unknown || lookupLoading) return;
          if (pickerMode === 'component') return run(async () => { const product = await ensureProduct(row); if (product.id === item.id) throw new Error('Товар не может входить в собственный состав.'); const previous = parts.find(p => p.id === product.id); if (previous) previous.quantity++; else parts.push({ ...product, quantity: 1 }); dirty = true; renderParts(); dialog.close(); });
          if (pickerMode === 'new-set' || pickerMode === 'new-kit') return run(async () => { const product = await ensureProduct(row); dirty = false; location.assign(`/products/items/${product.id}/composition?kind=${pickerMode === 'new-kit' ? 'kit' : 'set'}`); });
          pickCards([row]);
        }); el.append(info, choose); list.append(el);
      }
      dialog.querySelector('[data-picker-count]').textContent = `${data.total} карточек · страница ${data.page} из ${data.pages}`;
      dialog.querySelector('[data-picker-more]').hidden = data.page >= data.pages;
    } catch (error) { if (error.name !== 'AbortError') { const target = dialog.querySelector('[data-picker-error]'); target.textContent = error.message; target.hidden = false; } }
    finally { if (sequence === lookupSequence) { lookupLoading = false; syncPickerSelection(); } }
  }
  function openPicker(mode, initial = []) {
    if (busy || unknown) return;
    if (dirty && mode !== 'component') return notice('Сначала сохраните изменения карточки.', true);
    pickerMode = mode; picked = new Map(initial.map(c => [c.id, c])); lookupRows = new Map(); lookupPage = 1;
    dialog.querySelector('[data-picker-title]').textContent = mode === 'component' ? 'Добавить компонент' : mode.startsWith('new-') ? 'Выберите товар, который собирается по составу' : 'Сопоставить карточки';
    dialog.querySelector('[data-picker-search]').value = ''; dialog.querySelector('[data-picker-error]').hidden = true;
    dialog.querySelector('[data-picker-save]').hidden = ['component', 'new-set', 'new-kit'].includes(mode);
    selectedRows(); dialog.showModal(); lookup(); dialog.querySelector('[data-picker-search]').focus();
  }
  root.querySelector('[data-catalog-link]')?.addEventListener('click', () => openPicker('link'));
  root.querySelector('[data-catalog-link-selected]')?.addEventListener('click', () => {
    if (selections().some(c => c.checked && c.hasAttribute('data-product-select') && !JSON.parse(c.dataset.productSelect).length))
      return notice('У выбранного товара нет карточек площадки. Сначала добавьте карточки в его редакторе.', true);
    const cards = selectedCards();
    if (cards.length > 100) return notice('Для одного сопоставления выберите не больше 100 карточек.', true);
    if (cards.length >= 2) openPicker('link', cards);
  });
  root.querySelector('[data-catalog-attach]')?.addEventListener('click', () => openPicker('attach'));
  root.querySelector('[data-add-component]')?.addEventListener('click', () => openPicker('component'));
  root.querySelectorAll('[data-new-composition]').forEach(b => b.addEventListener('click', () => openPicker('new-' + b.dataset.newComposition)));
  dialog?.querySelectorAll('[data-picker-close]').forEach(b => b.addEventListener('click', () => { if (!busy) dialog.close(); }));
  dialog?.querySelector('[data-picker-search]').addEventListener('input', () => { clearTimeout(lookupTimer); lookupTimer = setTimeout(() => { lookupPage = 1; lookup(); }, 250); });
  dialog?.querySelector('[data-picker-cab]').addEventListener('change', () => { lookupPage = 1; lookup(); });
  dialog?.querySelector('[data-picker-more]').addEventListener('click', () => { lookupPage++; lookup(true); });
  dialog?.querySelector('[data-picker-save]').addEventListener('click', () => {
    if (!picked.size) return;
    const main = dialog.querySelector('[name=picker-main]:checked')?.value;
    const choice = dialog.querySelector('[data-recipe-choice]'); const composition = dialog.querySelector('[data-recipe-source]').value;
    if (!choice.hidden && !composition) { const error = dialog.querySelector('[data-picker-error]'); error.textContent = 'Выберите, чей состав сохранить.'; error.hidden = false; return; }
    const body = { entries: [...picked.values()].map(entry), main_offer_id: main, ...(pickerMode === 'attach' ? { product_id: item.id, revision: item.revision } : {}), composition_from: composition || null };
    run(async () => saved(await api('/api/v2/catalog/links', { method: 'POST', body })));
  });
  function renderParts() {
    const target = root.querySelector('[data-components]'); if (!target) return;
    const kind = root.querySelector('[name=kind]').value; target.replaceChildren();
    root.querySelector('[data-composition-rule]').textContent = kind === 'kit' ? 'Комплект: основной товар и обязательные вложения. Без вложений сборка не завершится.' : 'Набор: все части в нужном количестве или ШК готового набора.';
    if (kind === 'kit') { const tr = make('tr'); const td = make('td', '', item.name); td.append(make('div', 'badge accent', 'Основной товар')); tr.append(td, make('td', 'code-value', (item.codes || []).join(', ')), make('td', '', '1 шт.'), make('td')); target.append(tr); }
    parts.forEach((part, index) => {
      const tr = make('tr'); const label = make('td'); label.append(make('b', '', part.name), make('div', 'muted small', part.article || 'Компонент по ШК'));
      const quantity = make('input', 'catalog-component-quantity'); quantity.type = 'number'; quantity.min = '1'; quantity.max = '1000'; quantity.value = part.quantity; quantity.disabled = !root.dataset.editable; quantity.setAttribute('aria-label', 'Количество ' + part.name); quantity.addEventListener('input', () => { part.quantity = Number(quantity.value); dirty = true; });
      const td = make('td'); td.append(quantity); const actions = make('td');
      if (root.dataset.editable) { const remove = make('button', 'btn small', 'Убрать'); remove.type = 'button'; remove.onclick = () => { if (busy) return; parts.splice(index, 1); dirty = true; renderParts(); }; actions.append(remove); }
      tr.append(label, make('td', 'code-value', (part.codes || [part.code]).join(', ')), td, actions); target.append(tr);
    });
  }
  root.querySelector('[data-add-code-component]')?.addEventListener('click', () => { root.querySelector('[data-manual-part]').hidden = false; });
  root.querySelector('[data-manual-part-save]')?.addEventListener('click', () => { const name = root.querySelector('[name=component_name]'), code = root.querySelector('[name=component_code]'); if (!name.value.trim() || !code.value.trim()) return notice('Укажите название компонента и ШК.', true); parts.push({ name: name.value.trim(), code: code.value.trim(), quantity: 1 }); name.value = code.value = ''; root.querySelector('[data-manual-part]').hidden = true; dirty = true; renderParts(); });
  function compositionBody(active = true) { return { revision: item.revision, kind: root.querySelector('[name=kind]').value, active,
    components: parts.map(p => ({ id: p.id || null, revision: p.revision ?? null, quantity: p.quantity, code: p.code || '', name: p.name })) }; }
  root.querySelector('[data-composition-form]')?.addEventListener('submit', event => { event.preventDefault(); if (!root.dataset.editable) return; const body = compositionBody(); run(async () => saved(await api(`/api/v2/catalog/items/${item.id}/composition`, { method: 'PUT', body }), true)); });
  root.querySelector('[name=kind]')?.addEventListener('change', () => { dirty = true; renderParts(); });
  root.querySelector('[data-disable-composition]')?.addEventListener('click', () => { if (!confirm('Отключить состав для новых сборок? Начатые сборки сохранят свой состав.')) return; const body = compositionBody(false); run(async () => saved(await api(`/api/v2/catalog/items/${item.id}/composition`, { method: 'PUT', body }))); });
  window.addEventListener('beforeunload', event => { if (dirty && !busy) { event.preventDefault(); event.returnValue = ''; } });
  root.querySelectorAll('img.warehouse-photo').forEach(img => {
    const fallback = () => { const placeholder = make('span', 'warehouse-photo placeholder', '—'); placeholder.setAttribute('aria-hidden', 'true'); img.replaceWith(placeholder); };
    img.addEventListener('error', fallback, { once: true });
    if (img.complete && !img.naturalWidth) fallback();
  });
  ownRows(); renderParts(); syncSelection(); syncPickerSelection();
})();

// Use the top layer so the warehouse list is not clipped by the scrolling table.
document.querySelectorAll('[data-stock-tip]').forEach(button => {
  const tip = button.popoverTargetElement;
  if (!tip) return;
  let timer;
  function position() {
    const rect = button.getBoundingClientRect();
    const gap = 8;
    const supplier = button.closest(".supply-balances")?.querySelector(".supplier-stock");
    const right = Math.max(rect.right, supplier?.getBoundingClientRect().right ?? rect.right);
    const room = document.documentElement.clientWidth - right - 2 * gap;
    tip.style.maxWidth = room >= 220 ? room + 'px' : '';
    const maxLeft = document.documentElement.clientWidth - tip.offsetWidth - gap;
    const maxTop = innerHeight - tip.offsetHeight - gap;
    let left = right + gap;
    let top = rect.top;
    if (left > maxLeft) {
      left = rect.left - tip.offsetWidth - gap;
      if (left < gap) {
        // On narrow screens keep the whole stack of stock buttons clear.
        const cell = button.closest('td').getBoundingClientRect();
        left = Math.min(rect.left, maxLeft);
        top = cell.bottom + gap <= maxTop ? cell.bottom + gap : cell.top - tip.offsetHeight - gap;
      }
    }
    tip.style.left = Math.max(gap, left) + 'px';
    tip.style.top = Math.max(gap, Math.min(top, maxTop)) + 'px';
  }
  tip.addEventListener('toggle', () => {
    if (tip.matches(':popover-open')) {
      position();
      window.addEventListener('scroll', position, true);
      window.addEventListener('resize', position);
    } else {
      window.removeEventListener('scroll', position, true);
      window.removeEventListener('resize', position);
    }
  });
  for (const node of [button, tip]) {
    node.addEventListener('pointerenter', event => {
      clearTimeout(timer);
      if (event.pointerType === 'mouse') tip.showPopover();
    });
    node.addEventListener('pointerleave', event => {
      if (event.pointerType === 'mouse') timer = setTimeout(() => tip.hidePopover(), 180);
    });
  }
});

// Keep the header menu outside the horizontal table's clipping area.
document.querySelectorAll('.supply-sort > button').forEach(button => {
  const menu = button.popoverTargetElement;
  if (!menu) return;
  function place() {
    const rect = button.getBoundingClientRect();
    const left = Math.min(rect.left, document.documentElement.clientWidth - menu.offsetWidth - 8);
    const above = rect.bottom + menu.offsetHeight + 12 > window.innerHeight;
    menu.style.left = Math.max(8, left) + 'px';
    menu.style.top = Math.max(8, above ? rect.top - menu.offsetHeight - 4 : rect.bottom + 4) + 'px';
  }
  menu.addEventListener('toggle', () => {
    if (menu.matches(':popover-open')) {
      place();
      window.addEventListener('resize', place);
      window.addEventListener('scroll', place, true);
    } else {
      window.removeEventListener('resize', place);
      window.removeEventListener('scroll', place, true);
    }
  });
});

document.querySelector('.supply-list')?.addEventListener('click', async event => {
  const button = event.target.closest('[data-copy-value]');
  if (!button) return;
  const value = button.dataset.copyValue;
  try {
    await navigator.clipboard.writeText(value);
  } catch {
    const field = document.createElement('textarea');
    field.value = value;
    field.readOnly = true;
    field.style.position = 'fixed';
    document.body.append(field);
    try {
      field.select();
      if (!document.execCommand('copy')) return;
    } finally {
      field.remove();
      button.focus({preventScroll:true});
    }
  }
  const icon = button.querySelector('use');
  icon.setAttribute('href', '#ui-check');
  button.classList.add('copied');
  setTimeout(() => {
    icon.setAttribute('href', '#ui-copy');
    button.classList.remove('copied');
  }, 1300);
});

(() => {
  const bulk = document.getElementById('supply-bulk');
  if (!bulk) return;
  const all = bulk.querySelector('[data-supply-all]');
  const items = [...document.querySelectorAll('[data-supply-item]')];
  function update() {
    const selected = items.filter(item => item.checked).length;
    all.checked = selected === items.length;
    all.indeterminate = selected > 0 && !all.checked;
    bulk.querySelector('button').disabled = !selected;
  }
  all.addEventListener('change', () => {
    items.forEach(item => { item.checked = all.checked; });
    update();
  });
  items.forEach(item => item.addEventListener('change', () => {
    // One product can have several supplier rows.
    items.forEach(peer => { if (peer.value === item.value) peer.checked = item.checked; });
    update();
  }));
  window.addEventListener('pageshow', update);
  update();
})();
