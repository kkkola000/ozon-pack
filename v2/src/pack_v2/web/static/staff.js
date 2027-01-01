(() => {
  const dialog = document.querySelector('[data-staff-dialog]'); if (!dialog) return;
  const form = dialog.querySelector('form'), error = dialog.querySelector('[data-staff-error]');
  const picker = form.querySelector('[data-template-picker]');
  let selected = null;
  function open(employee) {
    selected = employee; form.reset(); error.hidden = true;
    dialog.querySelector('[data-staff-title]').textContent = employee ? 'Сотрудник · ' + employee.login : 'Добавить сотрудника';
    form.elements.login.value = employee?.login || '';
    form.elements.role.value = employee?.role || 'packer';
    form.elements.active.checked = employee?.active ?? true;
    form.elements.active.disabled = !employee;
    form.elements.password.required = !employee;
    form.querySelectorAll('[name=sections]').forEach(input => { input.checked = (employee?.sections || []).includes(input.value); });
    form.elements.all_accounts.checked = !!employee && employee.account_ids == null;
    form.querySelectorAll('[name=account_ids]').forEach(input => { input.checked = employee?.account_ids?.includes(input.value) ?? false; });
    form.elements.all_warehouses.checked = !!employee && employee.warehouse_ids == null;
    form.querySelectorAll('[name=warehouse_ids]').forEach(input => {
      input.checked = employee?.warehouse_ids?.includes(input.value) ?? false;
    });
    sectionsPolicy();dialog.showModal(); form.elements.login.focus();
  }
  function sectionsPolicy() {
    const owner = form.elements.role.value === 'owner';
    form.querySelectorAll('[name=sections]').forEach(input => { input.disabled = owner || input.hasAttribute('data-unavailable'); if (owner) input.checked = true; });
    const all = form.elements.all_accounts;
    all.disabled = owner || all.hasAttribute('data-unavailable');
    form.querySelector('[data-blueprints]').hidden = !!selected || owner;
    if (owner) all.checked = true;
    form.querySelector('[data-account-list]').hidden = all.checked;
    form.querySelector('[data-account-notice]').hidden = all.checked;
    const unrestricted = owner;
    const every = form.elements.all_warehouses;
    every.disabled = unrestricted || every.hasAttribute('data-unavailable');
    if (unrestricted) every.checked = true;
    const accounts = new Set([...form.querySelectorAll('[name=account_ids]:checked')].map(el => el.value));
    form.querySelectorAll('[data-warehouse-account]').forEach(group => {
      group.hidden = every.checked || (!all.checked && !accounts.has(group.dataset.warehouseAccount));
      group.querySelectorAll('input').forEach(el => { el.disabled = group.hidden; });
    });
    if (economicsEdit.checked) economicsView.checked = true;
  }
  form.elements.all_accounts.addEventListener('change',sectionsPolicy);
  form.querySelectorAll('[name=account_ids],[name=all_warehouses]').forEach(el => el.addEventListener('change', sectionsPolicy));
  const economicsView = form.querySelector('[name=sections][value=economics]');
  const economicsEdit = form.querySelector('[name=sections][value=economics_edit]');
  economicsView.addEventListener('change', () => { if (!economicsView.checked) economicsEdit.checked = false; });
  economicsEdit.addEventListener('change', () => { if (economicsEdit.checked) economicsView.checked = true; });
  picker.addEventListener('change', () => {
    const rights = JSON.parse(picker.selectedOptions[0].dataset.rights || '[]');
    form.querySelectorAll('[name=sections]').forEach(box => {box.checked = rights.includes(box.value);});
    sectionsPolicy();
  });
  form.elements.role.addEventListener('change', () => {
    if (form.elements.role.value !== 'owner') {
      form.querySelectorAll('[name=sections], [name=all_accounts], [name=all_warehouses]').forEach(box => {box.checked=false;});
      picker.value = '';
    }
    sectionsPolicy();
  });
  document.querySelector('[data-staff-add]').addEventListener('click', () => open(null));
  document.querySelectorAll('[data-staff-edit]').forEach(button => button.addEventListener('click', () => open(JSON.parse(button.dataset.staffEdit))));
  dialog.querySelector('[data-staff-close]').addEventListener('click', () => dialog.close());
  form.addEventListener('submit', async event => {
    event.preventDefault(); const button = form.querySelector('[type=submit]'); if (button.disabled) return;
    button.disabled = true; error.hidden = true;
    const payload = {login:form.elements.login.value,role:form.elements.role.value,sections:[...form.querySelectorAll('[name=sections]:checked:enabled')].map(input => input.value)};
    payload.account_ids = form.elements.all_accounts.checked ? null : [...form.querySelectorAll('[name=account_ids]:checked')].map(input => input.value);
    payload.warehouse_ids = form.elements.all_warehouses.checked ? null : [...form.querySelectorAll('[name=warehouse_ids]:checked:enabled')].map(el => el.value);
    if (selected) Object.assign(payload,{revision:selected.revision,active:form.elements.active.checked});
    if (form.elements.password.value) payload.password = form.elements.password.value;
    try {
      const response = await fetch('/api/v2/users' + (selected ? '/' + selected.id : ''), {method:selected ? 'PATCH' : 'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':document.querySelector('meta[name=csrf-token]').content},body:JSON.stringify(payload)});
      const result = await response.json();
      if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Проверьте данные сотрудника');
      location.reload();
    } catch (failure) { error.textContent = failure.message; error.hidden = false; }
    finally { button.disabled = false; }
  });
})();

