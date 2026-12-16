// Model Lab: pick, install, benchmark and switch local models. Server side: modellab.py (/api/models...).
// Adds its own "Models" tab; the Control tab has a small "Local models" card (#mlCard) that links here.
(function () {
  const H = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const GB = b => b == null ? '?' : (b / 2 ** 30 >= 100 ? (b / 2 ** 30).toFixed(0) : (b / 2 ** 30).toFixed(1)) + ' GB';
  const K = n => n >= 1024 ? Math.round(n / 1024) + 'K' : String(n);
  const ago = t => { if (!t) return 'never'; const m = (Date.now() / 1000 - t) / 60; return m < 2 ? 'just now' : m < 90 ? Math.round(m) + ' min ago' : m < 2880 ? Math.round(m / 60) + ' h ago' : Math.round(m / 1440) + ' days ago'; };
  const FIT = {gpu: ['On the graphics card', 'var(--ok)'], split: ['Card + memory', 'var(--warn)'], 'split-slow': ['Card + memory (slow)', 'var(--bad)'], no: ['Too big', 'var(--bad)']};
  const say = (m, ms) => (window.toast ? window.toast(m, ms) : alert(m));
  const api = async (b) => { const r = await fetch('/api/models', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(b)}); return r.json(); };
  const getj = async u => (await fetch(u)).json();

  let V = null, OPEN = {}, FILTER = 'fit', SORT = 'rank', polling = null, SHOWALL = false;

  // ---------- tab + section
  const nav = document.querySelector('nav');
  const btn = document.createElement('button'); btn.dataset.v = 'models'; btn.textContent = 'Models';
  const ctlBtn = nav.querySelector('button[data-v=control]');
  nav.insertBefore(btn, ctlBtn ? ctlBtn.nextSibling : null);
  const sec = document.createElement('section'); sec.className = 'view ctl'; sec.id = 'v-models'; sec.style.gridTemplateColumns = '1fr';
  (document.getElementById('v-control') || document.querySelector('.view')).after(sec);
  const css = document.createElement('style');
  css.textContent = `
#v-models .mlgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:8px}
#v-models .mlstat{background:var(--panel2);border:1px solid var(--line);border-radius:8px;padding:8px 10px}
#v-models .mlstat b{display:block;font-size:15px}#v-models .mlstat span{color:var(--mut);font-size:12px}
#v-models table{width:100%;border-collapse:collapse;font-size:13px}
#v-models th{text-align:left;color:var(--mut);font-weight:500;font-size:12px;padding:6px;border-bottom:1px solid var(--line);white-space:nowrap}
#v-models td{padding:7px 6px;border-bottom:1px solid var(--line);vertical-align:top}
#v-models tr.dim td{opacity:.55}
#v-models .chip{display:inline-block;padding:1px 7px;border-radius:999px;background:var(--panel2);border:1px solid var(--line);font-size:11.5px;margin:2px 3px 0 0;white-space:nowrap}
#v-models .chip.s{border-color:#2f6fd0}#v-models .chip.mine{border-color:var(--ok);color:var(--ok)}
#v-models .nm{font-weight:600}#v-models .sub{color:var(--mut);font-size:12px}
#v-models select{background:var(--panel2);color:var(--text);border:1px solid var(--line);border-radius:6px;padding:3px}
#v-models .bar{height:6px;background:var(--panel2);border-radius:4px;overflow:hidden;margin:6px 0}#v-models .bar i{display:block;height:100%;background:var(--acc)}
#v-models .log{font:12px/1.45 ui-monospace,Consolas,monospace;color:var(--mut);max-height:160px;overflow:auto;white-space:pre-wrap}
#v-models .rep{background:var(--panel2);border-radius:8px;padding:8px 10px;margin:6px 0;font-size:12.5px}
#v-models .rep q{display:block;color:var(--text);margin:3px 0;quotes:none}
#v-models .cmp td,#v-models .cmp th{text-align:center}#v-models .cmp td:first-child,#v-models .cmp th:first-child{text-align:left}
#v-models a{color:var(--acc);text-decoration:none}#v-models a:hover{text-decoration:underline}#v-models a.chip.s{color:#9cc4ff}
#v-models .good{color:var(--ok)}#v-models .badc{color:var(--bad)}
@media (max-width:700px){#v-models .hideS{display:none}
#v-models table:not(.cmp),#v-models table:not(.cmp) tbody,#v-models table:not(.cmp) tr,#v-models table:not(.cmp) td{display:block;width:100%}
#v-models table:not(.cmp) tr:first-child{display:none}#v-models table:not(.cmp) tr{border-bottom:1px solid var(--line);padding:6px 0}
#v-models table:not(.cmp) td{border:0;padding:3px 2px}#v-models table:not(.cmp) td:first-child:empty{display:none}}`;
  document.head.appendChild(css);

  btn.onclick = () => {
    if (window.VIEW !== 'models') window.scrollTo(0, 0);
    try { VIEW = 'models'; } catch (e) {}
    document.querySelectorAll('nav button').forEach(x => x.classList.toggle('on', x === btn));
    document.querySelectorAll('.view').forEach(v => v.classList.toggle('on', v.id === 'v-models'));
    load();
  };
  const isOpen = () => sec.classList.contains('on');

  // ---------- data
  async function load() {
    try { V = await getj('/api/models'); } catch (e) { sec.innerHTML = '<div class="card">Could not reach the server.</div>'; return; }
    render(); card();
    if (!V.catalog.fetched && !V.catalog_job.running) { await api({action: 'refresh'}); setTimeout(load, 6000); }
    if (V.catalog_job.running) setTimeout(load, 5000);
    if (V.job.status === 'running') startPoll();
  }
  function startPoll() {
    if (polling) return;
    polling = setInterval(async () => {
      const j = await getj('/api/models/job').catch(() => null); if (!j) return;
      V.job = j; renderJob();
      if (j.status !== 'running') { clearInterval(polling); polling = null; load(); }
    }, 2000);
  }

  // ---------- Control-tab card
  function card() {
    const c = document.getElementById('mlNow'); if (!c || !V) return;
    const cur = V.specs.current, act = V.active && V.downloads[V.active];
    c.innerHTML = cur ? `Running: <b>${H(cur.name)}</b> (${GB(cur.size)})${act ? ' · a Models-tab pick, <b>Back to default</b> returns to your usual model' : ' · your default'}`
                      : 'No model is running.';
    const back = document.getElementById('mlBack'); if (back) back.style.display = act ? '' : 'none';
    const inst = (V.installed.models || []).filter(m => !m.only_projector).length;
    const n = document.getElementById('mlCount'); if (n) n.textContent = `${inst} installed · ${V.catalog.models.filter(m => m.usable).length} free models fit this PC`;
  }
  async function back() {
    if (!confirm('Stop the model you picked and start your default model again?')) return;
    const r = await api({action: 'restore'}); say(r.msg); startPoll();
  }
  async function bindCard() {
    const o = document.getElementById('mlOpen'); if (o) o.onclick = () => btn.click();
    const b = document.getElementById('mlBack'); if (b) b.onclick = back;
    try { V = await getj('/api/models?card=1'); card(); } catch (e) {}
  }

  // ---------- render
  function render() {
    if (!V) return;
    const s = V.specs, b = s.budget;
    const gpuTxt = s.gpus.length ? s.gpus.map(g => `${H(g.name)} · ${GB(g.vram_total)}${g.bw ? ' · ' + g.bw + ' GB/s' : ''}`).join('<br>') : 'No NVIDIA card found (CPU only)';
    const cal = V.catalog.calibration;
    sec.innerHTML = `
<div class="card"><h2>This PC <span class="small">read just now</span></h2>
 <div class="mlgrid">
  <div class="mlstat"><span>Graphics</span><b style="font-size:13px">${gpuTxt}</b></div>
  <div class="mlstat"><span>Memory</span><b>${GB(s.ram_total)}</b><span>${s.ram_mts ? s.ram_mts + ' MT/s · ~' + s.ram_bw + ' GB/s' : ''}</span></div>
  <div class="mlstat"><span>Processor</span><b style="font-size:13px">${H((s.cpu.name || '').replace(/ with Radeon Graphics/, ''))}</b><span>${s.cpu.cores || '?'} cores / ${s.cpu.threads || '?'} threads</span></div>
  <div class="mlstat"><span>Disk for models</span><b>${GB(s.disk_free)} free</b><span title="${H(s.models_dir)}">${H(s.models_dir)}</span></div>
  <div class="mlstat"><span>A model may use</span><b>${GB(b.vram)} card + ${GB(b.ram)} RAM</b><span>${s.gpu_mode === 'all' ? 'all cards' : 'biggest card only'}, after the current model stops</span></div>
  <div class="mlstat"><span>Running now</span><b style="font-size:13px">${s.current ? H(s.current.name) : 'nothing'}</b><span>${s.current ? GB(s.current.size) : ''}</span></div>
 </div>
 <details class="how"><summary>How the estimates work</summary><div class="small">Fit and speed are estimates from the file size, the model's active parameters and your card's memory speed.
 ${cal ? `They are scaled by your own benchmark of ${H(cal.model)} (measured ${cal.measured} tok/s vs estimated ${cal.estimated}).` : 'Benchmark your current model once (Installed models below, or benchmark any download) and the estimates get scaled to your real speed.'}
 Only the Benchmark button gives real numbers. Model files and scores come live from Hugging Face; scores are what model makers and others published there, with a link to each source.</div></details>
</div>
<div class="card" id="mlJob"></div>
<div class="card"><h2>Installed models <span class="small">${GB(V.installed.disk_free)} free on the models disk</span></h2><div id="mlInst"></div></div>
<div class="card" id="mlCmpCard"><h2>Benchmark comparison</h2><div id="mlCmp"></div></div>
<div class="card"><h2>Free models for this PC <span class="small">${V.catalog.fetched ? 'from Hugging Face, ' + ago(V.catalog.fetched) + ' · refreshes by itself every ' + (V.catalog.refresh_hours || 6) + ' h' : 'loading from Hugging Face...'}</span></h2>
 <div class="btns" style="margin-bottom:6px">
  <select id="mlFilter"><option value="fit">Models that fit</option><option value="all">All models</option><option value="installed">Installed</option></select>
  <select id="mlSort"><option value="rank">Best overall</option><option value="quality">Best published scores</option><option value="speed">Fastest here</option><option value="size">Smallest</option><option value="new">Newest</option></select>
  <button id="mlRefresh">${V.catalog_job.running ? 'Reading...' : '↻ Refresh from Hugging Face'}</button>
 </div>
 <div style="overflow-x:auto"><table id="mlTable"></table></div>
 <details class="how"><summary>What the columns mean</summary><div class="small"><b>Good at</b>: from the model's own listing (accepts images, tool-call support, thinking mode, card tags) and the benchmarks it has published.
 <b>Scores</b>: published coding and agent results (SWE-bench, Terminal-Bench, LiveCodeBench and others) from each model's Hugging Face page; click one for its source. Models report different tests, so compare the same test.
 <b>Rank</b> mixes those scores (as a percentile among these models) with the estimated speed here; models without any published score get a size-based guess that never beats a model with good scores.
 <b>Reports</b> opens real users' speed posts with the hardware they used.</div></details>
</div>`;
    sec.querySelector('#mlFilter').value = FILTER; sec.querySelector('#mlSort').value = SORT;
    sec.querySelector('#mlFilter').onchange = e => { FILTER = e.target.value; renderTable(); };
    sec.querySelector('#mlSort').onchange = e => { SORT = e.target.value; renderTable(); };
    sec.querySelector('#mlRefresh').onclick = async () => { const r = await api({action: 'refresh'}); say(r.msg); setTimeout(load, 8000); };
    renderJob(); renderInstalled(); renderCompare(); renderTable();
  }

  function renderJob() {
    const el = sec.querySelector('#mlJob'); if (!el) return;
    const j = V.job;
    if (!j || !j.kind) { el.style.display = 'none'; return; }
    el.style.display = '';
    const p = j.progress;
    const pct = p && p.total ? Math.min(100, 100 * p.done / p.total) : null;
    el.innerHTML = `<h2>${j.status === 'running' ? '⏳' : j.status === 'done' ? '✅' : '⚠️'} ${H(j.kind)} <span class="small">${H(j.status)}</span></h2>
      ${pct != null ? `<div class="bar"><i style="width:${pct.toFixed(1)}%"></i></div><div class="small">${GB(p.done)} of ${GB(p.total)} · ${(p.rate / 2 ** 20).toFixed(1)} MB/s${p.rate > 0 ? ' · about ' + Math.ceil((p.total - p.done) / p.rate / 60) + ' min left' : ''}</div>` : ''}
      ${j.error ? `<div class="small badc">${H(j.error)}</div>` : ''}
      <div class="log">${H((j.log || []).slice(-14).join('\n'))}</div>
      ${j.status === 'running' ? '<div class="btns"><button id="mlCancel">Cancel</button></div>' : ''}`;
    const c = el.querySelector('#mlCancel'); if (c) c.onclick = async () => say((await api({action: 'cancel'})).msg);
  }

  function benchCell(r) {
    if (!r) return '<span class="sub">not tested</span>';
    return `<b>${r.passed}/${r.total}</b> items · write ${r.gen_tok_s} tok/s · read ${Math.round(r.prompt_tok_s)} tok/s <span class="sub">(${ago(r.when)})</span>`;
  }

  function renderInstalled() {
    const el = sec.querySelector('#mlInst'), I = V.installed;
    const rows = (I.models || []).filter(m => !m.only_projector);
    if (!rows.length) { el.innerHTML = '<div class="small">No models found in ' + H(I.root) + '.</div>'; return; }
    el.innerHTML = `<div style="overflow-x:auto"><table><tr><th>Model</th><th>On disk</th><th class="hideS">Deleting frees</th><th>Benchmark here</th><th></th></tr>` + rows.map(m => {
      const tags = (m.running ? '<span class="chip mine">running</span>' : '') + (m.protected ? '<span class="chip s">default / fallback</span>' : '') +
                   (m.lab_id && V.active === m.lab_id ? '<span class="chip mine">picked in Models</span>' : '') + (m.partial ? '<span class="chip">unfinished download</span>' : '');
      const acts = [];
      if (m.lab_id && !m.partial) {
        acts.push(`<button data-a="bench" data-id="${H(m.lab_id)}">Benchmark</button>`);
        if (!m.running) acts.push(`<button class="primary" data-a="use" data-id="${H(m.lab_id)}">Use this</button>`);
      }
      if (m.running) acts.push(`<button data-a="benchcur">Benchmark</button>`);
      if (!m.running) acts.push(`<button data-a="uninstall" data-dir="${H(m.dir)}">Uninstall</button>`);
      return `<tr><td><div class="nm">${H(m.name)}</div>${tags}<div class="sub">${m.files.length} file${m.files.length > 1 ? 's' : ''}</div></td><td>${GB(m.size)}</td>
        <td class="hideS">${GB(m.frees)}${m.shared ? `<div class="sub">${GB(m.shared)} is shared with another model folder</div>` : ''}</td><td>${benchCell(m.bench)}</td>
        <td><div class="btns">${acts.join('')}</div></td></tr>`;
    }).join('') + '</table></div>' +
      (V.loop_running ? '<div class="small" style="margin-top:6px">The work loop is running, so Benchmark and Use wait: press <b>Stop after this task</b> on Control first. Downloads and uninstalls work any time.</div>' : '');
    el.querySelectorAll('button[data-a]').forEach(b => b.onclick = () => act(b.dataset.a, b.dataset));
  }

  function renderCompare() {
    const el = sec.querySelector('#mlCmp');
    const res = Object.values(V.bench || {}).sort((a, b) => b.when - a.when);
    if (!res.length) { sec.querySelector('#mlCmpCard').style.display = 'none'; return; }
    const cur = V.specs.current && V.specs.current.key;
    const keyOf = r => Object.keys(V.bench).find(k => V.bench[k] === r);
    res.sort((a, b) => (keyOf(b) === cur) - (keyOf(a) === cur));
    const cols = res.slice(0, 5);
    const best = (f, hi) => { const v = cols.map(f).filter(x => x != null); return hi ? Math.max(...v) : Math.min(...v); };
    const row = (label, f, hi, fmt) => { const bv = best(f, hi); return `<tr><td>${label}</td>${cols.map(r => { const v = f(r); return `<td class="${v === bv && cols.length > 1 ? 'good' : ''}">${v == null ? '–' : fmt ? fmt(v) : v}</td>`; }).join('')}</tr>`; };
    const items = (cols[0].items || []).map(it => it.id);
    el.innerHTML = `<div style="overflow-x:auto"><table class="cmp"><tr><th></th>${cols.map(r => `<th>${H(r.model || r.label)}${keyOf(r) === cur ? '<br><span class="chip mine">running</span>' : ''}</th>`).join('')}</tr>
      ${row('Items passed', r => r.passed, true, v => v + '/4')}
      ${row('Writing speed (tok/s)', r => r.gen_tok_s, true)}
      ${row('Reading speed (tok/s)', r => Math.round(r.prompt_tok_s), true)}
      ${row('Time for the 4 items (s)', r => r.item_secs, false)}
      ${row('Size on disk', r => r.size, false, GB)}
      ${row('Load time (s)', r => r.load_s, false)}
      ${items.map(id => `<tr><td class="sub">${H((cols[0].items.find(x => x.id === id) || {}).title)}</td>${cols.map(r => { const it = (r.items || []).find(x => x.id === id); return `<td title="${H(it ? it.note : '')}">${it ? (it.pass ? '✅' : '❌') + ' ' + Math.round(it.secs) + ' s' : '–'}</td>`; }).join('')}</tr>`).join('')}
      <tr><td class="sub">Tested</td>${cols.map(r => `<td class="sub">${ago(r.when)}${r.cpu_only ? ' · CPU only' : ''}</td>`).join('')}</tr></table></div>
      <div class="small">Same prompts for every model: a 3,000-token read/write speed test, then four loop-style items checked automatically (write a function, fix a bug from a failing test, edit a file with SEARCH/REPLACE blocks, call a tool). Hover a ✅/❌ for details.</div>`;
  }

  function sorted() {
    let m = V.catalog.models.slice();
    if (FILTER === 'fit') m = m.filter(x => x.usable);
    if (FILTER === 'installed') m = m.filter(x => x.quants.some(q => q.downloaded));
    const sp = x => (x.best && x.best.tok_s) || 0;
    if (SORT === 'quality') m.sort((a, b) => (b.quality ?? -1) - (a.quality ?? -1));
    if (SORT === 'speed') m.sort((a, b) => sp(b) - sp(a));
    if (SORT === 'size') m.sort((a, b) => ((a.best || {}).size || 0) - ((b.best || {}).size || 0));
    if (SORT === 'new') m.sort((a, b) => (b.updated || '').localeCompare(a.updated || ''));
    return m;
  }

  function quantOf(x) { const pick = OPEN['q:' + x.repo]; return x.quants.find(q => q.quant === pick) || x.best; }

  function renderTable() {
    const t = sec.querySelector('#mlTable'); if (!t) return;
    const all = sorted(), list = SHOWALL ? all : all.slice(0, 12);
    if (!list.length) { t.innerHTML = `<tr><td class="small">${V.catalog.fetched ? 'Nothing matches.' : 'Reading the model list from Hugging Face...'}</td></tr>`; return; }
    t.innerHTML = `<tr><th>#</th><th>Model</th><th>Good at</th><th>Published scores</th><th>Version for this PC</th><th>Est. here</th><th></th></tr>` + list.map((x, i) => {
      const q = quantOf(x) || {};
      const fit = FIT[q.fit] || ['?', 'var(--mut)'];
      const orb = x.openrouter || {};
      const extra = (orb.intelligence_index != null ? `<a class="chip s" target="_blank" rel="noopener" href="https://artificialanalysis.ai/" title="Artificial Analysis Intelligence Index, via the dashboard's OpenRouter list">AA index ${orb.intelligence_index}</a>` : '') +
        (orb.arena || []).map(a => `<span class="chip s" title="Design Arena ${H(a.kind)} leaderboard · Elo ${a.elo} · win ${a.win}%">Arena #${a.rank} ${H(a.cat)}</span>`).join('');
      const scores0 = Object.values(x.scores || {}).map(s => `<a class="chip s" target="_blank" rel="noopener" href="${H(s.source || ('https://huggingface.co/' + (x.base || x.repo)))}" title="${H(s.dataset + (s.task ? ' · ' + s.task : '') + (s.date ? ' · ' + s.date : '') + (s.source_name ? ' · ' + s.source_name : '') + (s.verified ? ' · verified' : ' · self-reported'))}">${H(s.label)} ${s.value}</a>`).join('');
      const selfRep = Object.values(x.scores || {}).length && !Object.values(x.scores).some(s => s.verified);
      const scores = ((scores0 + extra) || '<span class="sub">none published on Hugging Face</span>') + (selfRep ? '<div class="sub">self-reported by the maker or others, not independently verified</div>' : '');
      const traits = Object.entries(x.traits || {}).map(([k, why]) => `<span class="chip" title="${H(why)}">${H(k)}</span>`).join('') || '<span class="sub">–</span>';
      const params = x.total_b ? (x.active_b && x.active_b < x.total_b * 0.7 ? `${x.total_b}B total, ${x.active_b}B active${x.active_est ? ' (est.)' : ''}` : `${x.total_b}B`) : '';
      const opts = x.quants.map(o => `<option value="${H(o.quant)}" ${o.quant === q.quant ? 'selected' : ''}>${H(o.quant)} · ${GB(o.size)}${o.downloaded ? ' ✓' : ''}${o.fit === 'no' ? ' · too big' : ''}</option>`).join('');
      const dl = q.downloaded ? '<span class="chip mine">installed</span>' : q.fit === 'no' ? '' : `<button class="primary" data-a="download" data-repo="${H(x.repo)}" data-quant="${H(q.quant)}">Install ${GB(q.size)}</button>`;
      const repOpen = OPEN['r:' + x.repo];
      const now = Date.now() / 1000, wk = 7 * 86400;
      const badge = (x.first_seen && now - x.first_seen < wk ? '<span class="chip mine" title="first appeared in this list ' + ago(x.first_seen) + '">new</span>' : '') +
                    (x.created && Date.now() - Date.parse(x.created) < 30 * 86400e3 ? '<span class="chip" title="uploaded to Hugging Face on ' + H(x.created) + '">released ' + H(x.created) + '</span>' : '') +
                    (x.changed && now - x.changed < wk ? '<span class="chip" title="its files changed ' + ago(x.changed) + '">updated</span>' : '');
      return `<tr class="${x.usable ? '' : 'dim'}"><td>${i + 1}</td>
        <td><div class="nm"><a href="https://huggingface.co/${H(x.repo)}" target="_blank" rel="noopener">${H(x.name)}</a> ${badge}</div>
          <div class="sub">${H(params)} · ${H(x.license || 'license?')}${x.open_license ? '' : ' (check license)'} · by ${H(x.author)} · ${H(x.updated)}</div>
          <div class="sub">${(x.downloads || 0).toLocaleString()} downloads/month · up to ${K(x.ctx_max || 0)} context</div>
          ${x.openrouter && x.openrouter.about ? `<div class="sub" style="margin-top:3px" title="Description from OpenRouter (${H(x.openrouter.id)})">${H(x.openrouter.about)}</div>` : ''}</td>
        <td>${traits}</td><td>${scores}${x.quality != null ? `<div class="sub">score percentile ${x.quality}</div>` : ''}</td>
        <td><select data-q="${H(x.repo)}">${opts}</select><div class="sub" style="color:${fit[1]}">${fit[0]}</div></td>
        <td>${q.tok_s ? `<b>~${q.tok_s}</b> tok/s` : '–'}<div class="sub">${q.ctx ? 'context ~' + K(q.ctx) : ''}</div></td>
        <td><div class="btns">${dl}<button data-a="reports" data-repo="${H(x.repo)}">${repOpen ? 'Hide reports' : 'User reports'}</button></div></td></tr>` +
        (repOpen ? `<tr><td></td><td colspan="6" id="rep-${H(x.repo.replace(/\W/g, '_'))}"><span class="small">Searching Hugging Face discussions and llama.cpp GitHub...</span></td></tr>` : '');
    }).join('');
    if (all.length > list.length || SHOWALL) t.insertAdjacentHTML('beforeend', `<tr><td></td><td colspan="6"><button id="mlMore">${SHOWALL ? 'Show the top 12 only' : 'Show all ' + all.length + ' models'}</button></td></tr>`);
    const mo = t.querySelector('#mlMore'); if (mo) mo.onclick = () => { SHOWALL = !SHOWALL; renderTable(); };
    t.querySelectorAll('select[data-q]').forEach(s => s.onchange = () => { OPEN['q:' + s.dataset.q] = s.value; renderTable(); });
    t.querySelectorAll('button[data-a]').forEach(b => b.onclick = () => act(b.dataset.a, b.dataset));
    list.filter(x => OPEN['r:' + x.repo]).forEach(x => loadReports(x));
  }

  async function loadReports(x, refresh) {
    const id = 'rep-' + x.repo.replace(/\W/g, '_');
    const r = await getj('/api/models/reports?repo=' + encodeURIComponent(x.repo) + (refresh ? '&refresh=1' : '')).catch(() => null);
    const el = document.getElementById(id); if (!el) return;
    if (!r || r.error) { el.innerHTML = '<span class="small">Could not load reports.</span>'; return; }
    const reps = r.reports || [];
    el.innerHTML = `<div class="small">Real users' speed reports for <b>${H(r.family)}</b> (any version, newest and same-card first). Their words are quoted as written; compare their hardware with yours (${H(r.my_gpus.join(', ') || 'no NVIDIA card')}).</div>` +
      (reps.length ? reps.map(p => `<div class="rep"><a href="${H(p.url)}" target="_blank" rel="noopener"><b>${H(p.title)}</b></a> <span class="sub">${H(p.source)} · ${H(p.date)} · ${H(p.author || '')}</span>
        ${p.same_gpu ? '<span class="chip mine">same card as yours</span>' : ''}
        <div>${(p.hardware || []).map(h => `<span class="chip">${H(h)}</span>`).join('') || '<span class="sub">hardware not stated</span>'} ${p.rates.length ? `<span class="sub">speeds mentioned: ${p.rates.slice(0, 6).join(', ')} tok/s</span>` : ''}</div>
        ${(p.quotes || []).map(q => `<q>“${H(q)}”</q>`).join('')}</div>`).join('') : '<div class="small">No speed reports found.</div>') +
      `<div class="sub">${(r.notes || []).map(H).join(' · ')} · checked ${ago(r.fetched)} <a href="#" data-rr="1">refresh</a></div>`;
    const rr = el.querySelector('[data-rr]'); if (rr) rr.onclick = e => { e.preventDefault(); el.innerHTML = '<span class="small">Searching...</span>'; loadReports(x, true); };
  }

  // ---------- actions
  async function act(a, d) {
    if (a === 'reports') { OPEN['r:' + d.repo] = !OPEN['r:' + d.repo]; renderTable(); return; }
    if (a === 'download') {
      const p = await getj(`/api/models/plan?repo=${encodeURIComponent(d.repo)}&quant=${encodeURIComponent(d.quant)}`);
      if (p.error) return say(p.error);
      if (!p.ok) return say(`Not enough disk space: needs ${GB(p.need)}, ${GB(p.disk_free)} free.`, 9000);
      if (!confirm(`Install ${d.repo.split('/')[1]} ${d.quant}?\n\nDownload: ${GB(p.need)}${p.already ? ' (' + GB(p.already) + ' already here)' : ''} in ${p.files} file(s) from huggingface.co/${d.repo}\nInto: ${p.dest}\nDisk free now: ${GB(p.disk_free)}, after: ${GB(p.disk_free - p.need)}\nLicense: ${p.license || 'not stated'}\n\nEach file is checked against Hugging Face's sha256. You can cancel and resume later.`)) return;
      const r = await api({action: 'download', repo: d.repo, quant: d.quant, size: p.size}); say(r.msg); if (r.ok) { V.job.status = 'running'; startPoll(); }
      return;
    }
    if (a === 'bench') {
      const m = V.downloads[d.id];
      if (!confirm(`Benchmark ${m.name} ${m.quant}?\n\nThis takes about 5-15 minutes. Your current model is measured first, then stopped so the test model gets the graphics card, then started again at the end. Nothing is switched for good.`)) return;
      const r = await api({action: 'bench', id: d.id}); say(r.msg, 8000); if (r.ok) startPoll();
      return;
    }
    if (a === 'benchcur') {
      if (!confirm('Benchmark the model that is running now? It takes a few minutes and does not stop anything.')) return;
      const r = await api({action: 'bench_current'}); say(r.msg, 8000); if (r.ok) startPoll();
      return;
    }
    if (a === 'use') {
      const m = V.downloads[d.id];
      const ctx = prompt(`Switch to ${m.name} ${m.quant}?\n\nThe current model stops and this one answers on the same address, so the loop and chat use it. "Back to default" on Control or here switches back in one click.\n\nContext size (tokens):`, '32768');
      if (!ctx) return;
      const r = await api({action: 'use', id: d.id, ctx: parseInt(ctx, 10) || 16384}); say(r.msg, 8000); if (r.ok) startPoll();
      return;
    }
    if (a === 'uninstall') {
      const m = V.installed.models.find(x => x.dir === d.dir); if (!m) return;
      let force = false;
      if (m.protected) {
        if (!confirm(`⚠ ${m.name} is your DEFAULT or FALLBACK model.\n\nIf you delete it, the normal start buttons stop working until you download it again. Continue?`)) return;
        force = true;
      }
      if (!confirm(`Uninstall ${m.name}?\n\nDeletes ${m.files.length} file(s), ${GB(m.size)} on disk.\nFrees ${GB(m.frees)}${m.shared ? ` (${GB(m.shared)} is shared with another model folder and stays)` : ''}.\n\nThis cannot be undone; you can install it again later.`)) return;
      const r = await api({action: 'uninstall', dir: m.dir, confirm: true, force}); say(r.msg, 7000); load();
    }
  }

  setInterval(() => {
    if (!isOpen() || !V || V.job.status === 'running') return;
    getj('/api/models').then(v => {
      const newList = v.catalog.fetched !== V.catalog.fetched; V = v;
      if (newList) render(); else { renderInstalled(); renderJob(); }   // a fresh model list redraws everything
      card();
    }).catch(() => {});
  }, 30000);
  bindCard();
})();
