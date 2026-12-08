(() => {
  const root = document.querySelector('[data-returns-list]');
  if (!root) return;
  const csrf = document.querySelector('meta[name=csrf-token]').content;
  const notice = root.querySelector('[data-returns-message]');
  const day = root.querySelector('[data-return-day]');
  const create = root.querySelector('[data-return-daily]');
  const preview = root.querySelector('[data-return-preview]');
  const sticker = root.querySelector('[data-return-sticker] input');
  const dialog = root.querySelector('[data-return-dialog]');
  const key = 'pack-v2:return-daily:' + document.body.dataset.downloadUser;
  const uuid = () => crypto.randomUUID ? crypto.randomUUID() : '10000000-1000-4000-8000-100000000000'.replace(/[018]/g,c => (c ^ crypto.getRandomValues(new Uint8Array(1))[0] & 15 >> c / 4).toString(16));
  const account = root.dataset.account || null;
  let pending = null, creating = false, generation = 0, closeTimer = null;
  try { pending = JSON.parse(sessionStorage.getItem(key)); } catch (_) {}
  const persist = value => { pending = value; try { value ? sessionStorage.setItem(key,JSON.stringify(value)) : sessionStorage.removeItem(key); } catch (_) {} };
  const message = (text, error=false) => { notice.textContent=text;notice.hidden=!text;notice.className='notice'+(error?' error':''); };
  async function request(path, payload) {
    const response = await fetch('/api/v2/returns'+path, {
      ...(payload === undefined ? {} : {method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:JSON.stringify(payload)}),
      signal:AbortSignal.timeout(20000)
    });
    const result = await response.json().catch(() => null);
    if (!response.ok) { const error=new Error(typeof result?.detail==='string'?result.detail:'Не удалось выполнить запрос (HTTP '+response.status+')');error.status=response.status;throw error; }
    if (result===null) throw new Error('Сервер вернул нечитаемый ответ');
    return result;
  }
  function focus() {
    const input = dialog?.open ? dialog.querySelector('[data-return-scan] input') : sticker;
    if (input && !input.readOnly && document.visibilityState !== 'hidden') input.focus({preventScroll:true});
  }
  document.addEventListener('pointerdown',event => {
    if (!event.target.closest('input,select,textarea,button,a,summary,label,kbd,.control-popup')) setTimeout(focus,0);
  });
  window.addEventListener('focus',() => {if(!document.activeElement?.matches('input,select,textarea'))focus();});
  function close() { clearTimeout(closeTimer);dialog?.close();focus(); }
  dialog?.addEventListener('close',() => { clearTimeout(closeTimer);focus(); });
  root.querySelector('[data-return-dialog-close]')?.addEventListener('click',close);
  dialog?.addEventListener('return-act-updated',event => {
    const act=event.detail,card=root.querySelector(`[data-act-card="${act.id}"]`);
    if (card) {card.querySelector('[data-act-progress]').textContent=`Отмечено ${act.marked} из ${act.total}`;card.querySelector('progress').value=act.marked;}
    const id=dialog.querySelector('[data-return-act]').dataset.returnId;
    const lines=act.lines.filter(line=>line.return_id===id);
    clearTimeout(closeTimer);
    if (lines.length && lines.every(line=>line.decision)) {
      if(lines.every(line=>line.decision==='accepted')) {
        const result=dialog.querySelector('[data-return-message]');result.textContent='Возврат принят';result.className='notice success';
      }
      closeTimer=setTimeout(close,2000);
    }
  });
  root.querySelector('[data-return-sticker]')?.addEventListener('submit',async event => {
    event.preventDefault();if(sticker.readOnly||!sticker.value)return;
    const code=sticker.value;sticker.value='';sticker.readOnly=true;message('Ищем возврат…');
    try {
      const record=await request('/scan',{code,account_id:account});
      if (!record.act_id) {message('Для возврата '+record.posting_number+' ещё не составлен акт. Выберите дату получения и нажмите «Составить акт».',true);return;}
      const response=await fetch(`/returns/acts/${record.act_id}/receive/${record.id}`,{signal:AbortSignal.timeout(20000)});
      if (!response.ok) throw new Error('Не удалось открыть приёмку возврата');
      clearTimeout(closeTimer);
      dialog.querySelector('[data-return-dialog-body]').innerHTML=await response.text();
      const receipt=dialog.querySelector('[data-return-act]');
      if(!receipt)throw new Error('Сервер не вернул окно приёмки. Проверьте вход в панель.');
      dialog.showModal();window.PackReturnAct.init(receipt);message('');
    } catch (error) {message(error.message,true);}
    finally {sticker.readOnly=false;focus();}
  });
  async function updatePreview() {
    if (!day) return;
    const current=++generation;
    if (!day.validity.valid) {create.disabled=!pending;preview.textContent='Выберите дату получения';return;}
    create.disabled=true;preview.textContent='Проверяем возвраты…';
    try {
      const query=new URLSearchParams({day:day.value});if(account)query.set('account_id',account);
      const result=await request('/daily-preview?'+query);
      if (current!==generation)return;
      preview.textContent=result.count?`В акт попадёт возвратов: ${result.count} · кабинетов: ${result.accounts}`:'За этот день полученных возвратов без акта нет';
      create.disabled=creating||(!pending&&!result.count);
    } catch (error) {if(current===generation){preview.textContent=error.message;create.disabled=!pending;}}
  }
  day?.addEventListener('change',updatePreview);
  create?.addEventListener('click',async () => {
    if (creating || (!pending&&!day.reportValidity()))return;
    creating=true;create.disabled=true;day.disabled=true;
    const payload=pending||{command_id:uuid(),day:day.value,account_id:account};
    const recovering=Boolean(pending);persist(payload);
    message(recovering?'Проверяем создание предыдущего акта…':'Составляем акт…');
    try {
      let result;
      if (recovering) {
        try {result=await request('/commands/'+payload.command_id);} catch(error) {if(error.status!==404)throw error;}
      }
      if (!result)result=await request('/daily-acts',payload);
      persist(null);
      const url=new URL('/returns',location.origin);url.searchParams.set('tab','acceptance');if(payload.account_id)url.searchParams.set('account_id',payload.account_id);
      history.replaceState(null,'',url+'#return-acts');location.reload();
    } catch (error) {
      if (error.status && error.status<500)persist(null);
      message(error.message,true);
    } finally {creating=false;day.disabled=false;create.textContent=pending?'Проверить создание акта':'Составить акт';updatePreview();}
  });
  if (create && pending) {create.textContent='Проверить создание акта';message('Создание предыдущего акта не подтверждено. Проверьте результат прежнего запроса перед новым актом.');}
  if (day) {updatePreview();focus();}
  root.querySelector('[data-return-policy]')?.addEventListener('submit',async event => {
    event.preventDefault();const form=event.currentTarget,button=form.querySelector('button');button.disabled=true;
    try {const result=await request('/settings',{revision:Number(form.dataset.revision),received_days:Number(form.elements.received_days.value),pickup_statuses:form.elements.pickup_statuses.value.split(',').map(s=>s.trim()).filter(Boolean),received_statuses:form.elements.received_statuses.value.split(',').map(s=>s.trim()).filter(Boolean)});form.dataset.revision=result.revision;message('Настройки сохранены. Применятся при следующем обновлении возвратов');}
    catch(error){message(error.message,true);}finally{button.disabled=false;}
  });
  root.addEventListener('click',async event => {
    const button=event.target.closest('[data-return-receive]');if(!button)return;button.disabled=true;
    try {await request('/'+button.dataset.returnReceive+'/receive',{observed_at:button.dataset.observed});location.reload();}
    catch(error){message(error.message,true);button.disabled=false;}
  });
  root.querySelector('[data-returns-sync]').addEventListener('click',async event => {
    const button=event.currentTarget;button.disabled=true;window.PackUI.button(button,'Обновляем возвраты…','refresh');
    try {
      const result=await request('/sync',{account_id:account});const ids=new Set(result.run_ids);
      if (!ids.size) {message(result.errors.join('. ')||'Нет активных кабинетов',true);return;}
      message('Обновление возвратов запрошено…');
      const query=new URLSearchParams();ids.forEach(id=>query.append('ids',id));
      for(let attempt=0;attempt<60;attempt++) {
        await new Promise(resolve=>setTimeout(resolve,1500));
        const rows=await request('/sync?'+query);
        if(rows.length===ids.size&&rows.every(row=>!['queued','running','retrying'].includes(row.status))) {
          const errors=[...result.errors,...rows.filter(row=>row.status!=='succeeded').map(row=>row.error||'Загрузка не завершена')];
          if(errors.length)message(errors.join('. '),true);
          else if(root.dataset.tab==='acceptance'){updatePreview();message('Возвраты обновлены.');}
          else if(!dialog?.open&&!creating&&!sticker?.value)location.reload();
          else message('Возвраты обновлены. Текущая приёмка сохранена.');
          return;
        }
      }
      message('Обновление продолжается в фоне. Проверьте результат позже.');
    }catch(error){message(error.message,true);}finally{button.disabled=false;window.PackUI.button(button,'Обновить возвраты','refresh');}
  });
})();
