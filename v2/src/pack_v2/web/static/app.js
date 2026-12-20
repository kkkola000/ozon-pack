// One SVG box and one label layout for static and asynchronously updated controls.
window.PackUI = Object.freeze({
  icon(name) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', 'ui-icon'); svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true'); svg.setAttribute('focusable', 'false');
    const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    use.setAttribute('href', '#ui-' + name); svg.append(use); return svg;
  },
  button(button, label, name) {
    button.replaceChildren();
    if (name) button.append(window.PackUI.icon(name));
    button.append(document.createTextNode(label));
  },
  orderRefresh(button, state, detail = '') {
    const waiting = state === 'loading';
    button.disabled = waiting;
    button.classList.toggle('is-pending', waiting);
    if (detail) {
      button.title = detail;
      button.setAttribute('aria-description', detail);
    } else {
      button.removeAttribute('title');
      button.removeAttribute('aria-description');
    }
    const labels = {
      idle: 'Обновить заказы', loading: 'Обновляем заказы…',
      done: 'Обновлено', failed: 'Повторить обновление'
    };
    window.PackUI.button(button, labels[state], waiting ? null : state === 'done' ? 'check' : 'refresh');
  }
});
document.querySelectorAll('button[aria-label="Закрыть"]').forEach(button => {
  if (button.textContent.trim() === '×') {
    button.replaceChildren(window.PackUI.icon('close')); button.classList.add('icon-only');
  }
});

const compactNavigation = window.matchMedia('(max-width: 700px)');
document.querySelectorAll('.dropdown').forEach((menu) => {
  const topbarMenu = menu.closest('.topbar');
  let timer;
  let openedByHover = false;
  menu.addEventListener('pointerenter', (event) => {
    if (event.pointerType === 'touch' || (topbarMenu && compactNavigation.matches)) return;
    clearTimeout(timer);
    if (!menu.open) {
      menu.open = true;
      openedByHover = true;
    }
  });
  menu.querySelector('summary').addEventListener('click', (event) => {
    // A first mouse click after hover confirms the open menu instead of closing it.
    if (event.detail && openedByHover && menu.open) event.preventDefault();
    openedByHover = false;
  });
  menu.addEventListener('pointerleave', (event) => {
    if (event.pointerType === 'touch' || (topbarMenu && compactNavigation.matches)) return;
    timer = setTimeout(() => { if (!menu.contains(document.activeElement)) menu.open = false; }, 150);
  });
  menu.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && menu.open) {
      event.preventDefault();
      menu.open = false;
      menu.querySelector('summary').focus();
    }
  });
  menu.addEventListener('focusout', () => {
    setTimeout(() => { if (!menu.contains(document.activeElement)) menu.open = false; }, 0);
  });
  document.addEventListener('click', (event) => { if (!menu.contains(event.target)) menu.open = false; });
});

const mobileMenu = document.querySelector('.mobile-menu-toggle');
if (mobileMenu) {
  const topbar = mobileMenu.closest('.topbar');
  const navigation = document.getElementById(mobileMenu.getAttribute('aria-controls'));
  const expanded = () => mobileMenu.getAttribute('aria-expanded') === 'true';
  function setExpanded(open) {
    mobileMenu.setAttribute('aria-expanded', String(open));
    if (!open) navigation.querySelectorAll('details[open]').forEach(menu => { menu.open = false; });
  }
  function dismissOutside(event) {
    if (expanded() && !topbar.contains(event.target)) setExpanded(false);
  }
  topbar.dataset.mobileMenuReady = '';
  mobileMenu.addEventListener('click', () => {
    setExpanded(!expanded());
    if (expanded()) mobileMenu.focus({preventScroll:true});
  });
  topbar.addEventListener('keydown', event => {
    if (event.key !== 'Escape' || event.defaultPrevented || !expanded()) return;
    event.preventDefault();
    setExpanded(false);
    mobileMenu.focus();
  });
  document.addEventListener('click', dismissOutside);
  document.addEventListener('focusin', dismissOutside);
  compactNavigation.addEventListener('change', () => setExpanded(false));
  window.addEventListener('pageshow', event => { if (event.persisted && expanded()) setExpanded(false); });
}

