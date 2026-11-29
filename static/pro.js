(function () {
  // ✒️ Clean UI: remove emojis from buttons, titles and labels (customer data is never touched)
  const EMOJI = /(?:\p{Extended_Pictographic}|\p{Regional_Indicator})(?:\uFE0F|\u200D\p{Extended_Pictographic})*\uFE0F?\s?/gu;
  const SEL = 'button:not(.chip), .btn, .logout, .back, h1, h3, .label, .hint, .subtitle, .chips-label, ' +
              '.hist-head, .stat .label, .gps-status, .tab, .ai-who, .toast, .ai-intent, .ai-what, ' +
              '.ai-learn, .hist-row span:not(.m), .error, .empty, .meta, .badge, .note';
  function strip(el) {
    el.childNodes.forEach(n => {
      if (n.nodeType === 3) { const t = n.nodeValue.replace(EMOJI, ''); if (t !== n.nodeValue) n.nodeValue = t; }
    });
  }
  function clean(root) {
    if (root.matches && root.matches(SEL)) strip(root);
    if (root.querySelectorAll) root.querySelectorAll(SEL).forEach(strip);
    document.querySelectorAll('input[placeholder], textarea[placeholder]').forEach(el => {
      const t = el.placeholder.replace(EMOJI, ''); if (t !== el.placeholder) el.placeholder = t;
    });
  }
  function start() {
    clean(document.body);
    new MutationObserver(muts => muts.forEach(m => {
      if (m.type === 'characterData') {
        const p = m.target.parentElement;
        if (p && p.matches(SEL)) strip(p);
      } else m.addedNodes.forEach(n => {
        if (n.nodeType === 1) clean(n);
        else if (n.nodeType === 3 && n.parentElement && n.parentElement.matches(SEL)) strip(n.parentElement);
      });
    })).observe(document.body, {childList: true, subtree: true, characterData: true});
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
})();


// 🚪 Logout is a POST (a GET could be triggered by another website, e.g. with an <img>)
document.addEventListener('click', (e) => {
  const link = e.target.closest('a[href="/logout"]');
  if (!link) return;
  e.preventDefault();
  const form = document.createElement('form');
  form.method = 'post';
  form.action = '/logout';
  document.body.appendChild(form);
  form.submit();
});


// ☰ close the menu when clicking anywhere else
document.addEventListener('click', (e) => {
  document.querySelectorAll('details.menu[open]').forEach(m => { if (!m.contains(e.target)) m.removeAttribute('open'); });
});

// ⚠️ A server error that belongs to one input ({"field": ...}): shown right under it, gone when edited
window.fieldError = (input, msg) => {
  if (!input) return false;
  let tip = input.nextElementSibling;
  if (!tip || !tip.classList.contains('field-err')) {
    tip = document.createElement('div');
    tip.className = 'field-err';
    input.after(tip);
    input.addEventListener('input', () => { tip.remove(); input.classList.remove('invalid'); }, {once: true});
  }
  tip.textContent = msg;
  input.classList.add('invalid');
  input.focus();
  return true;
};

// 💬 In-page replacements for alert / confirm / prompt. They look like the app, work inside
// installed phone apps (where native dialogs are often blocked) and never freeze the page.
window.ui = (() => {
  const make = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  };
  let toastBox = null;

  // Short message at the bottom; kind: 'info' | 'ok' | 'error'
  function toast(msg, kind = 'info', ms = 3200) {
    if (!toastBox) { toastBox = make('div', 'ui-toasts'); document.body.append(toastBox); }
    const t = make('div', 'ui-toast ui-' + kind, msg);
    t.setAttribute('role', kind === 'error' ? 'alert' : 'status');
    toastBox.append(t);
    setTimeout(() => t.classList.add('out'), ms);
    setTimeout(() => t.remove(), ms + 400);
  }

  // A modal card; resolves with the value passed to close()
  function modal(build) {
    return new Promise(resolve => {
      const dlg = make('dialog', 'ui-dlg');
      const close = v => { dlg.close(); dlg.remove(); resolve(v); };
      build(dlg, close);
      dlg.addEventListener('cancel', e => { e.preventDefault(); close(null); });   // Esc
      dlg.addEventListener('click', e => { if (e.target === dlg) close(null); });   // tap outside
      document.body.append(dlg);
      dlg.showModal();
    });
  }

  // Yes / no question; resolves true only on the OK button
  function confirmBox(msg, {ok = 'OK', cancel = 'Cancel', danger = false} = {}) {
    return modal((dlg, close) => {
      dlg.append(make('p', 'ui-msg', msg));
      const row = make('div', 'ui-actions');
      const no = make('button', 'ui-btn', cancel);
      const yes = make('button', 'ui-btn ' + (danger ? 'ui-danger' : 'ui-primary'), ok);
      no.type = yes.type = 'button';
      no.onclick = () => close(false);
      yes.onclick = () => close(true);
      row.append(no, yes);
      dlg.append(row);
      setTimeout(() => (danger ? no : yes).focus(), 0);
    }).then(v => v === true);
  }

  // Shows text the person must copy (a link, a temporary password), with a Copy button
  function show(title, text, {note = '', copyLabel = 'Copy', closeLabel = 'Close', copied = 'Copied'} = {}) {
    return modal((dlg, close) => {
      dlg.append(make('h3', 'ui-title', title));
      if (note) dlg.append(make('p', 'ui-msg', note));
      const box = make('textarea', 'ui-copybox');
      box.value = text;
      box.readOnly = true;
      box.rows = Math.min(4, Math.ceil(text.length / 34) || 1);
      box.onfocus = () => box.select();
      dlg.append(box);
      const row = make('div', 'ui-actions');
      const c = make('button', 'ui-btn', closeLabel);
      const cp = make('button', 'ui-btn ui-primary', copyLabel);
      c.type = cp.type = 'button';
      c.onclick = () => close(null);
      cp.onclick = async () => {
        try { await navigator.clipboard.writeText(text); toast(copied, 'ok'); close(true); }
        catch (e) { box.focus(); box.select(); }          // the person copies it by hand
      };
      row.append(c, cp);
      dlg.append(row);
      setTimeout(() => box.select(), 0);
    });
  }

  // Copies straight away; if the browser refuses, shows the text to copy by hand
  async function copy(text, {done = 'Copied', title = 'Copy this'} = {}) {
    try { await navigator.clipboard.writeText(text); toast(done, 'ok'); }
    catch (e) { await show(title, text); }
  }

  return {toast, confirm: confirmBox, show, copy};
})();
