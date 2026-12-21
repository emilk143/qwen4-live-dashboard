// Paid engines, the mentor and access from anywhere: three cards on the Control tab.
// Server side: engine_relay.py (/api/paid, /api/mode "paid:<engine>"), scripts/mentor.py (/api/mentor), remote.py (/api/remote).
(function () {
  const H = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const usd = n => '$' + (n || 0).toFixed(n && n < 0.1 ? 4 : 2);
  const q = (s, r) => (r || document).querySelector(s);
  const say = (m, ms) => (window.toast ? window.toast(m, ms) : alert(m));
  const send = async (u, b) => { try { const r = await fetch(u, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(b)}); return await r.json(); } catch (e) { return {ok: false, msg: 'Could not reach the dashboard.'}; } };
  const load = async u => { try { return await (await fetch(u)).json(); } catch (e) { return null; } };
  const WHERE = {deepseek: 'DeepSeek (hosted in China)', sonnet: 'Anthropic'};
  const KEYURL = {deepseek: 'platform.deepseek.com', sonnet: 'platform.claude.com'};
  const card = (id, html, after) => { const d = document.createElement('div'); d.className = 'card'; d.id = id; d.innerHTML = html; q(after).after(d); return d; };
  const css = document.createElement('style');
  css.textContent = `
.pe{border:1px solid var(--line);background:var(--panel2);border-radius:8px;padding:10px 12px;margin-top:8px}
.pe.on{border-color:var(--warn)}.pe b{font-size:14px}.pe .btns{margin-top:8px}
.pebar{height:6px;border-radius:3px;background:var(--line);margin:5px 0 2px;overflow:hidden}.pebar i{display:block;height:100%;background:var(--acc)}
.pebar i.hi{background:var(--warn)}.pealert{border:1px solid var(--bad);border-radius:8px;padding:9px 11px;margin-top:8px}
.peform{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}.peform input{min-width:0;flex:1 1 120px}
#mentorCard .peform input,#mentorCard select,#paidCard input,#remoteCard input{background:var(--bg);color:var(--text);border:1px solid var(--line);border-radius:7px;padding:7px 9px;font:inherit;font-size:13px}
#mentorCard .peform label{flex:1 1 130px;display:flex;flex-direction:column;gap:3px;min-width:0}
#mentorCard .peform label:first-child{flex-basis:100%}#mentorCard .peform input,#mentorCard select{flex:none;width:100%;box-sizing:border-box}
#mentorCard .peform label:not(:first-child){flex-basis:80px}`;
  document.head.append(css);

  // ------------------------------------------------------------ paid engines
  const pc = card('paidCard', `<h2>Paid engines</h2>
    <div class="small">Let a cloud model do the work instead of your own. It costs money on your own account with that company, and your code is sent to it. Every engine has a daily and a per-project limit. At the limit, or when the company stops answering, your own model takes over again.</div>
    <div id="peAlert"></div><div id="peList"></div><div class="small" id="peSum" style="margin-top:8px"></div>`, '#mlCard');
  let last = '', form = null, busy = false;
  const bar = (n, cap) => { const p = Math.min(100, 100 * (n || 0) / cap); return `<div class="pebar"><i class="${p >= 80 ? 'hi' : ''}" style="width:${p}%"></i></div>`; };
  function draw() {
    const e = typeof SYS !== 'undefined' && SYS && SYS.engines;
    if (!e || form) return;
    const key = JSON.stringify([e, SYS.busy]);
    if (key === last) return;
    last = key;
    const on = e.live && e.live.engine;
    q('#peAlert').innerHTML = e.alert ? `<div class="pealert small">${H(e.alert.text)} <button data-pe="seen">OK</button></div>` : '';
    q('#peList').innerHTML = e.options.map(o => `<div class="pe ${on === o.id ? 'on' : ''}" data-e="${H(o.id)}"><b>${H(o.label)}</b> <span class="small">${on === o.id ? 'is working now' : ''}</span>
      <div class="small">Today ${usd(o.day)} of ${usd(o.cap_day)}${bar(o.day, o.cap_day)}${H(e.project_name || 'This project')} ${usd(o.project)} of ${usd(o.cap_project)}${bar(o.project, o.cap_project)}</div>
      ${o.why && on !== o.id ? `<div class="small">Not ready: ${H(o.why)}</div>` : ''}
      <div class="btns">${on === o.id ? `<button class="primary" data-pe="back">Back to your own model</button>` : `<button data-pe="use" ${o.why || SYS.busy ? 'disabled' : ''}>Use this engine</button>`}
      <button data-pe="caps">Limits</button><button data-pe="key">${o.has_key ? 'Change key' : 'Add key'}</button>${o.has_key ? '<button data-pe="forget">Remove key</button>' : ''}</div></div>`).join('');
    q('#peSum').textContent = `Spent today: ${usd(e.day_total)} (mentor ${usd(e.day.mentor)}). These are estimates from the listed prices; the company's own bill is what counts.`;
  }
  const opt = id => SYS.engines.options.find(o => o.id === id);
  const refresh = async () => { form = null; last = ''; if (window.pollSys) await window.pollSys(); else if (typeof pollSys === 'function') await pollSys(); draw(); };
  function openForm(box, html, submit) {
    form = box; const f = document.createElement('form'); f.className = 'peform'; f.autocomplete = 'off'; f.innerHTML = html + '<button class="primary">Save</button><button type="button" data-x>Cancel</button>';
    box.append(f); f.querySelector('input').focus();
    f.querySelector('[data-x]').onclick = refresh;
    f.onsubmit = async ev => { ev.preventDefault(); if (busy) return; busy = true; const r = await submit(f); busy = false; say(r.msg || (r.ok ? 'Saved.' : r.error || 'That did not work.'), 7000); if (r.ok) { f.reset(); refresh(); } };
  }
  pc.onclick = async ev => {
    const b = ev.target.closest('button[data-pe]'); if (!b) return;
    const box = b.closest('.pe'), id = box && box.dataset.e, act = b.dataset.pe, o = id && opt(id);
    if (act === 'seen') { await send('/api/paid', {action: 'seen'}); return refresh(); }
    if (form) return say('Save or cancel the open form first.');
    if (act === 'caps') return openForm(box, `<label class="small">$ a day <input name="d" type="number" min="0.1" step="0.1" value="${o.cap_day}"></label><label class="small">$ per project <input name="p" type="number" min="0.1" step="0.1" value="${o.cap_project}"></label>`,
      f => send('/api/paid', {action: 'caps', engine: id, day: f.d.value, project: f.p.value}));
    if (act === 'key') return openForm(box, `<input name="k" type="password" autocomplete="new-password" aria-label="API key" placeholder="API key from ${H(KEYURL[id])}">`,
      f => send('/api/paid', {action: 'key', engine: id, key: f.k.value}));
    if (act === 'forget') { if (!confirm(`Remove the saved ${o.label} key from this PC?`)) return; const r = await send('/api/paid', {action: 'forget', engine: id}); say(r.msg); return refresh(); }
    if (act === 'use') {
      if (!confirm(`Switch to ${o.label}?\n\nThis costs real money on your own account: at most ${usd(o.cap_day)} a day and ${usd(o.cap_project)} per project, then your own model takes over.\n\nThe code and text of your project are sent to ${WHERE[id]}.\n\nYour own model stops while this engine works.`)) return;
      const r = await send('/api/mode', {mode: 'paid:' + id, resume: q('#resumeLoop') ? q('#resumeLoop').checked : true}); say(r.ok ? `Switching to ${o.label}...` : r.msg, 7000); return refresh();
    }
    if (act === 'back') {
      const l = (SYS.launchers || []).find(x => x.label === SYS.engines.back_to) || (SYS.launchers || [])[0];
      if (!l) return say('No mode of your own is set up on the Setup tab.');
      const r = await send('/api/mode', {mode: l.id, resume: q('#resumeLoop') ? q('#resumeLoop').checked : true}); say(r.ok ? 'Going back to your own model...' : r.msg, 7000); return refresh();
    }
  };
  setInterval(draw, 2000); setTimeout(draw, 800);

  // ------------------------------------------------------------ mentor
  const mc = card('mentorCard', `<h2>Mentor <span class="small" id="meOn"></span></h2>
    <div class="small">Optional. Before your model tries a failed item again, a bigger paid model reads what went wrong and gives it a direction. It can also decide on lesson proposals; anything about security, deleting or skipping checks always waits for you. Uses the keys above and has its own limits.</div>
    <form id="meForm"><div style="margin-top:8px"><label><input type="checkbox" name="enabled"> Mentor on</label></div>
    <div><label><input type="checkbox" name="rescue"> Help before a second try</label></div>
    <div><label><input type="checkbox" name="review"> Decide on lesson proposals</label></div>
    <div class="peform"><label class="small">Model <select name="model"></select></label><label class="small">Calls a day <input name="cap_calls" type="number" min="1" step="1"></label><label class="small">$ a day <input name="cap_day" type="number" min="0.1" step="0.1"></label><label class="small">$ a month <input name="cap_month" type="number" min="0.1" step="0.1"></label></div>
    <div class="btns"><button class="primary">Save</button><button type="button" id="meNow">Review proposals now</button></div></form>
    <div class="small" id="meInfo" style="margin-top:8px"></div>`, '#paidCard');
  const mf = q('#meForm');
  async function loadMentor() {
    const d = await load('/api/mentor'); if (!d || !d.models) return;
    q('#meOn').textContent = d.enabled ? '(on)' : '(off)';
    mf.model.innerHTML = d.models.map(m => `<option value="${H(m.id)}">${H(m.label)}${m.has_key ? '' : ' (no key)'}</option>`).join('');
    for (const k of ['enabled', 'rescue', 'review']) mf[k].checked = d[k];
    for (const k of ['model', 'cap_calls', 'cap_day', 'cap_month']) mf[k].value = d[k];
    q('#meInfo').innerHTML = `Today: ${d.spent.calls_day} call(s), ${usd(d.spent.day)}. This month: ${usd(d.spent.month)}.${d.enabled && d.why ? ' Not working now: ' + H(d.why) + '.' : ''}` +
      d.recent.slice(0, 4).map(r => `<div style="margin-top:4px">${H(r.ts.slice(5, 16))} ${r.kind === 'review' ? H(r.decision || 'review') + ': ' + H(r.title) : 'help with ' + H((r.item || '').slice(0, 60))}: ${H((r.note || '').slice(0, 160))}</div>`).join('');
  }
  mf.onsubmit = async ev => {
    ev.preventDefault();
    const b = {action: 'save'}; for (const k of ['enabled', 'rescue', 'review']) b[k] = mf[k].checked;
    for (const k of ['model', 'cap_calls', 'cap_day', 'cap_month']) b[k] = mf[k].value;
    if (b.enabled && q('#meOn').textContent !== '(on)' && !confirm(`Turn the mentor on?\n\nIt costs real money: at most $${b.cap_day} a day and $${b.cap_month} a month. The failed item, its plan and the code around it are sent to ${WHERE[b.model]}.`)) return;
    const r = await send('/api/mentor', b); say(r.msg || r.error); loadMentor();
  };
  q('#meNow').onclick = async () => { say('Asking the mentor...'); const r = await send('/api/mentor', {action: 'review'}); say(r.msg || r.error, 7000); loadMentor(); };

  // ------------------------------------------------------------ access from anywhere
  const lan = q('#lanInfo').closest('.card'); lan.id = lan.id || 'lanCard';
  card('remoteCard', `<h2>Phone access (anywhere)</h2><div id="reInfo" class="small"></div>
    <form id="reForm" class="peform" autocomplete="off"><input type="password" name="a" autocomplete="new-password" placeholder="Password (10+)" aria-label="New password"><input type="password" name="b" autocomplete="new-password" placeholder="Again" aria-label="Same password again"><button>Save password</button></form>
    <form id="reHost" class="peform" autocomplete="off"><input name="h" placeholder="pc-name.something.ts.net" aria-label="Tailscale address"><button>Save address</button></form>
    <div class="btns"><button class="primary" id="reToggle">Turn on</button><button id="reOutAll">Sign out all devices</button><button id="reOut" hidden>Sign out here</button></div>
    <details><summary class="small">How to set it up, and what is safe</summary><div class="small">Needs <b>Tailscale</b> (tailscale.com), a private link between your own devices, on this PC and on your phone.<br>1. Save a password here and turn this on.<br>2. In a terminal on this PC run <code id="reCmd"></code> and copy the address it shows into the box above.<br>3. Open that address on your phone while Tailscale is connected.<br>Always use exactly that port: the normal dashboard port trusts this PC and has no password. Never use Tailscale Funnel, which makes a page public. 5 wrong tries lock the sign-in for 5 minutes, and a sign-in lasts 30 days. These settings, keys and paid engines can only be changed on this PC.</div></details>`, '#' + lan.id);
  async function loadRemote() {
    const d = await load('/api/remote'); if (!d || !('port' in d)) return;
    q('#reInfo').innerHTML = (d.running ? '<span class="dot on"></span>On' + (d.url ? `: open <b>${H(d.url)}</b> on your phone with Tailscale connected.` : ', but no Tailscale address is saved yet.') : '<span class="dot"></span>Off.') +
      `<br>Password ${d.has_password ? 'is set' : '<b>not set yet</b>'}${d.sessions ? '. ' + d.sessions + ' signed-in device(s)' : ''}`;
    q('#reCmd').textContent = `tailscale serve --bg http://127.0.0.1:${d.port}`;
    q('#reToggle').textContent = d.enabled ? 'Turn off' : 'Turn on'; q('#reToggle').dataset.on = d.enabled ? '1' : '';
    document.querySelectorAll('#reForm input,#reForm button,#reHost input,#reHost button,#reToggle,#reOutAll').forEach(x => x.disabled = !d.local);
    q('#reOut').hidden = !d.remote;
    if (!d.local) document.querySelectorAll('#paidCard button,#mentorCard button,#mentorCard input,#mentorCard select').forEach(x => x.disabled = true);
  }
  const rem = async (b, okMsg) => { const r = await send('/api/remote', b); say(r.ok ? okMsg : r.msg || r.error, 7000); loadRemote(); return r.ok; };
  q('#reForm').onsubmit = async ev => { ev.preventDefault(); const f = ev.target; if (f.a.value !== f.b.value) return say('The two passwords are not the same.'); if (await rem({password: f.a.value}, 'Password saved. Devices must sign in again.')) f.reset(); };
  q('#reHost').onsubmit = ev => { ev.preventDefault(); rem({host: ev.target.h.value}, 'Address saved.'); };
  q('#reToggle').onclick = () => { const on = !q('#reToggle').dataset.on; rem({enabled: on}, on ? 'Access from anywhere is on.' : 'Access from anywhere is off.'); };
  q('#reOutAll').onclick = () => rem({sign_out_all: true}, 'All devices are signed out.');
  q('#reOut').onclick = async () => { await send('/api/logout', {}); location.href = '/'; };
  const loadBoth = () => { loadMentor(); loadRemote(); };
  loadBoth(); const t = document.querySelector('nav button[data-v=control]'); if (t) t.addEventListener('click', loadBoth);
})();
