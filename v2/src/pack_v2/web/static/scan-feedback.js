(() => {
  const preferenceKey = 'pack-v2:scan-success:' + document.body.dataset.downloadUser;

  function successEnabled() {
    try {
      return localStorage.getItem(preferenceKey) !== 'off';
    } catch (_) {
      return true;
    }
  }

  const toggle = document.querySelector('[data-scan-success-enabled]');
  if (toggle) {
    const notice = document.querySelector('[data-scan-success-notice]');
    const refresh = () => { toggle.checked = successEnabled(); };
    refresh();
    window.addEventListener('pageshow', refresh);
    window.addEventListener('storage', event => {
      if (event.key === preferenceKey || event.key === null) refresh();
    });
    toggle.addEventListener('change', () => {
      try {
        localStorage.setItem(preferenceKey, toggle.checked ? 'on' : 'off');
        notice.hidden = true;
      } catch (_) {
        refresh();
        notice.hidden = false;
      }
    });
    return;
  }

  const AudioContext = window.AudioContext || window.webkitAudioContext;
  if (!AudioContext) return;

  const script = new URL(document.currentScript.src);
  const clips = new Map();
  let context, resuming, current, sequence = 0;

  function load(name) {
    if (!clips.has(name)) {
      const url = new URL(name, script);
      url.search = script.search;
      const buffer = fetch(url)
        .then(response => {
          if (!response.ok) throw new Error('Scan sound unavailable');
          return response.arrayBuffer();
        })
        .then(data => context.decodeAudioData(data))
        .catch(() => {
          clips.delete(name);
          return null;
        });
      clips.set(name, buffer);
    }
    return clips.get(name);
  }

  function unlock(event) {
    if (!event.isTrusted) return;
    try {
      context ??= new AudioContext();
      if (context.state !== 'running' && !resuming) {
        resuming = context.resume().catch(() => {}).finally(() => { resuming = null; });
      }
      if (successEnabled()) load('scan-success.wav');
      load('scan-error.wav');
    } catch (_) { /* Scanner controls also work when the browser blocks audio. */ }
  }

  async function play(accepted) {
    if (accepted && !successEnabled()) return;
    const request = ++sequence;
    if (!context || document.hidden) return;
    try {
      const buffer = await load(accepted ? 'scan-success.wav' : 'scan-error.wav');
      if (!buffer || request !== sequence || context.state !== 'running' || document.hidden) return;
      if (accepted && !successEnabled()) return;
      const source = context.createBufferSource();
      source.buffer = buffer;
      source.connect(context.destination);
      source.onended = () => {
        source.disconnect();
        if (current === source) current = null;
      };
      current?.stop();
      source.start();
      current = source;
    } catch (_) { /* An audio failure does not change the scan result. */ }
  }

  document.addEventListener('keydown', unlock, true);
  document.addEventListener('pointerdown', unlock, {capture:true, passive:true});
  window.PackScanFeedback = {play};
})();
