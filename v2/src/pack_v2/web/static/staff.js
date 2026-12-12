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
    sectionsPolicy();dialog.showModal(); form.elements.login.focus();
  }
  function sectionsPolicy() {
    const owner = form.elements.role.value === 'owner';
    form.querySelectorAll('[name=sections]').forEach(input => { input.disabled = owner; if (owner) input.checked = true; });
    if (economicsEdit.checked) economicsView.checked = true;
  }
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
