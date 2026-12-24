# Qwen Live TODO loop: hands-off coding with a local model (Qwen 4) through the Cline CLI.
# Each round starts a brand-new Cline task that does ONLY the next unchecked "- [ ]" item in <project>\TODO.md.
#
#   - Planning step: before an item's first try, the model writes .plan.md (2-5 steps, files, "Done when").
#   - Optional check command (loop.check_command in config.json). A checked item only counts if the check passes.
#   - Git: a passing item is committed. A failed try is undone: changed files go back to the last good commit
#     (TODO.md is kept), new files are MOVED to data\rejected\<time> (never deleted), with a patch of the try.
#   - Fresh retries: a failed try's retry is a new task that gets a short "what went wrong" note.
#   - A try is stopped when the same action repeats several times in a row.
#   - Needs you: an item that does not fit the project gets a '> Needs you: why | Try: ... | Try: ...' note and is
#     parked; the loop carries on with the other items and you pick a better wording in the dashboard later.
#   - Planning can judge an item TOO BIG and split it first. After the tries run out, the item is broken into 2 to 4
#     smaller '(split)' items (up to max_split_depth levels deep) or comes back to you; only an item that is still stuck
#     at the deepest level is set aside. The run stops after max_skips set-aside items or max_rounds rounds.
#   - A code map (.codemap.md, kept out of git) is written before each try; the model reviews its own diff before
#     ticking; a try that changed code without ticking gets one review task; a server drop waits up to 20 minutes
#     and does not count as a failed try.
#   - Verify, don't rebuild: planning first searches the code; a feature that already exists is checked and ticked
#     off ('Already done') instead of being built again.
#   - Lessons: after a failed or slow item the model writes a lesson to data\lessons\lessons.md.
#   - Media items (images, sound, music, video): when ComfyUI and Comfy MCP are set up, those items get the ComfyUI
#     tools; code items run without them so their prompt stays small. ComfyUI must be running for a media item.
#   - Vision: when the server has a vision projector loaded, Cline is told it may send screenshots.
#
#   powershell -ExecutionPolicy Bypass -File scripts\run-todo.ps1 -Project "D:\Projects\My Game"
#   powershell -ExecutionPolicy Bypass -File scripts\run-todo.ps1 -Project "D:\Projects\My Game" -MaxRounds 5
#
# Settings come from config.json at the repository root (or -Config). Stop with Ctrl+C, or with
# "Stop after this task" in the dashboard. Log: <project>\todo-run.log (the dashboard reads it).
param(
  [Parameter(Mandatory = $true)][string]$Project,
  [string]$Config = (Join-Path (Split-Path $PSScriptRoot) 'config.json'),
  [int]$MaxRounds = 0
)

$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot
function Resolve-CfgPath([string]$p) {
  if (-not $p) { return '' }
  $p = [Environment]::ExpandEnvironmentVariables($p)
  if ([IO.Path]::IsPathRooted($p)) { return $p } else { return (Join-Path $root $p) }
}
$cfg = if (Test-Path $Config) { Get-Content $Config -Raw -Encoding utf8 | ConvertFrom-Json } else { [pscustomobject]@{} }
$lc = $cfg.loop
function Get-Opt($name, $default) { if ($lc -and $null -ne $lc.$name -and "$($lc.$name)" -ne '') { $lc.$name } else { $default } }
if ($MaxRounds -le 0) { $MaxRounds = [int](Get-Opt 'max_rounds' 100) }
$RoundTimeout = [int](Get-Opt 'round_timeout_s' 1800)
$PlanTimeout  = [int](Get-Opt 'plan_timeout_s' 420)
$MaxAttempts  = [int](Get-Opt 'max_attempts' 2)
$MaxSplitDepth = [int](Get-Opt 'max_split_depth' 3)   # an item can be broken down this many levels deep (split, split 2, split 3)
$MaxSkips     = [int](Get-Opt 'max_skips' 8)          # stop the run after this many items had to be set aside
$tryMins      = [math]::Max(5, [int]($RoundTimeout / 60))
$Learn        = [bool](Get-Opt 'learn' $true)
$SlowMinutes  = [int](Get-Opt 'slow_minutes' 15)
$Plan         = [bool](Get-Opt 'plan' $true)
$UseGit       = [bool](Get-Opt 'use_git' $true)
$RepeatLimit  = [int](Get-Opt 'repeat_limit' 3)
$checkCommand = [string](Get-Opt 'check_command' '')
$RunCheck     = [bool]$checkCommand
$userName     = if ($cfg.user_name) { $cfg.user_name } else { 'the user' }
$serverUrl    = if ($cfg.server -and $cfg.server.url) { ($cfg.server.url.TrimEnd('/') -replace '/v1$', '') } else { 'http://127.0.0.1:8080' }
$apiKey       = if ($cfg.server -and $cfg.server.api_key) { $cfg.server.api_key } else { 'local' }

$data          = Resolve-CfgPath $(if ($cfg.data_dir) { $cfg.data_dir } else { 'data' })
$lessonsDir    = Join-Path $data 'lessons'
$lessonsFile   = Join-Path $lessonsDir 'lessons.md'
$retryNote     = Join-Path $lessonsDir 'retry-note.txt'
$steerDir      = Join-Path $data 'steer'
$stopFlag      = Join-Path $data 'stop-after-item.flag'
$rejectedRoot  = Join-Path $data 'rejected'
New-Item -ItemType Directory -Force $lessonsDir, $steerDir | Out-Null
if (-not (Test-Path $lessonsFile)) { Set-Content $lessonsFile "# Lessons`r`n" -Encoding utf8 }

$todo  = Join-Path $Project 'TODO.md'
$log   = Join-Path $Project 'todo-run.log'
$planFile = Join-Path $Project '.plan.md'
# {project} in the check command is replaced by the project folder.
$checkCmd = $checkCommand.Replace('{project}', $Project).Replace('{root}', $root)

function Add-LogLine([string]$line) {
  for ($i = 0; $i -lt 5; $i++) {
    try { [System.IO.File]::AppendAllText($log, ($line -replace "`0", '') + "`r`n", [System.Text.Encoding]::UTF8); return } catch { Start-Sleep -Milliseconds 200 }
  }
}
# Log rotation: between items, a log over 8 MB is renamed todo-run.<date-time>.log (kept, never
# deleted) and a new todo-run.log starts with a 'Log continued' line, so the dashboard still knows the run is going.
$script:runStartedAt = ''
function Invoke-LogRotate {
  try { $fi = Get-Item -LiteralPath $log -ErrorAction Stop } catch { return }
  if ($fi.Length -lt 8MB) { return }
  $old = Join-Path $Project ("todo-run.{0}.log" -f (Get-Date -Format 'yyyyMMdd-HHmmss'))
  try { Move-Item -LiteralPath $log -Destination $old -ErrorAction Stop } catch { return }
  Add-LogLine ("[{0}] === Log continued (run started {1}; earlier lines are in {2}) ===" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $script:runStartedAt, (Split-Path $old -Leaf))
}
function Write-Log([string]$msg) {
  $line = "[{0}] {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $msg
  Write-Host $line -ForegroundColor Yellow
  Add-LogLine $line
}
try { Start-Transcript -Path (Join-Path $Project 'todo-run-console.log') -Append | Out-Null } catch {}

