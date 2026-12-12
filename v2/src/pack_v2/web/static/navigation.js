(() => {
  const badges = [...document.querySelectorAll('[data-nav-count]')];
  if (!badges.length) return;
  const descriptions = {
    pack: 'К сборке в панели',
    orders_awaiting_assembly: 'Ожидают сборки',
    orders_awaiting_dispatch: 'Ожидают отгрузки',
    returns: 'Возвраты к выдаче'
  };
  let timer, request, running = false, dirty = false, active = true, stopped = false;
  function schedule(delay) {
    clearTimeout(timer);
    if (active && !stopped && !document.hidden) timer = setTimeout(load, delay);
  }
  function refresh() {
    if (running) { dirty = true; return; }
    schedule(150);
  }
  async function load() {
    if (running || !active || stopped || document.hidden) return;
    running = true;
    request = new AbortController();
    const timeout = setTimeout(() => request.abort(), 5000);
    try {
      const response = await fetch('/api/v2/navigation/counts', {
        credentials: 'same-origin', cache: 'no-store', headers: {Accept: 'application/json'}, signal: request.signal
      });
      if ([401, 403].includes(response.status)) {
        stopped = true;
        badges.forEach(badge => { badge.hidden = true; });
        return;
      }
      if (!response.ok) throw new Error('Counts unavailable');
      const counts = await response.json();
      if (!counts || typeof counts !== 'object' || Array.isArray(counts) ||
          badges.some(badge => Object.hasOwn(counts, badge.dataset.navCount) &&
            (!Number.isSafeInteger(counts[badge.dataset.navCount]) || counts[badge.dataset.navCount] < 0)))
        throw new Error('Invalid counts');
      if (!active || document.hidden) return;
      for (const badge of badges) {
        const section = badge.dataset.navCount;
        badge.hidden = !Object.hasOwn(counts, section);
        if (badge.hidden) continue;
        const value = String(counts[section]);
        const number = badge.querySelector('.nav-count-value');
        if (number.textContent !== value) number.textContent = value;
        badge.title = descriptions[section] + ': ' + value;
        badge.setAttribute('aria-label', badge.title);
      }
    } catch (_) {
      // A temporary failure keeps the last confirmed numbers and never affects scanning.
    } finally {
      clearTimeout(timeout);
      running = false;
      request = null;
      schedule(dirty ? 150 : 15000);
      dirty = false;
    }
  }
  window.PackNavigation = Object.freeze({refresh});
  document.addEventListener('assembly-board-change', refresh, true);
  document.addEventListener('return-act-updated', refresh);
  window.addEventListener('focus', refresh);
  document.addEventListener('visibilitychange', () => {
    clearTimeout(timer);
    if (document.hidden) request?.abort(); else refresh();
  });
  window.addEventListener('pagehide', () => { active = false; clearTimeout(timer); request?.abort(); });
  window.addEventListener('pageshow', () => { if (!active) { active = true; refresh(); } });
  load();
})();
