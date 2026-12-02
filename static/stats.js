    function baseOptions() {
      return {
        responsive: true,
        maintainAspectRatio: false,
        plugins: { legend: { display: false } },
        scales: {
          x: { grid: { display: false } },
          y: { beginAtZero: true, ticks: { precision: 0 }, grid: { color: 'rgba(255,255,255,0.06)' } },
        },
      };
    }

    async function load() {
      let demoQ = '';
      try { if (localStorage.getItem('showDemo') === '1') demoQ = '?demo=1'; } catch (e) {}   // "Show demo orders"
      const res = await fetch('/api/stats' + demoQ);
      if (res.status === 401) { location.href = '/login'; return; }
      const d = await res.json();

      const week = d.delivered.reduce((a, b) => a + b, 0);
      const today = d.delivered[d.delivered.length - 1];
      document.getElementById('k-week').textContent = week;
      document.getElementById('k-today').textContent = today;
      document.getElementById('k-time').textContent = d.avg_minutes ?? '–';
      document.getElementById('k-ontime').textContent = d.on_time_pct !== null ? d.on_time_pct + '%' : '–';
      const yuan = n => '¥' + (Number.isInteger(n) ? n : n.toFixed(2));
      document.getElementById('k-rev-today').textContent = yuan(d.revenue_today ?? 0);
      // 🎫 Ticket packs: money in when sold, never part of the delivered-order revenue above
      document.getElementById('k-tickets').textContent = yuan(d.ticket_sales_today ?? 0);
      document.getElementById('k-tickets-week').textContent = `this week ${yuan(d.ticket_sales_week ?? 0)}`;
      document.getElementById('k-rev-week').textContent = yuan(d.revenue_week ?? 0);
      const collect = document.getElementById('k-collect');
      collect.textContent = yuan(d.to_collect ?? 0);
      collect.style.color = d.to_collect > 0 ? 'var(--warn)' : '';

      Chart.defaults.color = '#8a8f98';
      Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;

      new Chart(document.getElementById('chart-days'), {
        type: 'bar',
        data: {
          labels: d.days,
          datasets: [{ data: d.delivered, backgroundColor: '#2d6cdf', borderRadius: 6, maxBarThickness: 34 }],
        },
        options: baseOptions(),
      });

      const busiest = Math.max(...d.by_hour);
      new Chart(document.getElementById('chart-hours'), {
        type: 'bar',
        data: {
          labels: d.by_hour.map((_, h) => h + 'h'),
          datasets: [{
            data: d.by_hour,
            backgroundColor: d.by_hour.map(v => v === busiest && v > 0 ? '#f0a020' : '#1f9d55'),
            borderRadius: 4,
          }],
        },
        options: baseOptions(),
      });

      renderDrivers(d.drivers);
      renderProducts(d.top_products);
      renderLowStock(d.low_stock);
    }

    load();

    // Best sellers: what to always keep in stock
    // Tracked products at or below their alert threshold (available = stock - open orders)
    function renderLowStock(rows) {
      const box = document.getElementById('low-stock');
      box.textContent = '';
      if (!rows || !rows.length) { box.textContent = 'No low stock.'; return; }
      for (const p of rows) {
        const line = document.createElement('div');
        line.textContent = `${p.available <= 0 ? '🔴 Sold out · ' : '⚠️ '}${p.name}: ${p.available} available` +
          `${p.unit ? ' ' + p.unit : ''} (alert at ${p.low_at})`;
        box.append(line);
      }
    }

    function renderProducts(products) {
      const box = document.getElementById('product-stats');
      box.textContent = '';
      if (!products || !products.length) { box.textContent = 'No products sold yet.'; return; }
      const table = document.createElement('table');
      table.className = 'driver-table product-table';
      const head = table.createTHead().insertRow();
      for (const h of ['Product', 'Sold', 'Orders', 'Revenue']) {
        const th = document.createElement('th');
        th.textContent = h;
        head.append(th);
      }
      const body = table.createTBody();
      for (const p of products) {
        const row = body.insertRow();
        const name = row.insertCell();
        const label = document.createElement('div');
        label.textContent = p.name;
        const bar = document.createElement('div');
        bar.className = 'share-bar';
        bar.style.width = Math.max(4, p.share) + '%';     // share of everything sold
        name.append(label, bar);
        row.insertCell().textContent = p.qty + (p.unit ? ' ' + p.unit : '');
        row.insertCell().textContent = p.orders;
        row.insertCell().textContent = '¥' + p.revenue.toFixed(2);
      }
      box.append(table);
    }

    function renderDrivers(drivers) {
      const box = document.getElementById('driver-stats');
      if (!drivers || !drivers.length) { box.textContent = 'No deliveries yet.'; return; }
      const table = document.createElement('table');
      table.className = 'driver-table';
      const head = table.createTHead().insertRow();
      for (const h of ['Driver', 'Today', '7 days', 'Median time', 'On time', 'Late']) {
        const th = document.createElement('th');
        th.textContent = h;
        head.append(th);
      }
      const body = table.createTBody();
      for (const d of drivers) {
        const row = body.insertRow();
        for (const v of [d.name, d.today, d.week,
                         d.median_minutes == null ? '--' : d.median_minutes + ' min',
                         d.on_time_pct == null ? '--' : d.on_time_pct + '%', d.late]) {
          row.insertCell().textContent = v;
        }
        if (d.late) row.lastChild.className = 'bad';
      }
      box.append(table);
    }