function Test-Url([string]$url) {
  try { Invoke-WebRequest $url -TimeoutSec 10 -UseBasicParsing | Out-Null; $true } catch { $false }
}
# The next unchecked item. Items with a "> Needs you:" note (waiting on you) or a "> Blocked: skipped by the loop" note
# are passed over, so the model keeps working on the rest. The dashboard's "fresh start" clears those Blocked notes.
function Get-NextItem {
  $lines = @(Get-Content $todo -Encoding utf8)
  for ($i = 0; $i -lt $lines.Count; $i++) {
    if ($lines[$i] -match '^\s*- \[ \]\s*(.+)$') {
      $text = $Matches[1].Trim(); $parked = $false
      for ($j = $i + 1; $j -lt $lines.Count -and $lines[$j] -match '^\s+\S'; $j++) {
        if ($lines[$j] -match '^\s*> (Needs you:|Blocked: skipped by the loop)') { $parked = $true }
      }
      if (-not $parked) { return $text }
    }
  }
  return $null
}
# Unchecked items that are parked (waiting on you or skipped), for the end-of-run summary.
function Get-ParkedItems {
  $lines = @(Get-Content $todo -Encoding utf8); $out = @()
  for ($i = 0; $i -lt $lines.Count; $i++) {
    if ($lines[$i] -match '^\s*- \[ \]\s*(.+)$') {
      $text = $Matches[1].Trim()
      for ($j = $i + 1; $j -lt $lines.Count -and $lines[$j] -match '^\s+\S'; $j++) {
        if ($lines[$j] -match '^\s*> (Needs you:|Blocked: skipped by the loop)') { $out += $text; break }
      }
    }
  }
  return ,$out
}
# True while this exact item is still unchecked in TODO.md.
function Test-ItemOpen([string]$Item) {
  foreach ($l in Get-Content $todo -Encoding utf8) { if ($l -match '^\s*- \[ \]\s*(.+)$' -and $Matches[1].Trim() -eq $Item) { return $true } }
  return $false
}
# Adds one note line under an unchecked item.
function Add-ItemNote([string]$Item, [string]$Note) {
  $lines = [System.Collections.Generic.List[string]](Get-Content $todo -Encoding utf8)
  for ($i = 0; $i -lt $lines.Count; $i++) { if ($lines[$i] -match '^\s*- \[ \]\s*(.+)$' -and $Matches[1].Trim() -eq $Item) { $lines.Insert($i + 1, "  > $Note"); break } }
  [System.IO.File]::WriteAllLines($todo, [string[]]$lines, (New-Object System.Text.UTF8Encoding($false)))
}
# A map of the code (files, classes and functions with line numbers, and the tests) so the model does not spend the
# try searching. Covers Python, JavaScript/TypeScript, GDScript, C#, Lua, Go and Rust. Written to .codemap.md.
$codeMapDirs = '\\(\.git|node_modules|__pycache__|\.venv|venv|build|dist|_inbox|\.godot|bin|obj|target)(\\|$)'
function Write-CodeMap {
  $map = Join-Path $Project '.codemap.md'
  $out = New-Object System.Collections.Generic.List[string]
  $out.Add('# Code map (made by the TODO loop before each try; do not edit)')
  $files = @(Get-ChildItem $Project -File -Recurse -ErrorAction SilentlyContinue |
    Where-Object { $_.Extension -match '^\.(py|js|mjs|ts|tsx|jsx|gd|cs|lua|go|rs)$' -and $_.FullName.Substring($Project.Length) -notmatch $codeMapDirs -and $_.Length -lt 400KB } |
    Sort-Object FullName | Select-Object -First 300)
  $isTest = { param($n) $n -match '(^test_|_test\.|\.test\.|\.spec\.)' }
  $tests = @($files | Where-Object { & $isTest $_.Name } | ForEach-Object { $_.FullName.Substring($Project.Length).TrimStart('\') })
  $out.Add('Use it to find where things are instead of searching. Tests (copy one as a template for a new test): ' + $(if ($tests) { ($tests | Select-Object -First 40) -join ', ' } else { 'none yet' }))
  $re = '^(\s*)(?:export\s+)?(?:default\s+)?(?:public\s+|private\s+|protected\s+|internal\s+|static\s+|async\s+|pub\s+)*(def|class|func|function|fn|interface|struct|enum|class_name)\s+([A-Za-z_]\w*)'
  foreach ($f in $files | Where-Object { -not (& $isTest $_.Name) }) {
    $lines = @(Get-Content $f.FullName -Encoding utf8 -ErrorAction SilentlyContinue)
    $out.Add(''); $out.Add("## $($f.FullName.Substring($Project.Length).TrimStart('\')) ($($lines.Count) lines)")
    for ($i = 0; $i -lt $lines.Count; $i++) {
      if ($lines[$i] -match $re) { $out.Add(('{0}- {1} {2}  (line {3})' -f $Matches[1], $Matches[2], $Matches[3], ($i + 1))) }
      elseif ($lines[$i] -match '^(?:export\s+)?(?:const|let)\s+([A-Za-z_]\w*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|\w+)\s*=>') { $out.Add(('- function {0}  (line {1})' -f $Matches[1], ($i + 1))) }
      elseif ($lines[$i] -match '^([A-Z][A-Z0-9_]{2,})\s*=') { $out.Add(('- const {0}  (line {1})' -f $Matches[1], ($i + 1))) }
    }
    if ($out.Count -gt 4000) { $out.Add('(map cut here to keep it short)'); break }
  }
  [System.IO.File]::WriteAllLines($map, [string[]]$out, (New-Object System.Text.UTF8Encoding($false)))
  if ($UseGit) {
    $ex = Join-Path $Project '.git\info\exclude'
    foreach ($n in '.codemap.md', '.split.md', '.goal-review.md', '.plan.md', '.plan-context.md', '.findings.md', '.task.md') {
      if ((Test-Path (Split-Path $ex)) -and -not ((Test-Path $ex) -and (Select-String -Path $ex -SimpleMatch $n -Quiet))) { Add-Content $ex $n }
    }
    # The helper files must not be tracked either (a project may have committed one by hand).
    $tracked = @(Invoke-Git ls-files -- .codemap.md .split.md .goal-review.md .plan.md .plan-context.md .findings.md .task.md | Where-Object { $_ })
    if ($tracked.Count -gt 0) { Invoke-Git rm -q --cached -- @tracked | Out-Null; Invoke-Git commit -q -m 'Loop: stop tracking its own helper files' | Out-Null }
  }
}
# Ready-made headless test helper for pygame projects (tools\qtest.py): copied in once, then it belongs to the project.
function Add-QTest {
  $qt = Join-Path $Project 'qtest.py'; $qtSrc = Join-Path $root 'tools\qtest.py'
  if ((Get-Opt 'add_qtest' $true) -and -not (Test-Path $qt) -and (Test-Path $qtSrc) -and (Get-ChildItem $Project -Recurse -File -Filter '*.py' -ErrorAction SilentlyContinue | Select-Object -First 200 | Select-String -Pattern '^\s*import pygame|^\s*from pygame' -List -Quiet)) {
    Copy-Item $qtSrc $qt
    if ($UseGit) { Invoke-Git add qtest.py | Out-Null; Invoke-Git commit -q -m 'Loop: add qtest.py (headless test helper)' -- qtest.py | Out-Null }
    Write-Log '  added qtest.py, the ready-made headless test helper'
  }
}
# An item that obviously has several parts (a/b/c, numbered steps, a chain of arrows, or very long) is split before its
# first try instead of after two failures.
function Test-MultiPart([string]$Item) {
  if ((Get-SplitDepth $Item) -gt 0) { return $false }
  if ($Item -match '\(a\).*\(b\)|(^|\s)a\).*\sb\)') { return $true }
  if ($Item -match '(^|\s)1[.)]\s.*\s2[.)]\s') { return $true }
  if (([regex]::Matches($Item, '→|->|=>')).Count -ge 3) { return $true }
  return ($Item.Length -gt 1300)
}
# How many times an item has already been broken down: "... (split)" = 1, "... (split 2)" = 2.
function Get-SplitDepth([string]$Item) {
  if ($Item -match '\(split (\d+)\)\s*$') { return [int]$Matches[1] }
  if ($Item -match '\(split\)\s*$') { return 1 }
  return 0
}
# Replaces an unchecked item (and its note lines) with smaller unchecked items, marked with their split depth.
function Set-SplitItems([string]$Item, [string[]]$Parts) {
  $depth = (Get-SplitDepth $Item) + 1
  $tag = if ($depth -le 1) { ' (split)' } else { " (split $depth)" }
  $clean = @($Parts | ForEach-Object { ($_ -replace '^\s*(?:- \[[ xX]\]\s*|[-*]\s+|\d+[.)]\s+)', '' -replace '\s*\(split(?: \d+)?\)\s*$', '').Trim() } | Where-Object { $_.Length -gt 8 })
  if ($clean.Count -lt 2) { return $false }
  $lines = [System.Collections.Generic.List[string]](Get-Content $todo -Encoding utf8)
  for ($i = 0; $i -lt $lines.Count; $i++) {
    if ($lines[$i] -match '^\s*- \[ \]\s*(.+)$' -and $Matches[1].Trim() -eq $Item) {
      $j = $i + 1; while ($j -lt $lines.Count -and $lines[$j] -match '^\s+\S') { $j++ }
      $lines.RemoveRange($i, $j - $i)
      $lines.InsertRange($i, [string[]]@($clean | ForEach-Object { "- [ ] $_$tag" }))
      [System.IO.File]::WriteAllLines($todo, [string[]]$lines, (New-Object System.Text.UTF8Encoding($false)))
      if ($UseGit) { Invoke-Git add TODO.md | Out-Null; Invoke-Git commit -q -m "Loop: broke an item into $($clean.Count) smaller ones" | Out-Null }
      return $true
    }
  }
  return $false
}
# Asks the model (no code changes) to break an item into smaller ones. It writes .split.md; the loop edits TODO.md itself.
# Returns 'split', 'needs' or 'none'.
function Invoke-Split([string]$Item, [string]$Why) {
  $splitFile = Join-Path $Project '.split.md'
  if (Test-Path $splitFile) { Remove-Item $splitFile -Force }
  Write-CodeMap
  # Code-aware split: each piece = one file, at most two functions, one ready-to-run check; test work test-first.
  if ($DirectPlan) {
    $pa = @('--mode', 'split', ('--why=' + ($Why -replace '"', "'")))
    if (Test-Path $retryNote) { $pa += @('--retry-file', $retryNote) }
    $cs = Invoke-Planner $pa $Item
    if ($cs -and $cs.status -in 'split', 'needs' -and (Test-Path $splitFile)) {
      $out = @(Get-Content $splitFile -Encoding utf8 | Where-Object { $_.Trim() })
      Remove-Item $splitFile -Force -ErrorAction SilentlyContinue
      if ($cs.status -eq 'needs' -and "$($out[0])" -match '^\s*NEEDS YOU:\s*(.+)$') {
        [void](Add-NeedsNote $Item $Matches[1].Trim()); if ($UseGit) { Invoke-Git add TODO.md | Out-Null; Invoke-Git commit -q -m 'Loop: item needs the user' | Out-Null }; return 'needs'
      }
      if (Set-SplitItems $Item $out) { Write-Log "  code-aware split: $($out.Count) pieces in $($cs.secs) s"; return 'split' }
    } elseif ($cs -and $cs.status -eq 'keep') { Write-Log '  code-aware split: one try can do it'; return 'none' }
    elseif ($cs) { Write-Log "  code-aware split gave nothing usable ($(Get-ShortText $cs.why 120)); trying the split task" }
  }
  $sp = "BREAK DOWN ONLY, do not change any code file and do not edit TODO.md. This TODO item needs to be broken into smaller items: $(ConvertTo-PromptText $Item) ### Why: $(ConvertTo-PromptText $Why) ### " +
    "Read .codemap.md and only the code you need. Then write the file .split.md in this folder with 2 to 4 lines, each starting with - and each ONE small change that one $tryMins-minute try can finish and test: " +
    'say which file or screen, what to change, and end with how to verify it (a test or a visible result). Put them in the order they must be done; together they must do everything the item asks, nothing more. ' +
    "If the item is already ONE small change that one try can finish, write only the line: KEEP. " +
    "ONLY if the item does not fit this project or truly needs a decision from the user, write instead ONE line: 'NEEDS YOU: <why> | Try: <option 1> | Try: <option 2>'. End with a one-line summary."
  Invoke-ClineTask -Cwd $Project -Prompt $sp -Timeout $PlanTimeout -WatchRepeats $true
  if ($UseGit) { $stray = @(Invoke-Git status --porcelain | Where-Object { $_ -and $_ -notmatch '\s(TODO|\.split)\.md$' }); if ($stray.Count -gt 0) { Undo-FailedTry 'breakdown' } }
  if (-not (Test-Path $splitFile)) { return 'none' }
  $out = @(Get-Content $splitFile -Encoding utf8 | Where-Object { $_.Trim() })
  Remove-Item $splitFile -Force -ErrorAction SilentlyContinue
  $needs = $out | Where-Object { $_ -match '^\s*NEEDS YOU:\s*(.+)$' } | Select-Object -First 1
  if ($needs -and $needs -match '^\s*NEEDS YOU:\s*(.+)$') {
    [void](Add-NeedsNote $Item $Matches[1].Trim())
    if ($UseGit) { Invoke-Git add TODO.md | Out-Null; Invoke-Git commit -q -m 'Loop: item needs the user' | Out-Null }
    return 'needs'
  }
  $parts = @($out | Where-Object { $_ -match '^\s*(?:-|\*|\d+[.)])\s+\S' })
  if (Set-SplitItems $Item $parts) { return 'split' }
  return 'none'
}
# Lessons cleanup: when the lessons grow (or the dashboard asks), Qwen merges and trims them. The header and the
# standing rules are kept word for word (Qwen only sees the numbered lessons), the old file is backed up, and the
# result is only used when it still looks like a lessons list. At most once a day unless asked.
function Invoke-LessonsCleanup {
  if (-not (Test-Path $lessonsFile)) { return }
  $flag = Join-Path $lessonsDir 'cleanup-now.flag'; $stampFile = Join-Path $lessonsDir 'last-cleanup.txt'
  $all = [System.IO.File]::ReadAllLines($lessonsFile, [System.Text.Encoding]::UTF8)
  $first = -1; for ($i = 0; $i -lt $all.Count; $i++) { if ($all[$i] -match '^1\.\s') { $first = $i; break } }
  if ($first -lt 0) { return }
  $head = $all[0..($first - 1)]; $body = $all[$first..($all.Count - 1)]
  $count = @($body | Where-Object { $_ -match '^\d+\.\s' }).Count
  $bodyLen = ($body -join "`n").Length
  $asked = Test-Path $flag
  $recent = (Test-Path $stampFile) -and ((Get-Date) - (Get-Item $stampFile).LastWriteTime).TotalHours -lt 24
  if (-not $asked -and ($recent -or ($count -le 28 -and $bodyLen -le 10000))) { return }
  if ($asked) { Remove-Item $flag -Force -ErrorAction SilentlyContinue }
  Set-Content $stampFile (Get-Date -Format s)
  $bak = Join-Path $lessonsDir 'backups'; New-Item -ItemType Directory -Force $bak | Out-Null
  Copy-Item $lessonsFile (Join-Path $bak ("lessons-{0}.md" -f (Get-Date -Format 'yyyyMMdd-HHmmss'))) -Force
  $work = Join-Path $lessonsDir 'cleanup.md'
  [System.IO.File]::WriteAllLines($work, [string[]]$body, (New-Object System.Text.UTF8Encoding($false)))
  Write-Log "  lessons cleanup: $count lessons, asking the model to merge and trim them..."
  $cp = 'LESSONS CLEANUP ONLY. cleanup.md in this folder is a numbered list of lessons a coding agent learned from failed tasks. ' +
    'Rewrite cleanup.md as a tighter list: merge lessons that say the same thing, drop ones that are too specific to one old bug to help again, ' +
    'shorten each to at most three sentences, keep every concrete command, file name or number that makes a lesson useful, keep the (Dec N) dates, ' +
    'and number them 1, 2, 3... with at most 22 lessons, most useful first. Do not add new lessons. Edit only cleanup.md, do not run any commands, then end with a one-line summary.'
  Invoke-ClineTask -Cwd $lessonsDir -Prompt $cp -Timeout 600 -WatchRepeats $false
  $new = @(Get-Content $work -Encoding utf8)
  $newCount = @($new | Where-Object { $_ -match '^\d+\.\s' }).Count
  $newLen = ($new -join "`n").Length
  Remove-Item $work -Force -ErrorAction SilentlyContinue
  if ($newCount -lt 6 -or $newCount -gt 30 -or $newLen -lt ($bodyLen * 0.3) -or $newLen -gt $bodyLen) {
    Write-Log "  lessons cleanup: the result did not look right ($newCount lessons); kept the old lessons"
    return
  }
  [System.IO.File]::WriteAllLines($lessonsFile, [string[]]($head + $new), (New-Object System.Text.UTF8Encoding($false)))
  Write-Log "  lessons cleanup: $count lessons became $newCount ($bodyLen -> $newLen characters); backup in lessons\backups"
}

# ------------------------------------------------------------------ planning: always work with a plan
# 1) planner.py gathers the code that matters and gets the plan in ONE direct request (no tools, no searching);
# 2) if that fails, the Cline planning task; 3) last resort, a basic plan built from the item text.
# The plan's type is written on its last line so the dashboard and the log can show it.
$planner = Join-Path $PSScriptRoot 'planner.py'
$DirectPlan = [bool](Get-Opt 'direct_plan' $true)
function Get-PythonExe {
  if ($script:pyExe) { return $script:pyExe }
  $c = Get-Command python -ErrorAction SilentlyContinue | Where-Object { $_.Source -notmatch 'WindowsApps' } | Select-Object -First 1
  $script:pyExe = if ($c) { $c.Source } elseif (Get-Command py -ErrorAction SilentlyContinue) { 'py' } else { '' }
  return $script:pyExe
}
# Common arguments for every planner.py call: the server, model, try length, check command and history file.
$historyFile = Join-Path $data 'history\tries.jsonl'
function Get-PlannerArgs {
  $pa = @('--url', $serverUrl, '--model', $model, '--minutes', "$tryMins", '--history', $historyFile)
  if ($RunCheck) { $pa += @('--check', $checkCmd) }
  if ($serverCtx -gt 0) { $pa += @('--budget', "$([math]::Max(20000, [math]::Min(90000, [int]($serverCtx * 4 * 0.5))))") }
  return $pa
}
function Invoke-Planner([string[]]$PlannerArgs, [string]$Item) {
  if (-not (Test-Path $planner)) { return $null }
  $py = Get-PythonExe; if (-not $py) { return $null }
  $tmp = Join-Path $env:TEMP 'qwen-plan'; New-Item -ItemType Directory -Force $tmp | Out-Null
  $itemFile = Join-Path $tmp 'item.txt'; [System.IO.File]::WriteAllText($itemFile, $Item, (New-Object System.Text.UTF8Encoding($false)))
  $pa = @($planner, '--project', $Project, '--item-file', $itemFile) + (Get-PlannerArgs) + $PlannerArgs
  if ($py -eq 'py') { $pa = @('-3') + $pa }
  $env:QWEN_API_KEY = $apiKey
  $ErrorActionPreference = 'Continue'
  $last = & $py @pa 2>&1 | ForEach-Object { "$_" } | Select-Object -Last 1
  $ErrorActionPreference = 'Stop'
  Remove-Item Env:\QWEN_API_KEY -ErrorAction SilentlyContinue
  try { return ($last | ConvertFrom-Json) } catch { return $null }
}
# History: every try is recorded (data\history\tries.jsonl, never committed); look-alikes of past failures are split up front.
function Add-TryHistory([string]$Item, [string]$Result, [string]$Mins, [string]$Why, [int]$Attempt) {
  # '--why=<text>' as one argument: Windows PowerShell drops an empty '' argument, so a pass (empty why) made argparse fail
  # and passes were not recorded in the try history.
  [void](Invoke-Planner @('--mode', 'record', '--result', $Result, '--mins', "$Mins", ('--why=' + ($Why -replace '"', "'")), '--attempt', "$Attempt") $Item)
}
# learn.py: playbook recipe + training example after a pass, direct lessons, weekly consolidation, daily self-review.
$learnPy = Join-Path $PSScriptRoot 'learn.py'
function Invoke-Learn([string[]]$LearnArgs, [string]$Item) {
  if (-not (Test-Path $learnPy)) { return $null }
  $py = Get-PythonExe; if (-not $py) { return $null }
  $tmp = Join-Path $env:TEMP 'qwen-plan'; New-Item -ItemType Directory -Force $tmp | Out-Null
  $itemFile = Join-Path $tmp 'learn-item.txt'; [System.IO.File]::WriteAllText($itemFile, "$Item", (New-Object System.Text.UTF8Encoding($false)))
  $la = @($learnPy) + $LearnArgs + @('--project', $Project, '--item-file', $itemFile, '--data', $data, '--url', $serverUrl, '--model', $model)
  if ($py -eq 'py') { $la = @('-3') + $la }
  $env:QWEN_API_KEY = $apiKey
  $ErrorActionPreference = 'Continue'
  $last = & $py @la 2>&1 | ForEach-Object { "$_" } | Select-Object -Last 1
  $ErrorActionPreference = 'Stop'
  Remove-Item Env:\QWEN_API_KEY -ErrorAction SilentlyContinue
  try { return ($last | ConvertFrom-Json) } catch { return $null }
}
# After a failed try in a Python project: does the work it left behind fail in a way we can show exactly? Runs the
# changed test files (60 s each) or compiles the changed .py files, and returns @{cmd; out} for the first that fails.
function Get-FailingRun {
  $py = Get-PythonExe; if (-not $py -or $py -eq 'py') { return $null }
  $changed = @(Invoke-Git status --porcelain | ForEach-Object { ($_.Substring(3)).Trim('"') } | Where-Object { $_ -match '\.py$' -and (Test-Path (Join-Path $Project $_)) })
  if ($changed.Count -eq 0) { return $null }
  $tests = @($changed | Where-Object { (Split-Path $_ -Leaf) -match '(_test|_check)\.py$|^test_' })
  $runs = @()
  foreach ($t in $tests) { $runs += ,@("python $t", @("`"$t`"")) }
  foreach ($c in $changed) { $runs += ,@("python -m py_compile $c", @('-m', 'py_compile', "`"$c`"")) }
  foreach ($r in $runs) {
    $outFile = Join-Path $env:TEMP 'qwen-plan\run-out.txt'; $errFile = Join-Path $env:TEMP 'qwen-plan\run-err.txt'
    New-Item -ItemType Directory -Force (Split-Path $outFile) | Out-Null
    $env:SDL_VIDEODRIVER = 'dummy'; $env:SDL_AUDIODRIVER = 'dummy'
    $pr = Start-Process $py -ArgumentList $r[1] -WorkingDirectory $Project -NoNewWindow -PassThru -RedirectStandardOutput $outFile -RedirectStandardError $errFile
    $null = $pr.Handle   # Windows only fills ExitCode later if the handle was read while the process ran
    if (-not $pr.WaitForExit(60000)) { try { $pr.Kill() } catch { }; return @{ cmd = $r[0]; out = "it did not finish within 60 seconds (it hangs)" } }
    $pr.WaitForExit(); $code = $pr.ExitCode
    if ($null -ne $code -and $code -ne 0) {
      $out = @(Get-Content $outFile, $errFile -ErrorAction SilentlyContinue | Where-Object { $_ -notmatch '^pygame-ce|^Hello from the pygame' } | Select-Object -Last 25)
      return @{ cmd = $r[0]; out = ($out -join "`n") }
    }
  }
  return $null
}
# Shared tools that live outside the project's git (a check script, a test helper) cannot be restored by an undo.
# Put known-good copies in <dashboard folder>\tools-backup; whenever a try changed one, the loop puts it back (the
# changed copy is kept in <data>\changed-tools). Where the live copies are: loop.tools_dir (default <dashboard folder>\tools).
$toolsBackup = Join-Path $root 'tools-backup'
$toolsLive = $(if ((Get-Opt 'tools_dir' '')) { Resolve-CfgPath (Get-Opt 'tools_dir' '') } else { Join-Path $root 'tools' })
function Restore-LoopTools {
  if (-not (Test-Path $toolsBackup)) { return }
  foreach ($b in Get-ChildItem $toolsBackup -File) {
    $live = Join-Path $toolsLive $b.Name
    $same = (Test-Path $live) -and ((Get-FileHash $live).Hash -eq (Get-FileHash $b.FullName).Hash)
    if (-not $same) {
      if (Test-Path $live) {
        $keep = Join-Path $data ('changed-tools\' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + $b.Name)
        New-Item -ItemType Directory -Force (Split-Path $keep) | Out-Null; Copy-Item $live $keep -Force
      }
      New-Item -ItemType Directory -Force $toolsLive | Out-Null
      Copy-Item $b.FullName $live -Force
      Write-Log "  restored the shared tool $($b.Name): a try had changed it (the changed copy is in $(Join-Path $data 'changed-tools'))"
    }
  }
}
function Invoke-DirectPlan([string]$Item, [string]$PrevPlan, [string]$Steer) {
  if (-not $DirectPlan) { return $null }
  $pa = @()
  if (Test-Path $retryNote) { $pa += @('--retry-file', $retryNote) }
  if ($PrevPlan -and (Test-Path $PrevPlan)) { $pa += @('--prev-plan', $PrevPlan) }
  if ($Steer) { $nf = Join-Path $env:TEMP 'qwen-plan\note.txt'; New-Item -ItemType Directory -Force (Split-Path $nf) | Out-Null; [System.IO.File]::WriteAllText($nf, $Steer, (New-Object System.Text.UTF8Encoding($false))); $pa += @('--note-file', $nf) }
  $r = Invoke-Planner $pa $Item
  if (-not $r) { Write-Log '  planner gave no result' }
  return $r
}
function Add-PlanType([string]$type) {
  if (Test-Path $planFile) { Add-Content -Path $planFile -Value "`n(plan type: $type)" -Encoding utf8 }
}
function New-AutoPlan([string]$Item) {
  # The item's own "verify ..." clause becomes the check of step 1.
  $verify = if ($Item -match '(?i)\b(verify|verified|check|test)\b[^;)]*?(?=\.(\s|$)|;|\)|$)') { $Matches[0] } else { 'the change works and its test passes' }
  $last = if ($RunCheck) { "2. Run the project check: $checkCmd Done when: it passes" } else { '2. Run the tests that cover this change, one test file per command. Done when: they all pass' }
  $lines = @('PLAN:', "1. Do the item: $Item Done when: $verify.", $last, '', '(plan type: auto)')
  [System.IO.File]::WriteAllLines($planFile, [string[]]$lines, (New-Object System.Text.UTF8Encoding($false)))
}

function Test-ServerUp { (Test-Url "$serverUrl/health") -or (Test-Url "$serverUrl/v1/models") }
# Waits (up to $Minutes) for the model server instead of giving up, e.g. while it restarts or switches mode.
function Wait-ForServer([int]$Minutes = 20) {
  if (Test-ServerUp) { return $true }
  Write-Log "  the model server is not answering; waiting up to $Minutes min for it to come back..."
  $until = (Get-Date).AddMinutes($Minutes)
  while ((Get-Date) -lt $until) {
    Start-Sleep -Seconds 30
    if (Test-ServerUp) { Write-Log '  the model server is back; carrying on.'; Start-Sleep -Seconds 10; return $true }
  }
  return $false
}
function Get-ShortText([string]$t, [int]$n = 100) { if ($t.Length -gt $n) { $t.Substring(0, $n) + '...' } else { $t } }
# Prompts go to cline.cmd as one argument: one line, no double quotes (Windows PowerShell 5.1 mangles them).
function ConvertTo-PromptText([string]$t) { ($t -replace '"', "'" -replace '[\r\n]+', ' ').Trim() }
# The saved lessons go into every coding task: the standing rules (paragraphs starting '**Standing rule'), the lessons
# of the model that is working (numbered, see lessonbook.py) and the shared ones ("- " lines), cut to loop.lessons_chars characters (0 = leave them out). Nothing is written to
# the user's own Cline settings or to the project.
$LessonsChars = [int](Get-Opt 'lessons_chars' 6000)
# Kill guard (loop.kill_guard, default on): Cline is started with QWEN_LOOP=1, and hooks\PreToolUse.js is installed as
# Cline's PreToolUse hook (Documents\Cline\Hooks). It replaces a command that would stop processes by name, wildcard or
# pipeline, or by the ID of a program the task did not start (the model server, ComfyUI, the dashboard, the browser...),
# with a message telling the model so. Other Cline use is not affected (the hook does nothing without QWEN_LOOP=1). A
# PreToolUse hook of your own is never replaced; the loop then only stops a try that runs such a command.
$KillGuard = [bool](Get-Opt 'kill_guard' $true)
$KeepWork = [bool](Get-Opt 'keep_work' $true)   # carry unfinished but working code into the next try
if ($KillGuard) {
  $env:QWEN_LOOP = '1'; $env:QWEN_KILLGUARD_LOG = Join-Path $data 'killguard.log'
  try {
    $hookSrc = Join-Path $root 'hooks\PreToolUse.js'
    $hookDir = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'Cline\Hooks'
    $hookDst = Join-Path $hookDir 'PreToolUse.js'
    if (Test-Path $hookSrc) {
      $mine = (Test-Path $hookDst) -and ((Get-Content $hookDst -Raw -Encoding utf8) -match 'Qwen Live kill guard. Cline PreToolUse hook')
      if (-not (Test-Path $hookDst) -or ($mine -and (Get-Content $hookDst -Raw -Encoding utf8) -ne (Get-Content $hookSrc -Raw -Encoding utf8))) {
        New-Item -ItemType Directory -Force $hookDir | Out-Null; Copy-Item $hookSrc $hookDst -Force
      } elseif (-not $mine) { $script:killGuardNote = 'you have your own Cline PreToolUse hook, so the kill guard hook was not installed' }
    }
  } catch { $script:killGuardNote = "could not install the kill guard hook: $($_.Exception.Message)" }
} else { Remove-Item env:QWEN_LOOP -ErrorAction SilentlyContinue }
# loop.rules_file: an optional rules file (e.g. rules/code-standards.md) given in full before the lessons.
$rulesFile = [string](Get-Opt 'rules_file' 'rules/code-standards.md')
if ($rulesFile -and -not [System.IO.Path]::IsPathRooted($rulesFile)) { $rulesFile = Join-Path $root $rulesFile }
function Get-RulesText {
  if (-not $rulesFile -or -not (Test-Path $rulesFile)) { return '' }
  $parts = @(); $cur = ''
  foreach ($l in [System.IO.File]::ReadAllLines($rulesFile, [System.Text.Encoding]::UTF8)) {
    if ($l -match '^##\s+(.+)$') { if ($cur) { $parts += $cur }; $cur = $Matches[1].Trim() + ':' }
    elseif ($cur -and $l.Trim()) { $cur += ' ' + $l.Trim() }
  }
  if ($cur) { $parts += $cur }
  return (ConvertTo-PromptText (($parts | ForEach-Object { "- $_" }) -join ' '))
}
function Get-LessonsText {
  if ($LessonsChars -le 0 -or -not (Test-Path $lessonsFile)) { return '' }
  $rules = @(); $lessons = @(); $shared = @(); $inShared = $false
  foreach ($l in [System.IO.File]::ReadAllLines($lessonsFile, [System.Text.Encoding]::UTF8)) {
    if ($l -match '^\*\*Standing rule') { $rules += $l.Trim() }
    elseif ($l -match '^SHARED LESSONS') { $inShared = $true }
    elseif ($l -match '^(RULES FOR|LESSONS OF) ') { $inShared = $false }
    elseif ($inShared -and $l -match '^- \S') { $shared += $l.Substring(2).Trim() }   # lessons every model gets
    elseif ($l -match '^\s*\d+\.\s+\S') { $lessons += $l.Trim() }
    elseif ($l.Trim() -and $lessons.Count -gt 0 -and $l -match '^\s+\S') { $lessons[-1] += ' ' + $l.Trim() }
  }
  if ($rules.Count + $lessons.Count + $shared.Count -eq 0) { return '' }
  $out = ''
  foreach ($x in ($rules + $lessons + $shared)) {
    if (($out.Length + $x.Length) -gt $LessonsChars) { break }
    $out += ' ' + ($x -replace '\*\*', '')
  }
  return (ConvertTo-PromptText $out)
}

# ------------------------------------------------------------------ git
function Invoke-Git {
  $ErrorActionPreference = 'Continue'
  $out = & git -C $Project @args 2>&1 | ForEach-Object { "$_" }
  $script:gitExit = $LASTEXITCODE
  $out
}
function Initialize-Git {
  if (-not (Test-Path (Join-Path $Project '.git'))) {
    Invoke-Git init -q | Out-Null
    Invoke-Git config user.name 'Qwen TODO loop' | Out-Null
    Invoke-Git config user.email 'qwen-loop@localhost' | Out-Null
    Invoke-Git config core.autocrlf false | Out-Null
    Invoke-Git add -A | Out-Null
    Invoke-Git commit -q -m 'Baseline before the TODO loop' | Out-Null
    Write-Log "git: created the repository with a baseline commit"
  }
  if (-not (Invoke-Git config user.email)) {   # no git name on this PC: commits would fail, so the loop signs its own (your git settings stay as they are)
    $env:GIT_AUTHOR_NAME = 'Qwen TODO loop'; $env:GIT_AUTHOR_EMAIL = 'qwen-loop@localhost'
    $env:GIT_COMMITTER_NAME = $env:GIT_AUTHOR_NAME; $env:GIT_COMMITTER_EMAIL = $env:GIT_AUTHOR_EMAIL
  }
  if (@(Invoke-Git status --porcelain).Count -gt 0) {
    Invoke-Git add -A | Out-Null
    Invoke-Git commit -q -m 'Snapshot at loop start (changes made outside the loop)' | Out-Null
    Write-Log 'git: committed changes made outside the loop as a snapshot'
  }
}
function Save-Success([string]$Item) {
  $changed = @(Invoke-Git status --porcelain | Where-Object { $_ -notmatch '\sTODO\.md$' })
  if ($changed.Count -eq 0) { Write-Log '  note: only TODO.md changed in this item (no code changes)' }
  Invoke-Git add -A | Out-Null
  Invoke-Git commit -q -m (("Done: " + (Get-ShortText $Item 120)) -replace '"', '') | Out-Null
  $hash = (Invoke-Git rev-parse --short HEAD | Select-Object -First 1)
  Write-Log "  git: committed $hash ($($changed.Count) file(s) besides TODO.md)"
}
# Undo a failed try. TODO.md is kept (it holds Blocked notes and any edits made by hand).
# Nothing is deleted: a patch of the try and every new file are moved to _scratch\rejected\<time>.
function Undo-FailedTry([string]$Label) {
  $dest = Join-Path $rejectedRoot ((Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + $Label)
  $changed = @(Invoke-Git diff --name-only HEAD | Where-Object { $_ -and $_ -ne 'TODO.md' -and $_ -ne 'GOAL.md' })
  $new = @(Invoke-Git ls-files --others --exclude-standard | Where-Object { $_ -and $_ -ne 'GOAL.md' })   # GOAL.md is the user's, never moved
  if ($changed.Count -eq 0 -and $new.Count -eq 0) { Write-Log '  git: nothing to undo'; return }
  New-Item -ItemType Directory -Force $dest | Out-Null
  if ($changed.Count -gt 0) {
    $patch = Invoke-Git diff HEAD -- . ':(exclude)TODO.md' ':(exclude)GOAL.md'
    [System.IO.File]::WriteAllLines((Join-Path $dest 'failed-try.patch'), [string[]]$patch, [System.Text.Encoding]::UTF8)
    Invoke-Git checkout HEAD -- @changed | Out-Null
  }
  foreach ($f in $new) {
    $src = Join-Path $Project $f
    $to = Join-Path $dest $f
    New-Item -ItemType Directory -Force (Split-Path $to) | Out-Null
    Move-Item -LiteralPath $src -Destination $to -Force -ErrorAction SilentlyContinue
  }
  Write-Log "  git: undid the failed try ($($changed.Count) changed file(s) restored, $($new.Count) new file(s) moved). Saved in $dest"
}

# A try that did not finish can still be good work: it is kept for the next try when the project check passes with it, or
# when only a few checks fail (1 to 3 lines that start with FAIL). Anything that no longer starts or builds is undone.
# Returns @{cmd; out; green} or $null. Needs git and a check_command; loop.keep_work = false switches it off.
function Get-KeepableWork([string[]]$CheckOut, $CheckCode, [string]$StopWhy) {
  if (-not $KeepWork -or -not $UseGit -or -not $RunCheck -or $StopWhy -match 'KILL-GUARD' -or ($StopWhy -match 'SCOPE-GUARD' -and $script:scopeHit.kind -ne 'files')) { return $null }
  $changed = @(Invoke-Git status --porcelain | Where-Object { $_ -and $_ -notmatch '\s"?(TODO|GOAL|\.plan|\.codemap)\.md"?$' })
  if ($changed.Count -eq 0) { return $null }
  if ($null -eq $CheckCode) {
    $ErrorActionPreference = 'Continue'
    Push-Location $Project
    Restore-LoopTools
    $CheckOut = @(& cmd /c $checkCmd 2>&1 | ForEach-Object { "$_" })
    $CheckCode = $LASTEXITCODE
    Pop-Location
    $ErrorActionPreference = 'Stop'
  }
  if ($CheckCode -eq 0) { return @{ cmd = $checkCmd; out = 'the check passes'; green = $true } }
  $fails = @($CheckOut | Where-Object { $_ -match '^\s*FAIL(ED)?\b' })
  if ($fails.Count -lt 1 -or $fails.Count -gt 3) { return $null }
  if (($CheckOut -join "`n") -match '(?i)SyntaxError|IndentationError|ModuleNotFoundError|ImportError|Cannot find module|Parse error|build failed|FAIL(ED)?\s*:?\s*(syntax|compile|import|build)\b') { return $null }
  return @{ cmd = $checkCmd; out = (($CheckOut | Where-Object { $_.Trim() } | Select-Object -Last 30) -join "`n"); green = $false }
}
# Mentor (off unless you switch it on in the dashboard): before a retry, a bigger model reads what went wrong and gives a
# direction. mentor.py checks its own switch, key and spending limits, and answers {"skip": ...} when it may not run.
function Get-MentorNote([string]$Item, [int]$Attempt) {
  $mp = Join-Path $PSScriptRoot 'mentor.py'; $mc = Join-Path $data 'mentor.json'
  if (-not (Test-Path $mp) -or -not (Test-Path $mc)) { return '' }
  $py = Get-PythonExe; if (-not $py) { return '' }
  $tmp = Join-Path $env:TEMP 'qwen-plan'; New-Item -ItemType Directory -Force $tmp | Out-Null
  $itemFile = Join-Path $tmp 'mentor-item.txt'; [System.IO.File]::WriteAllText($itemFile, "$Item", (New-Object System.Text.UTF8Encoding($false)))
  $ma = @($mp, 'rescue', '--project', $Project, '--item-file', $itemFile, '--attempt', "$Attempt"); if ($py -eq 'py') { $ma = @('-3') + $ma }
  $ErrorActionPreference = 'Continue'
  $last = & $py @ma 2>$null | ForEach-Object { "$_" } | Select-Object -Last 1
  $ErrorActionPreference = 'Stop'
  try { $r = $last | ConvertFrom-Json } catch { return '' }
  if ($r.note) { Write-Log "  mentor ($($r.model)): $(Get-ShortText $r.note 200)"; return [string]$r.note }
  if ($r.skip) { Write-Log "  mentor: skipped ($($r.skip))" }
  return ''
}

# ------------------------------------------------------------------ cline
# Stops the Cline task this loop started (only this loop's own child processes).
function Stop-ClineTask {
  $all = @(Get-CimInstance Win32_Process)
  $kids = @($all | Where-Object { $_.ParentProcessId -eq $PID -and $_.Name -match '^(cmd|node)\.exe$' })
  foreach ($p in $kids) { & taskkill /PID $p.ProcessId /T /F 2>$null | Out-Null }
}

# The scope guard (loop.scope_guard, default on; a switch on the Learning tab, read before each try): scope.py says when a
# try has wandered far outside its item. Needs git and Python; without them the loop works as before.
$scopePy = Join-Path $PSScriptRoot 'scope.py'; $scopeState = Join-Path $env:TEMP "qwen-plan\scope-$PID.json"
$script:scopeOn = $false; $script:scopeHit = $null; $script:scopeNext = [datetime]::MinValue
function Invoke-Scope([string]$Cmd, [string[]]$More = @()) {
  $py = Get-PythonExe; if (-not $py) { return $null }
  $sa = @($scopePy, $Cmd, '--project', $Project, '--state', $scopeState) + $More; if ($py -eq 'py') { $sa = @('-3') + $sa }
  $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
  try { return (& $py @sa 2>$null | ForEach-Object { "$_" } | Select-Object -Last 1) | ConvertFrom-Json } catch { return $null } finally { $ErrorActionPreference = $old }
}
function Start-Scope([string]$Item, [string]$Steer = '') {
  $script:scopeOn = $false; $script:scopeHit = $null; $script:scopeNext = [datetime]::MinValue
  if (-not $UseGit -or -not (Test-Path -LiteralPath $scopePy)) { return }
  try { if ((Get-Content $Config -Raw -Encoding utf8 | ConvertFrom-Json).loop.scope_guard -eq $false) { return } } catch { }
  $f = Join-Path $env:TEMP 'qwen-plan\scope-item.txt'; New-Item -ItemType Directory -Force (Split-Path $f) | Out-Null
  [System.IO.File]::WriteAllText($f, ($Item + "`n" + $Steer), (New-Object System.Text.UTF8Encoding($false)))
  $r = Invoke-Scope 'start' @('--item-file', $f)
  if ($r -and $r.status -eq 'ok') { $script:scopeOn = $true } else { Write-Log "  scope guard: not used this try ($($r.why))" }
}
# True when the try must end. Looks at most every 10 seconds while the model works, and once more when the try is over.
function Test-Scope([switch]$Now) {
  if (-not $script:scopeOn -or $script:repeatStopped -or (-not $Now -and (Get-Date) -lt $script:scopeNext)) { return $false }
  $r = Invoke-Scope 'check'; $script:scopeNext = (Get-Date).AddSeconds(10)
  if (-not $r -or $r.status -ne 'stop') { return $false }
  $script:scopeHit = $r; $script:repeatStopped = $true
  $script:stopWhy = "SCOPE-GUARD: $($r.why)"; Write-Log "  SCOPE-GUARD: stopping this try: $($r.why)"
  return $true
}

# Runs one Cline task. Streams output to the window and log, stops it if the same action repeats.
function Invoke-ClineTask([string]$Cwd, [string]$Prompt, [int]$Timeout, [bool]$WatchRepeats, [bool]$Media = $false, [int]$Patience = 0) {
  $script:taskLines = New-Object System.Collections.Generic.List[string]
  $script:repeatStopped = $false
  $lastAction = $null; $same = 0; $probes = 0
  $seen = @{}   # actions since the last edit: catches loops that cycle through several commands
  $extra = @()
  if ($clineDataDir) { $extra = @('--data-dir', $(if ($Media -and $mediaDataDir) { $mediaDataDir } else { $clineDataDir })) }
  # Windows refuses a command line over 8,191 characters and the try would end in a second, so a long task goes into a file.
  if ((ConvertTo-PromptText $Prompt).Length -gt 6500) {
    $taskFile = Join-Path $Cwd '.task.md'
    [System.IO.File]::WriteAllText($taskFile, ($Prompt -replace ' ### ', "`r`n`r`n"), (New-Object System.Text.UTF8Encoding($false)))
    Write-Log "  long task ($($Prompt.Length) characters): handed over in .task.md"
    $Prompt = 'Your whole task is written in the file .task.md in this folder. Read that file completely first (Get-Content .task.md -Raw -Encoding UTF8), then do exactly what it says, with all its rules. Do only the one TODO.md item it names, and never edit .task.md.'
  }
  $ErrorActionPreference = 'Continue'
  & $cline -P openai -m $model -c $Cwd --thinking none --retries 5 -t $Timeout @extra (ConvertTo-PromptText $Prompt) 2>&1 |
    ForEach-Object {
      $s = "$_"; Write-Host $s; Add-LogLine $s; $script:taskLines.Add($s)
      if ($WatchRepeats -and -not $script:repeatStopped) {
        $plain = $s -replace '\x1b\[[0-9;]*m', ''
        if ($script:scopeOn -and $plain -match '^\[(\w*(editor|write|replace|submit|patch)\w*|run_commands)\]' -and (Test-Scope)) { Stop-ClineTask; return }
        if ($plain -match '^\[(\w+)\]' -and $Matches[1] -match 'editor|write|replace|submit') { $lastAction = $null; $same = 0; $seen = @{}; $probes = 0 }   # an edit in between means it is not stuck
        elseif ($plain -match '^\[status\]') { }   # Cline's own notes ('Auto compacting messages') are not actions
        elseif ($plain -match '^\[(\w+)\]\s*(.*)$') {
          $action = $plain.Trim()
          if ($action -match '^\[run_commands\]\s*Add-Content[^;|]*\.findings\.md') { return }   # writing down a finding: not a probe, not a repeat
          # Kill guard backup layer: a command that stops processes by name, wildcard or pipeline ends the try at once.
          if ($KillGuard -and $action -match '^\[run_commands\]' -and $action -match '(?i)Stop-Process\s+-(Process)?Name|taskkill.*/IM|Get-Process.*\|\s*(Stop-Process|spps|kill)\b|\bspps\b|\bkill\s+-(Process)?Name|\bpkill\b|\bkillall\b') {
            $script:repeatStopped = $true
            $script:stopWhy = "it tried to stop processes by name (KILL-GUARD). Rule: NEVER stop processes by name or wildcard; stop only a process ID your own command started; if a gate or test times out, report Blocked with the output instead"
            Write-Log "  KILL-GUARD: blocked command: $(Get-ShortText $action 160)"
            Stop-ClineTask; return
          }
          # Cline cuts long arguments off with '...', so different commands can print the same line. Only count those
          # when they are waits/polls (Start-Sleep), the classic stuck pattern; full lines always count.
          # Cycle guard: the same line seen again and again since the last edit (even with other commands in between)
          # means it is going round in circles. Cut-off '...' lines can hide different commands, so they need more repeats.
          # Cut-off read/search/list lines look the same even when they read different parts of a file: not counted.
          if ($action.EndsWith('...') -and $action -match '^\[(read_files|search_files|list_files|list_code_definition_names|fetch|browser)') { return }
          # Re-reading output or code (Get-Content, Select-String, git diff...) is normal while debugging: only the
          # same line several times IN A ROW counts for those, not the cycle count. Waits (Start-Sleep) always count.
          $readOnly = ($action -match '^\[run_commands\]\s*(Set-Location [^;]+;\s*|cd [^;]+;\s*)?(Get-Content|Select-String|Get-ChildItem|Get-Item|Test-Path|gc |cat |type |dir |ls |git (diff|status|log|show))') -and ($action -notmatch 'Start-Sleep|sleep ')
          if (-not $readOnly) { $seen[$action] = 1 + [int]$seen[$action] }
          # Endless probing: many different commands (probe scripts, one-off tests) with no code edit in between.
          if (-not $readOnly -and $action -match '^\[run_commands\]') { $probes++ }
          if ($probes -ge (18 + 4 * $Patience)) {
            $script:repeatStopped = $true
            $script:stopWhy = "it ran $probes commands without changing any code (endless probing)"; Write-Log "  STOPPING this try: $probes commands in a row without changing any code (endless probing)"
            Stop-ClineTask; return
          }
          $cycleLimit = $Patience + $(if ($action.EndsWith('...')) { 7 } else { 6 })
          if ($seen[$action] -ge $cycleLimit) {
            $script:repeatStopped = $true
            $script:stopWhy = "it kept repeating the same action"; Write-Log "  STOPPING this try: it keeps going in circles; this action ran $($seen[$action]) times with no edit in between: $(Get-ShortText $action 120)"
            Stop-ClineTask; return
          }
          if ($action.EndsWith('...') -and $action -notmatch 'Start-Sleep|sleep ') { $lastAction = $null; $same = 0; return }
          if ($action -eq $lastAction) { $same++ } else { $lastAction = $action; $same = 1 }
          if ($same -ge ($RepeatLimit + [math]::Min(1, $Patience))) {
            $script:repeatStopped = $true
            $script:stopWhy = $(if ($action -match 'Start-Sleep|sleep ') { 'it kept waiting with its own Start-Sleep commands; run a command that waits by itself and ends with a result' } else { 'it kept repeating the same action' }); Write-Log "  STOPPING this try: the same action ran $same times in a row: $(Get-ShortText $action 120)"
            Stop-ClineTask
          }
        }
      }
    }
  $script:taskExit = $LASTEXITCODE
  $ErrorActionPreference = 'Stop'
}

# "Needs you" notes: the model found the item does not fit the project (it assumes something that is not there).
# Format (one line under the item): "  > Needs you: <why> | Try: <suggestion 1> | Try: <suggestion 2>"
function Get-NeedsNote([string]$Item) {
  $lines = @(Get-Content $todo -Encoding utf8)
  $key = $Item.Substring(0, [math]::Min(50, $Item.Length))
  for ($i = 0; $i -lt $lines.Count; $i++) {
    if ($lines[$i].StartsWith('- [ ] ' + $key)) {
      for ($j = $i + 1; $j -lt $lines.Count -and $lines[$j] -match '^\s+\S'; $j++) {
        if ($lines[$j] -match '^\s*> Needs you:\s*(.*)$') { return $Matches[1] }
      }
      return $null
    }
  }
  return $null
}
function Add-NeedsNote([string]$Item, [string]$Text) {
  $lines = [System.Collections.Generic.List[string]](Get-Content $todo -Encoding utf8)
  $key = $Item.Substring(0, [math]::Min(50, $Item.Length))
  for ($i = 0; $i -lt $lines.Count; $i++) {
    if ($lines[$i].StartsWith('- [ ] ' + $key)) {
      $lines.Insert($i + 1, "  > Needs you: $Text")
      [System.IO.File]::WriteAllLines($todo, [string[]]$lines, (New-Object System.Text.UTF8Encoding($false)))
      return $true
    }
  }
  return $false
}

# ------------------------------------------------------------------ learning
function Invoke-Reflection([string]$Item, $Lines, [bool]$Failed, [double]$Minutes, [string]$Why) {
  if (-not (Test-Path $lessonsFile)) { Write-Log "  (no lessons file at $lessonsFile; skipping the lesson step)"; return }
  $blocked = @(Get-Content $todo -Encoding utf8 | Where-Object { $_ -match '^\s*> (Blocked|Loop):' }) | Select-Object -Last 3
  $tail = @($Lines | Where-Object { $_.Trim() } | ForEach-Object { if ($_.Length -gt 300) { $_.Substring(0, 300) + ' ...' } else { $_ } }) | Select-Object -Last 150
  $what = if ($Failed) { "FAILED after $Minutes min ($Why)" } else { "finished but was SLOW ($Minutes min)" }
  $excerpt = @("ITEM: $Item", "OUTCOME: $what", 'NOTES IN TODO.md:') + $blocked + @('', 'LAST LINES OF THE TASK LOG:') + $tail
  [System.IO.File]::WriteAllLines((Join-Path $lessonsDir 'last-task.txt'), [string[]]$excerpt, [System.Text.Encoding]::UTF8)
  Copy-Item $lessonsFile (Join-Path $lessonsDir 'lessons.prev.md') -Force
  $before = (Get-Item $lessonsFile).Length
  if (Test-Path $retryNote) { Remove-Item $retryNote -Force }

  # The model writes the lesson itself in one direct request (learn.py); the agent task below is the fallback.
  Write-Log '  learning: the model is writing a lesson from this round...'
  $la = @('reflect', '--outcome', ($what -replace '"', "'")); if ($Failed) { $la += '--failed' }
  $lr = Invoke-Learn $la $Item
  if ($lr -and $lr.status -eq 'ok') {
    if ($lr.action -eq 'new') { Write-Log "  learning: new lesson $(Get-ShortText $lr.lesson 200)" }
    elseif ($lr.action -eq 'sharpen') { Write-Log "  learning: sharpened lesson $(Get-ShortText $lr.lesson 200)" }
    else { Write-Log "  learning: no new lesson ($($lr.action))" }
    if ($Failed) { if (Test-Path $retryNote) { Write-Log '  learning: retry note written' } else { Write-Log '  learning: no retry note was written' } }
    return
  }
  Write-Log "  learning: direct lesson failed ($(if ($lr) { Get-ShortText $lr.why 140 } else { 'no answer' })); using the agent task"
  $rprompt = "Read last-task.txt in this folder. It is the log of a coding task that $what. Work out the main mistake that wasted time or made it fail. " +
    'Then edit lessons.md in this folder: add ONE new numbered lesson in one or two short sentences saying what went wrong and what to do instead, ' +
    "general enough to help in other projects, ending with the date ($(Get-Date -Format 'MMM d')). If an existing lesson already covers it, sharpen that lesson instead of adding a new one. " +
    'Keep at most 40 lessons; merge near-duplicates. Do not remove useful lessons. '
  if ($Failed) {
    $rprompt += 'ALSO create retry-note.txt in this folder with at most 5 short lines for the next try at the same item: what was tried, what exactly failed (error or check output), and what to do differently. The next try starts from the last good code, so describe the approach, not the edits. '
  }
  $rprompt += 'Edit only lessons.md and retry-note.txt, do not run any commands, then end with a one-line summary.'
  Write-Log '  learning: asking Qwen to write a lesson from this round...'
  Invoke-ClineTask -Cwd $lessonsDir -Prompt $rprompt -Timeout 600 -WatchRepeats $false

  $ok = $false
  if (Test-Path $lessonsFile) {
    $after = (Get-Item $lessonsFile).Length
    $ok = ($after -ge [math]::Floor($before * 0.7)) -and ($after -le 30000)
  }
  if (-not $ok) {
    Copy-Item (Join-Path $lessonsDir 'lessons.prev.md') $lessonsFile -Force
    Write-Log '  learning: the new lessons file looked wrong, kept the previous one'
  } elseif ($after -eq $before) { Write-Log '  learning: no change to lessons' }
  else { Write-Log "  learning: lessons updated ($before -> $after bytes)" }
  if ($Failed) { if (Test-Path $retryNote) { Write-Log '  learning: retry note written' } else { Write-Log '  learning: no retry note was written' } }
}

# Turn a checked item back to unchecked (when the loop's own check failed) and add a note under it.
function Undo-Checkmark([string]$Item, [string]$Note) {
  $lines = [System.Collections.Generic.List[string]](Get-Content $todo -Encoding utf8)
  $key = $Item.Substring(0, [math]::Min(50, $Item.Length))
  for ($i = 0; $i -lt $lines.Count; $i++) {
    if ($lines[$i].StartsWith('- [x] ' + $key)) {
      $lines[$i] = '- [ ] ' + $lines[$i].Substring(6)
      $lines.Insert($i + 1, "  > Loop: $Note")
      [System.IO.File]::WriteAllLines($todo, [string[]]$lines, (New-Object System.Text.UTF8Encoding($false)))
      return $true
    }
  }
  return $false
}

# ------------------------------------------------------------------ start-up checks
if (-not (Test-Path $todo)) { Write-Log "STOPPED: No TODO.md in $Project"; exit 1 }
$cline = [string](Get-Opt 'cline_path' '')
if (-not $cline) {
  $c = Get-Command cline.cmd, cline -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($c) { $cline = $c.Source } elseif (Test-Path "$env:APPDATA\npm\cline.cmd") { $cline = "$env:APPDATA\npm\cline.cmd" }
}
if (-not $cline -or -not (Test-Path $cline)) { Write-Log 'STOPPED: Cline CLI not found. Install it with:  npm install -g cline   (or set loop.cline_path in config.json)'; exit 1 }
foreach ($d in @("$env:ProgramFiles\nodejs", (Split-Path $cline))) { if ((Test-Path $d) -and ($env:Path -notlike "*$d*")) { $env:Path = "$d;$env:Path" } }
if (-not (Get-Command node -ErrorAction SilentlyContinue)) { Write-Log 'STOPPED: Node.js (node.exe) was not found. Install Node.js or add it to PATH.'; exit 1 }
$healthy = (Test-Url "$serverUrl/health") -or (Test-Url "$serverUrl/v1/models")
if (-not $healthy) { Write-Log "STOPPED: the model server is not answering at $serverUrl. Start it first."; exit 1 }

# Model id: config server.model, else the first model the server lists.
$model = if ($cfg.server -and $cfg.server.model) { $cfg.server.model } else { '' }
if (-not $model) {
  try { $model = @((Invoke-RestMethod "$serverUrl/v1/models" -TimeoutSec 10 -Headers @{ Authorization = "Bearer $apiKey" }).data)[0].id } catch {}
  if (-not $model) { $model = 'local-model' }
}
# Cline settings: by default the loop uses its own Cline settings folder (data\cline-data) pointed at the server
# above, so your own Cline setup is not touched. loop.cline_data_dir = "user" uses your normal Cline settings.
$clineDataDir = [string](Get-Opt 'cline_data_dir' '')
if ($clineDataDir -eq 'user') { $clineDataDir = '' }
elseif (-not $clineDataDir) { $clineDataDir = Join-Path $data 'cline-data' }
else { $clineDataDir = Resolve-CfgPath $clineDataDir }
# What the server can do (llama.cpp /props): context size and vision. Cline is told both.
$serverCtx = 0; $serverVision = $false
try { $props = Invoke-RestMethod "$serverUrl/props" -TimeoutSec 10; $serverCtx = [int]$props.default_generation_settings.n_ctx; $serverVision = [bool]$props.modalities.vision } catch {}

# ComfyUI tools for media items: Comfy MCP (Comfy-Org), registered in a second Cline settings folder.
$cc = $cfg.comfyui
$comfyUrl = if ($cc -and $cc.url) { $cc.url.TrimEnd('/') } else { 'http://127.0.0.1:8188' }
$comfyMcp = ''; $comfyBin = ''
if ($cc -and $cc.path -and ($cc.mcp -ne $false)) {
  $own = Join-Path $data 'comfy-venv\Scripts'
  if (Test-Path "$own\comfy-mcp.exe") { $comfyMcp = "$own\comfy-mcp.exe"; $comfyBin = "$own\comfy.exe" }
  else { $c = Get-Command comfy-mcp -ErrorAction SilentlyContinue; if ($c) { $comfyMcp = $c.Source; $b = Get-Command comfy -ErrorAction SilentlyContinue; if ($b) { $comfyBin = $b.Source } } }
}
$mediaDataDir = ''

function Initialize-ClineDir([string]$dir, [bool]$withMcp) {
  New-Item -ItemType Directory -Force $dir | Out-Null
  $ErrorActionPreference = 'Continue'
  & $cline auth --data-dir $dir -p openai -b "$serverUrl/v1" -k $apiKey -m $model 2>&1 | Out-Null
  $ErrorActionPreference = 'Stop'
  # context window and image support (settings\models.json), so Cline neither cuts the context short nor holds
  # back screenshots. This is the loop's own settings folder; your own Cline settings are not touched.
  $sd = Join-Path $dir 'settings'
  New-Item -ItemType Directory -Force $sd | Out-Null
  $caps = @('streaming', 'tools'); if ($serverVision) { $caps += 'images' }
  $ctxw = if ($serverCtx -gt 0) { $serverCtx } else { 65536 }
  $mj = @{ version = 1; providers = @{ 'openai-compatible' = @{
        provider = @{ name = 'OpenAI Compatible'; baseUrl = "$serverUrl/v1"; defaultModelId = $model }
        models = @{ $model = @{ id = $model; name = $model; maxTokens = 8192; contextWindow = $ctxw; maxInputTokens = $ctxw; capabilities = $caps; temperature = 0.7 } } } } }
  [IO.File]::WriteAllText((Join-Path $sd 'models.json'), ($mj | ConvertTo-Json -Depth 10), (New-Object System.Text.UTF8Encoding $false))
  $servers = @{}
  if ($withMcp) {
    $envs = @{ COMFY_LOCAL_URL = $comfyUrl; DO_NOT_TRACK = '1' }
    if ($comfyBin) { $envs.COMFY_BIN = $comfyBin }
    $servers.comfy = @{ command = $comfyMcp; args = @(); env = $envs; type = 'stdio'; disabled = $false; autoApprove = @(); timeout = 900 }
  }
  [IO.File]::WriteAllText((Join-Path $sd 'cline_mcp_settings.json'), (@{ mcpServers = $servers } | ConvertTo-Json -Depth 6), (New-Object System.Text.UTF8Encoding $false))
}
if ($clineDataDir) {
  Initialize-ClineDir $clineDataDir $false
  if ($comfyMcp) { $mediaDataDir = "$clineDataDir-media"; Initialize-ClineDir $mediaDataDir $true }
}
# ComfyUI on demand (loop.comfy_on_demand, default on): for an item that needs ComfyUI the loop starts it when it is
# set up and the model server leaves it a graphics card; jobs a try leaves queued are dropped afterwards; and when the
# loop started it, it is closed again once the next item does not need it (or the run ends), to give its memory back.
$ComfyOnDemand = [bool](Get-Opt 'comfy_on_demand' $true)
$script:comfyByLoop = $false
function Invoke-ComfyCtl([string[]]$CtlArgs) {
  $py = Get-PythonExe; if (-not $py) { return $null }
  $ca = @((Join-Path $PSScriptRoot 'comfy_ctl.py')) + $CtlArgs
  if ($py -eq 'py') { $ca = @('-3') + $ca }
  $ErrorActionPreference = 'Continue'
  $last = & $py @ca 2>&1 | ForEach-Object { "$_" } | Select-Object -Last 1
  $ErrorActionPreference = 'Stop'
  try { return ($last | ConvertFrom-Json) } catch { return $null }
}
function Close-ComfyIfOurs([string]$Why) {
  if (-not $script:comfyByLoop) { return }
  $r = Invoke-ComfyCtl @('stop')
  if ($r -and $r.stopped) { $script:comfyByLoop = $false; Write-Log "  ComfyUI: closed to give its memory back ($Why); it starts again for the next item that needs it" }
  elseif ($r -and -not $r.up) { $script:comfyByLoop = $false }
  elseif ($r) { Write-Log "  ComfyUI: left open ($Why, but $($r.why))" }
}
function Test-MediaItem([string]$t) {
  # "generate/create/compose ... image|sound|music|video" or ComfyUI by name; using existing files does not count
  $t -match '(?i)\bcomfy(ui)?\b|\b(generate|create|compose|render)\w*\s+(\S+\s+){0,4}(images?|pictures?|sprites?|textures?|icons?|artwork|sounds?|sound effects?|sfx|songs?|music|soundtracks?|audio|videos?|clips?)\b'
}

if ($UseGit -and -not (Get-Command git -ErrorAction SilentlyContinue)) { Write-Log 'git not found: running without git.'; $UseGit = $false }

# ------------------------------------------------------------------ goal mode
# GOAL.md in the project: '# Goal' text, '## Checklist' with '- [ ]' checks, '## Settings' with 'goal_mode: on',
# 'max_cycles: N', 'max_hours: N'. When the TODO list runs out, the model reviews the project against the checklist and
# writes the next items; the loop stops when every check passes or a limit is reached.
$goalFile = Join-Path $Project 'GOAL.md'
function Read-Goal {
  if (-not (Test-Path $goalFile)) { return $null }
  $lines = @(Get-Content $goalFile -Encoding utf8)
  $g = @{ lines = $lines; checks = @(); on = $true; maxCycles = 10; maxHours = 12; goal = '' }   # a saved goal is on unless GOAL.md says goal_mode: off
  $sec = ''; $goalText = @()
  for ($i = 0; $i -lt $lines.Count; $i++) {
    $l = $lines[$i]
    if ($l -match '^#\s*Goal\s*$') { $sec = 'goal'; continue }
    if ($l -match '^##\s*Checklist') { $sec = 'checks'; continue }
    if ($l -match '^##\s*Settings') { $sec = 'settings'; continue }
    if ($l -match '^#') { $sec = ''; continue }
    if ($sec -eq 'goal' -and $l.Trim()) { $goalText += $l.Trim() }
    if ($sec -eq 'checks' -and $l -match '^\s*- \[([ xX])\]\s*(.+)$') { $g.checks += @{ line = $i; done = ($Matches[1] -ne ' '); text = $Matches[2].Trim() } }
    if ($sec -eq 'settings') {
      if ($l -match '^\s*goal_mode:\s*(\S+)') { $g.on = $Matches[1] -match '^(on|yes|true|1)$' }
      if ($l -match '^\s*max_cycles:\s*(\d+)') { $g.maxCycles = [int]$Matches[1] }
      if ($l -match '^\s*max_hours:\s*([\d.]+)') { $g.maxHours = [double]$Matches[1] }
    }
  }
  $g.goal = $goalText -join ' '
  return $g
}
# Writes the review result into GOAL.md: ticks passing checks and puts one '  > Review' note under each check.
function Save-GoalReview($g, $results) {
  $out = New-Object System.Collections.Generic.List[string]
  $stamp = Get-Date -Format 'MMM d h:mm tt'
  for ($i = 0; $i -lt $g.lines.Count; $i++) {
    $l = $g.lines[$i]
    if ($l -match '^\s+> Review') { continue }
    $k = -1; for ($c = 0; $c -lt $g.checks.Count; $c++) { if ($g.checks[$c].line -eq $i) { $k = $c } }
    if ($k -ge 0 -and $results.ContainsKey($k + 1)) {
      $r = $results[$k + 1]
      $out.Add(('- [{0}] {1}' -f $(if ($r.pass) { 'x' } else { ' ' }), $g.checks[$k].text))
      $out.Add(('  > Review {0}: {1} - {2}' -f $stamp, $(if ($r.pass) { 'PASS' } else { 'NOT YET' }), $r.note))
    } else { $out.Add($l) }
  }
  [System.IO.File]::WriteAllLines($goalFile, [string[]]$out, (New-Object System.Text.UTF8Encoding($false)))
}
# One goal cycle. Returns 'off', 'reached', 'more', 'limit' or 'none'.
function Invoke-GoalCycle {
  $g = Read-Goal
  if (-not $g -or -not $g.on -or $g.checks.Count -eq 0) { return 'off' }
  if ($script:goalCycles -ge $g.maxCycles) { Write-Log "STOPPED: goal mode reached its limit of $($g.maxCycles) review cycles; $(@($g.checks | Where-Object { -not $_.done }).Count) of $($g.checks.Count) checks still open"; return 'limit' }
  if (((Get-Date) - $script:runStart).TotalHours -ge $g.maxHours) { Write-Log "STOPPED: goal mode reached its limit of $($g.maxHours) hours; $(@($g.checks | Where-Object { -not $_.done }).Count) of $($g.checks.Count) checks still open"; return 'limit' }
  $script:goalCycles++
  Write-Log "Goal review $($script:goalCycles) of up to $($g.maxCycles): the model checks the project against GOAL.md ($($g.checks.Count) checks)..."
  $reviewFile = Join-Path $Project '.goal-review.md'
  for ($try = 1; $try -le 2; $try++) {
    if (Test-Path $reviewFile) { Remove-Item $reviewFile -Force }
    Write-CodeMap
    $n = 0; $list = ($g.checks | ForEach-Object { $n++; "$n) $($_.text)" }) -join ' ; '
    $gp = "GOAL REVIEW ONLY. Do not change any code, GOAL.md or TODO.md. The goal for this project: $(ConvertTo-PromptText $g.goal) ### Checklist: $(ConvertTo-PromptText $list) ### " +
      'Check each item honestly against the project as it is now: read .codemap.md and the code, run the existing tests one at a time$(if ($RunCheck) { " or the project check ($checkCmd)" }), and run the program when that helps (only in a way that cannot hang). Do not guess: a check passes only with evidence. ' +
      "Then write the file .goal-review.md in this folder with one line per check: 'PASS <number>: <evidence>' or 'FAIL <number>: <what is missing>'. " +
      "After those lines write a line 'NEXT:' and then 3 to 6 lines starting with - : the next TODO items that move the most important FAIL checks forward, in order, each ONE small testable change (file or screen, what to change, how to verify it). " +
      'If every check passes, write NEXT: with nothing after it. End with a one-line summary.'
    # Direct review first: the loop runs the project check, then ONE request judges the checklist against the code as
    # it is now. The agent review (slower, and it tends to probe without writing anything) is the fallback.
    $direct = $false
    if ($try -eq 1 -and $DirectPlan -and (Test-Path $planner)) {
      $chk = Join-Path $env:TEMP 'qwen-plan\goal-check.txt'; New-Item -ItemType Directory -Force (Split-Path $chk) | Out-Null
      Restore-LoopTools
      if ($RunCheck) { & cmd /c $checkCmd *> $chk } else { Set-Content -Path $chk -Value '(no project check is configured)' -Encoding utf8 }
      $rr = Invoke-Planner @('--mode', 'review', '--goal-file', $goalFile, '--check-file', $chk) 'goal review'
      if ($rr -and $rr.status -eq 'review' -and (Test-Path $reviewFile)) { $direct = $true; Write-Log "  goal review (direct): written in $($rr.secs) s" }
      elseif ($rr) { Write-Log "  direct goal review gave nothing usable ($(Get-ShortText $rr.why 120)); asking the agent to review with tools" }
    }
    if (-not $direct) {
      Invoke-ClineTask -Cwd $Project -Prompt $gp -Timeout 900 -WatchRepeats $true
      if ($UseGit) { $stray = @(Invoke-Git status --porcelain | Where-Object { $_ -and $_ -notmatch '\s(TODO|GOAL|\.goal-review)\.md$' }); if ($stray.Count -gt 0) { Undo-FailedTry 'goal-review' } }
    }
    if (-not (Test-Path $reviewFile)) { Write-Log '  goal review: no review file was written'; continue }
    $rv = @(Get-Content $reviewFile -Encoding utf8)
    Remove-Item $reviewFile -Force -ErrorAction SilentlyContinue
    $results = @{}; $next = @(); $inNext = $false
    foreach ($l in $rv) {
      if ($l -match '^\s*NEXT:') { $inNext = $true; continue }
      if ($inNext) { if ($l -match '^\s*(?:-|\*|\d+[.)])\s+(\S.*)$') { $next += $Matches[1].Trim() }; continue }
      if ($l -match '^\s*(PASS|FAIL)\s*#?(\d+)\s*[:.-]\s*(.*)$') { $results[[int]$Matches[2]] = @{ pass = ($Matches[1] -eq 'PASS'); note = (Get-ShortText $Matches[3].Trim() 200) } }
    }
    if ($results.Count -eq 0) { Write-Log '  goal review: could not read the results'; continue }
    # A check without a result counts as not yet passing.
    for ($c = 1; $c -le $g.checks.Count; $c++) { if (-not $results.ContainsKey($c)) { $results[$c] = @{ pass = $false; note = 'not reviewed' } } }
    Save-GoalReview $g $results
    $passing = @($results.Values | Where-Object { $_.pass }).Count
    Write-Log "  goal review: $passing of $($g.checks.Count) checks pass"
    if ($passing -eq $g.checks.Count) {
      $ok = $true
      if ($RunCheck) { & cmd /c $checkCmd *> $null; $ok = ($LASTEXITCODE -eq 0) }
      if ($ok) {
        if ($UseGit) { Invoke-Git add GOAL.md | Out-Null; Invoke-Git commit -q -m 'Goal reached: every check passes' | Out-Null }
        Write-Log "STOPPED: Goal reached! All $($g.checks.Count) checks in GOAL.md pass."
        return 'reached'
      }
      $next = @("Make the project check pass again: run $checkCmd, read the first failure and fix that one problem")
    }
    if ($next.Count -eq 0) { Write-Log '  goal review: no next items were given'; continue }
    $todoLines = [System.Collections.Generic.List[string]](Get-Content $todo -Encoding utf8)
    $todoLines.Add(''); $todoLines.Add("## Goal cycle $($script:goalCycles) ($(Get-Date -Format 'MMM d h:mm tt'), $passing of $($g.checks.Count) checks pass)")
    foreach ($t in ($next | Select-Object -First 6)) { $todoLines.Add("- [ ] $t") }
    [System.IO.File]::WriteAllLines($todo, [string[]]$todoLines, (New-Object System.Text.UTF8Encoding($false)))
    if ($UseGit) { Invoke-Git add TODO.md GOAL.md | Out-Null; Invoke-Git commit -q -m "Goal cycle $($script:goalCycles): $passing of $($g.checks.Count) checks pass, $([Math]::Min(6, $next.Count)) new items" | Out-Null }
    Write-Log "  goal review: added $([Math]::Min(6, $next.Count)) new items; carrying on"
    return 'more'
  }
  Write-Log 'STOPPED: goal mode could not get a usable review from the model twice.'
  return 'none'
}

Write-Log "=== Run started in $Project (model=$model plan=$Plan git=$UseGit check=$RunCheck) ==="
$script:runStartedAt = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
if ($script:killGuardNote) { Write-Log "  kill guard: $script:killGuardNote" }
if ($UseGit) { Initialize-Git }
Add-QTest
$lastItem = $null; $attempts = 0; $round = 0; $skips = 0; $script:goalCycles = 0; $script:runStart = Get-Date
$script:selfStamp = (Get-Item $PSCommandPath).LastWriteTimeUtc; $script:reload = $false; $script:preSplit = @{}; $script:carryFix = $null
try {
  while ($round -lt $MaxRounds) {
    if ($script:carryFix -and (Test-Path $stopFlag) -and $UseGit) {
      Undo-FailedTry 'kept-work'; $script:carryFix = $null   # never leave half-done work behind when stopping
    }
    # The loop script was updated while running (for example by update.ps1): restart into the new version here,
    # between items, so no try is cut off. While a try's work is kept for the next one, the restart waits for that try.
    $stamp = (Get-Item $PSCommandPath).LastWriteTimeUtc
    if ($stamp -ne $script:selfStamp -and -not $script:carryFix) {
      $script:selfStamp = $stamp; $perr = $null
      [void][System.Management.Automation.Language.Parser]::ParseFile($PSCommandPath, [ref]$null, [ref]$perr)
      if ($perr.Count -eq 0) { Write-Log 'The loop was updated: restarting into the new version between items.'; $script:reload = $true; break }
      Write-Log 'The loop script was updated but has errors; keeping the running version.'
    }
    # Dashboard 'Stop after this task': checked only between items, so an item is never cut off.
    if (Test-Path $stopFlag) { Remove-Item $stopFlag -Force -ErrorAction SilentlyContinue; Write-Log 'STOPPED: asked to stop after the last item (dashboard Stop after this task).'; break }
    if ($Learn) { Invoke-LessonsCleanup }
    if ($Learn) {   # weekly lessons consolidation and the daily self-review, only when due (learn.py decides)
      $ld = Invoke-Learn @('due') ''
      if ($ld -and $ld.consolidate -and $ld.consolidate.status -eq 'ok') { Write-Log "  learning: lessons consolidated, $($ld.consolidate.before) -> $($ld.consolidate.after) lessons ($(@($ld.consolidate.dropped).Count) retired for no measurable benefit)" }
      if ($ld -and $ld.selfreview -and $ld.selfreview.status -eq 'ok') { Write-Log "  learning: daily self-review read $($ld.selfreview.fails) failed tries and proposed $($ld.selfreview.proposals) change(s); they wait for approval on the dashboard (Learning tab)" }
    }
    $item = Get-NextItem
    if (-not $item) {
      $gr = "$(@(Invoke-GoalCycle)[-1])"   # last value only, in case a helper wrote to the pipeline
      if ($gr -eq 'more') { $lastItem = $null; continue }
      if ($gr -ne 'off') { break }
      $parked = Get-ParkedItems
      if ($parked.Count -gt 0) { Write-Log "STOPPED: finished everything it could; $($parked.Count) item(s) need you (see their notes): $(Get-ShortText ($parked -join ' / ') 220)" }
      else { Write-Log 'All TODO items are checked. Done.' }
      break
    }

    if ($script:carryFix -and $item -ne $script:carryFix.item -and $UseGit) { Undo-FailedTry 'kept-work'; $script:carryFix = $null }
    if ($item -eq $lastItem) { $attempts++ } else {
      $lastItem = $item; $attempts = 1; if (Test-Path $retryNote) { Remove-Item $retryNote -Force }
      Remove-Item (Join-Path $Project '.findings.md') -Force -ErrorAction SilentlyContinue   # each item starts with an empty findings note
      $preWhy = $null
      if (-not $script:preSplit.ContainsKey($item) -and $item -notmatch '\(no split\)') {   # '(no split)' items are never pre-split
        if (Test-MultiPart $item) { $preWhy = 'It has several parts. Split it up front so each part is one try.' }
        elseif ($DirectPlan -and (Get-SplitDepth $item) -eq 0) {   # pieces of a split are never pre-split again
          $rk = Invoke-Planner @('--mode', 'risk') $item
          if ($rk -and $rk.risk -ge 0.5 -and $rk.n -ge 6) { $preWhy = "Items like this one often failed their first try ($($rk.why)). Split it into safer pieces up front." }
        }
      }
      if ($preWhy) {
        $script:preSplit[$item] = $true
        Write-Log "  splitting before the first try: $(Get-ShortText $preWhy 160)"
        $r = Invoke-Split $item $preWhy
        if ($r -eq 'split') { Write-Log '  split it up front; carrying on with the first part'; $lastItem = $null; continue }
        if ($r -eq 'needs') { Write-Log "  parked: Qwen says this item needs you: $(Get-ShortText (Get-NeedsNote $item) 200)"; $lastItem = $null; continue }
        Write-Log '  Qwen kept it as one item'
      }
    }
    if ($attempts -gt $MaxAttempts) {
      # A different approach: break the item down into smaller ones (up to $MaxSplitDepth levels), so the list keeps moving.
      $why = "$MaxAttempts tries failed. " + $(if (Test-Path $retryNote) { (Get-Content $retryNote -Encoding utf8 | Select-Object -First 5) -join ' / ' } else { '' })
      if ((Get-SplitDepth $item) -lt $MaxSplitDepth) {
        Write-Log "  breaking it down: $MaxAttempts tries failed, asking Qwen to split it into smaller items..."
        $r = Invoke-Split $item $why
        if ($r -eq 'split') { Write-Log '  broke it down into smaller items; carrying on with the first one'; $lastItem = $null; continue }
        if ($r -eq 'needs') { Write-Log "  parked: Qwen says this item needs you: $(Get-ShortText (Get-NeedsNote $item) 200)"; $lastItem = $null; continue }
        Write-Log '  the breakdown gave nothing usable'
      }
      # As small as it can get and still failing: set it aside and carry on with the rest of the list.
      $skips++
      if ($skips -gt $MaxSkips) { Write-Log "STOPPED: $MaxSkips items had to be set aside in this run; something bigger may be wrong. Last one: $item"; break }
      Add-ItemNote $item "Blocked: skipped by the loop after $MaxAttempts tries; the dashboard's fresh start retries it"
      if ($UseGit) { Invoke-Git add TODO.md | Out-Null; Invoke-Git commit -q -m 'Loop: set aside an item that kept failing' | Out-Null }
      Write-Log "  set aside (needs a look later): $(Get-ShortText $item 150)"
      $lastItem = $null; continue
    }

    if (-not (Wait-ForServer 20)) { Write-Log 'STOPPED: the model server stopped responding for 20 minutes.'; break }

    $waited = $false
    while ($true) {
      try { $busy = @((Invoke-RestMethod "$serverUrl/slots" -TimeoutSec 10) | Where-Object { $_.is_processing }).Count -gt 0 } catch { $busy = $false }   # llama.cpp only
      if (-not $busy) { break }
      if (-not $waited) { Write-Log 'The model server is busy with another request (Cline in VS Code?). Waiting until it is free...'; $waited = $true }
      Start-Sleep -Seconds 20
    }

    $media = [bool]$mediaDataDir -and (Test-MediaItem $item)
    if ($media -and $ComfyOnDemand) {
      $cs = Invoke-ComfyCtl @('can-start')
      if ($cs -and -not $cs.up -and $cs.ok) {
        Write-Log '  ComfyUI: starting it for this item...'
        $cs = Invoke-ComfyCtl @('start')
        if ($cs -and $cs.up) { $script:comfyByLoop = $true; Write-Log '  ComfyUI: up' } else { Write-Log "  ComfyUI: could not start it ($(if ($cs) { Get-ShortText $cs.why 140 } else { 'no answer' }))" }
      } elseif ($cs -and -not $cs.up -and $cs.why) { Write-Log "  ComfyUI: not started automatically: $($cs.why)" }
    }
    if ($media) {
      try { Invoke-WebRequest "$comfyUrl/system_stats" -TimeoutSec 5 -UseBasicParsing | Out-Null } catch {
        Add-ItemNote $item "Needs you: this item needs ComfyUI, which is not running at $comfyUrl | Try: start ComfyUI on the Control tab, then press Keep it as is"
        Write-Log "  parked: needs ComfyUI, which is not running: $(Get-ShortText $item 150)"
        $lastItem = $null; continue
      }
    }
    $round++
    Write-CodeMap
    Restore-LoopTools
    Invoke-LogRotate
    Write-Log "Round $round (attempt $attempts): $(Get-ShortText $item)$(if ($media) { '  [ComfyUI tools]' })"
    $itemText = ConvertTo-PromptText $item
    $start = Get-Date

    # ---- notes from the user (dashboard Redirect): steer\once.md is used for one round, steer\always.md every round
    $steerText = ''
    foreach ($sf in @('always.md', 'once.md')) {
      $sp = Join-Path $steerDir $sf
      if (Test-Path $sp) { $t = Get-Content $sp -Raw -Encoding utf8; if ($t -and $t.Trim()) { $steerText += ' ' + $t.Trim() } }
    }
    $steerText = ConvertTo-PromptText $steerText
    if ($steerText) { Write-Log "  steer: following the user's note: $(Get-ShortText $steerText 200)" }
    $onceFile = Join-Path $steerDir 'once.md'
    if (Test-Path $onceFile) { $usedDir = Join-Path $steerDir 'used'; New-Item -ItemType Directory -Force $usedDir | Out-Null; Move-Item $onceFile (Join-Path $usedDir ((Get-Date -Format 'yyyyMMdd-HHmmss') + '-once.md')) -Force }

    # ---- planning step (every try: the first plans from scratch, a retry fixes the earlier plan)
    $prevPlan = $null
    if ($Plan -and $attempts -gt 1 -and (Test-Path $planFile)) {
      $prevPlan = Join-Path $env:TEMP 'qwen-plan\prev-plan.md'; New-Item -ItemType Directory -Force (Split-Path $prevPlan) | Out-Null
      Copy-Item $planFile $prevPlan -Force
      # The undone try left 'STEP n DONE' marks; copied into the new plan they would claim work that is no longer there.
      if (-not $script:carryFix) { try { $pt = [System.IO.File]::ReadAllText($prevPlan); [System.IO.File]::WriteAllText($prevPlan, [regex]::Replace($pt, '[ \t]+-[ \t]*STEP \d+ DONE\b', ''), (New-Object System.Text.UTF8Encoding($false))) } catch { } }
    }
    $planDone = $false; Remove-Item (Join-Path $Project '.plan-context.md') -Force -ErrorAction SilentlyContinue
    if ($Plan) {
      if (Test-Path $planFile) { Remove-Item $planFile -Force }
      if ($DirectPlan) {
        Write-Log '  planning (direct)...'
        $dp = Invoke-DirectPlan $item $prevPlan $steerText
        if ($dp -and $dp.status -ne 'fail' -and (Test-Path $planFile)) {
          Add-PlanType "direct$(if ($prevPlan) { ', revised' })"
          Write-Log "  plan written: $($dp.status)$(if ($dp.steps) { ", $($dp.steps) steps" }) in $($dp.secs) s (direct$(if ($prevPlan) { ', revised from the last try' }))"
          $planDone = $true
        } elseif ($dp) { Write-Log "  direct planning failed ($(Get-ShortText $dp.why 140)); falling back to the planning task" }
      }
    }
    if ($Plan -and -not $planDone -and $attempts -eq 1) {
      $pprompt = "PLANNING ONLY. Open TODO.md in this folder; the first unchecked item is: $itemText ### " +
        'Start by reading .codemap.md in this folder: it lists every file, function and test with line numbers. ' +
        'FIRST check whether the project ALREADY HAS this feature: search the code for it (one Select-String with a few key words) and read the matching lines. ' +
        "If it is already there, write .plan.md with the FIRST line exactly 'ALREADY DONE: <file:line where it is> - <one sentence>' and then ONE step: how to confirm it works with an existing test$(if ($RunCheck) { " or the project check ($checkCmd)" }) or by reading the code. Do not plan to rebuild it or write a new test for it. " +
        "If the item is TOO BIG for one $tryMins-minute try (it asks for several different things, needs changes in more than 3 files, or a whole new system), do NOT plan it: write .plan.md with the FIRST line exactly 'TOO BIG: <why>' and then 2 to 4 lines starting with - , each one smaller item (which file or screen, what to change, how to verify it), in the order they must be done. " +
        "If the item does not fit this project because it assumes something the project does not have, do NOT plan it: write .plan.md with ONE line exactly 'NEEDS YOU: <why it does not fit, one sentence> | Try: <a reworded item that fits the project> | Try: <a second option>' and nothing else. " +
        'Otherwise read only the files you need to understand it. Then write the file .plan.md in this folder: 2 to 5 numbered steps. ' +
        "Each step names the file(s) to change and what to change, and ends with 'Done when:' plus one concrete check (a command and the output that proves it). " +
        $(if ($RunCheck) { "The last step is always: run the project check ($checkCmd) and it passes. " } else { 'The last step is always a concrete test that shows the item works. ' }) +
        'Do NOT change any other file, do not run tests, do not edit TODO.md. End with a one-line summary.'
      if ($steerText) { $pprompt += " NOTE FROM THE USER (plan around it): $steerText" }
      Write-Log '  planning...'
      Invoke-ClineTask -Cwd $Project -Prompt $pprompt -Timeout $PlanTimeout -WatchRepeats $true -Patience 2
      if (Test-Path $planFile) { Add-PlanType 'planning task'; Write-Log "  plan written ($((Get-Content $planFile).Count) lines, planning task)" }
    }
    if ($Plan -and (Test-Path $planFile)) {
      $planHead = if (Test-Path $planFile) { (Get-Content $planFile -Encoding utf8 | Where-Object { $_.Trim() } | Select-Object -First 1) } else { '' }
      if ($planHead -match '^\s*NEEDS YOU:\s*(.+)$') {
        $needText = $Matches[1].Trim()
        if ($UseGit) { $stray = @(Invoke-Git status --porcelain | Where-Object { $_ -and $_ -notmatch '\sTODO\.md$' }); if ($stray.Count -gt 0) { Undo-FailedTry 'planning' } }
        [void](Add-NeedsNote $item $needText)
        if ($UseGit) { Invoke-Git add TODO.md | Out-Null; Invoke-Git commit -q -m 'Needs the user: item does not fit the project' | Out-Null }
        Write-Log "  parked: Qwen needs you on this item: $(Get-ShortText $needText 220)"
        $lastItem = $null; continue
      }
      if ($planHead -match '^\s*TOO BIG:' -and $item -match '\(no split\)') {   # honour '(no split)': plan it as one item
        Write-Log '  the model said it is too big, but the item says (no split); trying it as one item'
      }
      elseif ($planHead -match '^\s*TOO BIG:' -and (Get-SplitDepth $item) -lt $MaxSplitDepth) {
        $parts = @(Get-Content $planFile -Encoding utf8 | Where-Object { $_ -match '^\s*(?:-|\*|\d+[.)])\s+\S' })
        if ($UseGit) { $stray = @(Invoke-Git status --porcelain | Where-Object { $_ -and $_ -notmatch '\sTODO\.md$' }); if ($stray.Count -gt 0) { Undo-FailedTry 'planning' } }
        if (Set-SplitItems $item $parts) {
          Write-Log "  broke it down: Qwen judged it too big and split it into $($parts.Count) smaller items"
          Remove-Item $planFile -Force -ErrorAction SilentlyContinue
          $lastItem = $null; continue
        }
        Write-Log '  Qwen said it is too big but gave no usable parts; trying it as it is'
      }
      if ($UseGit) {
        $stray = @(Invoke-Git status --porcelain | Where-Object { $_ })
        if ($stray.Count -gt 0 -and -not $script:carryFix) { Write-Log '  planning changed files it should not have; undoing that'; Undo-FailedTry 'planning' }
      }
    }

    if ($Plan -and -not (Test-Path $planFile)) { New-AutoPlan $item; Write-Log '  no plan from Qwen; using a basic plan built from the item text' }

    # ---- the work
    $prompt = "Open TODO.md in this folder. Read the notes at the top, then do ONLY this unchecked '- [ ]' item: $itemText ### " +
      'Use .codemap.md in this folder to find the right files and functions (it has line numbers), and copy an existing test when you need a new one. ' +
      $(if (Test-Path (Join-Path $Project 'qtest.py')) { 'For anything you need to try in the running game (keys, frames, screenshots, pixels) use qtest.py in this folder (read its first 40 lines for the API) instead of writing probe scripts. ' } else { '' })
    if ($steerText) { $prompt += "NOTE FROM THE USER (follow it, it overrides the plan where they differ): $steerText ### " }
    $workKept = [bool]$script:carryFix
    if ($script:carryFix -and $script:carryFix.green) {
      $prompt += "YOUR WORK FROM THE LAST TRY IS STILL IN THE FILES and the project check passes with it. Do not start over and do not write it again: run git diff once, compare it with the item, add only what is missing, run the check, then tick the item. ### "
      $script:carryFix = $null
    }
    if ($script:carryFix) {
      $prompt += "FIRST FIX THIS ERROR: the work from your previous try is still in the files, and the loop ran $($script:carryFix.cmd) which fails with: $(ConvertTo-PromptText (Get-ShortText $script:carryFix.out 1500)) ### Read the exact lines the error points to, fix that error, run $($script:carryFix.cmd) once to confirm it is gone, then carry on with the plan. Do not start over. ### "
      $script:carryFix = $null
    }
    if (Test-Path $planFile) {
      $prompt += 'A step plan for it is in .plan.md in this folder: follow it step by step, in order. After each step, run its Done when check; when it passes, append  - STEP n DONE  to the end of that step line in .plan.md (n = the step number), or  - STEP n FAILED: <why>  if it cannot pass. '
      if (Test-Path (Join-Path $Project '.plan-context.md')) { $prompt += 'The code that matters for this item is already gathered, with real line numbers, in .plan-context.md in this folder: read it before searching, and search only for what it does not have. ' }
    }
    $prompt += "VERIFY, DON'T REBUILD: if this feature already exists (the plan starts with ALREADY DONE, or you find it in the code), do NOT build it again and do NOT write a new test harness for it. " +
      "Confirm it with the existing tests$(if ($RunCheck) { " or the project check" }) or by reading the code, then mark the item [x] and add '(Already done - <file:line>, verified by <how>)'. If only part of it exists, build just the missing part. "
    if ($attempts -gt 1 -and (Test-Path $retryNote)) {
      $note = ConvertTo-PromptText ((@(Get-Content $retryNote -Encoding utf8 | Select-Object -First 5) + @(Get-Content $retryNote -Encoding utf8 | Where-Object { $_ -match '^KEPT: ' }) | Select-Object -Unique) -join ' / ')
      if ($workKept) { $prompt += "A PREVIOUS TRY AT THIS ITEM DID NOT FINISH, BUT ITS CODE IS STILL IN THE FILES (see git diff): carry on from it. What happened: $note ### " }
      else { $prompt += "A PREVIOUS TRY AT THIS ITEM FAILED and its changes were undone, so you start from the last good code. What went wrong: $note ### Use a different approach. " }
    }
    if ($attempts -gt 1) {
      $mnote = Get-MentorNote $item $attempts
      if ($mnote) { $prompt += 'DIRECTION FROM YOUR MENTOR (a bigger model that looked at this failure; follow it unless the code proves it wrong): ' + (ConvertTo-PromptText $mnote) + ' ### ' }
      $ff = Join-Path $Project '.findings.md'
      if (Test-Path $ff) { $prompt += "FINDINGS FROM THE LAST TRY (do not check these again): $(ConvertTo-PromptText (Get-ShortText ((Get-Content $ff -Encoding utf8 | Select-Object -Last 12) -join ' / ') 1200)) ### " }
    }
    if ($UseGit) { $prompt += "When you find out something the next try should not have to find again (a cause, a value, a command that works), add one short line to .findings.md in this folder with Add-Content. " }
    Start-Scope $item $steerText
    if ($script:scopeOn) { $prompt += 'STAY IN SCOPE: change the files this item names, plus its own test and a few lines of wiring where needed. A try that changes several other code files, or grows far past this item, is stopped at once. If you find another problem on the way, do not fix it: write one line about it in .findings.md. If the item cannot be done without other files, leave it unchecked and add ''  > Blocked: needs also <files>, because <why>''. ' }
    $prompt += 'Keep changes small and edit only the files it needs. ' +
      $(if ($RunCheck) { "Check your work with this command (it never hangs): $checkCmd . Never wait in Start-Sleep loops. " } else { 'Test your change with a quick command that cannot hang. Never wait in Start-Sleep loops. ' }) +
      'Never delete or fully rewrite an existing source file: change it with small targeted edits. ' +
      'Keep tool output short (pipe commands through Select-Object -First 40) and never read .pyc, binary or large generated files. ' +
      "Before ticking, review your own change once: run git diff --stat and git diff (pipe through Select-Object -First 120), check it does exactly what the item asks, and remove debug prints and leftovers. " +
      "When the item works$(if ($RunCheck) { ' and the check passes' }), change its '- [ ]' to '- [x]' in TODO.md, then end the task right away with a one-line summary. Do not start the next item. " +
      "If you cannot finish it, leave it unchecked and add one short line under it starting with '  > Blocked:' saying why. " +
      "If you find the item does not fit this project (it assumes something the project does not have), stop early: do not build it, leave it unchecked and add ONE line under it: '  > Needs you: <why, one sentence> | Try: <a reworded item that fits> | Try: <a second option>', then end the task."

    if ($media) { $prompt += ' ### You have ComfyUI tools (the comfy MCP server): call server_info first, start from a template (search_templates, fetch_template) and save results into this project with fetch_outputs. Media generation can take minutes: submit, then wait on the job.' }
    if ($serverVision) { $prompt += ' You can look at images and screenshots you save in this folder to check visual results.' }
    $codeRules = Get-RulesText
    if ($codeRules) { $prompt += " ### CODE STANDARDS (follow every one): $codeRules" }
    $lessonsText = Get-LessonsText
    if ($lessonsText) { $prompt += " ### LESSONS FROM YOUR EARLIER TASKS (follow them; standing rules always apply):$lessonsText" }
    $comfyBefore = if ($media) { $cj = Invoke-ComfyCtl @('jobs'); if ($cj) { @($cj.ids) } else { @() } } else { $null }
    Invoke-ClineTask -Cwd $Project -Prompt $prompt -Timeout $RoundTimeout -WatchRepeats $true -Media $media
    [void](Test-Scope -Now)
    $workLines = $script:taskLines
    if ($media) {   # jobs this try queued and nobody will collect; jobs that were there before belong to someone else
      $cj = Invoke-ComfyCtl @('jobs')
      $left = if ($cj) { @(@($cj.ids) | Where-Object { $comfyBefore -notcontains $_ }) } else { @() }
      if ($left.Count) { $dr = Invoke-ComfyCtl (@('drop') + $left); if ($dr -and $dr.dropped) { Write-Log "  ComfyUI: dropped $($dr.dropped) leftover job(s) from this try" } }
      $nx = Get-NextItem
      if (-not ($nx -and (Test-MediaItem $nx))) { Close-ComfyIfOurs 'no ComfyUI item next' }
    }
    $mins = [math]::Round(((Get-Date) - $start).TotalMinutes, 1)

    # ---- verdict
    $checked = -not (Test-ItemOpen $item)
    # The server went away during the try: undo it and try again when it is back, without counting the attempt.
    if (-not $checked -and -not (Test-ServerUp)) {
      Write-Log "  the model server stopped during this try ($mins min); undoing it and retrying when the server is back"
      if ($UseGit) { Undo-FailedTry ("try$attempts-serverlost") }
      $attempts--; $round--
      if (-not (Wait-ForServer 20)) { Write-Log 'STOPPED: the model server stopped responding for 20 minutes.'; break }
      continue
    }
    # Changed code but ended without ticking: one short review task decides whether it is actually done.
    if (-not $checked -and -not $script:repeatStopped -and -not (Get-NeedsNote $item) -and $UseGit) {
      $codeChanged = @(Invoke-Git status --porcelain | Where-Object { $_ -and $_ -notmatch '\sTODO\.md$' -and $_ -notmatch '\.(plan|codemap)\.md$' })
      if ($codeChanged.Count -gt 0) {
        Write-Log '  the try changed code but did not tick the item; asking Qwen to review it...'
        $rp = "REVIEW ONLY. The previous task worked on this TODO.md item but ended without ticking it: $itemText ### " +
          'Run git diff --stat and git diff (pipe through Select-Object -First 150). ' +
          $(if ($RunCheck) { "Run the project check once: $checkCmd . " } else { 'Test the change once with a quick command that cannot hang. ' }) +
          "If the change fully does what the item asks$(if ($RunCheck) { ' and the check passes' }), change the item's '- [ ]' to '- [x]' in TODO.md. " +
          'If something small is missing, you may finish it with small edits and check again. Otherwise leave it unchecked. End with a one-line summary.'
        Invoke-ClineTask -Cwd $Project -Prompt $rp -Timeout $PlanTimeout -WatchRepeats $true -Media $media
        [void](Test-Scope -Now)
        $workLines.AddRange([string[]]$script:taskLines)
        $checked = -not (Test-ItemOpen $item)
        $mins = [math]::Round(((Get-Date) - $start).TotalMinutes, 1)
        if ($checked) { Write-Log '  review: the work was done; Qwen ticked it' } else { Write-Log '  review: not done yet' }
      }
    }
    # Out of scope: the stray files go back to how they were when the try began (saved as a patch); work in the item's own files stays.
    $scopeHint = ''
    if ($script:scopeHit) {
      if ($checked -and (Undo-Checkmark $item "stopped by the scope guard: $($script:scopeHit.why)")) { $checked = $false }
      $scopeHint = "STAY IN SCOPE: the last try was stopped because $($script:scopeHit.why). "
      if ($script:scopeHit.kind -eq 'files') {
        $sd = Join-Path $rejectedRoot ((Get-Date -Format 'yyyyMMdd-HHmmss') + "-try$attempts-scope")
        $sb = Invoke-Scope 'putback' @('--dest', $sd)
        if ($sb -and $sb.status -eq 'ok' -and @($sb.back).Count) { Write-Log "  scope guard: put $(@($sb.back).Count) stray file(s) back; the changes are saved in $sd" }
        else { Write-Log "  scope guard: the stray files could not be put back ($($sb.why)); undoing the whole try"; $script:scopeHit.kind = 'all' }
        $scopeHint += 'Those files are back as they were: leave them alone. '
      }
      $scopeHint += 'Do only what the item asks, in the files it names.'
    }
    $script:scopeOn = $false; Remove-Item $scopeState -Force -ErrorAction SilentlyContinue   # planning and reviews after this are not guarded
    $why = ''; $checkOut = @(); $checkCode = $null
    if ($script:repeatStopped) { $why = "stopped: $($script:stopWhy)" }
    elseif (-not $checked) { $why = "still unchecked (exit code $($script:taskExit))" }
    $passed = $checked -and -not $script:repeatStopped
    if ($passed) {
      $key = "$item".Substring(0, [Math]::Min(40, "$item".Length))
      $doneLine = @(Get-Content $todo -Encoding utf8 | Where-Object { $_ -match '^\s*- \[x\]' -and $_ -match 'Already done' -and $_.Contains($key) })
      if ($doneLine.Count -gt 0) { Write-Log '  note: this was already in the project; Qwen verified it instead of rebuilding it' }
    }
    if ($passed -and $RunCheck) {
      $ErrorActionPreference = 'Continue'
      Push-Location $Project
      Restore-LoopTools
      $checkOut = @(& cmd /c $checkCmd 2>&1 | ForEach-Object { "$_" })
      Pop-Location
      $checkCode = $LASTEXITCODE
      $ErrorActionPreference = 'Stop'
      $checkOut | ForEach-Object { Add-LogLine "  check: $_" }
      if ($checkCode -ne 0) {
        $passed = $false
        $firstFail = ($checkOut | Where-Object { $_ -match 'FAIL|Error|error' } | Select-Object -First 1)
        if (-not $firstFail) { $firstFail = "exit code $checkCode" }
        $why = "checked off, but the check failed: $firstFail"
        if (Undo-Checkmark $item "the check failed after this try: $firstFail") { Write-Log '  unchecked the item again because the check failed' }
        $workLines.AddRange([string[]]($checkOut | Select-Object -Last 20))
      }
    }

    if ($passed) {
      Write-Log "  done in $mins min"
      Add-TryHistory $item 'passed' $mins '' $attempts
      if ($UseGit) {
        Save-Success $item
        $lp = Invoke-Learn @('pass', '--mins', "$mins", '--attempts', "$attempts") $item
        if ($lp -and $lp.status -eq 'saved') { Write-Log "  learning: recipe saved to the playbook ($($lp.recipe) in all), $($lp.dataset.added) training example(s) logged" }
      }
      if (Test-Path $retryNote) { Remove-Item $retryNote -Force }
      if ($Learn -and $mins -ge $SlowMinutes) { Invoke-Reflection -Item $item -Lines $workLines -Failed $false -Minutes $mins -Why '' }
    } elseif ($needs = Get-NeedsNote $item) {
      Write-Log "  Qwen says this item does not fit the project and suggested other wording (after $mins min)"
      if ($UseGit) { Undo-FailedTry ("try$attempts"); Invoke-Git add TODO.md | Out-Null; Invoke-Git commit -q -m 'Needs the user: item does not fit the project' | Out-Null }
      Write-Log "  parked: Qwen needs you on this item: $(Get-ShortText $needs 220)"
      $lastItem = $null; continue
    } else {
      Write-Log "  FAILED after $mins min: $why"
      Add-TryHistory $item 'failed' $mins $why $attempts
      $fr = if ($UseGit -and $attempts -lt $MaxAttempts) { Get-FailingRun } else { $null }
      if ($Learn) { Invoke-Reflection -Item $item -Lines $workLines -Failed $true -Minutes $mins -Why $why }
      if ($scopeHint) { $rn = @($scopeHint) + @(if (Test-Path $retryNote) { Get-Content $retryNote -Encoding utf8 }); [System.IO.File]::WriteAllLines($retryNote, [string[]]$rn, (New-Object System.Text.UTF8Encoding($false))) }
      if ($fr) {
        $first = @($fr.out -split "`n" | Where-Object { $_.Trim() })[-1]
        Write-Log "  kept the work: $($fr.cmd) fails with: $(Get-ShortText $first 160). The next try fixes exactly this error."
        if (Test-Path $retryNote) { Add-Content $retryNote "The loop ran $($fr.cmd) after the try and it failed with: $(Get-ShortText $first 300)" -Encoding utf8 }
        $script:carryFix = @{ item = $item; cmd = $fr.cmd; out = $fr.out }
      } elseif ($UseGit) {
        $kw = if ($attempts -lt $MaxAttempts) { Get-KeepableWork $checkOut $checkCode $(if ($script:repeatStopped) { $script:stopWhy } else { '' }) } else { $null }
        if ($kw) {
          $what = if ($kw.green) { 'the project check passes, but the item was not ticked' } else { (@($kw.out -split "`n" | Where-Object { $_ -match '^\s*FAIL' }) -join '; ') }
          Write-Log "  kept the work: $(Get-ShortText $what 220). The next try carries on from here."
          Add-Content $retryNote "KEPT: the code of the last try is still in the files (see git diff), it was NOT undone. Plan only what is left. Check after the try: $(Get-ShortText $what 300)" -Encoding utf8
          $script:carryFix = @{ item = $item; cmd = $kw.cmd; out = $kw.out; green = $kw.green }
        } else { Undo-FailedTry ("try$attempts") }
      }
    }
  }
  if ($round -ge $MaxRounds) { Write-Log "Stopped after the -MaxRounds limit of $MaxRounds." }
}
finally {
  if ($script:carryFix -and $UseGit) { Undo-FailedTry 'kept-work'; $script:carryFix = $null }   # no half-done work left behind
  Close-ComfyIfOurs 'the run ended'
  Write-Log "=== Run ended after $round round(s) ==="
}
if ($script:reload) { & $PSCommandPath @PSBoundParameters; exit $LASTEXITCODE }
