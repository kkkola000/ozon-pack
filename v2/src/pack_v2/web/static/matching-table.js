(() => {
  const dialog=document.querySelector('[data-matching-dialog]');if(!dialog)return;
  const root=dialog.closest('[data-catalog-workspace]'),csrf=document.querySelector('meta[name=csrf-token]').content;
  const file=dialog.querySelector('[data-matching-file]'),preview=dialog.querySelector('[data-matching-preview]'),apply=dialog.querySelector('[data-matching-apply]');
  const notice=dialog.querySelector('[data-matching-message]'),errors=dialog.querySelector('[data-matching-errors]'),results=dialog.querySelector('[data-matching-results]');
  const key='pack-v2:matching-table:'+document.body.dataset.downloadUser,successKey=key+':saved';
  let token=null,pending=null,busy=false,missing=false;
  let exporting=false;
  const uuid=()=>crypto.randomUUID?crypto.randomUUID():'10000000-1000-4000-8000-100000000000'.replace(/[018]/g,c=>(c^crypto.getRandomValues(new Uint8Array(1))[0]&15>>c/4).toString(16));
  const text=(node,value)=>{node.textContent=value;return node;};
  function message(value,error=false){notice.hidden=!value;notice.textContent=value;notice.className='notice'+(error?' error':'');}
  function persist(value){pending=value;try{value?sessionStorage.setItem(key,JSON.stringify(value)):sessionStorage.removeItem(key);}catch(_){} }
  function controls(){
    file.disabled=busy||!!pending;preview.disabled=busy||!!pending;
    apply.disabled=busy||(!token&&!pending);
    apply.textContent=pending?(missing?'Повторить загрузку':'Проверить сохранение'):'Применить сопоставления';
    dialog.querySelectorAll('[data-matching-close]').forEach(b=>b.disabled=busy);
  }
  function open(){document.body.classList.add('matching-table-is-open');dialog.showModal();}
  dialog.addEventListener('close',()=>{document.body.classList.remove('matching-table-is-open');root.querySelector('[data-matching-open]').focus({preventScroll:true});});
  async function request(path,options={}){
    const response=await fetch('/api/v2/catalog/matching-table/'+path,{credentials:'same-origin',signal:AbortSignal.timeout(90000),...options});
    const result=await response.json().catch(()=>null);
    if(!response.ok){const e=new Error(typeof result?.detail==='string'?result.detail:'Не удалось выполнить запрос (HTTP '+response.status+')');e.status=response.status;throw e;}
    if(!result)throw new Error('Сервер вернул нечитаемый ответ');return result;
  }
  function success(result){
    persist(null);token=null;missing=false;
    message('Сопоставления сохранены. Изменено групп: '+result.changed_groups);
    try{sessionStorage.setItem(successKey,String(result.changed_groups));}catch(_){}
    location.reload();
  }
  root.querySelector('[data-matching-export]')?.addEventListener('click',async event=>{
    event.preventDefault();if(exporting)return;exporting=true;
    const link=event.currentTarget,node=root.querySelector('[data-matching-export-message]');link.setAttribute('aria-busy','true');
    try{
      const response=await fetch(link.href,{credentials:'same-origin',signal:AbortSignal.timeout(90000)});
      if(!response.ok){const result=await response.json().catch(()=>null);throw new Error(typeof result?.detail==='string'?result.detail:'Не удалось выгрузить таблицу');}
      if(!response.headers.get('content-type')?.includes('spreadsheetml.sheet'))throw new Error('Сервер не вернул таблицу XLSX. Повторите выгрузку.');
      const blob=await response.blob(),url=URL.createObjectURL(blob),download=document.createElement('a');
      download.href=url;download.download=response.headers.get('content-disposition')?.match(/filename="([^"]+)"/)?.[1]||'matching.xlsx';
      document.body.append(download);download.click();download.remove();setTimeout(()=>URL.revokeObjectURL(url),30000);
      node.hidden=true;
    }catch(e){node.textContent=e.message;node.hidden=false;node.className='notice error';}
    finally{exporting=false;link.removeAttribute('aria-busy');}
  });
  async function transmit(){
    try{success(await request('apply',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:JSON.stringify(pending)}));}
    catch(e){
      if(e.status&&e.status<500){persist(null);token=null;missing=false;message(e.message,true);}
      else{missing=false;message('Сохранение не подтверждено. Нажмите «Проверить сохранение», прежде чем загружать другую таблицу.',true);}
    }
  }
  root.querySelector('[data-matching-open]').addEventListener('click',()=>{open();controls();if(pending)message('Проверьте результат предыдущей загрузки перед новой таблицей.');});
  dialog.querySelectorAll('[data-matching-close]').forEach(b=>b.addEventListener('click',()=>dialog.close()));
  dialog.addEventListener('cancel',e=>{if(busy)e.preventDefault();});
  file.addEventListener('change',()=>{token=null;results.hidden=true;errors.hidden=true;message('');controls();});
  dialog.querySelector('[data-matching-upload]').addEventListener('submit',async e=>{
    e.preventDefault();if(busy||pending||!file.files.length)return;
    if(file.files[0].size>4*1024*1024){message('Файл больше 4 МБ',true);return;}
    token=null;busy=true;controls();results.hidden=true;errors.hidden=true;message('Проверяем таблицу. Изменения пока не сохраняются…');
    try{
      const data=new FormData();data.append('file',file.files[0]);
      const result=await request('preview',{method:'POST',headers:{'X-CSRF-Token':csrf},body:data});
      token=result.token;
      const list=errors.querySelector('ul');list.replaceChildren();
      for(const item of result.errors){const li=document.createElement('li');li.textContent=(item.row?'Строка '+item.row+': ':'')+item.message;list.append(li);}
      errors.hidden=!result.errors.length;
      text(dialog.querySelector('[data-matching-summary]'),`Строк: ${result.rows} · групп: ${result.groups} · изменений: ${result.changed} · без изменений: ${result.unchanged}`);
      const body=dialog.querySelector('[data-matching-changes]');body.replaceChildren();
      for(const change of result.changes){const tr=document.createElement('tr');[change.group,change.cards,change.main+' · '+change.market+' · '+change.account,change.action].forEach(value=>tr.append(text(document.createElement('td'),value)));body.append(tr);}
      results.hidden=false;
      message(result.errors.length?'Изменения не будут записаны, пока есть ошибки.':result.changed?'Проверьте список и нажмите «Применить сопоставления».':'Сопоставления уже соответствуют таблице.',!!result.errors.length);
    }catch(e){message(e.message,true);}finally{busy=false;controls();}
  });
  apply.addEventListener('click',async()=>{
    if(busy||(!pending&&!token))return;busy=true;controls();
    try{
      if(pending&&!missing){
        message('Проверяем результат прежней загрузки…');
        try{success(await request('commands/'+pending.command_id));}
        catch(e){if(e.status===404){missing=true;message('Загрузка не сохранена. Нажмите «Повторить загрузку» — будет использован прежний запрос.');}else message(e.message,true);}
      }else{
        if(!pending)persist({command_id:uuid(),token});message('Сохраняем сопоставления…');await transmit();
      }
    }finally{busy=false;controls();}
  });
  try{pending=JSON.parse(sessionStorage.getItem(key));const saved=sessionStorage.getItem(successKey);if(saved!==null){const node=root.querySelector('[data-catalog-message]');node.textContent='Сопоставления сохранены. Изменено групп: '+saved;node.hidden=false;node.className='notice success';sessionStorage.removeItem(successKey);}}catch(_){}
  if(pending){open();message('Результат предыдущей загрузки не подтверждён. Проверьте сохранение.');}
  controls();
})();
