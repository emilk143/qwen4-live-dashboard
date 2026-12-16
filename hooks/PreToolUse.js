// Qwen Live kill guard. Cline PreToolUse hook (installed into Documents\Cline\Hooks by scripts\run-todo.ps1).
// Active only when QWEN_LOOP=1, which the TODO loop sets for the Cline it starts; other Cline use is not affected.
// Blocks run_commands that stop processes by name/wildcard/pipeline, or by an ID that
// belongs to a protected program, BEFORE the command runs: the command is replaced by a
// Write-Output that tells Qwen it was blocked, so the task keeps going.
const fs = require('fs');
const { execFileSync } = require('child_process');
const LOG = process.env.QWEN_KILLGUARD_LOG || '';
const MSG = 'Blocked by Qwen Live kill guard: stop processes only by the -Id your own command started. ' +
  'Never stop chrome, python, powershell, node, cmd, llama-server, ComfyUI, the dashboard or the loop. ' +
  'If a gate or test times out, report Blocked with the output instead.';

function log(s) { if (!LOG) return; try { fs.appendFileSync(LOG, `[${new Date().toISOString()}] ${s}\n`); } catch {} }

let raw = '';
try { raw = fs.readFileSync(0, 'utf8'); } catch {}
if (process.env.QWEN_LOOP !== '1') process.exit(0);
let payload; try { payload = JSON.parse(raw); } catch { process.exit(0); }

// find the tool call wherever the payload keeps it
function findCall(o, depth = 0) {
  if (!o || typeof o !== 'object' || depth > 6) return null;
  if (typeof o.name === 'string' && 'input' in o) return o;
  if (typeof o.toolName === 'string' && 'input' in o) return { name: o.toolName, input: o.input };
  for (const v of Object.values(o)) { const r = findCall(v, depth + 1); if (r) return r; }
  return null;
}
const call = findCall(payload);
if (!call || !/run_commands|execute_command|run_command/i.test(call.name)) process.exit(0);

function cmdList(input) {
  if (typeof input === 'string') return [input];
  if (Array.isArray(input)) return input;
  if (input && typeof input === 'object') {
    if ('commands' in input) return Array.isArray(input.commands) ? input.commands : [input.commands];
    if ('command' in input) return [input];
    if ('cmd' in input) return [input.cmd];
  }
  return [input];
}
const asText = c => typeof c === 'string' ? c : (c && typeof c === 'object')
  ? [c.command, ...(c.args || [])].filter(Boolean).join(' ') : String(c);

const KILL = /\b(Stop-Process|spps|kill|taskkill(\.exe)?|tskill|pskill|wmic\b[^\n]*\bprocess\b[^\n]*\b(delete|terminate|call)|Invoke-CimMethod[^\n]*Terminate|Remove-CimInstance)\b|\.Kill\s*\(/i;
const PROTECT = /llama-server|ollama|vllm|chrome|msedge|comfyui|main\.py --listen|server\.py|voice_server|run-todo|run-loop|\\cline|cline\.exe|cline\.cmd|claude/i;

// Process table (only read when a by-ID stop is about to be judged).
let PROCS = null;
function procs() {
  if (PROCS) return PROCS;
  try {
    const out = execFileSync('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command',
      "Get-CimInstance Win32_Process | % { [pscustomobject]@{p=[int]$_.ProcessId;q=[int]$_.ParentProcessId;n=''+$_.Name;c=''+$_.CommandLine;t=$_.CreationDate.ToFileTimeUtc()} } | ConvertTo-Json -Compress"],
      { encoding: 'utf8', timeout: 15000, windowsHide: true, maxBuffer: 64 * 1024 * 1024 });
    PROCS = new Map(JSON.parse(out).map(o => [o.p, o]));
  } catch { PROCS = new Map(); }
  return PROCS;
}
const isClineProc = o => o && (/^cline\.exe$/i.test(o.n) || (/^node\.exe$/i.test(o.n) && /[\\\/]cline[\\\/]|cline\.cmd|node_modules\\cline/i.test(o.c)) || (/^cmd\.exe$/i.test(o.n) && /cline\.cmd/i.test(o.c)));
// The Cline task this hook belongs to: the topmost Cline process above the hook.
function taskRoot() {
  const m = procs(); let cur = m.get(process.pid), root = null, guard = 0;
  while (cur && guard++ < 50) {
    if (isClineProc(cur)) root = cur;
    const par = m.get(cur.q);
    if (!par || par.t > cur.t) break;            // parent gone or PID reused
    if (/run-todo|run-loop/i.test(par.c)) break;   // stop at the loop itself
    cur = par;
  }
  return root;
}
// 'descendant': parent chain reaches the task root. 'orphan': chain breaks at a dead parent and the
// process was created after the task started (what Start-Process from a finished shell leaves).
function relation(pid, root) {
  const m = procs(); let cur = m.get(pid), guard = 0;
  if (!cur) return 'gone';
  const chainUp = new Set(); { let h = m.get(process.pid), g = 0; while (h && g++ < 50) { chainUp.add(h.p); const par = m.get(h.q); if (!par || par.t > h.t) break; h = par; } }
  if (chainUp.has(pid)) return 'ancestor';         // the hook's own chain: Cline itself, never
  while (cur && guard++ < 50) {
    const par = m.get(cur.q);
    if (root && cur.q === root.p) return 'descendant';
    if (!par || par.t > cur.t) return (root && m.get(pid).t > root.t) ? 'orphan' : 'outside';
    cur = par;
  }
  return 'outside';
}

