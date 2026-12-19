(() => {
  const root = document.querySelector('[data-assembly]');
  if (!root) return;
  const csrf = document.querySelector('meta[name=csrf-token]').content;
  const modal = root.querySelector('[data-assembly-modal]');
  const backdrop = root.querySelector('[data-assembly-backdrop]');
  const storageKey = `pack-v2:assembly:pending:${root.dataset.user}`;
  const queue = [];
  const closedSessions = new Set();
  const drafts = new Map();
  const omissionDrafts = new Map();
  const queuedValues = new Map();
  const labelQueue = [];
  const labelQueued = new Map();
  const labelAttempts = new Map();
  const downloadedLabels = new Set();
  const labelErrors = new Map();
  let labelBusy = false;
  let manualPrintBusy = false;
  let lastIssue = null;
  let rendering = false;
  let session = JSON.parse(root.dataset.session);
  let busy = false;
  let pending = null;
  let recovery = null;
  let paused = false;
  let layoutDraft = null;
  let draggingUnit = null;
  let pollTimer = null;
  let polling = false;
  let pollSoon = false;
  let waitingForRequirements = null;
  let openingScan = null;
  const find = (name) => root.querySelector(`[data-${name}]`);
  const uuid = () => {
    if (crypto.randomUUID) return crypto.randomUUID();
    // getRandomValues also works when the panel is opened by IP over HTTP.
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 15) | 64; bytes[8] = (bytes[8] & 63) | 128;
    const hex = [...bytes].map(value => value.toString(16).padStart(2, '0')).join('');
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  };
  const input = () => session ? root.querySelector('#assembly-code') : root.querySelector('#assembly-home-code');
  const canEditLayout = () => session?.layout?.editable && session.status === 'scanning'
    && !['prepared', 'checking', 'uncertain'].includes(session.data?.status);
  const fillFirstBox = 'Переместите товар в первое грузоместо перед сохранением.';
  const stages = { opening: 'Проверяем отправление', scanning: 'Проверка товаров', blocked: 'Повторите скан для проверки…',
    verified: 'Товары проверены', preparing: 'Площадка обрабатывает сборку', ready: 'Готов к отгрузке', stale: 'Нужна повторная проверка', expired: 'Время истекло', cancelled: 'Отменено' };
  const make = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  };
  const interactive = node => node?.closest?.('input:not([data-scan-input]), textarea, select, button, a[href], summary, [contenteditable]:not([contenteditable="false"]), [tabindex]');
  const focus = (preserveControls = false) => {
    const scanner = input();
    const editing = document.activeElement?.closest('input:not([data-scan-input]), textarea, select, .assembly-gtd, [contenteditable]:not([contenteditable="false"])');
    if (scanner && !scanner.readOnly && !document.hidden && !document.querySelector('dialog[open]') && !editing && !(preserveControls && interactive(document.activeElement))) scanner.focus({preventScroll:true});
  };
  // A click on the page/background must not strand keyboard-wedge scans on <body>.
  // Keep intentional focus in GTD/extra fields, controls and keyboard navigation.
  document.addEventListener('click', event => {
    if (!interactive(event.target) && window.getSelection()?.isCollapsed !== false) focus();
  });
  root.addEventListener('focusout', event => {
    if (event.target.matches('[data-scan-input]')) setTimeout(() => focus(true), 0);
  });
  window.addEventListener('focus', () => focus());
  root.addEventListener('assembly-focus-scanner', () => focus());
  document.addEventListener('visibilitychange', () => { if (!document.hidden) { focus(); wakePoll(); } });
  function notice(message, error = false) {
    const target = session ? find('assembly-message') : find('home-message');
    target.hidden = !message;
    target.textContent = message || '';
    target.className = `notice ${error ? 'error' : ''}`;
  }
  function render() {
    if (draggingUnit) return;
    modal.hidden = backdrop.hidden = !session;
    document.body.classList.toggle('assembly-is-open', Boolean(session));
    root.querySelector('.assembly-home-scanner').hidden = Boolean(session);
    const waiting = busy && !session || session?.status === 'opening';
    const scannerStatus = find('home-scanner-status');
    scannerStatus.classList.toggle('is-pending', Boolean(waiting));
    scannerStatus.classList.toggle('is-paused', paused);
    scannerStatus.querySelector('span').textContent = paused ? 'Сканирование приостановлено' : waiting ? 'Проверяем отправление…' : 'Сканер готов';
    root.querySelectorAll('[data-scan-input]').forEach(node => { node.readOnly = paused || waiting || Boolean(layoutDraft) || Boolean(session && !['scanning', 'blocked'].includes(session.status)); });
    root.querySelectorAll('[data-network-retry]').forEach(node => { node.hidden = !paused; });
    if (!session) return;
    find('assembly-account').textContent = `${session.market_title || 'Ozon'} · ${session.account_title}`;
    find('assembly-number').textContent = session.posting_number;
    renderLabels();
    find('assembly-progress').max = Math.max(1, session.need);
    find('assembly-progress').value = session.scanned;
    find('assembly-count').textContent = `${session.scanned} из ${session.need}`;
    find('assembly-footer').textContent = `Склад ${session.warehouse || '—'}`;
    rendering = true;
    try {
      const container = find('assembly-items');
      // A refresh can arrive between typing the weight and pressing Enter.
      const weight = !busy && document.activeElement?.dataset.weightFor ? document.activeElement : null;
      let restoreWeight;
      const editing = document.activeElement?.dataset.gtdUnit || document.activeElement?.dataset.gtdAbsent;
      const editingAbsent = Boolean(document.activeElement?.dataset.gtdAbsent);
      const selection = editing && !editingAbsent ? [document.activeElement.selectionStart, document.activeElement.selectionEnd] : null;
      container.replaceChildren();
      const yandex = session.marketplace === 'yandex';
      const canEdit = canEditLayout();
      const editable = canEdit && (!yandex || Boolean(layoutDraft));
      const groups = layoutDraft || session.layout?.groups || [];
      const display = [];
      if ((editable || yandex && groups.length > 1) && groups.length) {
        groups.forEach((group, index) => {
          const zone = make('section', 'assembly-layout-group'); zone.dataset.layoutGroup = index;
          const heading = make('h3', 'small', `${yandex ? 'Грузоместо' : 'Отправление'} ${index + 1}`);
          if (yandex && canEdit && index > 0) {
            const header = make('div', 'assembly-layout-heading');
            const remove = make('button', 'btn small assembly-cancel', 'Удалить');
            remove.type = 'button';
            remove.dataset.removeYandexBox = index;
            remove.setAttribute('aria-label', `Удалить грузоместо ${index + 1}`);
            remove.disabled = busy || paused || queue.length > 0;
            header.append(heading, remove);
            zone.append(header);
          } else zone.append(heading);
          container.append(zone);
          if (!group.length) zone.append(make('span', 'muted small', 'Перетащите товар сюда'));
          for (const uid of group) {
            const unit = session.layout.units.find(u => u.id === uid);
            const item = session.items.find(i => i.id === unit?.item_id);
            if (item) display.push({ ...item, need: 1, scanned: unit.scanned ? 1 : 0, _unitId: uid, _zone: zone });
          }
        });
      } else display.push(...session.items);
      let highlighted = false;
      for (const item of display) {
        const complete = item.scanned >= item.need;
        const selected = !complete && !highlighted;
        if (selected) highlighted = true;
        const card = make('article', `assembly-item ${complete ? 'complete' : selected ? 'selected' : ''}`);
        card.dataset.itemId = item.id;
        if (item._unitId) {
          card.draggable = editable && !busy && !paused && !queue.length; card.dataset.layoutUnit = item._unitId;
          const grip = make('button', 'assembly-layout-handle', '⠿'); grip.type = 'button'; grip.draggable = card.draggable;
          grip.title = yandex ? 'Перетащите товар в грузоместо. Alt при переносе — часть товара; Ctrl + стрелка — перенос с клавиатуры' : 'Перетащите товар в другое отправление. Клавиатура: Ctrl + стрелка вправо или влево';
          grip.setAttribute('aria-label', `Переместить ${item.name}`); grip.disabled = !card.draggable; card.append(grip);
        }
        const info = make('div', 'product-name');
        if (item.image_url?.startsWith('https://')) {
          const img = make('img'); img.src = item.image_url; img.width = 63; img.height = 84; img.alt = ''; img.referrerPolicy = 'no-referrer'; info.append(img);
        }
        const description = make('div', 'assembly-description');
        description.append(make('b', '', item.name));
        const sku = item.references.filter(pair => pair[0] === 'sku').map(pair => pair[1]).join(', ');
        description.append(make('div', 'muted small', `Артикул ${item.article || '—'}${sku ? ' · SKU ' + sku : ''}`));
        description.append(make('div', 'muted small code-value', `ШК ${item.codes.join(', ') || '—'}`));
        if (item.composition) {
          description.append(make('span', 'badge accent', item.composition.kind === 'kit' ? 'Комплект' : 'Набор'));
          const parts = item._unitId ? item.composition.units[item._unitId]?.parts || [] : item.composition.parts;
          const group = make('div', 'assembly-components');
          for (const part of parts) {
            const row = make('div', `assembly-component ${part.scanned >= part.need ? 'complete' : ''}`);
            row.append(make('span', '', part.name), make('b', '', `${part.scanned} / ${part.need}`)); group.append(row);
          }
          description.append(group);
        }
        if (selected && session.status === 'scanning') description.append(make('span', 'badge accent', 'Сканируйте этот товар'));
        info.append(description); card.append(info);
        const extra = session.data?.items?.[item.id];
        if (extra ? extra.cis : item.marking_hint) {
          const physicalStatus = item._unitId ? extra?.units?.find(unit => unit.id === item._unitId)?.cis_status : null;
          const state = physicalStatus ? ['accepted', 'rejected'].includes(physicalStatus) ? physicalStatus : 'pending' : extra?.mark_status || 'pending';
          const mark = make('span', `assembly-mark ${state}`, 'М');
          mark.title = state === 'accepted' ? session.marketplace === 'yandex' ? 'Честный знак принят Яндекс Маркетом' : 'Честный знак принят Ozon' : state === 'rejected' ? 'Честный знак не прошёл проверку' : 'Честный знак не проверен';
          mark.setAttribute('aria-label', mark.title); card.append(mark);
        }
        for (const [index, unit] of (extra?.units || []).entries()) {
          if (item._unitId && unit.id !== item._unitId) continue;
          if (unit.market_cis_message) description.append(make('div', `small ${unit.cis_status === 'rejected' ? 'access-error' : unit.cis_status === 'accepted' ? 'access-ok' : 'muted'}`, unit.market_cis_message));
          if (!unit.gtd_required) continue;
          const form = make('form', 'assembly-gtd'); form.dataset.gtdForm = unit.id;
          const field = make('input'); field.type = 'text'; field.autocomplete = 'off'; field.maxLength = 100;
          field.placeholder = `Указать ГТД${extra.units.length > 1 ? ' · ' + (index + 1) + '/' + extra.units.length : ''}`;
          field.setAttribute('aria-label', field.placeholder); field.dataset.gtdUnit = unit.id;
          field.value = drafts.get(unit.id) ?? unit.gtd;
          const disabled = !unit.scanned || paused || session.status !== 'scanning' || ['prepared', 'checking', 'uncertain'].includes(session.data?.status);
          const omitted = omissionDrafts.get(unit.id) ?? unit.gtd_omitted;
          field.disabled = disabled || omitted;
          const choice = make('label', 'assembly-gtd-choice');
          const checkbox = make('input'); checkbox.type = 'checkbox'; checkbox.dataset.gtdAbsent = unit.id;
          checkbox.checked = Boolean(omitted); checkbox.disabled = disabled;
          choice.append(checkbox, document.createTextNode('Не указывать'));
          form.append(field); if (unit.gtd_omission_allowed !== false) form.append(choice);
          const label = unit.gtd_status === 'accepted' ? session.marketplace === 'yandex' ? 'ГТД принята Яндекс Маркетом' : 'ГТД принята Ozon' : unit.gtd_status === 'rejected' ? 'Площадка не приняла ГТД' : unit.gtd_omitted ? 'Выбор «Не указывать» сохранён' : unit.gtd ? 'ГТД сохранена' : 'Введите ГТД и нажмите Enter';
          form.append(make('span', `small ${unit.gtd_status === 'accepted' ? 'access-ok' : unit.gtd_status === 'rejected' ? 'access-error' : 'muted'}`, label));
          description.append(form);
        }

        for (const unit of extra?.units || []) for (const entry of unit.extra || []) {
          const form=make('form','assembly-gtd'), field=make('input');
          const title={rnpt:'Указать РНПТ',weight:'Вес, г',imei:'Указать IMEI',origin_country:'Код страны происхождения'}[entry.field];
          field.type=entry.field==='weight'?'number':'text';field.value=entry.value;field.placeholder=title;field.setAttribute('aria-label',title);field.autocomplete='off';field.maxLength=100;
          if (entry.field === 'weight') {
            field.step = session.marketplace === 'ozon' ? 'any' : '1';
            field.dataset.weightFor = session.id + '/' + unit.id;
            if (weight?.dataset.weightFor === field.dataset.weightFor) restoreWeight = field;
          }
          field.disabled=!unit.scanned||paused||session.status!=='scanning'||['prepared','checking','uncertain'].includes(session.data?.status);
          const save=make('button','btn small','Сохранить');save.type='submit';save.disabled=field.disabled;
          form.append(field,save,make('span','small muted',entry.status==='accepted'?'Принято площадкой':entry.status==='rejected'?'Площадка отклонила значение':''));
          form.addEventListener('submit',event=>{event.preventDefault();if(!busy&&!paused){queue.push({action:'extra',code:{unit_id:unit.id,field:entry.field,value:field.value}});drain();}});
          description.append(form);
        }
        const amount = make('div', 'assembly-amount'); amount.append(make('b', '', `${complete ? '✓ ' : ''}${item.scanned} / ${item.need}`), make('span', 'small muted', complete ? 'проверено' : 'шт')); card.append(amount);
        (item._zone || container).append(card);
      }
      if (editable && groups.length < Math.min(session.layout.units.length, 100)) {
        const drop = make('section', 'assembly-layout-new'); drop.dataset.layoutGroup = groups.length;
        drop.append(make('b', '', `${yandex ? 'Новое грузоместо' : 'Новое отправление'} ${groups.length + 1}`), make('span', 'muted small', 'Перетащите товар сюда'));
        container.append(drop);
      }
      if (yandex && canEdit && !layoutDraft) {
        const add = make('button', 'btn small assembly-layout-save', 'Добавить грузоместо'); add.type = 'button'; add.dataset.addYandexBox = ''; add.disabled = busy || paused || queue.length > 0; container.append(add);
      }
      if (layoutDraft) {
        const save = make('button', 'btn small assembly-layout-save', 'Сохранить'); save.type = 'button';
        save.dataset.saveLayout = '';
        save.disabled = !canEdit || busy || paused || queue.length > 0 || (yandex && !groups[0]?.length);
        if (yandex) {
          const actions = make('div', 'assembly-layout-actions');
          const discard = make('button', 'btn small', 'Отменить изменения');
          discard.type = 'button';
          discard.dataset.discardYandexLayout = '';
          discard.disabled = busy || paused || queue.length > 0;
          actions.append(save, discard);
          container.append(actions);
        } else container.append(save);
      }
      for (const child of session.readiness?.children || []) {
        const link = make('a', 'btn assembly-layout-result', child.posting_number);
        link.href = `/pack?shipment_id=${encodeURIComponent(child.shipment_id)}`; container.append(link);
        const label = (session.labels || []).find(l => l.shipment_id === child.shipment_id && l.status === 'ready');
        if (label) { const pdf = make('a', 'btn small', 'Открыть PDF'); pdf.href = label.url; pdf.target = '_blank'; pdf.rel = 'noopener'; container.append(pdf); }
      }
      if (restoreWeight && !restoreWeight.disabled) {
        restoreWeight.value = weight.value;
        restoreWeight.focus({preventScroll:true});
      }
      if (editing) {
        const field = root.querySelector(`[data-gtd-${editingAbsent ? 'absent' : 'unit'}="${editing}"]`);
        if (field && !field.disabled) { field.focus(); if (selection) field.setSelectionRange(...selection); }
      }
    } finally { rendering = false; }
    const verify = root.querySelector('[data-assembly-action=complete], [data-assembly-action=verify]');
    verify.dataset.assemblyAction = session.shipping_supported === false ? 'verify' : 'complete';
    verify.textContent = session.shipping_supported === false ? 'Проверить товары' : 'Завершить сборку';
    verify.hidden = session.shipping_supported !== false || Boolean(session.readiness?.children?.length) || !['scanning', ...(session.shipping_supported === false ? [] : ['verified'])].includes(session.status);
    verify.disabled = busy || paused || Boolean(layoutDraft) || queue.length > 0 || session.need === 0 || session.scanned !== session.need || session.data?.can_verify === false;
    root.querySelector('[data-assembly-action=check_data]').hidden = !['uncertain', 'rejected'].includes(session.data?.status);
    root.querySelector('[data-assembly-action=cancel]').disabled = busy || paused || queue.length > 0;
    root.querySelector('[data-assembly-action=check_ready]').hidden = !session.readiness?.can_recheck;
    find('assembly-queue').hidden = !['ready', 'cancelled', ...(session.shipping_supported === false || session.readiness?.children?.length ? ['verified'] : [])].includes(session.status) && !['uncertain', 'rejected', 'stale'].includes(session.readiness?.status);
    const labelReady = (session.labels || []).some(label => label.status === 'ready');
    if (!paused) {
      if (lastIssue && ['opening', 'preparing', 'scanning'].includes(session.status)) notice(lastIssue, true);
      else if (session.status === 'opening') notice(session.refresh_status === 'retrying' ? session.refresh_message || 'Площадка временно недоступна. Повторяем проверку…' : session.refresh_status === 'succeeded' ? session.data?.message || 'Завершаем проверку отправления…' : 'Получаем актуальный состав и состояние отправления…');
      else if (session.data?.can_complete_sticker && session.need > 0 && session.scanned === session.need) notice(session.data.message);
      else if (session.status === 'ready') notice('Сборка завершена.');
      else if (session.readiness?.status !== 'accepted' && session.readiness?.message) notice(session.readiness.message, ['rejected', 'stale'].includes(session.readiness.status));
      else if (labelReady && session.status === 'scanning') notice('Наклейте и отсканируйте стикер отправления');
      else if (session.readiness?.status === 'accepted') notice('Получаем стикер отправления…');
      else if (session.status === 'verified') notice(session.shipping_supported === false ? 'Товары и дополнительные данные проверены. Готовность и ярлыки Яндекс Маркета будут подключены следующим этапом.' : `Товары проверены. Завершите сборку для подтверждения готовности ${session.market_title}.`);
      else if (session.data?.message) notice(session.data.message, ['rejected', 'uncertain', 'blocked'].includes(session.data.status));
      else if (session.message) notice(session.message, session.status === 'stale');
      else if (session.data?.status === 'accepted') notice('');
    }
    if (session.status === 'scanning') {
      if (session.data?.pending_unit_id) input().placeholder = 'Сканируйте код «Честный знак» этого товара…';
      else if (labelReady) input().placeholder = 'Сканируйте стикер отправления…';
      else if (session.need && session.scanned === session.need && (session.data?.can_verify || session.data?.can_complete_sticker)) {
        input().placeholder = session.shipping_supported === false ? 'Нажмите «Проверить товары»…' : 'Получаем стикер отправления…';
      } else input().placeholder = 'Сканируйте товар…';
    } else input().placeholder = session.status === 'preparing' ? `${session.market_title} обрабатывает сборку` : stages[session.status];
    find('assembly-message').classList.toggle('is-loading', !paused && (['opening', 'preparing'].includes(session.status) || ['prepared', 'checking'].includes(session.data?.status)));
    if (session.status === 'blocked' && !paused) notice(session.message || 'Не удалось проверить отправление. Повторите скан для проверки.', true);
  }
  function labelReceipt(label) { return `pack-v2:label:${root.dataset.user}:${label.key}`; }
  function wasDownloaded(label) {
    if (downloadedLabels.has(label.key)) return true;
    try { return sessionStorage.getItem(labelReceipt(label)) === 'done'; } catch (_) { return false; }
  }
  function renderLabels() {
    const labels = session.labels || [], ready = labels.filter(l => l.status === 'ready');
    const buttons = find('label-buttons'); buttons.replaceChildren();
    if (labels.length === 1 && ready.length) {
      const pdf = make('a', 'btn', 'Открыть PDF'); pdf.href = ready[0].url; pdf.target = '_blank'; pdf.rel = 'noopener'; buttons.append(pdf);
    }
    if (labels.length) {
      const print = make('button', 'btn', labels.length > 1 ? 'Печать стикеров' : 'Печать стикера');
      print.type = 'button'; print.dataset.labelPrintAll = ''; print.disabled = !ready.length || manualPrintBusy; buttons.append(print);
      const download = make('button', 'btn', labels.length > 1 ? 'Скачать стикеры' : 'Скачать стикер');
      download.type = 'button'; download.dataset.labelDownloadAll = ''; download.disabled = !ready.length; buttons.append(download);
      if(labels.length>1&&ready.length===labels.length){const zip=make('a','btn','Скачать ZIP');zip.href='/api/v2/assembly/'+session.id+'/labels.zip';buttons.append(zip);}
    }
    if (labels.some(l => l.status === 'failed')) {
      const retry = make('button', 'btn', 'Повторить загрузку'); retry.type = 'button'; retry.dataset.assemblyAction = 'retry_label';
      retry.disabled = busy || paused; buttons.append(retry);
    }
    const failedDownload = ready.some(l => labelErrors.has(l.key));
    const status = find('label-status'); status.hidden = !labels.length;
    status.textContent = failedDownload ? 'Стикер получен. Не удалось скачать файл — нажмите «Скачать стикер».' : labels.length === 1 ? labels[0].message :
      `Получено стикеров: ${ready.length} из ${labels.length}${labels.some(l => l.status === 'failed') ? '. Повторите загрузку недостающих.' : ''}`;
    for (const label of ready) {
      if (!wasDownloaded(label) && (labelAttempts.get(label.key) || 0) < 3) queueLabel(label, true);
    }
  }
  function queueLabel(label, automatic, source = session) {
    if (labelQueued.has(label.key)) return;
    const filename = `${source.marketplace || 'ozon'}-${source.account_id || root.dataset.account || 'panel'}-${label.posting_number.replace(/[^a-zA-Z0-9_-]/g, '')}.pdf`;
    const job = { label, automatic, filename, sessionId: source.id, completed: source.status === 'ready' && source.sticker_verified };
    labelQueued.set(label.key, job);
    labelQueue.push(job);
    downloadLabel();
  }
  async function downloadLabel() {
    if (labelBusy || !labelQueue.length) return;
    const job = labelQueue.shift();
    const { label, automatic, filename } = job;
    const valid = () => job.completed || (session?.id === job.sessionId &&
      session.labels?.some(l => l.key === label.key && l.status === 'ready'));
    labelBusy = true;
    try {
      if (!valid() || automatic && wasDownloaded(label)) return;
      labelAttempts.set(label.key, (labelAttempts.get(label.key) || 0) + 1);
      const response = await fetch(label.url + '?download=true', { signal: AbortSignal.timeout(20000) });
      if (!response.ok || !response.headers.get('content-type')?.startsWith('application/pdf')) throw new Error('Label unavailable');
      const file = await response.blob();
      if (!file.size || file.size > 8388608 || await file.slice(0, 5).text() !== '%PDF-') throw new Error('Invalid label');
      if (!valid()) return;
      const savedToFolder = await window.PackDownloads?.save(file, filename);
      if (!savedToFolder) {
        const url = URL.createObjectURL(file), anchor = document.createElement('a');
        anchor.href = url; anchor.download = filename;
        document.body.append(anchor); anchor.click(); anchor.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
      }
      downloadedLabels.add(label.key);
      try { sessionStorage.setItem(labelReceipt(label), 'done'); } catch (_) { /* The manual button remains available. */ }
      labelErrors.delete(label.key);
    } catch (_) { labelErrors.set(label.key, true); }
    finally { labelBusy = false; labelQueued.delete(label.key); downloadLabel(); }
  }
  async function finishDownloads(source) {
    const id = source.id;
    const keys = new Set((source.labels || []).map(label => label.key));
    const deadline = Date.now() + 120000;
    while (source?.id === id && source.status === 'ready' && source.sticker_verified) {
      let pending = false;
      for (const label of source.labels || []) {
        if (!keys.has(label.key) || wasDownloaded(label)) continue;
        if (['queued', 'processing'].includes(label.status)) pending = true;
        if (label.status !== 'ready') continue;
        const job = labelQueued.get(label.key);
        if (job?.sessionId === id) job.completed = true;
        else if ((labelAttempts.get(label.key) || 0) < 3) queueLabel(label, true, source);
      }
      if (!pending || Date.now() >= deadline) return;
      await new Promise(resolve => setTimeout(resolve, 1500));
      try {
        const response = await fetch(`/api/v2/assembly/${id}`, { signal: AbortSignal.timeout(10000) });
        if (!response.ok) return;
        source = (await response.json()).session;
      } catch (_) { /* Retry pending labels within the same deadline. */ }
    }
  }
  function apply(next) {
    if (next && session?.id === next.id && next.revision < session.revision) return;
    const finishedByScan = next?.status === 'ready' && next.sticker_verified;
    if (finishedByScan || next?.status === 'cancelled') {
      const alreadyClosed = closedSessions.has(next.id);
      closedSessions.add(next.id);
      if (session && session.id !== next.id) return;
      // Only verified completion may outlive the modal. Keep cancellation and stale labels blocked.
      if (finishedByScan && !alreadyClosed) finishDownloads(next);
      next = null;
    }
    if (next && closedSessions.has(next.id)) return;
    if (openingScan && (openingScan !== next?.id || next.status !== 'opening')) {
      if (openingScan === next?.id) window.PackScanFeedback?.play(next.status === 'scanning');
      openingScan = null;
    }
    if (session?.id !== next?.id) { drafts.clear(); omissionDrafts.clear(); queuedValues.clear(); }
    if (session?.id !== next?.id || next?.status !== 'scanning') { layoutDraft = null; draggingUnit = null; }
    const scannerWasReadOnly = input()?.readOnly ?? true;
    const previous = session;
    session = next;
    if (previous?.id !== next?.id) lastIssue = null;
    if (previous?.id !== next?.id || previous?.status !== next?.status) root.dispatchEvent(new Event('assembly-board-change'));
    render();
    // A background read can unblock the scanner without send() restoring focus.
    // Preserve intentional focus in GTD, other fields and keyboard controls.
    if (finishedByScan) focus();
    else if (scannerWasReadOnly) focus(true);
    window.PackPrinting?.sync(session, printNotice);
    const shouldPrepare = session?.data?.can_verify || session?.data?.can_complete_sticker && !session.labels?.length;
    if (session?.status === 'scanning' && session.need > 0 && session.scanned === session.need && shouldPrepare && !session.readiness && !layoutDraft && !hasUnsavedGtd() && !queue.some(task => task.action === 'prepare')) {
      queue.push({ action: 'prepare' });
      drain();
    }
  }
  function printNotice(text, state) {
    let note = root.querySelector('[data-print-status]');
    if (!note) { note = make('p', 'muted small printing-status'); note.dataset.printStatus = ''; note.setAttribute('role','status'); root.querySelector('.assembly-scan-body').append(note); }
    note.hidden = !text;
    note.textContent = text; note.className = `muted small printing-status ${state || ''}`;
  }
  async function decode(response) {
    const data = await response.json();
    if ([401, 403].includes(response.status)) { paused = true; notice(data.detail || 'Войдите в панель заново', true); render(); window.location.assign('/login?next=%2Fpack'); }
    return data;
  }
  function persist(request) {
    const metadata = { ...request, payload: { ...request.payload } };
    metadata.needsCode = Object.hasOwn(metadata.payload, 'code');
    delete metadata.payload.code;
    metadata.needsGtd = (request.action === 'gtd' && !request.payload.absent) || request.action === 'extra';
    delete metadata.payload.value;
    try { sessionStorage.setItem(storageKey, JSON.stringify(metadata)); } catch (_) { /* Retry still uses the in-memory command. */ }
  }
  function scanOutcome(request, result) {
    if (!request?.scanFeedback || result.pending) return;
    if (result.ok && result.code === 'opening' && result.session) {
      openingScan = result.session.id;
      return;
    }
    if (request.action === 'activate') openingScan = null;
    window.PackScanFeedback?.play(result.ok === true);
  }
  async function send(request) {
    busy = true; pending = request; persist(request); render();
    if (['open', 'retry'].includes(request.action)) waitingForRequirements = null;
    if (!session) notice('Проверяем отправление…');
    try {
      const response = await fetch(request.url, { method: 'POST', signal: AbortSignal.timeout(20000), headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf }, body: JSON.stringify(request.payload) });
      const result = await decode(response);
      if (request.action === 'activate') waitingForRequirements = result.pending && result.code === 'waiting_data' ? session?.id : null;
      sessionStorage.removeItem(storageKey); pending = recovery = null;
      const failed = !result.pending && (!response.ok || result.ok === false);
      const message = result.message || (typeof result.detail === 'string' && result.detail) || (failed ? 'Не удалось выполнить действие. Повторите попытку.' : '');
      lastIssue = failed ? message : null;
      if (request.action === 'gtd') {
        queuedValues.delete(request.payload.unit_id);
        if (result.ok) { drafts.delete(request.payload.unit_id); omissionDrafts.delete(request.payload.unit_id); }
      }
      if (request.action === 'layout' && result.ok) layoutDraft = null;
      scanOutcome(request, result);
      if (result.session) apply(result.session);
      notice(message, failed);
      if (!response.ok && !result.session) {
        const current = await fetch('/api/v2/assembly/current');
        if (current.ok) apply((await current.json()).session);
      }
    } catch (_) {
      paused = true;
      notice('Связь прервана. Повторите запрос — скан не будет засчитан дважды.', true);
      if (request.scanFeedback) window.PackScanFeedback?.play(false);
    } finally { busy = false; render(); if (!paused) { focus(); drain(); if (request.action !== 'activate') wakePoll(); } }
  }
  function build(action, code, target) {
    const payload = { command_id: uuid() };
    if (action === 'open') {
      if (root.dataset.account) payload.account_id = root.dataset.account;
      if (target) payload.shipment_id = target; else payload.code = code;
      return { action, url: '/api/v2/assembly/open', payload };
    }
    Object.assign(payload, { lease_token: session.lease_token, revision: session.revision });
    if (action === 'gtd') { payload.unit_id = target; payload.value = code.value; if (code.absent) payload.absent = true; }
    else if (action === 'extra') Object.assign(payload,code);
    else if (action === 'layout') payload.groups = code;
    else if (code !== undefined) payload.code = code;
    return { action, url: `/api/v2/assembly/${session.id}/${action}`, payload };
  }
  function drain() {
    if (busy || paused || !queue.length) return;
    const task = queue.shift();
    const request = task.request || build(task.action, task.code, task.target);
    if (task.scanFeedback || task.action === 'activate' && openingScan === session?.id) request.scanFeedback = true;
    send(request);
  }
  function moveUnit(uid, target, partial = false) {
    if (!session?.layout?.editable || session.status !== 'scanning' || busy || paused || queue.length) return;
    const groups = (layoutDraft || session.layout.groups).map(group => [...group]);
    if (!session.layout.units.some(u => u.id === uid) || target < 0 || target > groups.length || target >= 100) return;
    if (groups[target]?.includes(uid)) return;
    const destination = groups[target] || [];
    if (target === groups.length) groups.push(destination);
    const yandex = session.marketplace === 'yandex';
    const makePart = partial && yandex;
    if (makePart) {
      const source = groups.find(g => g.includes(uid));
      if (source && source.length > 1) { source.splice(source.indexOf(uid), 1); groups.push([uid]); }
    } else groups.forEach(group => { const at = group.indexOf(uid); if (at >= 0) group.splice(at, 1); });
    destination.push(uid);
    layoutDraft = groups.filter((group, index) => group.length || (yandex && index === 0));
    render();
    notice(yandex && !layoutDraft[0].length ? fillFirstBox : 'Сохраните распределение товаров');
  }
  function removeYandexBox(index) {
    if (session?.marketplace !== 'yandex' || !canEditLayout() || busy || paused || queue.length) return;
    const current = layoutDraft || session.layout.groups;
    if (index <= 0 || !current[index]) return;
    const remaining = current.filter((_, i) => i !== index).map(group => [...group]);
    const copies = new Map();
    for (const uid of remaining.flat()) copies.set(uid, (copies.get(uid) || 0) + 1);
    // Parts that still have another box stay assigned to the same physical unit.
    const wholeUnits = current[index].filter(uid => !copies.has(uid));
    let message = 'Нажмите «Сохранить», чтобы удалить грузоместо.';
    if (wholeUnits.length) {
      const target = remaining.findIndex(group => group.every(uid => copies.get(uid) === 1));
      if (target < 0) {
        layoutDraft = current;
        render();
        notice('В оставшихся грузоместах только части товаров. Перераспределите товары перед удалением.', true);
        return;
      }
      remaining[target].push(...wholeUnits);
      message = `Товары перенесены в грузоместо ${target + 1}. Нажмите «Сохранить».`;
    }
    layoutDraft = JSON.stringify(remaining) === JSON.stringify(session.layout.groups) ? null : remaining;
    render();
    if (layoutDraft) {
      notice(layoutDraft[0].length ? message : fillFirstBox);
      find('save-layout')?.focus({preventScroll:true});
    } else {
      notice('');
      focus();
    }
  }
  root.addEventListener('dragstart', event => {
    const card = event.target.closest('[data-layout-unit]');
    if (!card?.draggable || busy || paused) { event.preventDefault(); return; }
    draggingUnit = card.dataset.layoutUnit; event.dataTransfer.setData('text/plain', draggingUnit); event.dataTransfer.effectAllowed = 'move';
    root.classList.add('assembly-layout-dragging');
  });
  root.addEventListener('dragover', event => { if (draggingUnit && event.target.closest('[data-layout-group]')) event.preventDefault(); });
  root.addEventListener('drop', event => {
    const zone = event.target.closest('[data-layout-group]');
    if (!draggingUnit) return;
    event.preventDefault(); const uid = draggingUnit; draggingUnit = null; root.classList.remove('assembly-layout-dragging');
    if (zone) moveUnit(uid, Number(zone.dataset.layoutGroup), event.altKey); else render();
  });
  root.addEventListener('dragend', () => { draggingUnit = null; root.classList.remove('assembly-layout-dragging'); render(); });
  root.addEventListener('pointerdown', event => {
    const grip = event.target.closest('.assembly-layout-handle');
    if (!grip || grip.disabled || event.pointerType === 'mouse') return;
    draggingUnit = grip.closest('[data-layout-unit]').dataset.layoutUnit; root.classList.add('assembly-layout-dragging'); grip.setPointerCapture(event.pointerId);
  });
  root.addEventListener('pointerup', event => {
    if (event.pointerType === 'mouse' || !draggingUnit) return;
    const zone = document.elementFromPoint(event.clientX, event.clientY)?.closest('[data-layout-group]');
    const uid = draggingUnit; draggingUnit = null; root.classList.remove('assembly-layout-dragging');
    if (zone) moveUnit(uid, Number(zone.dataset.layoutGroup), event.altKey); else render();
  });
  root.addEventListener('pointercancel', event => {
    // Native mouse drag cancels the pointer stream; rebuilding its source aborts HTML drag-and-drop.
    if (event.pointerType === 'mouse') return;
    draggingUnit = null; root.classList.remove('assembly-layout-dragging'); render();
  });
  root.addEventListener('click', event => {
    const remove = event.target.closest('[data-remove-yandex-box]');
    if (remove && !remove.disabled) {
      removeYandexBox(Number(remove.dataset.removeYandexBox));
      return;
    }
    const discard = event.target.closest('[data-discard-yandex-layout]');
    if (discard && !discard.disabled) {
      layoutDraft = null;
      render(); notice(''); focus();
      return;
    }
    if (event.target.closest('[data-add-yandex-box]') && session && !busy && !paused) {
      const groups = session.layout.groups.map(g => [...g]);
      if (session.layout.units.length === 1) groups.push([...groups[0]]);
      else groups.push([]);
      layoutDraft = groups; render(); notice('Перетащите товары и нажмите «Сохранить». Для разделения товара удерживайте Alt при переносе.');
    }
    const printButton = event.target.closest('[data-label-print-all]');
    if (printButton && !printButton.disabled && !manualPrintBusy) {
      manualPrintBusy = true; printButton.disabled = true;
      const current = session;
      Promise.all((current.labels || []).filter(l => l.status === 'ready').map(label => window.PackPrinting.label(label,current.id,(text,state) => { if (session?.id === current.id) printNotice(text,state); }))).finally(() => { manualPrintBusy = false; if (session) renderLabels(); });
    }
    if (event.target.closest('[data-label-download-all]')) {
      for (const label of session?.labels || []) if (label.status === 'ready') queueLabel(label, false);
    }
    if (event.target.closest('[data-assembly-action=retry_label]') && !busy && !paused && session) { queue.push({ action: 'retry_label' }); drain(); }
    const save = event.target.closest('[data-save-layout]');
    if (save && !save.disabled && layoutDraft && !busy && !paused) {
      queue.push({ action: 'layout', code: layoutDraft.map(group => [...group]) }); drain();
    }
  });
  root.addEventListener('keydown', event => {
    const grip = event.target.closest('.assembly-layout-handle');
    if (!grip || !event.ctrlKey || !['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
    event.preventDefault(); const card = grip.closest('[data-layout-unit]');
    moveUnit(card.dataset.layoutUnit, Number(card.closest('[data-layout-group]').dataset.layoutGroup) + (event.key === 'ArrowRight' ? 1 : -1), event.altKey);
    root.querySelector(`[data-layout-unit="${card.dataset.layoutUnit}"] .assembly-layout-handle`)?.focus();
  });
  // Keyboard scanners can send a full code while the server is still opening the order.
  // Discard that scan through Enter, even if the field becomes editable midway.
  let blockedScanAt = 0;
  document.addEventListener('keydown', event => {
    if (event.ctrlKey || event.metaKey || event.altKey || document.querySelector('dialog[open]')) return;
    const now = Date.now();
    if (now - blockedScanAt > 1000) blockedScanAt = 0;
    if (!blockedScanAt && (!session || paused || !input().readOnly ||
        !['opening', 'preparing'].includes(session.status) ||
        event.target.closest('textarea, select, input:not([data-scan-input]), [contenteditable]'))) return;
    if (event.key.length === 1 && event.key !== ' ') {
      blockedScanAt = now;
      event.preventDefault();
    } else if (event.key === 'Enter' && blockedScanAt) {
      blockedScanAt = 0;
      event.preventDefault();
      event.stopPropagation();
      lastIssue = 'Скан не засчитан. Дождитесь окончания проверки и повторите скан.';
      notice(lastIssue, true);
      window.PackScanFeedback?.play(false);
    }
  }, true);
  root.querySelectorAll('[data-scan-form]').forEach(form => form.addEventListener('submit', event => {
    event.preventDefault();
    const field = form.querySelector('input');
    const code = field.value; field.value = '';
    if (!code || field.readOnly) return;
    if (recovery?.needsCode) {
      const request = { ...recovery, scanFeedback:true, payload: { ...recovery.payload, code } };
      paused = false; queue.unshift({ request }); drain(); return;
    }
    if (session?.status === 'blocked') { queue.push({ action:'retry', scanFeedback:true }); drain(); return; }
    if (hasUnsavedGtd()) {
      lastIssue = 'Укажите ГТД или выберите «Не указывать»';
      notice(lastIssue, true);
      window.PackScanFeedback?.play(false);
      return;
    }
    queue.push({ action:session ? 'scan' : 'open', code, scanFeedback:true }); drain();
  }));
  root.addEventListener('input', event => {
    if (event.target.dataset.gtdUnit) drafts.set(event.target.dataset.gtdUnit, event.target.value);
  });
  const gtdUnit = id => Object.values(session?.data?.items || {}).flatMap(item => item.units).find(unit => unit.id === id);
  function hasUnsavedGtd() {
    return [...new Set([...drafts.keys(), ...omissionDrafts.keys()])].some(id => {
      const saved = gtdUnit(id); if (!saved) return false;
      const absent = omissionDrafts.get(id) ?? saved.gtd_omitted;
      return absent !== saved.gtd_omitted || !absent && (drafts.get(id) ?? saved.gtd).trim() !== saved.gtd;
    });
  }
  function saveGtd(field) {
    const unitId = field.dataset.gtdUnit, saved = gtdUnit(unitId);
    const absent = omissionDrafts.get(unitId) ?? saved?.gtd_omitted ?? false;
    const value = absent ? '' : field.value.trim();
    const choice = JSON.stringify({ value, absent });
    if (rendering || !field.isConnected || !saved || !absent && (field.disabled || !value) || queuedValues.get(unitId) === choice) return;
    if (!recovery?.needsGtd && saved.gtd_omitted === absent && (absent || saved.gtd === value) && saved.gtd_status !== 'rejected') {
      drafts.delete(unitId); omissionDrafts.delete(unitId); return;
    }
    if (recovery?.needsGtd) {
      if (recovery.payload.unit_id !== unitId || absent) { notice('Сначала повторите ГТД последнего запроса', true); return; }
      paused = false; queue.unshift({ request: { ...recovery, payload: { ...recovery.payload, value } } });
    } else if (paused) return;
    else queue.push({ action: 'gtd', target: unitId, code: { value, absent } });
    queuedValues.set(unitId, choice); drain();
  }
  root.addEventListener('submit', event => {
    if (!event.target.dataset.gtdForm) return;
    event.preventDefault(); const field = event.target.querySelector('[data-gtd-unit]'); saveGtd(field);
  });
  root.addEventListener('change', event => {
    if (event.target.dataset.gtdAbsent) {
      const id = event.target.dataset.gtdAbsent;
      omissionDrafts.set(id, event.target.checked);
      const field = event.target.closest('form').querySelector('[data-gtd-unit]');
      field.disabled = event.target.checked;
      saveGtd(field);
    } else if (event.target.dataset.gtdUnit && drafts.has(event.target.dataset.gtdUnit)) saveGtd(event.target);
  });
  root.addEventListener('focusout', event => {
    if (event.relatedTarget?.dataset.gtdAbsent === event.target.dataset.gtdUnit) return;
    if (event.target.dataset.gtdUnit && drafts.has(event.target.dataset.gtdUnit)) saveGtd(event.target);
  });
  function openRow(row) {
    if (!row || row.getAttribute('aria-disabled') === 'true' || busy || paused || session) return;
    queue.push({ action: 'open', target: row.dataset.openShipment }); drain();
  }
  root.addEventListener('click', event => openRow(event.target.closest('[data-open-shipment]')));
  root.addEventListener('keydown', event => {
    const row = event.target.closest('[data-open-shipment]');
    if (row && ['Enter', ' '].includes(event.key)) { event.preventDefault(); openRow(row); }
  });
  root.querySelectorAll('[data-assembly-action]').forEach(button => button.addEventListener('click', () => { if (!busy && !paused && session) { if (button.dataset.assemblyAction === 'complete' && hasUnsavedGtd()) { notice('Укажите ГТД или выберите «Не указывать»', true); return; } queue.push({ action: button.dataset.assemblyAction }); drain(); } }));
  root.querySelectorAll('[data-network-retry]').forEach(button => button.addEventListener('click', () => {
    if (busy) return;
    paused = false;
    if (pending) send(pending);
    else if (recovery) recover().then(() => { render(); if (recovery?.needsCode && !paused) notice('Повторите последний скан'); focus(); });
  }));
  async function recover() {
    try { recovery = JSON.parse(sessionStorage.getItem(storageKey)); } catch (_) { sessionStorage.removeItem(storageKey); }
    if (!recovery) return;
    try {
      const response = await fetch(`/api/v2/assembly/commands/${recovery.payload.command_id}`);
      if (response.ok) {
        const result = await response.json();
        scanOutcome(recovery, result);
        if (result.session) apply(result.session);
        sessionStorage.removeItem(storageKey); recovery = null;
      }
      else if (response.status === 404 && !recovery.needsCode && !recovery.needsGtd) { await send(recovery); }
      else if (response.status === 404) { notice(recovery.needsGtd ? 'Повторно введите ГТД для последнего запроса' : 'Повторите последний незавершённый скан'); }
      else { paused = true; notice('Войдите в панель заново', true); }
    } catch (_) { paused = true; notice('Не удалось проверить предыдущий запрос. Повторите попытку.', true); }
  }
  function wakePoll() {
    clearTimeout(pollTimer);
    if (polling) { pollSoon = true; return; }
    pollTimer = setTimeout(poll, 0);
  }
  async function poll() {
    if (polling) return;
    polling = true;
    try {
      if (!busy && !paused && session && !document.hidden && (['opening', 'scanning', 'blocked', 'preparing'].includes(session.status) || ['queued', 'checking'].includes(session.readiness?.status) || (session.labels || []).some(l => ['queued', 'processing'].includes(l.status)))) {
        const sessionId = session.id;
        const response = await fetch(`/api/v2/assembly/${sessionId}`);
        if (response.ok && session?.id === sessionId && !busy) {
          const next = (await response.json()).session;
          // A cancelled/replaced assembly must never be restored by an old poll.
          if (session?.id !== sessionId || busy) return;
          apply(next);
          if (session?.status === 'opening' && ['succeeded', 'failed', 'stale'].includes(session.refresh_status) && (waitingForRequirements !== session.id || session.data?.status !== 'pending') && !queue.some(task => task.action === 'activate')) { queue.push({ action: 'activate' }); drain(); }
        }
      }
    } catch (_) { /* Read failures never advance the product counter. */ }
    finally {
      polling = false;
      const fast = ['opening', 'preparing'].includes(session?.status) || ['prepared', 'checking'].includes(session?.data?.status) || (session?.labels || []).some(l => ['queued', 'processing'].includes(l.status));
      pollTimer = setTimeout(poll, pollSoon ? 0 : fast ? 500 : 5000);
      pollSoon = false;
    }
  }
  setInterval(async () => {
    if (!session || busy || paused || document.hidden || !['opening', 'scanning', 'blocked', 'preparing'].includes(session.status)) return;
    try {
      const response = await fetch(`/api/v2/assembly/${session.id}/heartbeat`, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf }, body: JSON.stringify({ lease_token: session.lease_token }) });
      const result = await decode(response); if (result.session) apply(result.session);
    } catch (_) { /* The server lease remains authoritative. */ }
  }, 20000);
  root.addEventListener('keydown', event => {
    if (event.target.matches('[data-scan-input]') && !event.target.readOnly && (event.key === '\x1d' || event.key === 'GroupSeparator' || event.ctrlKey && event.code === 'BracketRight')) {
      event.preventDefault(); event.target.setRangeText('\x1d', event.target.selectionStart, event.target.selectionEnd, 'end'); return;
    }
    if (!session) return;
    if (event.key === 'Escape') input().focus();
    if (event.key === 'Tab') {
      const nodes = [...modal.querySelectorAll('input, button, a[href]')].filter(node => !node.disabled && node.getClientRects().length);
      const first = nodes[0], last = nodes[nodes.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    }
  });
  render();
  window.PackPrinting?.sync(session, printNotice);
  recover().then(() => {
    if (!recovery && root.dataset.open && !session) { queue.push({ action: 'open', target: root.dataset.open }); drain(); }
    focus(); wakePoll();
  });
})();
