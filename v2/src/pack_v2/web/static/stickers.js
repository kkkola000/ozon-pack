(() => {
  const archive = document.querySelector('[data-sticker-archive]');
  if (!archive) return;
  const csrf = document.querySelector('meta[name=csrf-token]').content;
  const dialog = document.querySelector('[data-marking-dialog]');
  const rows = dialog.querySelector('[data-marking-rows]');
  const error = dialog.querySelector('[data-marking-error]');
  const printReport = (node, text, state='') => { node.hidden = !text; node.textContent = text; node.className = `notice ${state}`; };
  async function printMarks(marks) {
    if (busy || !labelId) return;
    busy = true; rows.querySelectorAll('button').forEach(n => { n.disabled = true; });
    try { await window.PackPrinting.marking(labelId, marks.map(m => ({id:m.id,revision:m.revision})), (text,state) => printReport(dialog.querySelector('[data-marking-print-notice]'),text,state)); }
    finally { busy = false; rows.querySelectorAll('button').forEach(n => { n.disabled = false; }); }
  }
  let labelId = null, busy = false, requestVersion = 0;
  const make = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  };
  const checks = { accepted:['Принят','ok'], rejected:['Отклонён','err'], pending:['Ожидает проверки',''], unknown:['Результат не подтверждён','warn'] };
  const showError = text => { error.hidden = !text; error.textContent = text; };
  function draw(data) {
    rows.replaceChildren();
    document.getElementById('marking-title').textContent = `Честный знак · ${data.posting_number}`;
    dialog.querySelector('[data-marking-release-help]').hidden = !data.can_manage;
    for (const mark of data.marks) {
      const row = make('tr'); row.dataset.markId = mark.id;
      const product = make('td'); product.append(make('b','',mark.product.name || 'Товар'), make('div','muted small',mark.product.article || ''));
      const identity = make('td'); identity.append(make('div','code-value',mark.gtin), make('div','code-value',mark.serial));
      if (mark.code) { const full = make('details','stickers-full-code'); full.append(make('summary','small','Полный код'),make('code','',mark.code)); identity.append(full); }
      const binding = make('td');
      const title = mark.binding === 'unbound' ? mark.release_reason === 'shipment_split' ? 'Перенесён' : mark.release_reason === 'replacement_confirmed' ? 'Заменён' : 'Отвязан' : mark.binding === 'retired' ? 'Ожидает сверки' : 'Привязан';
      binding.append(make('span',`badge ${mark.binding === 'bound' ? 'accent' : ''}`,title));
      const check = make('td'), status = checks[mark.check] || checks.unknown;
      check.append(make('span',`badge ${status[1]}`,status[0]));
      const actions = make('td','stickers-actions');
      if (data.can_reprint) {
        const print = make('button','btn small','Печать'); print.type = 'button'; print.disabled = busy;
        print.addEventListener('click', () => printMarks([mark])); actions.append(print);
      }
      if (mark.can_release) {
        const button = make('button','btn small','Отвязать'); button.type = 'button'; button.disabled = busy;
        button.addEventListener('click', () => release(mark)); actions.append(button);
      }
      row.append(product,identity,binding,check,actions); rows.append(row);
    }
    if (!data.marks.length) { const row = make('tr'), cell = make('td','muted','Коды не найдены'); cell.colSpan = 5; row.append(cell); rows.append(row); }
    const all = dialog.querySelector('[data-marking-print-all]'); all.replaceChildren();
    const printable = data.can_reprint ? data.marks : [];
    if (printable.length > 1) { const print = make('button','btn small','Печать всех кодов «Честный знак»'); print.type = 'button'; print.addEventListener('click',() => printMarks(printable)); all.append(print); }
    const archiveRow = archive.querySelector(`[data-sticker-row="${labelId}"]`);
    const note = archiveRow?.querySelector('[data-marking-bound]');
    if (note) note.textContent = data.marks.some(m => m.binding !== 'unbound') ? 'Есть привязанные коды' : 'Коды отвязаны';
  }
  async function open(id) {
    labelId = id; const version = ++requestVersion;
    showError(''); rows.replaceChildren();
    dialog.querySelector('[data-marking-print-notice]').hidden = true;
    document.getElementById('marking-title').textContent = 'Честный знак';
    dialog.querySelector('[data-marking-release-help]').hidden = true;
    if (!dialog.open) dialog.showModal();
    try {
      const response = await fetch(`/api/v2/stickers/${id}/marking`, { signal:AbortSignal.timeout(20000) });
      const data = await response.json();
      if (version !== requestVersion || !dialog.open) return;
      if (!response.ok) { showError(data.detail || 'Не удалось получить коды'); return; }
      draw(data);
    } catch (_) { if (version === requestVersion && dialog.open) showError('Нет связи. Откройте список заново.'); }
  }
  async function release(mark) {
    if (busy || !labelId) return;
    if (!window.confirm(`Отвязать Честный знак ${mark.gtin}, серия ${mark.serial} от этого отправления? Данные на площадке останутся.`)) return;
    const id = labelId, version = requestVersion;
    busy = true; showError(''); rows.querySelectorAll('button').forEach(button => { button.disabled = true; });
    try {
      const response = await fetch(`/api/v2/stickers/${id}/marking/${mark.id}/unbind`, {
        method:'POST', signal:AbortSignal.timeout(20000), headers:{'Content-Type':'application/json','X-CSRF-Token':csrf}, body:JSON.stringify({revision:mark.revision}),
      });
      const data = await response.json();
      if (version !== requestVersion || !dialog.open) return;
      if (!response.ok) showError(data.detail || 'Не удалось отвязать код');
      else { busy = false; draw(data); }
    } catch (_) { if (version === requestVersion && dialog.open) showError('Ответ не получен. Откройте список заново, чтобы проверить привязку.'); }
    finally { busy = false; rows.querySelectorAll('button').forEach(button => { button.disabled = false; }); }
  }
  archive.addEventListener('click', async event => {
    const retry = event.target.closest('[data-sticker-retry]');
    if (retry && !retry.disabled) {
      retry.disabled = true;
      const notice = archive.querySelector('[data-stickers-notice]');
      try {
        const response = await fetch(`/api/v2/stickers/${retry.dataset.stickerRetry}/retry`, {
          method:'POST', signal:AbortSignal.timeout(20000),
          headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},
          body:JSON.stringify({generation:Number(retry.dataset.generation)}),
        });
        const data = await response.json();
        printReport(notice,response.ok ? data.message : data.detail || 'Не удалось получить стикер',response.ok ? '' : 'error');
      } catch (_) { printReport(notice,'Нет связи. Обновите список, чтобы проверить результат.','error'); }
      finally { retry.disabled = false; }
      return;
    }
    const print = event.target.closest('[data-sticker-print]');
    if (print && !print.disabled) {
      print.disabled = true;
      const row = print.closest('[data-sticker-row]');
      window.PackPrinting.label({id:row.dataset.stickerRow,generation:Number(row.dataset.stickerGeneration)},null,(text,state) => printReport(archive.querySelector('[data-stickers-notice]'),text,state)).finally(() => { print.disabled = false; });
    }
    const button = event.target.closest('[data-sticker-marking]');
    if (button && !busy) open(button.dataset.stickerMarking);
  });
  dialog.querySelector('[data-marking-close]').addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => { labelId = null; requestVersion++; });
  archive.querySelectorAll('input[type=date]').forEach(input => input.addEventListener('change', () => { input.parentElement.dataset.dateEmpty = input.value ? 'false' : 'true'; }));
  archive.addEventListener('click', async event => {
    const more = event.target.closest('[data-stickers-more]');
    if (!more) return;
    event.preventDefault(); if (more.getAttribute('aria-disabled') === 'true') return;
    more.setAttribute('aria-disabled','true'); more.textContent = 'Загружаем…';
    const notice = archive.querySelector('[data-stickers-notice]'); notice.hidden = true;
    try {
      const response = await fetch(more.href,{signal:AbortSignal.timeout(20000)});
      if (!response.ok || !response.headers.get('content-type')?.startsWith('text/html')) throw new Error();
      const page = new DOMParser().parseFromString(await response.text(),'text/html');
      const added = page.querySelectorAll('[data-sticker-row]');
      if (!page.querySelector('[data-sticker-archive]')) throw new Error();
      const body = archive.querySelector('[data-stickers-rows]');
      const known = new Set([...body.querySelectorAll('[data-sticker-row]')].map(row => row.dataset.stickerRow));
      for (const row of added) if (!known.has(row.dataset.stickerRow)) body.append(document.importNode(row,true));
      const pager = page.querySelector('[data-list-pager]');
      if (pager) archive.querySelector('[data-list-pager]').replaceWith(document.importNode(pager,true));
      const next = page.querySelector('[data-stickers-more]');
      if (next) more.href = next.href; else more.remove();
      archive.querySelector('[data-stickers-count]').textContent = `Показано: ${body.querySelectorAll('[data-sticker-row]').length}`;
    } catch (_) { notice.hidden = false; notice.textContent = 'Не удалось загрузить список. Повторите попытку или нажмите «Найти» заново.'; }
    finally { more.removeAttribute('aria-disabled'); more.textContent = 'Ещё'; }
  });
})();

(() => {
 const button=document.querySelector('[data-stickers-zip]'); if(!button)return;
 button.addEventListener('click',async()=>{
 const labels=[...document.querySelectorAll('[data-sticker-select]:checked')].map(n=>({id:n.dataset.stickerSelect,generation:Number(n.dataset.generation)}));
 const notice=document.querySelector('[data-stickers-notice]');
 if(!labels.length){notice.hidden=false;notice.textContent='Выберите стикеры';return;}
 button.disabled=true;
 try { const r=await fetch('/api/v2/stickers/zip',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':document.querySelector('meta[name=csrf-token]').content},body:JSON.stringify({labels})});
 if(!r.ok){const d=await r.json();throw new Error(d.detail||'Не удалось скачать архив');}
 const url=URL.createObjectURL(await r.blob()),a=document.createElement('a');a.href=url;a.download='stickers.zip';a.click();setTimeout(()=>URL.revokeObjectURL(url),60000);
 }catch(e){notice.hidden=false;notice.textContent=e.message;}finally{button.disabled=false;}
 });
})();
