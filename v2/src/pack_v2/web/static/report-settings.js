(() => {
  const form = document.querySelector('[data-report-settings]'); if (!form) return;
  form.addEventListener('submit',async event => {
    event.preventDefault();const button = form.querySelector('button'),message = form.querySelector('[data-report-settings-message]');
    if (button.disabled) return;button.disabled = true;
    try {
      const response = await fetch('/api/v2/reports/settings',{method:'PUT',headers:{'Content-Type':'application/json','X-CSRF-Token':document.querySelector('meta[name=csrf-token]').content},body:JSON.stringify({cutoff:form.elements.cutoff.value,revision:Number(form.dataset.revision)})});
      const result = await response.json();if (!response.ok) throw new Error(result.detail || 'Не удалось сохранить');
      form.dataset.revision = result.revision;message.textContent = 'Настройки сохранены';
    } catch (error) { message.textContent = error.message; } finally { button.disabled = false; }
  });
})();
