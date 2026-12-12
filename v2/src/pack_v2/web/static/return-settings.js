(() => {
  const form=document.querySelector('[data-return-policy]');if(!form)return;
  const note=document.querySelector('[data-return-policy-message]'),button=form.querySelector('button');
  form.addEventListener('submit',async event=>{
    event.preventDefault();button.disabled=true;note.hidden=false;note.className='notice';note.textContent='Сохраняем…';
    try{
      const list=name=>form.elements[name].value.split(',').map(value=>value.trim()).filter(Boolean);
      const response=await fetch('/api/v2/returns/settings',{
        method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':document.querySelector('meta[name=csrf-token]').content},
        body:JSON.stringify({revision:Number(form.dataset.revision),received_days:Number(form.elements.received_days.value),pickup_statuses:list('pickup_statuses'),received_statuses:list('received_statuses')}),
        signal:AbortSignal.timeout(20000)
      });
      const result=await response.json();
      if(!response.ok)throw new Error(typeof result.detail==='string'?result.detail:'Проверьте настройки возвратов');
      form.dataset.revision=result.revision;note.textContent='Настройки сохранены';note.className='notice success';
    }catch(error){note.textContent=error.message;note.className='notice error';}finally{button.disabled=false;}
  });
})();
