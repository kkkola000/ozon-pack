(() => {
  const csrf = document.querySelector('meta[name=csrf-token]').content;
  const uuid = () => crypto.randomUUID ? crypto.randomUUID() : '10000000-1000-4000-8000-100000000000'.replace(/[018]/g,c => (c ^ crypto.getRandomValues(new Uint8Array(1))[0] & 15 >> c / 4).toString(16));
  async function send(path,payload) {
    const response = await fetch('/api/v2/returns'+path,{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:JSON.stringify(payload),signal:AbortSignal.timeout(20000)});
    const result = await response.json();
    if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Проверьте данные');
    return result;
  }
  function init(root) {
    if (!root || root.dataset.receiptBound) return;
    root.dataset.receiptBound='true';
    const notice = root.querySelector('[data-return-message]');
    let warningAnimation;
    function message(text, error=false, highlight=false) {
      warningAnimation?.cancel();
      notice.hidden=!text;
      notice.textContent=text;
      notice.className='notice'+(error?' error':'');
      if (highlight && !window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
        warningAnimation=notice.animate?.(
          {transform:['translateX(0)', 'translateX(-3px)', 'translateX(3px)', 'translateX(0)']},
          {duration:240, easing:'ease-out'}
        );
      }
    }
  root.querySelectorAll('[data-act-history-action]').forEach(b=>b.addEventListener('click',async()=>{
    b.disabled=true;try{await send('/acts/'+root.dataset.id,{command_id:uuid(),revision:Number(root.dataset.revision),action:b.dataset.actHistoryAction});location.reload();}catch(e){message(e.message,true);b.disabled=false;}
  }));
  if (root.dataset.readonly === 'true') {
    root.querySelector('[data-return-retry]')?.addEventListener('click',async () => { try { await send('/acts/'+root.dataset.id+'/retry-release',{});location.reload(); } catch(error) { message(error.message,true); } });
    return;
  }
  let busy = false, paused = false, pending = null, queue = [], mismatch = false;
  const key = `pack-v2:return:${document.body.dataset.downloadUser}:${root.dataset.id}${root.dataset.returnId ? ':' + root.dataset.returnId : ''}`;
  const scanner = root.querySelector('[data-return-scan] input');
  const receiptComment = root.querySelector('[data-receipt-comment]');
  const receiptNote = root.querySelector('[data-receipt-note]');
  function focusScanner() {
    const active=document.activeElement;
    if(active?.closest('input,select,textarea,[contenteditable],.control-popup') && active!==scanner)return;
    if (scanner && root.getClientRects().length && document.visibilityState !== 'hidden') scanner.focus({preventScroll:true});
  }
  root.addEventListener('pointerdown',event => {
    if (!event.target.closest('input,select,textarea,button,a,summary,label,[contenteditable],.control-popup')) setTimeout(focusScanner,0);
  });
  root.addEventListener('focusout',() => setTimeout(() => {
    if (!document.activeElement?.closest('input,select,textarea,button,a,summary,[contenteditable],.control-popup')) focusScanner();
  },0));
  const retry = document.createElement('button');retry.type='button';retry.className='btn small no-print';retry.textContent='Проверить сохранение';retry.hidden=true;
  notice.after(retry);
  const dirty = row => {
    const note=row.querySelector('[data-return-note]'),select=row.querySelector('[data-return-decision]');
    return note && (note.value!==note.defaultValue || select.value!==([...select.options].find(option => option.defaultSelected)?.value || ''));
  };
  function controls() {
    retry.hidden=!paused;
    root.querySelectorAll('[data-return-save], [data-return-confirm]').forEach(button => { button.disabled=busy || paused && !(pending?.needsNote && button.closest('[data-return-line]')?.dataset.returnLine===pending.line_id) || button.hasAttribute('data-return-confirm') && button.dataset.ready!=='true'; });
    let rejectionOffered=false;
    root.querySelectorAll('[data-return-reject]').forEach(button => {
      const row=button.closest('[data-return-line]');
      const recovering=paused && pending?.needsNote && pending.decision==='rejected' && pending.line_id===row.dataset.returnLine;
      button.hidden=row.dataset.returnDecisionValue==='rejected' || !(mismatch || recovering);
      button.disabled=busy || paused && !recovering;
      rejectionOffered ||= !button.hidden;
    });
    if (receiptNote) {
      receiptNote.readOnly=busy;
      receiptComment.hidden=!rejectionOffered && !root.querySelector('[data-return-decision-value=""]');
    }
    if (scanner) scanner.readOnly=false;
  }
  function persist(request) {
    const stored={...request,needsCode:Object.hasOwn(request,'code'),needsNote:Object.hasOwn(request,'note')};
    delete stored.code;delete stored.note;
    try { sessionStorage.setItem(key,JSON.stringify(stored)); } catch (_) { /* In-memory retry remains available. */ }
  }
  function clear() { pending=null;paused=false;try { sessionStorage.removeItem(key); } catch (_) {} }
  function scanSound(request, accepted) {
    if (request?.action==='scan') window.PackScanFeedback?.play(accepted);
  }
  function apply(result, request) {
    const act=result.act;root.dataset.revision=act.revision;
    if (act.confirmed_at) { location.reload();return; }
    scanSound(request, result.ok===true);
    mismatch=false;
    if (receiptNote && receiptNote.value.trim()===request?.note) receiptNote.value='';
    if (root.dataset.returnId && act.lines.every(line => line.return_id!==root.dataset.returnId || line.decision)) queue=[];
    for (const line of act.lines) {
      const row=root.querySelector(`[data-return-line="${line.id}"]`);if (!row) continue;
      if (root.dataset.returnId) {
        row.dataset.returnDecisionValue=line.decision;
        row.querySelector('[data-receipt-quantity]').textContent=`${line.scanned} / ${line.quantity}`;
        const savedNote=row.querySelector('[data-receipt-saved-note]');
        savedNote.textContent=line.note;savedNote.hidden=!line.note;
        continue;
      }
      row.cells[2].textContent=`${line.quantity} / ${line.scanned}`;
      const note=row.querySelector('[data-return-note]'),select=row.querySelector('[data-return-decision]');
      if (!dirty(row) || note.value===line.note && select.value===line.decision) {
        note.value=note.defaultValue=line.note;select.value=line.decision;
        for (const option of select.options) option.defaultSelected=option.value===line.decision;
      }
    }
    const confirm=root.querySelector('[data-return-confirm]');if(confirm) confirm.dataset.ready=String(act.can_confirm);
    message(result.message || 'Запрос сохранён');
    root.dispatchEvent(new CustomEvent('return-act-updated',{bubbles:true,detail:act}));
  }
  async function transmit(request) {
    busy=true;pending=request;persist(request);controls();
    try {
      const response=await fetch('/api/v2/returns/acts/'+root.dataset.id,{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:JSON.stringify(request),signal:AbortSignal.timeout(20000)});
      const result=await response.json();
      if (!response.ok) {
        if(response.status>=500)paused=true;else clear();
        const barcodeMismatch=result.code==='return_barcode_mismatch';
        if (root.dataset.returnId && request.action==='scan') mismatch=barcodeMismatch;
        queue=[];
        message(typeof result.detail==='string' ? result.detail : 'Проверьте данные', true, barcodeMismatch);
        scanSound(request, false);
        return;
      }
      clear();apply(result,request);
    } catch (_) {
      paused=true;
      message('Не удалось подтвердить сохранение. Проверьте результат перед повторной приёмкой.',true);
      scanSound(request, false);
    }
    finally { busy=false;controls();drain();focusScanner(); }
  }
  function drain() {
    if (busy || paused || !queue.length) return;
    const next=queue.shift();transmit({command_id:uuid(),revision:Number(root.dataset.revision),...next});
  }
  function command(payload) {
    if (root.dataset.returnId) payload={...payload,return_id:root.dataset.returnId};
    const draft=[...root.querySelectorAll('[data-return-line]')].some(row => dirty(row) && row.dataset.returnLine!==payload.line_id);
    if (draft) {
      message('Сначала сохраните изменённые отметки и комментарии',true);
      scanSound(payload, false);
      return;
    }
    if (paused) {
      if (!pending) return;
      if (Object.hasOwn(pending,'code') && payload.action==='scan' && pending.code===payload.code) {recover();return;}
      if (pending.needsCode && payload.action==='scan') {
        const request={...pending,code:payload.code};delete request.needsCode;delete request.needsNote;
        if (pending.needsNote) {
          if (!payload.note) {
            message('Восстановите комментарий и повторите последний скан.',true);
            scanSound(payload, false);
            receiptNote?.focus();
            return;
          }
          request.note=payload.note;
        }
        paused=false;transmit(request);return;
      }
      message('Сначала проверьте сохранение предыдущего запроса',true);
      scanSound(payload, false);
      return;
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
      if (response.ok) { const result=await response.json(), request=pending;clear();apply(result,request);controls();drain(); }
      else if (response.status===404) {
        if (Object.hasOwn(pending,'code') || Object.hasOwn(pending,'note') || !pending.needsCode && !pending.needsNote) {
          const request={...pending};delete request.needsCode;delete request.needsNote;paused=false;transmit(request);
        } else if (pending.needsCode) {
          message(pending.needsNote ? 'Восстановите комментарий и повторите последний скан.' : 'Повторите последний скан — он будет отправлен с прежним номером запроса.',true);
        } else message('Последняя отметка не подтверждена. Восстановите её данные и повторите сохранение.',true);
      } else message('Не удалось проверить сохранение. Проверьте вход и доступ к приёмке.',true);
    } catch (_) { message('Связь недоступна. Сохранение пока не подтверждено.',true); }
    finally {controls();focusScanner();}
  }
  root.querySelector('[data-return-scan]')?.addEventListener('submit',event => {
    event.preventDefault();const code=scanner.value;scanner.value='';
    const note=busy ? '' : receiptNote?.value.trim();
    if(code) command({action:'scan',code,...(note ? {note} : {})});
  });
  function saveMark(payload) {
    if (paused && pending?.needsNote && pending.line_id===payload.line_id && pending.decision===payload.decision) {
      const request={...pending,note:payload.note};delete request.needsNote;delete request.needsCode;paused=false;transmit(request);
    } else {
      command(payload);
    }
  }
  root.querySelectorAll('[data-return-save]').forEach(button => button.addEventListener('click',() => {
    const row=button.closest('[data-return-line]');
    saveMark({action:'mark',line_id:row.dataset.returnLine,decision:row.querySelector('[data-return-decision]').value,note:row.querySelector('[data-return-note]').value});
  }));
  root.querySelectorAll('[data-return-reject]').forEach(button => button.addEventListener('click',() => {
    if (button.hidden || button.disabled) return;
    const note=receiptNote.value.trim();
    if (!note) {message('Укажите причину, почему товар не принят.',true);receiptNote.focus();return;}
    saveMark({action:'mark',line_id:button.closest('[data-return-line]').dataset.returnLine,decision:'rejected',note});
  }));
  const confirm=root.querySelector('[data-return-confirm]');
  if(confirm) { confirm.dataset.ready=String(!confirm.disabled);confirm.addEventListener('click',() => command({action:'confirm'})); }
  retry.addEventListener('click',recover);
  root.querySelector('[data-return-retry]')?.addEventListener('click',async () => { try { await send('/acts/'+root.dataset.id+'/retry-release',{});location.reload(); } catch(error) { message(error.message,true); } });
  controls();recover();
  }
  window.PackReturnAct={init};
  init(document.querySelector('[data-return-act]'));
})();
