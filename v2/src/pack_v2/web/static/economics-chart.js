(() => {
  const chart = document.querySelector('[data-economics-chart]');
  if (!chart) return;

  const root = chart.closest('[data-economics]');
  const months = JSON.parse(chart.dataset.economicsChart);
  const current = Number(root.dataset.month) - 1;
  const plot = chart.querySelector('[data-chart-plot]');
  const details = chart.querySelector('[data-chart-details]');
  const buttons = [...chart.querySelectorAll('.economics-months button')];
  const fold = chart.querySelector('[data-fold-chart]');
  const body = chart.querySelector('[data-chart-body]');
  const currency = new Intl.NumberFormat('ru-RU', {style: 'currency', currency: 'RUB'});
  const scale = new Intl.NumberFormat('ru-RU', {notation: 'compact', maximumSignificantDigits: 3});
  let selected;
  let folded = false;

  function svg(tag, attributes, text) {
    const element = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
    if (text) element.textContent = text;
    plot.append(element);
  }

  function draw() {
    const {width, height} = plot.getBoundingClientRect();
    if (!width || !height) return;
    const values = months.filter(Boolean).flatMap(m => [m.income, m.expense, m.net]);
    const low = Math.min(0, ...values);
    const high = Math.max(0, ...values);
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

    const x = index => slot * (index + 0.5);
    const paths = {expense: '', net: ''};
    months.forEach((month, index) => {
      if (!month) return;
      svg('rect', {
        x: x(index) - barWidth / 2, width: barWidth, rx: Math.min(5, slot / 12),
        y: y(Math.max(0, month.income)), height: Math.abs(y(0) - y(month.income)),
        'data-index': index, class: index === selected ? 'active' : '',
      });
      const command = months[index - 1] ? 'L' : 'M';
      for (const key of Object.keys(paths)) paths[key] += `${command}${x(index)} ${y(month[key])}`;
    });
    svg('path', {d: paths.expense, class: 'expense'});
    svg('path', {d: paths.net, class: 'net-line'});
    const r = slot > 32 ? 4 : 2.9;
    months.forEach((month, index) => {
      if (!month) return;
      const cx = x(index), cy = y(month.net), d = r + 1;
      svg('circle', {cx, cy: y(month.expense), r});
      svg('polygon', {points: [cx, cy - d, cx + d, cy, cx, cy + d, cx - d, cy].join(' ')});
    });
  }

  function select(index) {
    if (selected === index) return;
    selected = index;
    buttons.forEach((button, i) => button.setAttribute('aria-pressed', String(index === i)));
    plot.querySelectorAll('rect').forEach(bar => bar.classList.toggle('active', Number(bar.dataset.index) === index));
    details.querySelector('[data-chart-month]').textContent = buttons[index].getAttribute('aria-label');
    const month = months[index];
    for (const key of ['income', 'expense', 'net']) {
      const value = details.querySelector(`[data-chart-${key}]`);
      value.textContent = month ? currency.format(month[key] / 100) : '—';
    }
    details.querySelector('[data-chart-net]').classList.toggle('loss', month?.net < 0);
    details.querySelector('[data-chart-missing]').hidden = Boolean(month);
  }

  function refresh() {
    const empty = !months.some(Boolean);
    chart.hidden = false;
    chart.querySelector('[data-chart-empty]').hidden = !empty;
    fold.hidden = empty;
    fold.setAttribute('aria-expanded', String(!folded));
    fold.setAttribute('aria-label', folded ? 'Развернуть график' : 'Свернуть график');
    body.hidden = empty || folded;
    if (empty) return;
    selected = null;
    select(months[current] ? current : months.findLastIndex(Boolean));
    draw();
  }

  fold.addEventListener('click', () => {
    folded = !folded;
    refresh();
  });
  buttons.forEach((button, index) => {
    button.addEventListener('click', () => select(index));
    button.addEventListener('focus', () => select(index));
    button.addEventListener('pointermove', event => {
      if (event.pointerType === 'mouse') select(index);
    });
    button.addEventListener('keydown', event => {
      if (event.key === 'ArrowRight') buttons[index + 1]?.focus();
      if (event.key === 'ArrowLeft') buttons[index - 1]?.focus();
    });
  });

  root.addEventListener('economics:saved', ({detail}) => {
    const hasRows = detail.rows.some(row => row.type !== 'custom');
    const formula = detail.blocks.some(block => block.kind !== 'custom' && block.formula);
    const {income, expense, net} = detail;
    months[current] = hasRows || formula ? {income, expense, net} : null;
    refresh();
  });
  refresh();
  new ResizeObserver(draw).observe(plot);
})();
