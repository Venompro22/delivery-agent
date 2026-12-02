// Regular customers who went quiet: one tap copies a casual WeChat reminder to bring them back.
// The dashboard card and the Stats page; the list and the message come from /api/customers/quiet.
(async function () {
  const box = document.getElementById('quiet');
  if (!box) return;
  const esc = t => String(t).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  let d = {};
  try { d = await (await fetch('/api/customers/quiet')).json(); } catch (e) {}
  if (!d.ok || !d.customers.length) {
    box.innerHTML = '<div class="q-empty">Everyone is ordering as usual.</div>';
    return;
  }
  box.innerHTML = d.customers.map((c, i) => `
    <div class="q-row">
      <div><b>${esc(c.name)}</b>
        <div class="q-sub">usually every ${c.every_days} days · last order ${c.since_days} days ago</div></div>
      <button type="button" data-i="${i}">Copy reminder</button>
    </div>`).join('');
  box.onclick = e => {
    const b = e.target.closest('button[data-i]');
    if (b) ui.copy(d.customers[+b.dataset.i].message, {done: 'Copied', title: 'Copy reminder'});
  };
})();