function verdict(text) {
  if (!KILL.test(text)) return null;
  // anything piped into a stopper, any by-name / wildcard form, any WMI/.Kill() route
  if (/\|\s*(%\s*\{[^}]*)?(Stop-Process|spps|kill)\b/i.test(text)) return 'piped Stop-Process';
  if (/\b(Stop-Process|spps|kill)\b[^;|&\n]*-(Name|ProcessName|InputObject)\b/i.test(text)) return 'Stop-Process by name';
  if (/\btaskkill(\.exe)?\b[^;|&\n]*\/(IM|FI)\b/i.test(text)) return 'taskkill /IM or /FI';
  if (/\b(tskill|pskill)\b/i.test(text)) return 'tskill/pskill';
  if (/\bwmic\b|Invoke-CimMethod|Remove-CimInstance|\.Kill\s*\(/i.test(text)) return 'WMI/.Kill() process stop';
  if (/[*?]/.test((text.match(/\b(Stop-Process|spps|kill|taskkill)\b[^;|&\n]*/i) || [''])[0])) return 'wildcard';
  // by-ID forms: every ID must be numeric and not a protected program
  const ids = [];
  for (const m of text.matchAll(/\b(?:Stop-Process|spps|kill)\b([^;|&\n]*)/gi)) {
    const idm = m[1].match(/-Id\s+([\d,\s]+)/i) || m[1].match(/^\s+([\d,\s]+)/);
    if (!idm) return 'Stop-Process without a numeric -Id';
    ids.push(...idm[1].split(/[,\s]+/).filter(Boolean));
  }
  for (const m of text.matchAll(/\btaskkill(?:\.exe)?\b([^;|&\n]*)/gi)) {
    const pids = [...m[1].matchAll(/\/PID\s+(\d+)/gi)].map(x => x[1]);
    if (!pids.length) return 'taskkill without /PID';
    ids.push(...pids);
  }
  const root = ids.length ? taskRoot() : null;
  for (const id of ids) {
    if (!/^\d+$/.test(id)) return `non-numeric id ${id}`;
    const o = procs().get(Number(id));
    if (!o) continue;                                   // already gone: harmless
    const info = (o.n + ' ' + o.c).trim();
    const rel = relation(Number(id), root);
    if (rel === 'ancestor') return `process ${id} is part of the running Cline task`;
    if (rel === 'descendant' || (rel === 'orphan' && !PROTECT.test(info))) continue;   // started by this task
    return PROTECT.test(info) ? `protected process ${id} (${info.slice(0, 80)})`
                              : `process ${id} was not started by this task (${info.slice(0, 80)})`;
  }
  return null;
}

const list = cmdList(call.input);
const reasons = list.map(c => verdict(asText(c)));
if (!reasons.some(Boolean)) process.exit(0);

const safe = list.map((c, i) => reasons[i]
  ? `Write-Output 'KILL-GUARD: ${MSG.replace(/'/g, "''")} (${reasons[i].replace(/'/g, "''")})'` : c);
let override;
if (typeof call.input === 'string') override = safe[0];
else if (Array.isArray(call.input)) override = safe;
else if (call.input && 'commands' in call.input) override = { ...call.input, commands: Array.isArray(call.input.commands) ? safe : safe[0] };
else if (call.input && 'command' in call.input) override = { ...call.input, command: safe[0], args: [] };
else override = { commands: safe };

list.forEach((c, i) => { if (reasons[i]) log(`KILL-GUARD: blocked (${reasons[i]}): ${asText(c).slice(0, 300)}`); });
process.stdout.write(JSON.stringify({ overrideInput: override, errorMessage: 'KILL-GUARD: ' + MSG }));
