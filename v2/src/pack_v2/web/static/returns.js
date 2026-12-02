(() => {
  const list = document.querySelector('[data-returns-list]'), root = document.querySelector('[data-return-act]');
  if (!list && !root) return;
  const csrf = document.querySelector('meta[name=csrf-token]').content;
  const uuid = () => crypto.randomUUID ? crypto.randomUUID() : '10000000-1000-4000-8000-100000000000'.replace(/[018]/g,c => (c ^ crypto.getRandomValues(new Uint8Array(1))[0] & 15 >> c / 4).toString(16));
  async function send(path,payload) {
    const response = await fetch('/api/v2/returns'+path,{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:JSON.stringify(payload),signal:AbortSignal.timeout(20000)});
    const result = await response.json();
    if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Проверьте данные');
    return result;
  }
  const message = (text,error=false) => { const node = document.querySelector('[data-returns-message], [data-return-message]');node.hidden = !text;node.textContent = text;node.className = 'notice'+(error ? ' error':''); };
  if (list) {
    list.querySelector('[data-return-policy]')?.addEventListener('submit',async event=>{
      event.preventDefault();const f=event.currentTarget,b=f.querySelector('button');b.disabled=true;
      try{const r=await send('/settings',{revision:Number(f.dataset.revision),received_days:Number(f.elements.received_days.value),pickup_statuses:f.elements.pickup_statuses.value.split(',').map(v=>v.trim()).filter(Boolean),received_statuses:f.elements.received_statuses.value.split(',').map(v=>v.trim()).filter(Boolean)});f.dataset.revision=r.revision;message('Настройки сохранены. Применятся при следующем обновлении возвратов');}catch(e){message(e.message,true);}finally{b.disabled=false;}
    });
    list.addEventListener('click',async event=>{
      const button=event.target.closest('[data-return-receive]');if(!button)return;button.disabled=true;
      try{await send('/'+button.dataset.returnReceive+'/receive',{observed_at:button.dataset.observed});location.reload();}catch(e){message(e.message,true);button.disabled=false;}
    });
    list.querySelector('[data-return-sticker]')?.addEventListener('submit',async event=>{
      event.preventDefault();const input=event.target.elements.code;
      try{const record=await send('/scan',{code:input.value,account_id:list.dataset.account||null});
        if(record.act_id){location.assign('/returns/acts/'+record.act_id);return;}
        const selected=list.querySelector('[data-return-select][value="'+record.id+'"]');
        if(selected){selected.checked=true;selected.closest('tr').scrollIntoView({block:'center'});message('Возврат выбран. Включите его в акт после получения');}
        else{message('Найден возврат '+record.posting_number+'. Откройте его через поиск по номеру');}
        input.value='';input.focus();
      }catch(e){message(e.message,true);}
    });

    let dailyCommand=null;
    list.querySelector('[data-return-daily]')?.addEventListener('click',async event=>{
      const b=event.currentTarget;b.disabled=true;
      dailyCommand=dailyCommand||{command_id:uuid(),day:list.querySelector('[data-return-day]').value,account_id:list.dataset.account||null};
      try{const r=await send('/daily-acts',dailyCommand);location.assign('/returns/acts/'+r.act_id);}catch(e){message(e.message,true);}finally{b.disabled=false;}
    });
    const createKey='pack-v2:return-create:'+document.body.dataset.downloadUser;
    const forgetCreate=() => { try { sessionStorage.removeItem(createKey); } catch (_) {} };
    let creating=null;
    try { creating=JSON.parse(sessionStorage.getItem(createKey)); } catch (_) {}
    async function saveAct(payload) {
      creating=creating || payload;
      try { sessionStorage.setItem(createKey,JSON.stringify(creating)); } catch (_) {}
      const response=await fetch('/api/v2/returns/acts',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:JSON.stringify(creating),signal:AbortSignal.timeout(20000)});
      const result=await response.json();
      if (!response.ok) { creating=null;forgetCreate();throw new Error(typeof result.detail==='string' ? result.detail : 'Не удалось создать акт'); }
      creating=null;forgetCreate();location.assign('/returns/acts/'+result.act_id);
    }
    if (creating) {
      message('Проверяем создание предыдущего акта…');
      fetch('/api/v2/returns/commands/'+creating.command_id).then(async response => {
        if (response.ok) { const result=await response.json();forgetCreate();location.assign('/returns/acts/'+result.act_id); }
        else if (response.status===404) await saveAct(creating);
        else message('Не удалось проверить создание акта',true);
      }).catch(() => message('Создание акта не подтверждено. Повторите действие — повторный акт не создастся.',true));
    }
    list.querySelector('[data-return-create]').addEventListener('click',async event => {
      const chosen = [...list.querySelectorAll('[data-return-select]:checked')], button = event.currentTarget;
      if (!creating && (!chosen.length || new Set(chosen.map(input => input.dataset.account)).size !== 1)) { message('Выберите возвраты одного кабинета',true);return; }
      button.disabled = true;
      try { await saveAct(creating || {command_id:uuid(),account_id:chosen[0].dataset.account,day:list.querySelector('[data-return-day]').value,return_ids:chosen.map(input => input.value)}); }
      catch (error) { message(error.message,true); } finally { button.disabled = false; }
    });
    list.querySelector('[data-returns-sync]').addEventListener('click',async event => {
      const button = event.currentTarget;button.disabled = true;button.textContent = 'Обновляем возвраты…';
      try {
        const result = await send('/sync',{account_id:list.dataset.account || null});
        if (result.errors.length) message(result.errors.join('. '),true);
        const ids = new Set(result.run_ids);
        if (!ids.size) { if (!result.errors.length) message('Нет активных кабинетов');return; }
        for (let attempt=0;attempt<60;attempt++) {
          await new Promise(resolve => setTimeout(resolve,1500));
          const response = await fetch('/api/v2/returns/sync');if (!response.ok) throw new Error('Не удалось проверить обновление');
          const runs = (await response.json()).filter(run => ids.has(run.id));
          if (runs.length === ids.size && runs.every(run => !['queued','running','retrying'].includes(run.status))) {
            const errors = [...result.errors,...runs.filter(run => run.status !== 'succeeded').map(run => run.error || 'Загрузка не завершена')];
            if (!errors.length && !list.querySelector('[data-return-select]:checked')) location.reload();
            else message(errors.length ? errors.join('. ') : 'Возвраты обновлены. Обновите страницу после работы с выбранными строками.',errors.length > 0);
            return;
          }
        }
        message('Обновление продолжается в фоне. Проверьте результат позже.');
      } catch (error) { message(error.message,true); }
      finally { button.disabled = false;button.textContent = 'Обновить возвраты'; }
    });return;
  }
  root.querySelectorAll('[data-act-history-action]').forEach(b=>b.addEventListener('click',async()=>{
    b.disabled=true;try{await send('/acts/'+root.dataset.id,{command_id:uuid(),revision:Number(root.dataset.revision),action:b.dataset.actHistoryAction});location.reload();}catch(e){message(e.message,true);b.disabled=false;}
  }));
  if (root.dataset.readonly === 'true') {
    root.querySelector('[data-return-retry]')?.addEventListener('click',async () => { try { await send('/acts/'+root.dataset.id+'/retry-release',{});location.reload(); } catch(error) { message(error.message,true); } });
    return;
  }
  let busy = false, paused = false, pending = null, queue = [];
  const key = `pack-v2:return:${document.body.dataset.downloadUser}:${root.dataset.id}`;
  const scanner = root.querySelector('[data-return-scan] input');
  const retry = document.createElement('button');retry.type='button';retry.className='btn small no-print';retry.textContent='Проверить сохранение';retry.hidden=true;
  root.querySelector('[data-return-message]').after(retry);
  const dirty = row => {
    const note=row.querySelector('[data-return-note]'),select=row.querySelector('[data-return-decision]');
    return note && (note.value!==note.defaultValue || select.value!==([...select.options].find(option => option.defaultSelected)?.value || ''));
  };
  function controls() {
    retry.hidden=!paused;
    root.querySelectorAll('[data-return-save], [data-return-confirm]').forEach(button => { button.disabled=busy || paused && !(pending?.needsNote && button.closest('[data-return-line]')?.dataset.returnLine===pending.line_id) || button.hasAttribute('data-return-confirm') && button.dataset.ready!=='true'; });
    if (scanner) scanner.readOnly=paused && !pending?.needsCode;
  }
  function persist(request) {
    const stored={...request,needsCode:Object.hasOwn(request,'code'),needsNote:Object.hasOwn(request,'note')};
    delete stored.code;delete stored.note;
    try { sessionStorage.setItem(key,JSON.stringify(stored)); } catch (_) { /* In-memory retry remains available. */ }
  }
  function clear() { pending=null;paused=false;try { sessionStorage.removeItem(key); } catch (_) {} }
  function apply(result) {
    const act=result.act;root.dataset.revision=act.revision;
    if (act.confirmed_at) { location.reload();return; }
    for (const line of act.lines) {
      const row=root.querySelector(`[data-return-line="${line.id}"]`);if (!row) continue;
      row.cells[2].textContent=`${line.quantity} / ${line.scanned}`;
      const note=row.querySelector('[data-return-note]'),select=row.querySelector('[data-return-decision]');
      if (!dirty(row) || note.value===line.note && select.value===line.decision) {
        note.value=note.defaultValue=line.note;select.value=line.decision;
        for (const option of select.options) option.defaultSelected=option.value===line.decision;
      }
    }
    const confirm=root.querySelector('[data-return-confirm]');if(confirm) confirm.dataset.ready=String(act.can_confirm);
    message(result.message || 'Запрос сохранён');
  }
  async function transmit(request) {
    busy=true;pending=request;persist(request);controls();
    try {
      const response=await fetch('/api/v2/returns/acts/'+root.dataset.id,{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:JSON.stringify(request),signal:AbortSignal.timeout(20000)});
      const result=await response.json();
      if (!response.ok) { clear();queue=[];message(typeof result.detail==='string' ? result.detail : 'Проверьте данные',true);return; }
      clear();apply(result);
    } catch (_) { paused=true;message('Не удалось подтвердить сохранение. Проверьте результат перед повторной приёмкой.',true); }
    finally { busy=false;controls();drain(); }
  }
  function drain() {
    if (busy || paused || !queue.length) return;
    const next=queue.shift();transmit({command_id:uuid(),revision:Number(root.dataset.revision),...next});
  }
  function command(payload) {
    const draft=[...root.querySelectorAll('[data-return-line]')].some(row => dirty(row) && row.dataset.returnLine!==payload.line_id);
    if (draft) { message('Сначала сохраните изменённые отметки и комментарии',true);return; }
    if (paused) {
      if (!pending) return;
      if (pending.needsCode && payload.action==='scan') {
        const request={...pending,code:payload.code};delete request.needsCode;delete request.needsNote;
        paused=false;transmit(request);return;
      }
      message('Сначала проверьте сохранение предыдущего запроса',true);return;
    }
    queue.push(payload);drain();
  }
  async function recover() {
    if (busy) return;
    try { if(!pending) pending=JSON.parse(sessionStorage.getItem(key)); } catch (_) {}
    if (!pending) return;
    paused=true;controls();
    try {
      const response=await fetch('/api/v2/returns/commands/'+pending.command_id,{signal:AbortSignal.timeout(15000)});
      if (response.ok) { const result=await response.json();clear();apply(result);controls();drain(); }
      else if (response.status===404) {
        if (Object.hasOwn(pending,'code') || Object.hasOwn(pending,'note') || !pending.needsCode && !pending.needsNote) {
          const request={...pending};delete request.needsCode;delete request.needsNote;paused=false;transmit(request);
        } else message(pending.needsCode ? 'Повторите последний скан — он будет отправлен с прежним номером запроса.' : 'Последняя отметка не подтверждена. Восстановите её данные и повторите сохранение.',true);
      } else message('Не удалось проверить сохранение. Проверьте вход и доступ к приёмке.',true);
    } catch (_) { message('Связь недоступна. Сохранение пока не подтверждено.',true); }
  }
  root.querySelector('[data-return-scan]')?.addEventListener('submit',event => {
    event.preventDefault();const code=scanner.value;scanner.value='';if(code) command({action:'scan',code});
  });
  root.querySelectorAll('[data-return-save]').forEach(button => button.addEventListener('click',() => {
    const row=button.closest('[data-return-line]'),payload={action:'mark',line_id:row.dataset.returnLine,decision:row.querySelector('[data-return-decision]').value,note:row.querySelector('[data-return-note]').value};
    if (paused && pending?.needsNote && pending.line_id===payload.line_id && pending.decision===payload.decision) {
      const request={...pending,note:payload.note};delete request.needsNote;delete request.needsCode;paused=false;transmit(request);
    } else {
      command(payload);
    }
  }));
  const confirm=root.querySelector('[data-return-confirm]');
  if(confirm) { confirm.dataset.ready=String(!confirm.disabled);confirm.addEventListener('click',() => command({action:'confirm'})); }
  retry.addEventListener('click',recover);
  root.querySelector('[data-return-retry]')?.addEventListener('click',async () => { try { await send('/acts/'+root.dataset.id+'/retry-release',{});location.reload(); } catch(error) { message(error.message,true); } });
  controls();recover();
})();