(() => {
  const box=document.querySelector('[data-template-dialog]');
  if (!box) return;
  const form=box.querySelector('form'), notice=form.querySelector('[role=alert]');
  const remove=form.querySelector('[data-template-remove]');
  let selected=null, pending=false;
  const boxes=[...form.querySelectorAll('[name=rights]')];
  const view=boxes.find(el=>el.value==='economics'), edit=boxes.find(el=>el.value==='economics_edit');
  edit.onchange=()=>{ if (edit.checked) view.checked=true; };
  view.onchange=()=>{ if (!view.checked) edit.checked=false; };
  function open(item) {
    selected=item; form.reset(); notice.hidden=true;
    form.elements.namedItem('title').value=item?.title||'';
    for (const input of boxes) input.checked=item?.sections.includes(input.value)||false;
    remove.hidden=!item;
    box.showModal();
  }
  async function save(deleting) {
    if (pending) return;
    if (deleting && !confirm('Удалить шаблон? Права сотрудников останутся прежними.')) return;
    const data={title:form.elements.namedItem('title').value.trim(),sections:boxes.filter(el=>el.checked).map(el=>el.value),remove:deleting};
    if (selected) Object.assign(data,{id:selected.id,revision:selected.revision});
    pending=true; notice.hidden=true;
    try {
      const response=await fetch('/api/v2/staff-templates',{method:'POST',
        headers:{'Content-Type':'application/json','X-CSRF-Token':document.querySelector('meta[name=csrf-token]').content},
        body:JSON.stringify(data)});
      const result=await response.json();
      if (!response.ok) throw new Error(typeof result.detail==='string'?result.detail:'Проверьте название и права');
      location.reload();
    } catch (e) {notice.textContent=e.message;notice.hidden=false;}
    finally {pending=false;}
  }
  document.querySelector('[data-template-add]').onclick=()=>open(null);
  document.querySelectorAll('[data-template-edit]').forEach(btn=>{btn.onclick=()=>open(JSON.parse(btn.dataset.templateEdit));});
  form.querySelector('[data-template-close]').onclick=()=>box.close();
  form.onsubmit=event=>{event.preventDefault();save(false);};
  remove.onclick=()=>save(true);
})();
