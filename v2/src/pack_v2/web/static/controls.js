/* Shared pickers keep the original native fields, form values and change events. */
(() => {
  const popup=document.createElement('div'); popup.className='control-popup';popup.id='pack-control-picker';popup.hidden=true;
  const hasPopover=typeof popup.showPopover==='function';if(hasPopover)popup.setAttribute('popover','manual');
  let source=null,kind='',active=-1,typed='',typedAt=0,month=null;
  const make=(tag,cls,text)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=text;return e;};
  const enabled=o=>Boolean(o)&&!o.disabled&&!o.parentElement?.disabled&&!o.hidden;
  const available=c=>c&&!c.matches(':disabled')&&!c.readOnly;
  const field=node=>node?.closest?.('select:not([multiple]):not([size]), input[type=date]');
  function close(restore=false){
    const previous=source;if(hasPopover&&popup.matches(':popover-open'))popup.hidePopover();popup.hidden=true;
    source=null;kind='';popup.replaceChildren();popup.removeAttribute('aria-label');previous?.setAttribute('aria-expanded','false');previous?.removeAttribute('aria-activedescendant');
    if(restore&&previous?.isConnected&&!previous.disabled)previous.focus({preventScroll:true});
  }
  function position(){
    if(!source?.isConnected){close();return;}
    const r=source.getBoundingClientRect();if(r.bottom<0||r.top>innerHeight){close();return;}const w=Math.min(Math.max(r.width,kind==='date'?300:190),innerWidth-16);
    popup.style.width=w+'px';popup.style.left=Math.max(8,Math.min(r.left,innerWidth-w-8))+'px';
    const below=innerHeight-r.bottom-8,above=r.top-8,up=below<250&&above>below;
    popup.style.maxHeight=Math.max(100,Math.min(kind==='date'?460:330,up?above:below))+'px';
    popup.style.top=(up?Math.max(8,r.top-popup.offsetHeight-6):r.bottom+6)+'px';
  }
  function show(control,type){
    close();source=control;kind=type;typed='';
    (control.closest('dialog[open]')||document.body).append(popup);
    popup.hidden=false;popup.className='control-popup '+(type==='date'?'control-calendar':'control-select-menu');
    popup.setAttribute('role',type==='date'?'dialog':'listbox');
    popup.setAttribute('aria-label',type==='date'?'Выбор даты':'Варианты: '+(control.getAttribute('aria-label')||'выбор значения'));
    control.setAttribute('aria-expanded','true');control.setAttribute('aria-controls',popup.id);
    if(hasPopover)popup.showPopover();
  }
  function highlight(index){
    active=index;
    popup.querySelectorAll('[data-option-index]').forEach(e=>e.classList.toggle('is-active',Number(e.dataset.optionIndex)===index));
    const e=popup.querySelector(`[data-option-index="${index}"]`);
    if(e){source.setAttribute('aria-activedescendant',e.id);if(e.offsetTop<popup.scrollTop)popup.scrollTop=e.offsetTop;else if(e.offsetTop+e.offsetHeight>popup.scrollTop+popup.clientHeight)popup.scrollTop=e.offsetTop+e.offsetHeight-popup.clientHeight;}
  }
  function choose(index){
    if(!available(source)||!enabled(source.options[index]))return;
    const control=source;control.selectedIndex=index;control.dispatchEvent(new Event('input',{bubbles:true}));control.dispatchEvent(new Event('change',{bubbles:true}));if(source===control)close(true);
  }
  function select(control){
    show(control,'select');control.focus({preventScroll:true});
    let group=null;
    [...control.options].forEach((option,index)=>{
      if(option.hidden)return;
      const parent=option.parentElement;
      if(parent.tagName==='OPTGROUP'&&parent!==group){popup.append(make('div','control-option-group',parent.label));group=parent;}
      const row=make('div','control-option',option.textContent);row.id=`pack-option-${index}`;row.dataset.optionIndex=index;row.setAttribute('role','option');row.setAttribute('aria-selected',String(option.selected));row.setAttribute('aria-disabled',String(!enabled(option)));popup.append(row);
    });
    position();highlight(enabled(control.options[control.selectedIndex])?control.selectedIndex:[...control.options].findIndex(enabled));
  }
  const iso=d=>String(d.getUTCFullYear()).padStart(4,'0')+'-'+String(d.getUTCMonth()+1).padStart(2,'0')+'-'+String(d.getUTCDate()).padStart(2,'0');
  const parse=s=>/^\d{4}-\d{2}-\d{2}$/.test(s||'')?new Date(s+'T00:00:00Z'):null;
  const today=()=>{const p=new Intl.DateTimeFormat('en-CA',{timeZone:'Europe/Moscow',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date());return parse(['year','month','day'].map(k=>p.find(x=>x.type===k).value).join('-'));};
  const allowed=d=>d.getUTCFullYear()>=1&&d.getUTCFullYear()<=9999&&(!source.min||iso(d)>=source.min)&&(!source.max||iso(d)<=source.max);
  const dayLabel=new Intl.DateTimeFormat('ru-RU',{day:'numeric',month:'long',year:'numeric',timeZone:'UTC'});
  const monthLabel=new Intl.DateTimeFormat('ru-RU',{month:'long',timeZone:'UTC'});
  function setDate(value){
    if(!available(source)){close();return;}const control=source;control.value=value;control.dispatchEvent(new Event('input',{bubbles:true}));control.dispatchEvent(new Event('change',{bubbles:true}));close(true);
  }
  function calendar(focusDate=null){
    popup.replaceChildren();
    const head=make('div','control-calendar-heading');
    const nav=(step,label)=>{const b=make('button','control-calendar-nav',step<0?'‹':'›');b.type='button';b.setAttribute('aria-label',label);const next=new Date(month);next.setUTCMonth(next.getUTCMonth()+step);b.disabled=next.getUTCFullYear()<1||next.getUTCFullYear()>9999;b.addEventListener('click',()=>{month=next;calendar();popup.querySelector(step<0?'button:first-child':'button:last-child')?.focus();});return b;};
    const name=make('span','control-calendar-month',monthLabel.format(month));
    const year=make('input','control-calendar-year');year.type='number';year.min='1';year.max='9999';year.required=true;year.value=month.getUTCFullYear();year.setAttribute('aria-label','Год');
    const changeYear=()=>{if(year.validity.valid){month.setUTCFullYear(Number(year.value));calendar();popup.querySelector('.control-calendar-year').focus();}};
    year.addEventListener('change',changeYear);year.addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();changeYear();}});
    head.append(nav(-1,'Предыдущий месяц'),name,year,nav(1,'Следующий месяц'));popup.append(head);
    const weekdays=make('div','control-calendar-weekdays');for(const name of ['Пн','Вт','Ср','Чт','Пт','Сб','Вс'])weekdays.append(make('span','',name));popup.append(weekdays);
    const grid=make('div','control-calendar-days');grid.setAttribute('role','group');grid.setAttribute('aria-label','Дни месяца');
    const start=new Date(month);start.setUTCDate(1-(start.getUTCDay()+6)%7);const now=iso(today()),selected=source.value;
    for(let n=0;n<42;n++){
      const date=new Date(start);date.setUTCDate(start.getUTCDate()+n);const value=iso(date),button=make('button','control-calendar-day',date.getUTCDate());button.type='button';button.dataset.date=value;
      button.setAttribute('aria-label',dayLabel.format(date));button.setAttribute('aria-pressed',String(value===selected));button.disabled=!allowed(date);
      button.classList.toggle('is-other-month',date.getUTCMonth()!==month.getUTCMonth());button.classList.toggle('is-today',value===now);button.tabIndex=-1;
      button.addEventListener('click',()=>setDate(value));grid.append(button);
    }
    popup.append(grid);
    const foot=make('div','control-calendar-footer'),current=make('button','','Сегодня'),clear=make('button','','Очистить');current.type=clear.type='button';current.disabled=!allowed(today());current.addEventListener('click',()=>setDate(iso(today())));clear.addEventListener('click',()=>setDate(''));foot.append(current,clear);popup.append(foot);position();
    const target=popup.querySelector(`[data-date="${focusDate||selected||now}"]:not(:disabled)`)||popup.querySelector('.control-calendar-day:not(:disabled)');
    if(target){target.tabIndex=0;if(focusDate)target.focus({preventScroll:true});}
  }
  function date(control){show(control,'date');const initial=parse(control.value)||today();month=new Date(initial);month.setUTCDate(1);calendar(iso(initial));}
  document.addEventListener('mousedown',e=>{const c=field(e.target);if(e.button===0&&available(c))e.preventDefault();});
  document.addEventListener('click',e=>{const c=field(e.target);if(!available(c))return;e.preventDefault();if(source===c){close(true);return;}c.tagName==='SELECT'?select(c):date(c);});
  popup.addEventListener('mousedown',e=>{if(kind==='select')e.preventDefault();});
  popup.addEventListener('click',e=>{const row=e.target.closest('[data-option-index]');if(row&&row.getAttribute('aria-disabled')!=='true')choose(Number(row.dataset.optionIndex));});
  document.addEventListener('pointerdown',e=>{if(source&&e.target!==source&&!popup.contains(e.target))close();});
  document.addEventListener('focusin',e=>{if(source&&e.target!==source&&!popup.contains(e.target))close();});
  document.addEventListener('keydown',e=>{
    if(source&&e.key==='Escape'){e.preventDefault();e.stopPropagation();close(true);return;}
    if(source&&e.key==='Tab'){
      if(kind==='select'){close();return;}
      const nodes=[...popup.querySelectorAll('button:not(:disabled),input:not(:disabled)')].filter(n=>n.tabIndex>=0),first=nodes[0],last=nodes[nodes.length-1];
      if(e.shiftKey&&e.target===first){e.preventDefault();last?.focus();}else if(!e.shiftKey&&e.target===last){e.preventDefault();first?.focus();}
      return;
    }
    const c=field(e.target);
    if(available(c)&&!source&&!e.ctrlKey&&!e.metaKey&&(['ArrowDown','ArrowUp',' ','Enter','F4'].includes(e.key))){e.preventDefault();c.tagName==='SELECT'?select(c):date(c);return;}
    if(kind==='select'&&e.target===source){
      const options=[...source.options],indices=options.map((o,i)=>enabled(o)?i:-1).filter(i=>i>=0);
      if(['ArrowDown','ArrowUp','Home','End','PageDown','PageUp'].includes(e.key)){
        e.preventDefault();const at=indices.indexOf(active),step=e.key==='ArrowUp'?-1:e.key==='PageUp'?-5:e.key==='PageDown'?5:1;
        highlight(indices[e.key==='Home'?0:e.key==='End'?indices.length-1:Math.max(0,Math.min(indices.length-1,at+step))]);
      }else if(e.key==='Enter'||e.key===' '){e.preventDefault();if(active>=0)choose(active);}
      else if(e.key.length===1&&!e.ctrlKey&&!e.metaKey){e.preventDefault();typed=Date.now()-typedAt>700?e.key:typed+e.key;typedAt=Date.now();const i=indices.find(i=>options[i].textContent.trim().toLocaleLowerCase().startsWith(typed.toLocaleLowerCase()));if(i!==undefined)highlight(i);}
    }
    if(kind==='date'&&e.target.dataset.date&&['ArrowLeft','ArrowRight','ArrowUp','ArrowDown','Home','End','PageUp','PageDown'].includes(e.key)){
      e.preventDefault();const next=parse(e.target.dataset.date),weekday=(next.getUTCDay()+6)%7;
      if(e.key==='PageUp'||e.key==='PageDown'){const day=next.getUTCDate();next.setUTCDate(1);next.setUTCMonth(next.getUTCMonth()+(e.key==='PageUp'?-1:1));const end=new Date(next);end.setUTCMonth(end.getUTCMonth()+1);end.setUTCDate(0);next.setUTCDate(Math.min(day,end.getUTCDate()));}
      else next.setUTCDate(next.getUTCDate()+({ArrowLeft:-1,ArrowRight:1,ArrowUp:-7,ArrowDown:7,Home:-weekday,End:6-weekday}[e.key]));
      if(allowed(next)){month=new Date(next);month.setUTCDate(1);calendar(iso(next));}
    }
  },true);
  window.addEventListener('resize',()=>{if(source)position();});
  document.addEventListener('scroll',e=>{if(source&&!popup.contains(e.target))position();},true);
  new MutationObserver(()=>{if(source&&(!source.isConnected||!available(source)))close();}).observe(document.body,{childList:true,subtree:true,attributes:true,attributeFilter:['disabled','readonly']});
})();