document.querySelectorAll('form[data-pending]').forEach((form) => {
  form.addEventListener('submit', (event) => {
    if (form.dataset.busy === 'true') { event.preventDefault(); return; }
    const button = event.submitter || form.querySelector('button[type=submit]');
    if (!button) return;
    form.dataset.busy = 'true';
    form.setAttribute('aria-busy', 'true');
    button.dataset.originalText = button.textContent;
    button.disabled = true;
    button.classList.add('is-pending');
    button.textContent = button.dataset.pendingText || 'Сохраняем…';
  });
});

window.addEventListener('pageshow', () => {
  document.querySelectorAll('form[data-busy=true]').forEach((form) => {
    form.dataset.busy = 'false';
    form.removeAttribute('aria-busy');
    const button = form.querySelector('button.is-pending');
    if (button) {
      button.disabled = false;
      button.classList.remove('is-pending');
      button.textContent = button.dataset.originalText;
    }
  });
});

document.querySelectorAll('[data-sync-status]').forEach((catalogStatus) => {
  const labels = JSON.parse(catalogStatus.dataset.syncLabels);
  const cards = [...catalogStatus.querySelectorAll('[data-account-id]')];
  const formatter = new Intl.DateTimeFormat('ru-RU', { timeZone: 'Europe/Moscow', day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit' });
  const active = () => cards.some(card => ['queued', 'running', 'retrying'].includes(card.dataset.runStatus));
  const poll = async () => {
    let delay = 30000;
    if (!document.hidden) {
      try {
        const response = await fetch(catalogStatus.dataset.syncUrl, { headers: { Accept: 'application/json' } });
        if ([401, 403].includes(response.status)) return;
        if (!response.ok) throw new Error('status unavailable');
        const statuses = await response.json();
        for (const card of cards) {
          const row = statuses.find(item => item.account_id === card.dataset.accountId);
          if (!row || !labels[row.status]) continue;
          const changed = card.dataset.runId !== row.id || card.dataset.runStatus !== row.status;
          if (changed && row.status === 'succeeded') document.getElementById(catalogStatus.dataset.refreshId).hidden = false;
          card.dataset.runId = row.id;
          card.dataset.runStatus = row.status;
          const badge = card.querySelector('[data-sync-badge]');
          badge.textContent = labels[row.status][0];
          badge.className = `badge ${labels[row.status][1]}`;
          card.querySelector('[data-sync-progress]').textContent = `${catalogStatus.dataset.syncUnit}: ${row.items} · Страниц: ${row.pages}`;
          card.querySelector('[data-sync-time]').textContent = catalogStatus.dataset.syncCaption + ': ' + (row.last_success_at ? formatter.format(new Date(row.last_success_at)) : '—');
          const error = card.querySelector('[data-sync-error]');
          error.textContent = row.error || '';
          error.hidden = !row.error;
          error.className = row.status === 'failed' ? 'small access-error' : 'small muted';
        }
        delay = active() ? 5000 : 30000;
      } catch (_) { /* Keep the saved list usable when the status endpoint is temporarily unavailable. */ }
    }
    window.setTimeout(poll, delay);
  };
  window.setTimeout(poll, active() ? 1500 : 30000);
});

// Avito client identifiers are opaque strings, unlike Ozon/Yandex numeric IDs.
document.querySelectorAll('[data-marketplace]').forEach((select) => {
  const form = select.closest('form');
  const update = () => {
    const avito = select.value === 'avito', wb = select.value === 'wildberries';
    form.querySelector('[data-account-identifier]').textContent = avito ? 'Client ID' : select.value === 'yandex' ? 'Business ID' : 'Client-Id';
    form.querySelector('[data-account-secret]').textContent = avito ? 'Client secret' : wb ? 'API-токен' : 'Api-Key';
    const field = form.querySelector('[data-account-id-field]');
    field.maxLength = avito ? 128 : 32;
    field.closest('label').hidden = wb;
    field.disabled = wb;
    if (avito) { field.removeAttribute('pattern'); field.removeAttribute('inputmode'); }
    else { field.pattern = '[0-9]+'; field.inputMode = 'numeric'; }
  };
  select.addEventListener('change', update);
  update();
});

document.addEventListener('change', event => {
  const select = event.target.closest('[data-page-size]');
  if (!select || !['10','20','50','100'].includes(select.value)) return;
  const url = new URL(location.href);
  for (const name of ['page','review_page','cursor','shipment_id','queued']) url.searchParams.delete(name);
  url.searchParams.set('page_size',select.value);
  document.cookie = 'pack_page_size=' + select.value + '; Path=/; SameSite=Lax; Max-Age=31536000' +
    (location.protocol === 'https:' ? '; Secure' : '');
  location.assign(url);
});
