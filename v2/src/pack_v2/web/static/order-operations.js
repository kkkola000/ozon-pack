(() => {
  const root=document.querySelector('[data-order-operations]');if(!root)return;
  const csrf=document.querySelector('meta[name=csrf-token]').content;
  const note=root.querySelector('[data-operation-notice]'),run=root.querySelector('[data-operation-run]');
  const key='pack-v2:order-operation:'+document.body.dataset.downloadUser;
  const uuid=()=>{const b=crypto.getRandomValues(new Uint8Array(16));b[6]=b[6]&15|64;b[8]=b[8]&63|128;const h=[...b].map(x=>x.toString(16).padStart(2,'0')).join('');return `${h.slice(0,8)}-${h.slice(8,12)}-${h.slice(12,16)}-${h.slice(16,20)}-${h.slice(20)}`;};
  let pending=null,busy=false;try{pending=JSON.parse(sessionStorage.getItem(key));}catch(_){}
  const chosen=()=>[...document.querySelectorAll('[data-operation-shipment]:checked')].map(n=>n.dataset.operationShipment);
  const all=document.querySelector('[data-operation-select-all]');
  function selection(){
    const checked=chosen().length,total=document.querySelectorAll('[data-operation-shipment]').length;
    root.hidden=!(checked||pending||busy||!note.hidden);
    root.querySelector('[data-operation-count]').textContent='Выбрано: '+checked;
    if(all){all.checked=total>0&&checked===total;all.indeterminate=checked>0&&checked<total;}
  }
  document.addEventListener('change',event=>{
    if(event.target===all)document.querySelectorAll('[data-operation-shipment]').forEach(box=>{box.checked=all.checked;});
    if(event.target===all||event.target.matches('[data-operation-shipment]'))selection();
  });
  const notice=(text,error=false)=>{note.hidden=false;note.textContent=text;note.className='notice'+(error?' error':'');};
  async function post(path,payload){const r=await fetch('/api/v2/order-operations'+path,{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:JSON.stringify(payload),signal:AbortSignal.timeout(20000)});if(!r.ok){const d=await r.json();const error=new Error(typeof d.detail==='string'?d.detail:'Не удалось выполнить операцию');error.status=r.status;throw error;}return r;}
  async function execute(){
    if(busy)return;
    if(!pending){const ids=chosen();if(!ids.length){notice('Выберите заказы',true);return;}pending={command_id:uuid(),action:'ready',shipment_ids:ids};}
    sessionStorage.setItem(key,JSON.stringify(pending));busy=true;run.disabled=pdf.disabled=true;
    try{
      if(!pending.ids){const d=await(await post('',pending)).json();pending.ids=d.operation_ids;sessionStorage.setItem(key,JSON.stringify(pending));}
      await post('/recheck',{ids:pending.ids});
      for(let i=0;i<40;i++){
        const rows=await(await post('/status',{ids:pending.ids})).json();const done=rows.filter(r=>r.status==='succeeded').length,errors=rows.filter(r=>['failed','stale','uncertain'].includes(r.status));
        const details=rows.filter(r=>r.status!=='succeeded').map(r=>(r.posting_number?r.posting_number+': ':'')+r.message);
        const packages=rows.filter(r=>r.status==='succeeded'&&r.package_count>1).map(r=>(r.posting_number?r.posting_number+': ':'')+'упаковок — '+r.package_count);
        notice(`Готово: ${done} из ${rows.length}. `+[...details,...packages].join('. '),errors.length>0);
        if(rows.every(r=>['succeeded','failed','stale'].includes(r.status))){pending=null;sessionStorage.removeItem(key);return;}
        if(errors.some(r=>r.status==='uncertain'))return;
        await new Promise(resolve=>setTimeout(resolve,1500));
      }
      notice('Проверка продолжается. Нажмите «Проверить результат» позже.');
    }catch(e){if(!pending.ids&&[400,403,404,409,422].includes(e.status)){pending=null;sessionStorage.removeItem(key);notice(e.message,true);}else notice(e.message+'. Для проверки используйте ту же кнопку.',true);}finally{busy=false;run.disabled=pdf.disabled=false;run.textContent=pending?'Проверить результат':'Собрать на площадке';window.PackNavigation?.refresh();}
  }
  run.addEventListener('click',execute);if(pending){run.textContent='Проверить результат';notice('Сохранена незавершённая операция. Проверьте результат.');}selection();
  const pdf=root.querySelector('[data-operation-pdf]'),caption=pdf.querySelector('span');
  pdf.addEventListener('click',async ()=>{
    if(busy)return;
    const ids=chosen();
    if(!ids.length){notice('Выберите заказы',true);return;}
    const original=caption.textContent;
    busy=true;run.disabled=pdf.disabled=true;note.hidden=true;
    caption.textContent=`Загрузка 0 из ${ids.length}`;
    try{
      const deadline=Date.now()+210000;
      let progress=await(await post('/labels/prepare',{ids})).json();
      while(true){
        caption.textContent=`Загрузка ${progress.ready} из ${ids.length}`;
        if(progress.ready===ids.length)break;
        if(!progress.pending||Date.now()>=deadline)throw new Error();
        await new Promise(resolve=>setTimeout(resolve,1500));
        progress=await(await post('/labels/status',{ids})).json();
      }
      const response=await post('/labels.pdf',{ids});
      if(!response.headers.get('content-type')?.includes('application/pdf'))throw new Error();
      const url=URL.createObjectURL(await response.blob()),a=document.createElement('a');
      a.href=url;a.download='order-labels.pdf';a.click();
      setTimeout(()=>URL.revokeObjectURL(url),60000);
    }catch{
      notice('По некоторым заказам не удалось получить стикеры',true);
    }finally{
      busy=false;run.disabled=pdf.disabled=false;caption.textContent=original;selection();
    }
  });
})();
