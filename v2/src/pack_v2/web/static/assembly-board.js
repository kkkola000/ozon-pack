/* Refresh only the board: never replace scanner inputs, drafts, or an active assembly. */
(() => {
  const root = document.querySelector('[data-assembly]');
  if (!root) return;
  const csrf = document.querySelector('meta[name=csrf-token]').content;
  const refresh = root.querySelector('[data-orders-refresh]');
  const message = root.querySelector('[data-refresh-message]');
  let loading = false, posting = false, tracked = new Set(), pendingReload = false, submissionErrors = [], lastRows = null;
  let pollTimer = null, successTimer = null, successUntil = 0, generation = 0;
  const dates = new Intl.DateTimeFormat('ru-RU', {timeZone:'Europe/Moscow',day:'2-digit',month:'2-digit',year:'numeric',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
  const deadline = value => {
    if (!value) return '—';
    const date = new Date(value); if (Number.isNaN(date.getTime())) return '—';
    const parts = Object.fromEntries(dates.formatToParts(date).map(p => [p.type,p.value]));
    return `${parts.day}.${parts.month}.${parts.year} ${parts.hour}:${parts.minute}`;
  };
  const element = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  };
  function note(text, error = false) {
    message.textContent = text; message.hidden = !text;
    message.className = 'assembly-refresh-message small ' + (error ? 'access-error' : 'muted');
  }
  function refreshButton() {
    const waiting = posting || tracked.size > 0;
    refresh.disabled = waiting;
    refresh.classList.toggle('is-pending', waiting);
    const label = waiting ? 'Обновляем заказы…' : successUntil > Date.now() ? 'Обновлено' : 'Обновить заказы';
    window.PackUI.button(refresh, label, waiting ? null : successUntil > Date.now() ? 'check' : 'refresh');
  }
  function finishRefresh(errors) {
    tracked.clear(); submissionErrors = [];
    note(errors.join('. '), errors.length > 0);
    if (!errors.length) {
      successUntil = Date.now() + 2000;
      clearTimeout(successTimer);
      successTimer = setTimeout(() => { successUntil = 0; refreshButton(); }, 2000);
    }
    refreshButton();
    window.PackNavigation?.refresh();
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
      const focusedArrow = document.activeElement?.matches('.assembly-queue-open');
      const fragment = document.createDocumentFragment();
      for (const shipment of board.queue) {
        const row = element('tr'); row.dataset.openShipment = shipment.id; row.tabIndex = 0;
        row.setAttribute('role', 'button'); row.setAttribute('aria-label', 'Открыть отправление ' + shipment.posting_number);
        if (shipment.busy && !shipment.mine) row.setAttribute('aria-disabled', 'true');
        const number = element('td'); number.append(element('b', shipment.posting_number, 'shipment-number'));
        if (shipment.secondary_number) { const extra=element('div',shipment.secondary_number,'muted small code-value');extra.dataset.shipmentSecondary='';number.append(extra); }
        const due=element('div',`Отгрузить до ${deadline(shipment.deadline)}${shipment.deadline ? ' МСК' : ''}`,'muted small');due.dataset.shipmentDeadline='';number.append(due);
        if (shipment.busy) number.append(element('div', shipment.mine ? 'Идёт ваша сборка' : 'Собирает другой сотрудник', 'muted small'));
        row.append(number);
        const products = element('td');
        for (const item of shipment.items) {
          const product = element('div', undefined, 'shipment-product product-name order-line-preview shipment-product-large');
          if (item.image_url?.startsWith('https://')) {
            const image=element('img');image.src=item.image_url;image.width=60;image.height=80;image.alt='';image.loading='lazy';image.referrerPolicy='no-referrer';product.append(image);
          } else product.append(element('span','—','shipment-photo-placeholder'));
          const text=element('div');text.append(element('b', item.name),element('div',`${item.article || '—'} · ${item.quantity} шт.`,'muted small'));product.append(text);products.append(product);
        }
        row.append(products);
        const account = element('td');account.append(element('b',shipment.account_title));
        account.append(element('div',`${({ozon:'Ozon',yandex:'Яндекс Маркет',avito:'Авито'})[shipment.marketplace] || shipment.marketplace} · ${shipment.warehouse || '—'}`,'muted small')); row.append(account);
        const statusCell = element('td'), waiting = shipment.state === 'awaiting_assembly';
        const badge = element(
          'span', waiting ? 'Ожидает сборки' : 'Ожидает отгрузки',
          'badge shipment-status ' + (waiting ? 'shipment-awaiting-assembly' : 'shipment-awaiting-dispatch')
        );
        badge.title = [shipment.source_status, shipment.source_substatus].filter(Boolean).join(' / ');
        statusCell.append(badge); row.append(statusCell);
        const action = element('td', undefined, 'assembly-queue-action');
        const open = element('button', undefined, 'btn small icon-only assembly-queue-open');
        open.type = 'button'; open.disabled = shipment.busy && !shipment.mine;
        open.setAttribute('aria-label', 'Перейти к сборке отправления ' + shipment.posting_number);
        open.append(window.PackUI.icon('arrow')); action.append(open); row.append(action); fragment.append(row);
      }
      if (!board.queue.length) {
        const row = element('tr'), cell = element('td', 'Заказов к сборке нет. Нажмите «Обновить заказы».', 'muted');
        cell.colSpan = 5; row.append(cell); fragment.append(row);
      }
      root.querySelector('[data-queue-rows]').replaceChildren(fragment);
      lastRows = signature;
      if (focused) {
        const row = [...root.querySelectorAll('[data-open-shipment]')].find(row => row.dataset.openShipment === focused);
        (focusedArrow ? row?.querySelector('.assembly-queue-open:not(:disabled)') || row : row)?.focus();
      }
    }
    const jobs = board.syncs.filter(s => tracked.has(s.id));
    if (tracked.size && !posting) {
      if (jobs.length !== tracked.size) {
        finishRefresh([...submissionErrors, 'Не удалось подтвердить обновление. Проверьте доступность кабинетов и повторите запрос']);
      } else if (jobs.every(run => ['succeeded', 'failed', 'stale'].includes(run.status))) {
        finishRefresh([...submissionErrors, ...jobs.filter(run => run.status !== 'succeeded').map(run => run.error || 'Не удалось обновить заказы кабинета')]);
      } else {
        const progress = jobs.map(run => {
          const account = board.accounts.find(a => a.id === run.account_id)?.title || 'Кабинет';
          const state = run.status === 'queued' ? 'ожидает очереди' : run.status === 'retrying' ? 'повтор после ошибки площадки' : run.status === 'running' ? `загружено ${run.items || 0}, страниц ${run.pages || 0}` : run.status === 'succeeded' ? 'обновлён' : run.error || 'не обновлён';
          return `${account}: ${state}`;
        });
        note([...submissionErrors, ...progress].join('. '), submissionErrors.length > 0 || jobs.some(run => ['failed', 'stale'].includes(run.status)));
      }
    }
    refreshButton();
  }
  async function reload() {
    if (loading) { pendingReload = true; return; }
    loading = true;
    const requestedGeneration = generation;
    try {
      const query = new URLSearchParams();
      if (root.dataset.account) query.set('account_id', root.dataset.account);
      for (const id of tracked) query.append('run_id', id);
      const response = await fetch('/api/v2/assembly/board?' + query, {signal:AbortSignal.timeout(15000)});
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
    clearTimeout(successTimer); successUntil = 0;
    posting = true; refreshButton();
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
      note(result.errors.length ? result.errors.join('. ') : tracked.size ? 'Заказы загружаются…' : 'Нет активных кабинетов для обновления', result.errors.length > 0 || !tracked.size);
    } catch (error) { note(error.message || 'Не удалось запросить заказы', true); }
    finally { generation++; posting = false; refreshButton(); reload(); }
  });
  root.addEventListener('assembly-board-change', reload);
  function schedulePoll() { clearTimeout(pollTimer); pollTimer = setTimeout(poll, tracked.size ? 1000 : 15000); }
  async function poll() { if (!document.hidden) await reload(); else schedulePoll(); }
  poll();
})();
