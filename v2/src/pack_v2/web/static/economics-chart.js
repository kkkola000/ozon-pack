(() => {
  const chart = document.querySelector('[data-economics-chart]');
  if (!chart) return;

  const root = chart.closest('[data-economics]');
  const reports = JSON.parse(chart.dataset.economicsChart);
  const current = Number(root.dataset.month) - 1;
  const plot = chart.querySelector('[data-chart-plot]');
  const details = chart.querySelector('[data-chart-details]');
  const buttons = [...chart.querySelectorAll('.economics-months button')];
  const currency = new Intl.NumberFormat('ru-RU', {style: 'currency', currency: 'RUB', minimumFractionDigits: 0});
  const scale = new Intl.NumberFormat('ru-RU', {notation: 'compact', maximumSignificantDigits: 3});
  const palette = ['#336cc7', '#229981', '#e6ae46', '#8367bf', '#549ebc', '#a97150', '#697d92'];
  const series = new Map();
  let months;
  let selected;

  // IDs are local to a monthly report. Use its resolved labels across the year.
  function prepare(report) {
    if (!report) return null;
    const amounts = new Map();
    for (const [name, amount] of report.rows) {
      amounts.set(name, (amounts.get(name) ?? 0) + amount);
      if (!series.has(name)) {
        const index = series.size;
        const color = palette[index] ?? `hsl(${(index * 137.5) % 360} 45% 48%)`;
        series.set(name, {index, color});
      }
    }
    const bars = [...amounts].map(([name, amount]) => ({name, amount, ...series.get(name)}));
    bars.sort((a, b) => a.index - b.index);
    if (!bars.length && report.income) {
      bars.push({name: 'Доходы по формуле', amount: report.income, color: 'var(--neutral)'});
    }
    let positive = 0, negative = 0;
    for (const bar of bars) {
      bar.start = bar.amount >= 0 ? positive : negative;
      bar.end = bar.start + bar.amount;
      if (bar.amount >= 0) positive = bar.end;
      else negative = bar.end;
    }
    return {bars, positive, negative, income: report.income, expense: report.expense};
  }

  function svg(tag, attributes, text) {
    const element = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
    if (text) element.textContent = text;
    plot.append(element);
  }

  function draw() {
    const {width, height} = plot.getBoundingClientRect();
    if (!width || !height) return;
    const data = months.filter(Boolean);
    const low = Math.min(0, ...data.map(m => Math.min(m.negative, m.expense)));
    const high = Math.max(0, ...data.map(m => Math.max(m.positive, m.expense)));
    // Choose readable ticks in kopecks, including zero even for negative formulas.
    const target = Math.max(1, (high - low || 100) / 4);
    const power = 10 ** Math.floor(Math.log10(target));
    const step = [1, 2, 2.5, 5, 10].map(n => Math.ceil(n * power)).find(n => n >= target);
    const min = Math.floor(low / step) * step;
    const max = high === low ? 100 : Math.ceil(high / step) * step;
    const y = value => 6 + (height - 12) * (max - value) / (max - min);
    const slot = width / 12;
    const barWidth = Math.min(52, slot * 0.56);
    plot.replaceChildren();
    for (let value = min; value <= max; value += step) {
      svg('line', {x1: 0, x2: width, y1: y(value), y2: y(value), class: value ? 'guide' : 'baseline'});
      svg('text', {x: -8, y: y(value), dy: '0.35em', 'text-anchor': 'end'}, scale.format(value / 100));
    }

    const points = [];
    let path = '';
    months.forEach((month, index) => {
      if (!month) return;
      const x = slot * (index + 0.5);
      for (const {start, end, color} of month.bars) {
        if (start === end) continue;
        svg('rect', {x: x - barWidth / 2, y: y(Math.max(start, end)), width: barWidth,
          height: Math.abs(y(start) - y(end)), fill: color, rx: Math.min(3, slot / 18)});
      }
      const cy = y(month.expense);
      path += `${months[index - 1] ? 'L' : 'M'}${x} ${cy}`;
      points.push({cx: x, cy, r: 3.6});
    });
    svg('path', {d: path, class: 'expenses'});
    for (const point of points) svg('circle', point);
  }

  function select(index) {
    if (selected === index) return;
    selected = index;
    buttons.forEach((button, i) => button.setAttribute('aria-pressed', String(index === i)));
    const heading = document.createElement('strong');
    heading.textContent = buttons[index].getAttribute('aria-label');
    details.replaceChildren(heading);
    details.scrollTop = 0;
    const month = months[index];
    if (!month) {
      details.append('Нет данных');
      return;
    }
    function item(name, amount, color) {
      const row = document.createElement('span');
      const label = document.createElement('span');
      const value = document.createElement('b');
      label.textContent = name;
      value.textContent = currency.format(amount / 100);
      if (color) {
        const mark = document.createElement('i');
        if (color === 'line') mark.className = 'chart-line';
        else mark.style.backgroundColor = color;
        row.append(mark);
      }
      row.append(label, value);
      details.append(row);
    }
    for (const bar of month.bars) item(bar.name, bar.amount, bar.color);
    if (month.income !== month.positive + month.negative) item('Доходы по формуле', month.income);
    else if (month.bars.length > 1) item('Всего доходов', month.income);
    item('Расходы', month.expense, 'line');
  }

  function refresh() {
    series.clear();
    months = reports.map(prepare);
    const empty = !months.some(Boolean);
    chart.hidden = false;
    chart.querySelector('[data-chart-empty]').hidden = !empty;
    chart.querySelector('[data-chart-body]').hidden = empty;
    chart.querySelector('[data-chart-key]').hidden = empty;
    if (empty) return;
    selected = null;
    select(months[current] ? current : months.findLastIndex(Boolean));
    draw();
  }

  buttons.forEach((button, index) => {
    button.addEventListener('click', () => select(index));
    button.addEventListener('focus', () => select(index));
    button.addEventListener('pointerenter', event => {
      if (event.pointerType === 'mouse') select(index);
    });
    button.addEventListener('keydown', event => {
      if (event.key === 'ArrowRight') buttons[index + 1]?.focus();
      if (event.key === 'ArrowLeft') buttons[index - 1]?.focus();
    });
  });

  root.addEventListener('economics:saved', ({detail}) => {
    const rows = detail.rows.filter(row => row.type !== 'custom');
    const formula = detail.blocks.some(block => block.kind !== 'custom' && block.formula);
    reports[current] = rows.length || formula ? {
      rows: rows.filter(row => row.type === 'income').map(row => [row.display_name, row.amount]),
      income: detail.income, expense: detail.expense,
    } : null;
    refresh();
  });
  refresh();
  new ResizeObserver(draw).observe(plot);
})();
