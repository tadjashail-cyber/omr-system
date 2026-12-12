/* Answer-key bubbles shared by the "create exam" and "edit answer key" pages. */
(function () {
  function rowHtml(n, labels, g, i, chosen) {
    const few = labels.length <= 3 ? ' few' : '';
    const wide = labels.length > 6 ? ' wide' : '';
    return `<div class="key-q${wide}" data-type="${g.type || ''}" data-idx="${i}"><b>${n}.</b><div class="opts${few}">` +
      labels.split('').map(x => `<label><input type="radio" name="answer_${n}" value="${x}"${chosen === x ? ' checked' : ''}><span>${x}</span></label>`).join('') + '</div></div>';
  }
  /* groups: [{type,title,start,count,labels,chosen:[letter|undefined,...]}] */
  function build(container, groups) {
    let html = '';
    groups.forEach((g, index) => {
      const heading = g.title || ('Part ' + (index + 1));
      const partType = g.type || (g.labels === 'TF' ? 'TF' : 'MC');
      g.type = partType; // edit-key groups infer their type from the existing answer labels
      html += `<section class="key-part" data-key-part="${partType}">`;
      html += `<div class="gtitle" style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap"><span>${heading}</span>`;
      html += `<span class="actions"><button type="button" class="btn small" data-key-action="random" data-key-type="${partType}">Random Fill</button><button type="button" class="btn small" data-key-action="clear" data-key-type="${partType}">Clear</button></span></div>`;
      html += '<div class="key-grid">';
      for (let i = 0; i < g.count; i++) html += rowHtml(g.start + i, g.labels, g, i, g.chosen && g.chosen[i]);
      html += '</div></section>';
    });
    container.innerHTML = html;
  }
  function bind(form, o) {
    const rows = () => [].slice.call(form.querySelectorAll('.key-q'));
    const answered = r => !!r.querySelector('input:checked');
    function update() {
      const rs = rows(), done = rs.filter(answered).length, N = rs.length;
      rs.forEach(r => { if (answered(r)) r.classList.remove('missing'); });
      o.prog.textContent = done + ' / ' + N + ' answered';
      o.save.disabled = N === 0 || done < N || (o.extraOk && !o.extraOk());
      o.hint.textContent = N === 0 ? '' : (done < N ? 'Still missing: ' + (N - done) + ' item(s). The key cannot be saved until every item has an answer.' : 'Complete — ready to save.');
    }
    form.addEventListener('change', update);
    // Each part has independent controls: randomize or clear only its own rows.
    form.addEventListener('click', ev => {
      const button = ev.target.closest && ev.target.closest('[data-key-action][data-key-type]');
      if (!button || !form.contains(button)) return;
      ev.preventDefault();
      const type = button.getAttribute('data-key-type');
      const action = button.getAttribute('data-key-action');
      const partRows = rows().filter(r => r.dataset.type === type);
      partRows.forEach(r => {
        const inputs = Array.from(r.querySelectorAll('.opts input[type=radio]'));
        if (action === 'random' && inputs.length) {
          inputs.forEach(i => { i.checked = false; });
          inputs[Math.floor(Math.random() * inputs.length)].checked = true;
        } else if (action === 'clear') {
          inputs.forEach(i => { i.checked = false; });
        }
      });
      update();
    });
    form.addEventListener('submit', ev => {
      const miss = rows().filter(r => !answered(r));
      if (miss.length) { ev.preventDefault(); miss.forEach(r => r.classList.add('missing')); miss[0].scrollIntoView({behavior: 'smooth', block: 'center'}); }
    });
    // slide a finger / mouse across the bubbles of ONE row to change its answer
    let dragRow = null;
    document.addEventListener('pointerdown', ev => { const l = ev.target.closest && ev.target.closest('.opts label'); dragRow = l ? l.closest('.key-q') : null; });
    document.addEventListener('pointermove', ev => {
      if (!dragRow) return;
      const el = document.elementFromPoint(ev.clientX, ev.clientY), l = el && el.closest && el.closest('.opts label');
      if (l && l.closest('.key-q') === dragRow) { const i = l.querySelector('input'); if (i && !i.checked) { i.checked = true; i.dispatchEvent(new Event('change', {bubbles: true})); } }
    });
    ['pointerup', 'pointercancel'].forEach(t => document.addEventListener(t, () => { dragRow = null; }));
    return update;
  }
  window.KeyGrid = {build: build, bind: bind};
})();
