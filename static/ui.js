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

  // A question with one input; resolves with the typed text, or null on Cancel / Esc
  function ask(msg, {ok = 'OK', cancel = 'Cancel', value = '', inputmode = 'text', placeholder = '', type = 'text'} = {}) {
    return modal((dlg, close) => {
      dlg.append(make('p', 'ui-msg', msg));
      const input = make('input', 'ui-copybox');
      input.type = type;                                  // e.g. 'date' for a native date picker
      input.value = value;
      input.inputMode = inputmode;
      input.placeholder = placeholder;
      input.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); close(input.value); } };
      dlg.append(input);
      const row = make('div', 'ui-actions');
      const no = make('button', 'ui-btn', cancel);
      const yes = make('button', 'ui-btn ui-primary', ok);
      no.type = yes.type = 'button';
      no.onclick = () => close(null);
      yes.onclick = () => close(input.value);
      row.append(no, yes);
      dlg.append(row);
      setTimeout(() => input.focus(), 0);
    });
  }

  // Quick choice: one button per label (e.g. 0..N buckets) and an optional checkbox under them.
  // Resolves {index, checked} for the button pressed, or null on Cancel / Esc.
  function choose(msg, labels, {cancel = 'Cancel', check = null} = {}) {
    return modal((dlg, close) => {
      dlg.append(make('p', 'ui-msg', msg));
      const grid = make('div', 'ui-choices');
      let box = null;
      if (check) {
        const lab = make('label', 'ui-check');
        box = make('input');
        box.type = 'checkbox';
        box.checked = !!check.checked;
        lab.append(box, document.createTextNode(' ' + check.label));
        dlg.append(lab);
      }
      labels.forEach((label, i) => {
        const b = make('button', 'ui-btn ui-choice', label);
        b.type = 'button';
        b.onclick = () => close({index: i, checked: box ? box.checked : false});
        grid.append(b);
      });
      dlg.append(grid);
      const row = make('div', 'ui-actions');
      const no = make('button', 'ui-btn', cancel);
      no.type = 'button';
      no.onclick = () => close(null);
      row.append(no);
      dlg.append(row);
      setTimeout(() => grid.firstChild && grid.firstChild.focus(), 0);
    });
  }

  // Read-only lines under a title (e.g. a product's stock history), with a Close button
  function list(title, lines, {empty = 'Nothing yet', closeLabel = 'Close'} = {}) {
    return modal((dlg, close) => {
      dlg.append(make('h3', 'ui-title', title));
      const box = make('div', 'ui-list');
      if (!lines.length) box.append(make('p', 'ui-msg', empty));
      lines.forEach(t => box.append(make('div', 'ui-row', t)));
      dlg.append(box);
      const row = make('div', 'ui-actions');
      const c = make('button', 'ui-btn ui-primary', closeLabel);
      c.type = 'button';
      c.onclick = () => close(null);
      row.append(c);
      dlg.append(row);
      setTimeout(() => c.focus(), 0);
    });
  }

  // Copies straight away; if the browser refuses, shows the text to copy by hand
  async function copy(text, {done = 'Copied', title = 'Copy this'} = {}) {
    try { await navigator.clipboard.writeText(text); toast(done, 'ok'); }
    catch (e) { await show(title, text); }
  }

  return {toast, confirm: confirmBox, show, copy, ask, list, choose};
})();
