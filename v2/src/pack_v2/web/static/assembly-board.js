/* Refresh only the board: never replace scanner inputs, drafts, or an active assembly. */
(() => {
  const root = document.querySelector('[data-assembly]');
  if (!root) return;
  const csrf = document.querySelector('meta[name=csrf-token]').content;
  const refresh = root.querySelector('[data-orders-refresh]');
  const message = root.querySelector('[data-refresh-message]');
  const scope = root.dataset.account ? '?account_id=' + encodeURIComponent(root.dataset.account) : '';
  let loading = false, posting = false, tracked = new Set(), pendingReload = false, submissionErrors = [], lastRows = null;
  let pollTimer = null, generation = 0;
  const element = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  };
  function note(text, error = false) {
    message.textContent = text; message.hidden = !text;
    message.className = 'notice' + (error ? ' error' : '');
  }
  function render(board) {
    for (const badge of root.querySelectorAll('[data-account-count]')) {
      badge.textContent = badge.dataset.accountCount === 'all' ? board.all_count : board.accounts.find(a => a.id === badge.dataset.accountCount)?.count ?? 0;
    }
    root.querySelector('[data-queue-count]').textContent = board.count;
    root.querySelector('[data-assembled-count]').textContent = board.assembled;
    const signature = JSON.stringify(board.queue);
    if (signature !== lastRows) {
      const focused = document.activeElement?.closest('[data-open-shipment]')?.dataset.openShipment;
      const fragment = document.createDocumentFragment();
      for (const shipment of board.queue) {
        const row = element('tr'); row.dataset.openShipment = shipment.id; row.tabIndex = 0;
        row.setAttribute('role', 'button'); row.setAttribute('aria-label', 'Открыть отправление ' + shipment.posting_number);
        if (shipment.busy && !shipment.mine) row.setAttribute('aria-disabled', 'true');
        const photoCell = element('td'), photos = element('div', undefined, 'assembly-photos');
        for (const item of shipment.items.slice(0, 3)) {
          if (item.image_url?.startsWith('https://')) {
            const image = element('img'); image.src = item.image_url; image.width = image.height = 60;
            image.alt = ''; image.loading = 'lazy'; image.referrerPolicy = 'no-referrer'; photos.append(image);
          } else photos.append(element('span', '—', 'assembly-photo-placeholder'));
        }
        photoCell.append(photos); row.append(photoCell);
        const products = element('td');
        for (const item of shipment.items) {
          const product = element('div', undefined, 'assembly-queue-product');
          product.append(element('b', item.name), element('div', `${item.article || '—'} · ${item.quantity} шт.`, 'muted small'));
          products.append(product);
        }
        row.append(products);
        const number = element('td', shipment.posting_number, 'shipment-number');
        if (shipment.busy) number.append(element('div', shipment.mine ? 'Идёт ваша сборка' : 'Собирает другой сотрудник', 'muted small'));
        row.append(number);
        const account = element('td', `${({ozon: 'Ozon', yandex: 'Яндекс Маркет', avito: 'Авито'})[shipment.marketplace] || shipment.marketplace} · ${shipment.account_title}`);
        account.append(element('div', shipment.warehouse || '—', 'muted small')); row.append(account);
        const statusCell = element('td'), waiting = shipment.state === 'awaiting_assembly';
        const badge = element('span', waiting ? 'Ожидает сборки' : 'Ожидает отгрузки', 'badge ' + (waiting ? 'warn' : 'accent'));
        badge.title = [shipment.source_status, shipment.source_substatus].filter(Boolean).join(' / ');
        statusCell.append(badge); row.append(statusCell); fragment.append(row);
      }
      if (!board.queue.length) {
        const row = element('tr'), cell = element('td', 'Заказов к сборке нет. Нажмите «Обновить заказы».', 'muted');
        cell.colSpan = 5; row.append(cell); fragment.append(row);
      }
      root.querySelector('[data-queue-rows]').replaceChildren(fragment);
      lastRows = signature;
      if (focused) [...root.querySelectorAll('[data-open-shipment]')].find(row => row.dataset.openShipment === focused)?.focus();
    }
    const active = board.syncs.filter(s => ['queued', 'running', 'retrying'].includes(s.status));
    if (!tracked.size && active.length) tracked = new Set(active.map(s => s.id));
    const jobs = board.syncs.filter(s => tracked.has(s.id));
    const waiting = active.length > 0;
    refresh.disabled = posting || waiting;
    refresh.classList.toggle('is-pending', posting || waiting);
    refresh.textContent = posting || waiting ? 'Обновляем заказы…' : 'Обновить заказы';
    if (tracked.size && waiting && !posting) {
      const progress = jobs.map(run => {
        const account = board.accounts.find(a => a.id === run.account_id)?.title || 'Кабинет';
        const state = run.status === 'queued' ? 'ожидает очереди' : run.status === 'retrying' ? 'повтор после ошибки площадки' : run.status === 'running' ? `загружено ${run.items || 0}, страниц ${run.pages || 0}` : run.status === 'succeeded' ? 'обновлён' : run.error || 'не обновлён';
        return `${account}: ${state}`;
      });
      note([...submissionErrors, ...progress].join('. '), submissionErrors.length > 0 || jobs.some(run => ['failed', 'stale'].includes(run.status)));
    }
    if (tracked.size && !waiting && !posting) {
      const errors = [...submissionErrors, ...jobs.filter(s => ['failed', 'stale'].includes(s.status)).map(s => s.error || 'Не удалось обновить заказы кабинета')];
      note(errors.length ? errors.join('. ') : 'Заказы обновлены', errors.length > 0);
      submissionErrors = [];
      tracked.clear();
    }
  }
  async function reload() {
    if (loading) { pendingReload = true; return; }
    loading = true;
    const requestedGeneration = generation;
    try {
      const response = await fetch('/api/v2/assembly/board' + scope, {signal:AbortSignal.timeout(15000)});
      if (!response.ok) throw new Error('Не удалось обновить список заказов');
      const board = await response.json();
      if (requestedGeneration === generation) render(board);
    } catch (error) {
      if (tracked.size) note('Не удалось получить результат обновления. Проверим повторно.', true);
    } finally {
      loading = false;
      if (pendingReload) { pendingReload = false; reload(); }
      else schedulePoll();
    }
  }
  refresh.addEventListener('click', async () => {
    if (posting || refresh.disabled) return;
    generation++;
    posting = true; refresh.disabled = true; refresh.classList.add('is-pending'); refresh.textContent = 'Обновляем заказы…';
    note('Запрашиваем свежие заказы у площадок…');
    try {
      const response = await fetch('/api/v2/assembly/refresh', {
        method:'POST', signal:AbortSignal.timeout(15000),
        headers:{'Content-Type':'application/json', 'X-CSRF-Token':csrf},
        body:JSON.stringify({account_id:root.dataset.account || null}),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Не удалось запросить заказы');
      tracked = new Set(result.run_ids); submissionErrors = result.errors;
      note(result.errors.length ? result.errors.join('. ') : tracked.size ? 'Заказы загружаются…' : 'Нет активных кабинетов для обновления', result.errors.length > 0);
    } catch (error) { note(error.message || 'Не удалось запросить заказы', true); }
    finally { generation++; posting = false; refresh.disabled = false; refresh.classList.remove('is-pending'); refresh.textContent = 'Обновить заказы'; reload(); }
  });
  root.addEventListener('assembly-board-change', reload);
  function schedulePoll() { clearTimeout(pollTimer); pollTimer = setTimeout(poll, tracked.size ? 1000 : 15000); }
  async function poll() { if (!document.hidden) await reload(); else schedulePoll(); }
  poll();
})();
