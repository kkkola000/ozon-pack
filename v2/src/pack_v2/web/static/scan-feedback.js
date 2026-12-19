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
  }

  const AudioContext = window.AudioContext || window.webkitAudioContext;


  const script = new URL(document.currentScript.src);
  const clips = new Map();
  let context, current, player, sequence = 0;
  const status = document.querySelector('[data-scan-audio-status]');

  function clipUrl(name) {
    const url = new URL(name, script);
    url.search = script.search;
    return url;
  }

  // Local fallback for a missing file or a browser that cannot decode WAV.
  function fallback(accepted) {
    const rate = context.sampleRate;
    const buffer = context.createBuffer(1, Math.round(rate * (accepted ? .241 : .308)), rate);
    const samples = buffer.getChannelData(0);
    const period = accepted ? .137 : .17;
    const length = buffer.duration - period;
    for (let i = 0; i < samples.length; i++) {
      const t = i / rate % period;
      if (t >= length) continue;
      const phase = 2 * Math.PI * t * (accepted ? (i / rate < period ? 440 : 880) : 170);
      const envelope = Math.min(1, t * 250, (length - t) * 150);
      samples[i] = .35 * envelope * (accepted ? Math.sin(phase) :
        Math.tanh(4 * Math.sin(phase + 2 * Math.sin(phase * 2.3))));
    }
    return buffer;
  }

  function load(name) {
    if (!clips.has(name)) {
      const buffer = fetch(clipUrl(name))
        .then(response => {
          if (!response.ok) throw new Error('Scan sound unavailable');
          return response.arrayBuffer();
        })
        .then(data => context.decodeAudioData(data))
        .catch(() => {
          setTimeout(() => clips.delete(name), 30000);
          return null;
        });
      clips.set(name, buffer);
    }
    return clips.get(name);
  }

  function activate() {
    if (!AudioContext) return null;
    try {
      if (!context || context.state === 'closed') context = new AudioContext();
      // Retry on each gesture. A previous resume() may still be waiting for permission.
      if (context.state !== 'running') return context.resume().catch(() => {});
    } catch (_) { return null; }
    return null;
  }

  function unlock(event) {
    if (!event.isTrusted) return;
    activate();
    if (!context) return;
    if (successEnabled()) load('scan-success.wav');
    load('scan-error.wav');
  }

  async function play(accepted, preview = false) {
    if (accepted && !preview && !successEnabled()) return;
    const request = ++sequence;
    const name = accepted ? 'scan-success.wav' : 'scan-error.wav';
    const stale = () => request !== sequence || document.hidden || (accepted && !preview && !successEnabled());
    if (stale()) return;
    if (status) status.hidden = true;
    player?.pause();
    try {
      const resume = activate();
      if (context && context.state !== 'closed') {
        const clip = load(name);
        if (resume) await Promise.race([resume, new Promise(resolve => setTimeout(resolve, 800))]);
        if (stale()) return;
        if (context.state === 'running') {
          const buffer = await Promise.race([clip, new Promise(resolve => setTimeout(resolve, 700))]);
          if (stale()) return;
          const source = context.createBufferSource();
          source.buffer = buffer || fallback(accepted);
          source.connect(context.destination);
          source.onended = () => {
            source.disconnect();
            if (current === source) current = null;
          };
          current?.stop();
          source.start();
          current = source;
          return;
        }
      }
    } catch (_) { /* Try the browser's media player below. */ }
    if (stale()) return;
    try {
      player = new Audio(clipUrl(name).href);
      await player.play();
    } catch (_) {
      if (!stale() && status) status.hidden = false;
    }
  }

  document.querySelectorAll('[data-scan-audio-test]').forEach(button => {
    button.addEventListener('click', () => play(button.dataset.scanAudioTest === 'success', true));
  });
  for (const event of ['keydown', 'pointerdown', 'click', 'touchend', 'input']) {
    document.addEventListener(event, unlock, {capture:true, passive:true});
  }
  window.PackScanFeedback = {play};
})();
