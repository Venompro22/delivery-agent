// Inside pages: 3D tilt on stat cards, and numbers that count up when they change.
(function () {
  const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  // The card under the pointer leans toward it, like a real object (theme.css reads --rx / --ry / --lift).
  // Desktop mouse only; never on cards with a map (clicks must land) or inside dialogs.
  if (!reduce && window.matchMedia('(hover: hover) and (pointer: fine)').matches) {
    const SEL = '.order, .stat, .kpi, .count, .chart-box, .card, .me-card, .me-order';
    const MAX = 5;                                   // degrees, for a ~300px card; wide cards lean less
    let card = null;
    const reset = c => ['--rx', '--ry'].forEach(v => c.style.removeProperty(v));
    document.addEventListener('pointermove', e => {
      const c = e.target.closest ? e.target.closest(SEL) : null;
      if (card && card !== c) reset(card);
      card = c && !c.matches('.box-3d') && !c.querySelector('.leaflet-container, .box-3d') && !c.closest('dialog') ? c : null;
      if (!card) return;
      const r = card.getBoundingClientRect();
      const max = MAX * Math.min(1, 300 / r.width);
      const x = (e.clientX - r.left) / r.width - 0.5, y = (e.clientY - r.top) / r.height - 0.5;
      card.style.setProperty('--ry', (x * max).toFixed(2) + 'deg');
      card.style.setProperty('--rx', (-y * max).toFixed(2) + 'deg');
    }, { passive: true });
    document.addEventListener('pointerleave', () => { if (card) reset(card); card = null; });
  }
  if (reduce) return;

  // Numbers count up from the old value to the new one (0 → 128) instead of jumping
  function countTo(el, from, to) {
    const start = performance.now(), dur = 700;
    el.dataset.counting = '1';
    function step(now) {
      const p = Math.min(1, (now - start) / dur), eased = 1 - Math.pow(1 - p, 3);
      el.textContent = Math.round(from + (to - from) * eased);
      if (p < 1) requestAnimationFrame(step); else delete el.dataset.counting;
    }
    requestAnimationFrame(step);
  }
  document.querySelectorAll('.num, .n').forEach(el => {
    let last = parseInt(el.textContent, 10) || 0;
    new MutationObserver(() => {
      if (el.dataset.counting) return;               // our own animation, not new data
      const txt = el.textContent.trim();
      if (!/^\d+$/.test(txt)) return;               // "92%", "--": leave as is
      const to = parseInt(txt, 10);
      if (to !== last) { countTo(el, last, to); last = to; }
    }).observe(el, { childList: true, characterData: true, subtree: true });
  });
})();

// Dashboard: a button to slide the floating panel away and see the whole map
(function () {
  const side = document.getElementById('sidebar');
  if (!side || !document.getElementById('map')) return;
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'panel-toggle';
  btn.setAttribute('aria-label', 'Hide or show the panel');
  btn.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m15 18-6-6 6-6"/></svg>';
  btn.onclick = () => document.body.classList.toggle('panel-hidden');
  document.body.appendChild(btn);
})();

// "Show demo orders" toggle (owner pages): remembered per browser, the page reloads with it
document.querySelectorAll('[data-demo-toggle]').forEach(box => {
  try { box.checked = localStorage.getItem('showDemo') === '1'; } catch (e) {}
  box.addEventListener('change', () => {
    try { localStorage.setItem('showDemo', box.checked ? '1' : '0'); } catch (e) {}
    location.reload();
  });
});