// ETA brain: what the learned ETA model knows (owner only)
(async function loadEtaBrain() {
  try {
    const res = await fetch('/api/eta-model');
    if (!res.ok) return;
    const m = await res.json();
    if (!m.legs) return;
    document.getElementById('eta-brain').hidden = false;
    document.getElementById('k-eta-legs').textContent = m.legs;
    if (m.mae == null) {
      document.getElementById('k-eta-err').textContent = 'learning';
      document.getElementById('k-eta-sub').textContent = 'needs more deliveries';
      return;
    }
    document.getElementById('k-eta-err').textContent = '±' + m.mae + ' min';
    document.getElementById('k-eta-sub').textContent = m.active
      ? `in use · simple formula was ±${m.baseline_mae} min`
      : `not better than the simple formula (±${m.baseline_mae} min) yet`;
    document.getElementById('k-eta-slow').textContent = m.slowest.hours;
    document.getElementById('k-eta-slow-sub').textContent = m.slowest.min_per_km + ' min per km';
  } catch (e) {}
})();


// 💰 Profit and expenses (owner only: the markup is only there for the owner)
(function () {
  if (!document.getElementById('profit-box')) return;
  const yuan = n => '¥' + (Number.isInteger(n) ? n : Number(n).toFixed(2));
  const CATS = {fuel: 'Fuel', rent: 'Rent', salary: 'Salary', bottles: 'Bottles', other: 'Other'};
  let chart = null;
  async function loadProfit() {
    const d = await (await fetch('/api/profit')).json();
    if (!d.ok) return;
    for (const w of ['today', 'week', 'month']) {
      const c = d[w];
      document.getElementById(`k-profit-${w}`).textContent = yuan(c.profit);
      document.getElementById(`k-profit-${w}-s`).textContent =
        `revenue ${yuan(c.revenue)} · goods ${yuan(c.goods)} · expenses ${yuan(c.expenses)}`;
    }
    document.getElementById('k-margin').textContent = d.month.margin_pct === null ? '–' : d.month.margin_pct + '%';
    const unknown = d.month.unknown;
    const box = document.getElementById('cost-unknown');
    box.hidden = !unknown.length;
    box.textContent = unknown.length ? 'Cost unknown (not counted, margin not shown): ' +
      unknown.map(u => `${u.name} ×${u.qty}`).join(', ') + '. Add a cost price on the Products page.' : '';
    if (chart) chart.destroy();
    chart = new Chart(document.getElementById('chart-profit'), {
      type: 'line',
      data: {labels: d.days.map(x => x.day), datasets: [
        {label: 'Revenue', data: d.days.map(x => x.revenue), borderColor: '#3b82f6', tension: .25, pointRadius: 0},
        {label: 'Profit', data: d.days.map(x => x.profit), borderColor: '#22c55e', tension: .25, pointRadius: 0}]},
      options: {responsive: true, maintainAspectRatio: false, plugins: {legend: {display: true}}},
    });
  }
  async function loadExpenses() {
    const d = await (await fetch('/api/expenses')).json();
    if (!d.ok) return;
    document.getElementById('exp-total').textContent = yuan(d.total);
    const list = document.getElementById('exp-list');
    list.textContent = '';
    if (!d.expenses.length) { list.textContent = 'No expenses this month.'; return; }
    for (const e of d.expenses) {
      const row = document.createElement('div');
      row.className = 'stock-line';
      row.textContent = `${e.day.slice(5)} · ${CATS[e.category] || e.category} · ${yuan(e.amount)}${e.note ? ' · ' + e.note : ''} `;
      const del = document.createElement('button');
      del.type = 'button';
      del.className = 'btn';
      del.style.cssText = 'width:auto; padding:2px 10px; margin-left:6px';
      del.textContent = 'Delete';
      del.onclick = async () => {
        if (!await ui.confirm(`Delete ${CATS[e.category]} ${yuan(e.amount)} (${e.day})?`, {ok: 'Delete', danger: true})) return;
        await fetch(`/api/expenses/${e.id}`, {method: 'DELETE'});
        loadExpenses(); loadProfit();
      };
      row.append(del);
      list.append(row);
    }
  }
  // ➕ Add expense: category, amount, date (today by default) and note in one dialog
  const expDlg = document.getElementById('exp-dlg');
  const expForm = document.getElementById('exp-form');
  const catSel = document.getElementById('exp-category');
  for (const [k, label] of Object.entries(CATS)) catSel.append(new Option(label, k));
  const todayIso = () => {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  };
  document.getElementById('exp-add').onclick = () => {
    expForm.reset();
    expForm.querySelectorAll('.field-err').forEach(el => el.remove());
    expForm.querySelectorAll('.invalid').forEach(el => el.classList.remove('invalid'));
    document.getElementById('exp-day').value = todayIso();
    expDlg.showModal();
    document.getElementById('exp-amount').focus();
  };
  document.getElementById('exp-cancel').onclick = () => expDlg.close();
  expDlg.addEventListener('click', e => { if (e.target === expDlg) expDlg.close(); });
  expForm.addEventListener('submit', async e => {
    e.preventDefault();
    const save = document.getElementById('exp-save');
    save.disabled = true;
    try {
      const res = await fetch('/api/expenses', {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({category: catSel.value, amount: document.getElementById('exp-amount').value.trim(),
                              day: document.getElementById('exp-day').value,
                              note: document.getElementById('exp-note').value.trim()})});
      const d = await res.json().catch(() => ({}));
      if (!res.ok) {
        const input = d.field && document.getElementById('exp-' + d.field);
        if (!(input && fieldError(input, d.error))) ui.toast(d.error || 'Could not save', 'error');
        return;
      }
      expDlg.close();
      ui.toast('Saved', 'ok');
      loadExpenses(); loadProfit();
    } catch (err) {
      ui.toast('Network problem, try again', 'error');
    } finally {
      save.disabled = false;
    }
  });
  loadProfit(); loadExpenses();
})();
