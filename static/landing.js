// Landing page: 3D city behind the hero, 3D tilt that follows the pointer, fade-in on scroll,
// show/hide password.
(function () {
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;

  // The phone leans toward the pointer (desktop only)
  const tilt = document.querySelector('.tilt');
  if (tilt && window.matchMedia('(pointer: fine)').matches) {
    window.addEventListener('pointermove', e => {
      const x = e.clientX / window.innerWidth - 0.5;
      const y = e.clientY / window.innerHeight - 0.5;
      tilt.style.setProperty('--ry', (-16 + x * 18) + 'deg');
      tilt.style.setProperty('--rx', (6 - y * 12) + 'deg');
    });
  }

  // Cards fade up when they scroll into view (hidden only once JS is sure it can show them)
  if (!('IntersectionObserver' in window)) return;
  const items = document.querySelectorAll('.feature, .how li');
  items.forEach(el => el.classList.add('reveal'));
  const io = new IntersectionObserver(entries => entries.forEach(en => {
    if (en.isIntersecting) { en.target.classList.add('in'); io.unobserve(en.target); }
  }), { threshold: 0.15 });
  items.forEach(el => io.observe(el));
})();

document.querySelectorAll('.eye').forEach(btn => btn.addEventListener('click', () => {
  const input = btn.parentElement.querySelector('input');
  input.type = input.type === 'password' ? 'text' : 'password';
  btn.classList.toggle('on', input.type === 'text');
}));

// Sign-up: live phone check and password strength, so mistakes show before submitting
(function () {
  let zh = true;
  try { zh = (localStorage.getItem('lang') || navigator.language || 'zh').startsWith('zh'); } catch (e) {}
  const phone = document.querySelector('.signup input[name="phone"]');
  const tip = document.querySelector('.signup .phone-tip');
  if (phone && tip) phone.addEventListener('input', () => {
    const v = phone.value.trim();
    const ok = /^1[3-9]\d{9}$/.test(v);
    tip.textContent = !v ? '' : ok ? '✓' : (zh ? '请输入11位手机号' : '11-digit China mobile number');
    tip.className = 'phone-tip' + (ok ? ' ok' : v ? ' bad' : '');
  });
  const pw = document.querySelector('.signup input[name="password"]');
  const meter = document.querySelector('.signup .meter');
  if (pw && meter) pw.addEventListener('input', () => {
    const v = pw.value;
    let score = 0;
    if (v.length >= 8) score++;
    if (v.length >= 12) score++;
    if (/[a-z]/.test(v) && /[A-Z]/.test(v)) score++;
    if (/\d/.test(v) && /[^A-Za-z0-9]/.test(v)) score++;
    const labels = zh ? ['太短', '弱', '一般', '好', '很强'] : ['Too short', 'Weak', 'OK', 'Good', 'Strong'];
    meter.dataset.score = v ? score : '';
    meter.querySelector('.meter-label').textContent = v ? labels[score] : '';
  });
})();

// The 3D city behind the hero (static/city3d.js + three.js): loaded after the page is ready, and only
// with WebGL and without data saver. Reduced motion: one still frame. Any failure: the page stays as it was.
(function () {
  const host = document.querySelector('.city');
  if (!host) return;
  if (navigator.connection && navigator.connection.saveData) return;
  try {
    const c = document.createElement('canvas');
    if (!(c.getContext('webgl2') || c.getContext('webgl'))) return;
  } catch (e) { return; }
  const still = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const start = () => import(host.dataset.src).then(m => m.mount(host, { still })).catch(() => {});
  if ('requestIdleCallback' in window) requestIdleCallback(start, { timeout: 1500 });
  else setTimeout(start, 400);
})();

// Landing, login and sign-up: cards lean toward the pointer (desktop only). The login box leans less,
// and stays still while you type in it.
(function () {
  if (!window.matchMedia('(hover: hover) and (pointer: fine)').matches) return;
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  const SEL = '.feature, .how li, .landing .card';
  let card = null;
  const reset = c => ['--rx', '--ry'].forEach(v => c.style.removeProperty(v));
  document.addEventListener('pointermove', e => {
    const c = e.target.closest ? e.target.closest(SEL) : null;
    if (card && card !== c) reset(card);
    card = c;
    if (!c) return;
    if (c.matches('.card') && c.contains(document.activeElement) && document.activeElement.tagName === 'INPUT') {
      reset(c);
      return;
    }
    const r = c.getBoundingClientRect();
    const max = c.matches('.card') ? 4 : 9;
    const x = (e.clientX - r.left) / r.width - 0.5, y = (e.clientY - r.top) / r.height - 0.5;
    c.style.setProperty('--ry', (x * max).toFixed(2) + 'deg');
    c.style.setProperty('--rx', (-y * max).toFixed(2) + 'deg');
  }, { passive: true });
  document.addEventListener('pointerleave', () => { if (card) reset(card); card = null; });
  document.addEventListener('focusin', e => { const c = e.target.closest && e.target.closest('.landing .card'); if (c) reset(c); });
})();
