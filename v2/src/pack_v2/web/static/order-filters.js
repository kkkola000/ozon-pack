(() => {
  const form = document.querySelector('.orders-filters');
  if (!form) return;

  const since = form.elements.namedItem('since');
  const until = form.elements.namedItem('until');
  const values = () => new URLSearchParams(new FormData(form)).toString();
  const applied = values();
  const validatePeriod = () => {
    until.setCustomValidity(since.value && until.value && since.value > until.value
      ? 'Дата окончания периода не может быть раньше даты начала.' : '');
  };

  form.addEventListener('input', validatePeriod);
  form.addEventListener('change', event => {
    if (!event.target.matches('select[name="account_id"], input[type="date"]')) return;
    validatePeriod();
    if (values() !== applied) form.requestSubmit();
  });
  validatePeriod();
})();
