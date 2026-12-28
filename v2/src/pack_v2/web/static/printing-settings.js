(() => {
  const root = document.querySelector('[data-printing-settings]'); if (!root) return;
  const api = window.PackPrinting, body = root.querySelector('[data-printer-rows]');
  let setup = JSON.parse(root.dataset.setup), rows = structuredClone(setup.profiles), names = [], busy = false;
  root.querySelector('[data-qz-create]')?.addEventListener('click', async event => {
    if (!window.confirm('Заменить сертификат и закрытый ключ QZ Tray для всех рабочих мест? Для печати потребуется установить новый сертификат.')) return;
    const button = event.currentTarget, result = root.querySelector('[data-qz-created]');
    button.disabled = true;
    result.hidden = true;
    try {
      await api.json('/qz/certificate/regenerate', {});
      result.className = 'notice success';
      result.textContent = 'Сертификат создан. Скачайте override.crt, установите его на каждом рабочем месте, перезапустите QZ Tray и обновите страницу панели.';
    } catch (error) {
      result.className = 'notice error';
      result.textContent = error.message || 'Не удалось создать сертификат';
    } finally {
      button.disabled = false;
      result.hidden = false;
    }
  });
  root.querySelector('[data-qz-import]')?.addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.currentTarget, button = form.querySelector('button');
    const result = root.querySelector('[data-qz-result]');
    button.disabled = true;
    result.hidden = true;
    try {
      const response = await fetch(form.action, {
        method: 'POST', body: new FormData(form),
        headers: {'X-CSRF-Token': document.querySelector('meta[name=csrf-token]').content}
      });
      if (response.status === 413) throw new Error("Слишком большие файлы. Лимит запроса — 16 КБ.");
      const data = await response.json();
      if (!response.ok || !data.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '');
      form.reset();
      result.className = 'notice success';
      result.textContent = 'Сертификат и ключ заменены. Перезагрузите открытые страницы панели на всех рабочих местах.';
    } catch (error) {
      result.className = 'notice error';
      result.textContent = error.message || 'Не удалось загрузить сертификат и ключ';
    } finally {
      button.disabled = false;
      result.hidden = false;
    }
  });
  const sizes = {'58x40':'58×40 мм','75x120':'75×120 мм','100x150':'100×150 мм',a4:'A4',custom:'Свой размер…'};
  const titles = {'ozon:label':'Ozon: стикеры','yandex:label':'Яндекс Маркет: ярлыки','avito:label':'Авито: этикетки','wildberries:label':'Wildberries eDBS: стикеры панели','marking:duplicate':'Дубликаты «Честный знак»','pack:sheet':'Лист заказов А4','returns:sheet':'Лист возвратов А4','returns:act':'Акт возврата А4'};
  const papers = {'58x40':[58,40],'75x120':[75,120],'100x150':[100,150],a4:[210,297]};
  const make = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = text; return n; };
  const report = (text, state='') => { const n = root.querySelector('[data-print-settings-notice]'); n.hidden = !text; n.textContent = text; n.className = `notice ${state}`; };
  function select(values, value, change, label) {
    const n = make('select'); n.setAttribute('aria-label',label);
    for (const [key,title] of values) { const option = make('option','',title); option.value = key; n.append(option); }
    n.value = value; n.addEventListener('change', () => change(n.value)); return n;
  }
  function number(row, key, title, low, high) {
    const label = make('label','small',title), input = make('input');
    Object.assign(input,{type:'number',min:String(low),max:String(high),step:'0.1',value:row[key],required:true});
    input.setAttribute('aria-label',title); input.addEventListener('input', () => { row[key] = Number(input.value); }); label.append(input); return label;
  }
  function render() {
    body.replaceChildren(); const labelNumbers = {};
    rows.forEach((row, index) => {
      const line = make('tr'), doc = make('td');
      doc.append(make('b','',titles[row.kind] || row.kind));
      const isA4 = ['pack:sheet','returns:sheet','returns:act'].includes(row.kind);
      if (row.kind === 'marking:duplicate') doc.append(make('div','muted small','Один общий принтер для всех площадок.'));
      const paper = make('td'); paper.append(select(Object.entries(isA4 ? {a4:'A4'} : sizes),row.size,value => {
        row.size = value; if (papers[value]) [row.width,row.height] = papers[value]; render();
      }, 'Бумага для печати'));
      if (row.size === 'custom') { const custom = make('div','printing-custom'); custom.append(number(row,'width','Ширина, мм',30,500),number(row,'height','Высота, мм',30,500)); paper.append(custom); }
      const printer = make('td');
      printer.append(select(printerOptions(row),row.printer,value => { row.printer = value; },'Принтер'));
      const orientation = make('td'); orientation.append(select([['','Как в файле'],['portrait','Вертикальная'],['landscape','Горизонтальная']],row.orientation,value => { row.orientation = value; },'Ориентация'));
      const actions = make('td'), buttons = make('div','printing-actions');
      const test = make('button','btn small','Пробная печать'); test.type = 'button'; test.disabled = busy;
      test.prepend(window.PackUI.icon('print'));
      test.addEventListener('click',async () => { if (busy) return; test.disabled = true; await api.test(row,report); test.disabled = false; }); buttons.append(test);
      const calibration = make('details','printing-calibration'), calibrationButton = make('summary','btn small icon-only');
      calibrationButton.setAttribute('aria-label','Подгонка'); calibrationButton.title = 'Подгонка';
      calibrationButton.prepend(window.PackUI.icon('settings')); calibration.append(calibrationButton);
      const fields = make('div','printing-calibration-fields'); if (!isA4) fields.append(number(row,'gap','Зазор, мм',0,20)); fields.append(number(row,'x','Сдвиг X, мм',-30,30),number(row,'y','Сдвиг Y, мм',-30,30)); calibration.append(fields);
      if (row.kind.endsWith(':label')) {
        labelNumbers[row.kind] = (labelNumbers[row.kind] || 0) + 1;
        if (labelNumbers[row.kind] > 1) { const remove = make('button','btn small','Убрать размер'); remove.type = 'button'; remove.addEventListener('click',() => { rows.splice(index,1); render(); }); buttons.append(remove); }
      }
      actions.append(buttons,calibration); line.append(doc,paper,printer,orientation,actions); body.append(line);
      if (row.kind.endsWith(':label') && rows[index + 1]?.kind !== row.kind && labelNumbers[row.kind] < 4) {
        const add = make('button','btn small printing-add-size','+ ещё размер'); add.type = 'button';
        add.addEventListener('click',() => { const used = new Set(rows.filter(r => r.kind === row.kind).map(r => r.size)); const size = Object.keys(papers).find(s => !used.has(s)) || 'custom'; rows.splice(index + 1,0,{...row,size,width:(papers[size] || [60,40])[0],height:(papers[size] || [60,40])[1]}); render(); });
        doc.append(add);
      }
    });
  }
  function printerOptions(row) {
    const options = [['','Через браузер'], ...names.map(name => [name,name])];
    if (row.printer && !names.includes(row.printer)) {
      options.push([row.printer, row.printer + ' — не проверен на этом компьютере']);
    }
    return options;
  }
  const check = root.querySelector('[data-qz-check]');
  const status = root.querySelector('[data-qz-status]');
  async function discover() {
    if (check.disabled) return;
    check.disabled = true;
    status.className = 'small muted';
    status.textContent = 'Проверяем QZ Tray…';
    try {
      names = await api.printers();
      // Discovery may finish after editing starts. Keep all fields and their focus.
      body.querySelectorAll('select[aria-label="Принтер"]').forEach((field, i) => {
        field.replaceChildren(...printerOptions(rows[i]).map(([key,label]) => new Option(label,key)));
        field.value = rows[i].printer;
      });
      status.textContent = names.length ? `QZ Tray подключён · принтеров: ${names.length}`
        : 'QZ Tray подключён, но не вернул ни одного принтера';
      status.className = names.length ? 'small access-ok' : 'small access-warning';
    } catch (error) {
      status.textContent = error.message || 'QZ Tray недоступен';
      status.className = 'small access-warning';
    } finally { check.disabled = false; }
  }
  check.addEventListener('click', discover);
  root.querySelector('[data-print-save]').addEventListener('click', async event => {
    if (busy || ![...root.querySelectorAll('input[type=number]')].every(n => n.reportValidity())) return;
    const button = event.currentTarget; busy = true; button.disabled = true; button.textContent = 'Сохраняем…';
    try { setup = await api.json('/settings',{revision:setup.revision,product_barcodes:root.querySelector('[data-print-product]').checked,marking_duplicates:root.querySelector('[data-print-marking]').checked,profiles:rows,automatic_printing:root.querySelector('[data-print-auto]').checked,ozon_size:root.querySelector('[data-ozon-size]').value,yandex_format:root.querySelector('[data-yandex-format]').value}); rows = structuredClone(setup.profiles); report('Настройки сохранены'); }
    catch (error) { report(error.message || 'Не удалось сохранить настройки','error'); }
    finally { busy = false; button.disabled = false; window.PackUI.button(button, 'Сохранить', 'check'); render(); }
  });
  render();
  discover();
})();
