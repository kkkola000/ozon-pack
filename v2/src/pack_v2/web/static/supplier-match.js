(() => {
  const dialog = document.querySelector('[data-supplier-picker]');
  const search = dialog.querySelector('input');
  const list = dialog.querySelector('[data-options]');
  const status = dialog.querySelector('[role=status]');
  const more = dialog.querySelector('[data-more]');
  let target, timer, pending, page;
  async function load(number) {
    pending?.abort();
    const controller = pending = new AbortController();
    more.hidden = true;
    status.textContent = 'Загрузка…';
    try {
      const query = new URLSearchParams({state:'active', q:search.value.trim(), page:number});
      const response = await fetch('/api/v2/catalog/warehouse?' + query,{signal:controller.signal});
      if (!response.ok) throw new Error();
      const result = await response.json();
      if (controller.signal.aborted) return;
      for (const item of result.items) {
        const option = document.createElement('button');
        option.type = 'button';
        option.className = 'btn';
        const label = [item.name, item.article, ...item.codes].filter(Boolean).join(' · ');
        option.textContent = label;
        option.addEventListener('click', () => {
          const value = item.id || item.offer_id;
          if (![...target.options].some(o => o.value === value)) target.add(new Option(label, value));
          target.value = value;
          dialog.close();
        });
        list.append(option);
      }
      page = result.page;
      more.hidden = page >= result.pages;
      status.textContent = result.total ? 'Найдено: ' + result.total : 'Товары не найдены';
    } catch (_) {
      if (!controller.signal.aborted) status.textContent = 'Не удалось получить товары. Повторите поиск.';
    }
  }
  function reset() {
    clearTimeout(timer);
    pending?.abort();
    more.hidden = true;
    list.replaceChildren();
  }
  document.querySelectorAll('[data-find-product]').forEach(button => button.addEventListener('click', () => {
    target = button.form.elements.namedItem('target');
    search.value = '';
    dialog.showModal();
    load(1);
  }));
  dialog.querySelector('[data-close]').onclick = () => dialog.close();
  dialog.addEventListener('close', reset);
  search.oninput = () => { reset(); timer = setTimeout(() => load(1),250); };
  more.onclick = () => load(page + 1);
})();
