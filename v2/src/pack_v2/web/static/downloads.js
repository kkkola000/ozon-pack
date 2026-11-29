/* Directory handles stay on this browser/computer, isolated by authenticated user. */
(() => {
  const user = document.querySelector('[data-download-user]')?.dataset.downloadUser;
  if (!user) return;
  const key = 'directory:' + user;
  function database() {
    return new Promise((resolve, reject) => {
      const request = indexedDB.open('pack-v2-downloads',1);
      request.onupgradeneeded = () => request.result.createObjectStore('settings');
      request.onsuccess = () => resolve(request.result); request.onerror = () => reject(request.error);
    });
  }
  async function stored(value, write = false) {
    const db = await database();
    try {
      return await new Promise((resolve,reject) => {
        const tx = db.transaction('settings',write ? 'readwrite' : 'readonly'), store = tx.objectStore('settings');
        const request = write ? value ? store.put(value,key) : store.delete(key) : store.get(key);
        tx.oncomplete = () => resolve(write ? value : request.result); tx.onerror = () => reject(tx.error); tx.onabort = () => reject(tx.error);
      });
    } finally { db.close(); }
  }
  const available = () => window.isSecureContext && typeof window.showDirectoryPicker === 'function';
  window.PackDownloads = {
    async save(blob, filename) {
      if (!available()) return false;
      try {
        const directory = await stored();
        if (!directory || await directory.queryPermission({mode:'readwrite'}) !== 'granted') return false;
        const file = await directory.getFileHandle(filename,{create:true});
        const stream = await file.createWritable();
        try { await stream.write(blob); await stream.close(); }
        catch (error) { await stream.abort().catch(() => {}); throw error; }
        return true;
      } catch (_) { return false; } // No automatic permission prompts; browser download remains available.
    }
  };
  const chooser = document.querySelector('[data-download-choose]'); if (!chooser) return;
  const name = document.querySelector('[data-download-folder]'), note = document.querySelector('[data-download-note]');
  async function show() {
    try { const directory = await stored(); name.value = directory?.name || 'Загрузки браузера'; }
    catch (_) { name.value = 'Загрузки браузера'; }
    chooser.disabled = !available();
    note.textContent = available() ? 'Папка сохраняется только на этом компьютере для вашего пользователя.' : 'Выбор папки доступен в Chrome / Edge через HTTPS. Сейчас используются загрузки браузера.';
  }
  chooser.addEventListener('click', async () => {
    try {
      const directory = await window.showDirectoryPicker({mode:'readwrite',id:'pack-stickers'});
      await stored(directory,true); await show();
    } catch (error) { if (error.name !== 'AbortError') note.textContent = 'Не удалось сохранить доступ к папке. Используются загрузки браузера.'; }
  });
  document.querySelector('[data-download-reset]').addEventListener('click', async () => { try { await stored(null,true); await show(); } catch (_) { note.textContent = 'Не удалось сбросить папку'; } });
  show();
})();
