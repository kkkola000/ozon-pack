(() => {
  const form = document.querySelector('[data-select-upload]');
  if (form) {
    const file = form.querySelector('input[type=file]');
    const upload = form.querySelector('button');
    upload.addEventListener('click', () => file.click());
    file.addEventListener('change', () => {
      if (!file.files.length) return;
      upload.disabled = true;
      upload.textContent = 'Загрузка…';
      form.requestSubmit();
    });
    window.addEventListener('pageshow', () => {
      file.value = '';
      upload.disabled = false;
      upload.textContent = 'Загрузить комиссии';
    });
  }
  for (const button of document.querySelectorAll('.fee-trigger')) {
    const card = document.getElementById(button.getAttribute('aria-controls'));
    let timer;
    function keep() { clearTimeout(timer); }
    function close() { keep(); card.hidePopover(); }
    function leave() { timer = setTimeout(close, 200); }
    function show() {
      keep();
      card.showPopover();
      const rect = button.getBoundingClientRect();
      const h = card.offsetHeight;
      card.style.left = Math.max(10, Math.min(innerWidth - card.offsetWidth - 10, rect.right - card.offsetWidth)) + 'px';
      card.style.top = Math.max(10, rect.bottom + h + 18 <= innerHeight ? rect.bottom + 8 : rect.top - h - 8) + 'px';
    }
    button.addEventListener('pointerenter', e => { if (e.pointerType === 'mouse') show(); });
    button.addEventListener('pointerleave', e => { if (e.pointerType === 'mouse') leave(); });
    button.addEventListener('click', show);
    button.addEventListener('blur', leave);
    card.addEventListener('pointerenter', keep);
    card.addEventListener('pointerleave', leave);
    card.addEventListener('toggle', e => {
      button.setAttribute('aria-expanded', String(e.newState === 'open'));
    });
  }
})();
