// "Models used" on the Progress tab: one tab per model that worked on this project, and a side-by-side comparison.
// Server side: modelwork.py (/api/modelwork).
(function () {
  const H = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const host = document.getElementById('v-progress'); if (!host) return;
  const KIND = {test: 'Tests', debug: 'Fixing problems', ui: 'Screens and menus', sound: 'Sound', gameplay: 'Gameplay', web: 'Web', art: 'Art and animation', other: 'Other'};
  const css = document.createElement('style');
  css.textContent = `
#mwCard .tabs{flex-wrap:wrap}#mwCard .tabs button{max-width:100%;text-align:left}
#mwCard .mwwrap{overflow-x:auto}
#mwCard table{border-collapse:collapse;font-size:13px;width:100%}
#mwCard th,#mwCard td{text-align:left;padding:7px 10px 7px 0;border-bottom:1px solid var(--line);vertical-align:top}
#mwCard thead th{font-weight:600;min-width:88px}#mwCard tbody th{font-weight:400;color:var(--mut);min-width:96px}
#mwCard tr.mwgrp th{color:var(--text);font-weight:600;padding-top:14px}
#mwCard .mwn{font-variant-numeric:tabular-nums}#mwCard .mwn small{display:block;color:var(--mut);font-size:12px}
#mwCard .mwgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:8px;margin:10px 0}
#mwCard .mwstat{background:var(--panel2);border:1px solid var(--line);border-radius:8px;padding:8px 10px}
#mwCard .mwstat b{display:block;font-size:17px}#mwCard .mwstat span{color:var(--mut);font-size:12px}
#mwCard h3{font-size:13px;margin:16px 0 6px}
#mwCard .mwit{border-bottom:1px solid var(--line);padding:7px 0;overflow-wrap:anywhere}
#mwCard .mwit .r{font-weight:600}#mwCard .mwit .y{color:var(--ok)}#mwCard .mwit .n{color:var(--bad)}
#mwCard .mwnote{margin:8px 0}`;
  document.head.appendChild(css);
  const card = document.createElement('div'); card.className = 'card'; card.id = 'mwCard'; host.appendChild(card);
  let D = null, TAB = 'all', ALL = false, FOR = '';

  const n = (x, one, many) => `${x} ${x === 1 ? one : many || one + 's'}`;
  const pct = (a, b) => b ? Math.round(100 * a / b) + '%' : '–';
  const time = m => m >= 90 ? (m / 60).toFixed(1) + ' h' : (m < 10 ? +m.toFixed(1) : Math.round(m)) + ' min';
  const day = t => t ? new Date(t.replace(' ', 'T')).toLocaleDateString([], {month: 'short', day: 'numeric'}) : '';
  const span = m => day(m.from) === day(m.to) ? day(m.to) : `${day(m.from)} to ${day(m.to)}`;
  const nameOf = id => { const m = D.models.find(x => x.id === id); return m ? m.short : id; };
  const clean = s => s.replace(/\*\*|`/g, '').replace(/\s*Check: powershell.*$/i, '');
  const cut = (s, k) => s.length > k ? s.slice(0, k).replace(/\s+\S*$/, '') + '…' : s;

  function compare() {
    const M = D.models, few = M.filter(m => m.fresh < 10);
    const row = (t, f, tip) => `<tr><th scope="row"${tip ? ` title="${H(tip)}"` : ''}>${t}</th>${M.map(m => `<td class="mwn">${f(m)}</td>`).join('')}</tr>`;
    const kinds = Object.keys(KIND).filter(k => M.some(m => m.kinds[k]));
    let h = '';
    if (M.length > 1) h += `<div class="mwnote">Each model got different items, some easier than others, so this shows how each one did on its own work. It is not a like-for-like test: for that, run the Benchmark on the Models tab.</div>`;
    else h += `<div class="mwnote">Only one model has worked on this project so far. Pick another one on the Control tab and it gets its own tab here after its first try.</div>`;
    if (M.length > 1 && few.length) h += `<div class="note">Too few items to judge yet: ${few.map(m => `${H(m.short)} (${m.fresh})`).join(', ')}.</div>`;
    h += `<div class="mwwrap"><table><thead><tr><th></th>${M.map(m => `<th scope="col" title="${H(m.full)}">${H(m.short)}</th>`).join('')}</tr></thead><tbody>
      ${row('Items finished', m => `${m.done} of ${m.items}`)}
      ${row('Right on the first try', m => `${pct(m.first_try, m.fresh)}<small>${m.first_try} of ${m.fresh}</small>`, 'Only items that no other model had tried before')}
      ${row('Time per finished item', m => m.per_item == null ? '–' : time(m.per_item), 'All its working time, failed tries included, divided by the items it finished')}
      ${row('Tries', m => `${m.tries}<small>${m.tries - m.passed_tries} failed</small>`)}
      ${row('Working time', m => time(m.mins))}
      ${row('When', m => span(m))}
      ${kinds.length ? `<tr class="mwgrp"><th colspan="${M.length + 1}">Right on the first try, by kind of work</th></tr>` + kinds.map(k => row(KIND[k], m => m.kinds[k] ? `${m.kinds[k][0]} of ${m.kinds[k][1]}` : '–')).join('') : ''}
      </tbody></table></div>`;
    h += `<div class="small" style="margin-top:6px">${kinds.length ? 'An item can count for more than one kind of work. ' : ''}An item that was too big and got split counts as not finished; its smaller pieces count as items of their own.</div>`;
    if (D.shared.length) h += `<h3>Items more than one model worked on</h3>` + D.shared.map(s => `<div class="mwit" title="${H(clean(s.text))}">${H(cut(clean(s.text), 150))}
      <div class="small">${s.parts.map(p => `${H(nameOf(p.m))}: <span class="r ${p.ok ? 'y' : 'n'}">${p.ok ? 'finished' : 'not finished'}</span>, ${n(p.tries, 'try', 'tries')}, ${time(p.mins)}`).join('<br>')}</div></div>`).join('');
    return h;
  }

  function one(m) {
    const L = ALL ? m.list : m.list.slice(0, 15);
    let h = m.unknown ? '<div class="mwnote">These tries were made before Qwen Live wrote down which model did them.</div>'
      : `<div class="small" style="overflow-wrap:anywhere">${H(m.full)} · ${span(m)}</div>`;
    h += `<div class="mwgrid">
      <div class="mwstat"><b>${m.done} of ${m.items}</b><span>items finished</span></div>
      <div class="mwstat"><b>${pct(m.first_try, m.fresh)}</b><span>right on the first try (${m.first_try} of ${m.fresh})</span></div>
      <div class="mwstat"><b>${m.per_item == null ? '–' : time(m.per_item)}</b><span>per finished item, failed tries included</span></div>
      <div class="mwstat"><b>${m.tries}</b><span>${m.tries === 1 ? 'try' : 'tries'} in ${time(m.mins)}</span></div></div>`;
    if (m.reasons.length) h += `<h3>Why tries failed</h3><table><tbody>${m.reasons.map(r => `<tr><th scope="row">${H(r[0])}</th><td class="mwn">${r[1]}</td></tr>`).join('')}</tbody></table>`;
    h += `<h3>Its items, newest first</h3>` + L.map(i => `<div class="mwit" title="${H(clean(i.text))}">${H(cut(clean(i.text), 170))}
      <div class="small"><span class="r ${i.done ? 'y' : 'n'}">${i.done ? 'Finished' : i.ok ? 'Passed, then worked on again by another model' : 'Not finished'}</span> · ${n(i.tries, 'try', 'tries')} · ${time(i.mins)} · ${day(i.t)}${
        i.after.length ? ` · after ${H(i.after.map(nameOf).join(', '))}` : ''}${i.switched ? ' · the model was switched during a try' : ''}${i.why ? `<br>Last problem: ${H(cut(i.why, 180))}` : ''}</div></div>`).join('');
    if (!ALL && m.list.length > L.length) h += `<div class="btns" style="margin-top:8px"><button id="mwAll">Show all ${m.list.length}</button></div>`;
    if (ALL && m.more) h += `<div class="small" style="margin-top:6px">${m.more} older items are counted above but not listed.</div>`;
    return h;
  }

  function draw() {
    if (!D) return;
    if (TAB !== 'all' && !D.models.some(m => m.id === TAB)) TAB = 'all';
    let h = `<h2>Models used <span class="small">· ${H(D.project)}</span></h2>`;
    if (!D.models.length) h += '<div class="empty">No finished tries on this project yet. Each model that works on it gets its own tab here.</div>';
    else {
      h += `<div class="tabs"><button data-mw="all" class="${TAB === 'all' ? 'on' : ''}">Compare</button>${D.models.map(m => `<button data-mw="${H(m.id)}" class="${TAB === m.id ? 'on' : ''}" title="${H(m.full)}">${H(m.short)}</button>`).join('')}</div>`;
      h += TAB === 'all' ? compare() : one(D.models.find(m => m.id === TAB));
      if (D.from_notes) h += `<div class="small" style="margin-top:10px">${n(D.from_notes, 'older try was', 'older tries were')} matched to a model by date.</div>`;
    }
    card.innerHTML = h;
    card.querySelectorAll('button[data-mw]').forEach(b => b.onclick = () => { TAB = b.dataset.mw; ALL = false; draw(); });
    const a = card.querySelector('#mwAll'); if (a) a.onclick = () => { ALL = true; draw(); };
  }

  let last = '';
  async function load() {
    if (!host.classList.contains('on') && getComputedStyle(host).display === 'none') return;
    let t; try { const r = await fetch('/api/modelwork'); if (!r.ok) return; t = await r.text(); } catch (e) { return; }
    if (t === last) return;
    last = t; D = JSON.parse(t);
    if (D.project !== FOR) { FOR = D.project; TAB = 'all'; ALL = false; }
    draw();
  }
  document.querySelectorAll('nav button[data-v=progress]').forEach(b => b.addEventListener('click', () => setTimeout(load, 50)));
  setInterval(load, 15000); setTimeout(load, 800);
})();
