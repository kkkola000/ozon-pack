(() => {
  const dialog = document.querySelector('[data-staff-dialog]'); if (!dialog) return;
  const form = dialog.querySelector('form'), error = dialog.querySelector('[data-staff-error]');
  let selected = null;
  function open(employee) {
    selected = employee; form.reset(); error.hidden = true;
    dialog.querySelector('[data-staff-title]').textContent = employee ? 'Сотрудник · ' + employee.login : 'Добавить сотрудника';
    form.elements.login.value = employee?.login || '';
    form.elements.role.value = employee?.role || 'packer';
    form.elements.active.checked = employee?.active ?? true;
    form.elements.active.disabled = !employee;
    form.elements.password.required = !employee;
    form.querySelectorAll('[name=sections]').forEach(input => { input.checked = (employee?.sections || ['pack','orders','returns']).includes(input.value); });
    form.elements.all_accounts.checked = employee?.account_ids == null;
    form.querySelectorAll('[name=account_ids]').forEach(input => { input.checked = employee?.account_ids?.includes(input.value) ?? false; });
    form.elements.all_warehouses.checked = employee?.warehouse_ids == null;
    form.querySelectorAll('[name=warehouse_ids]').forEach(input => {
      input.checked = employee?.warehouse_ids?.includes(input.value) ?? false;
    });
    sectionsPolicy();dialog.showModal(); form.elements.login.focus();
  }
  function sectionsPolicy() {
    const owner = form.elements.role.value === 'owner';
    form.querySelectorAll('[name=sections]').forEach(input => { input.disabled = owner || input.hasAttribute('data-unavailable'); if (owner) input.checked = true; });
    const all = form.elements.all_accounts;
    all.disabled = owner;
    if (owner) all.checked = true;
    form.querySelector('[data-account-list]').hidden = all.checked;
    form.querySelector('[data-account-notice]').hidden = all.checked;
    const unrestricted = owner || form.elements.role.value === 'admin';
    const every = form.elements.all_warehouses;
    every.disabled = unrestricted;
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
  form.elements.role.addEventListener('change',sectionsPolicy);
  document.querySelector('[data-staff-add]').addEventListener('click', () => open(null));
  document.querySelectorAll('[data-staff-edit]').forEach(button => button.addEventListener('click', () => open(JSON.parse(button.dataset.staffEdit))));
  dialog.querySelector('[data-staff-close]').addEventListener('click', () => dialog.close());
  form.addEventListener('submit', async event => {
    event.preventDefault(); const button = form.querySelector('[type=submit]'); if (button.disabled) return;
    button.disabled = true; error.hidden = true;
    const payload = {login:form.elements.login.value,role:form.elements.role.value,sections:[...form.querySelectorAll('[name=sections]:checked')].map(input => input.value)};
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
