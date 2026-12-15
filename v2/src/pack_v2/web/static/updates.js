(() => {
  const root = document.querySelector('[data-system-update]'); if (!root) return;
  requestAnimationFrame(() => document.querySelector('.tabs .tab.active')?.scrollIntoView({block:'nearest',inline:'nearest'}));
  const csrf = document.querySelector('meta[name=csrf-token]').content;
  const check = root.querySelector('[data-update-check]'), install = root.querySelector('[data-update-install]');
  const retry = root.querySelector('[data-update-retry]'), notice = root.querySelector('[data-update-message]');
  const key = 'pack-v2:update-request:' + document.body.dataset.downloadUser;
  const labels = {idle:'Готово к проверке',queued:'Ожидает запуска',running:'Выполняется',succeeded:'Завершено',failed:'Ошибка'};
  const dates = new Intl.DateTimeFormat('ru-RU', {timeZone:'Europe/Moscow',hour:'2-digit',minute:'2-digit',second:'2-digit'});
  const checkDate = new Intl.DateTimeFormat('ru-RU', {timeZone:'Europe/Moscow',dateStyle:'short',timeStyle:'short'});
  let value = null, pending = null, sending = false, timer = null, paused = false;
  try { pending = JSON.parse(sessionStorage.getItem(key)); } catch (_) {}
  const uuid = () => crypto.randomUUID ? crypto.randomUUID() : '10000000-1000-4000-8000-100000000000'.replace(/[018]/g,c=>(c^crypto.getRandomValues(new Uint8Array(1))[0]&15>>c/4).toString(16));
  function persist(body) { pending=body; try {body?sessionStorage.setItem(key,JSON.stringify(body)):sessionStorage.removeItem(key);}catch(_){} }
  function message(text, error=false) {notice.textContent=text;notice.hidden=!text;notice.className='notice'+(error?' error':'');}
  function controls() {
    const state = value?.state, busy = ['queued','running'].includes(state?.status);
    check.disabled = sending || busy || !!pending || !value?.enabled;
    install.disabled = check.disabled || value.active_assemblies !== 0 || !state?.available || (state.available.commit === state.current_commit && !state.maintenance);
    retry.hidden = !pending; retry.disabled = sending || busy;
    window.PackUI.button(install, busy && state?.action==='update' ? 'Обновляем…' : 'Обновить', 'download');
  }
  function showCommit(selector, commit) {
    const label = root.querySelector(selector);
    const sha = /^[0-9a-f]{40}$/.test(commit) ? commit : '';
    label.hidden = !sha;
    const code = label.querySelector('code');
    if (code.textContent !== sha) code.textContent = sha;
  }
  function draw(data) {
    value=data;
    root.querySelector('[data-update-setup]').hidden=data.enabled;
    root.querySelector('[data-update-configured]').hidden=!data.enabled;
    root.querySelector('[data-update-version]').textContent=data.version;
    const state=data.state;
    const badge=root.querySelector('[data-update-badge]');badge.textContent=labels[state?.status]||'Не настроено';
    badge.className='badge '+(state?.status==='failed'?'err':state?.status==='succeeded'?'ok':'');
    if(pending && data.request_ids?.includes(pending.command_id))persist(null);
    root.querySelector('[data-update-available]').textContent=state?.available?.version||'Проверка ещё не выполнялась';
    // The new web process may start before the updater records its commit.
    showCommit('[data-current-sha]', state?.current_version === data.version ? state.current_commit : null);
    showCommit('[data-available-sha]', state?.available?.commit);
    root.querySelector('[data-update-candidate]').hidden =
      !!state?.available && state.available.commit === state.current_commit && !state.maintenance;
    const checked = root.querySelector('[data-update-checked]');
    const checkedAt = Date.parse(state?.checked_at);
    checked.hidden = !Number.isFinite(checkedAt);
    if (!checked.hidden) {
      const time = checked.querySelector('time');
      time.dateTime = state.checked_at;
      time.textContent = checkDate.format(checkedAt);
    }
    root.querySelector('[data-update-assemblies]').textContent=data.active_assemblies===null?'Не удалось проверить активные сборки':`Активных сборок: ${data.active_assemblies}`;
    const list=root.querySelector('[data-update-log]');list.replaceChildren();
    for(const item of state?.log||[]) {
      const row=document.createElement('li'), at=document.createElement('time');
      at.textContent=dates.format(new Date(item.at))+' МСК';row.append(at,document.createTextNode(item.text));list.append(row);
    }
    const repair = state?.maintenance && !['queued','running'].includes(state.status);
    message(data.error || (pending?'Ответ на запрос не подтверждён. Повтор отправит ту же команду.':repair?'Рабочие действия приостановлены. После устранения причины повторите обновление.':state?.message||''),!!data.error || repair || state?.status==='failed');
    controls();
    if(data.version!==root.dataset.version && !['queued','running'].includes(state?.status))location.reload();
  }
  async function request(options={}) {
    const response=await fetch('/api/v2/system-update',{credentials:'same-origin',signal:AbortSignal.timeout(15000),...options});
    const data=await response.json().catch(()=>null);
    if(!response.ok) {const error=new Error(typeof data?.detail==='string'?data.detail:'Не удалось получить состояние обновления');error.status=response.status;throw error;}
    if(!data)throw new Error('Не удалось прочитать ответ панели');return data;
  }
  async function transmit() {
    if(sending||!pending)return;sending=true;controls();
    try {const data=await request({method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:JSON.stringify(pending)});persist(null);draw(data);}
    catch(error) {if(error.status && error.status<500)persist(null);message(error.message,true);}
    finally {sending=false;controls();clearTimeout(timer);timer=setTimeout(poll,1000);}
  }
  check.addEventListener('click',()=>{if(check.disabled)return;persist({command_id:uuid(),action:'check'});transmit();});
  install.addEventListener('click',()=>{
    if(install.disabled)return;
    if(!confirm(`Обновить панель до ${value.state.available.version}? Рабочие действия будут временно приостановлены.`))return;
    persist({command_id:uuid(),action:'update',target:value.state.available.commit});transmit();
  });
  retry.addEventListener('click',transmit);
  async function poll() {
    if(paused)return;
    try {draw(await request());}
    catch(error) {
      if([401,403].includes(error.status)){message(error.message,true);return;}
      message('Панель временно недоступна. Проверяем результат обновления повторно…');
    }
    clearTimeout(timer);
    timer=setTimeout(poll,pending||['queued','running'].includes(value?.state?.status)?2000:15000);
  }
  window.addEventListener('pagehide',()=>{paused=true;clearTimeout(timer);});
  window.addEventListener('pageshow',()=>{if(paused){paused=false;poll();}});
  poll();
})();
