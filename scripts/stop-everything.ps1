# Stops everything the dashboard started and frees the graphics card and RAM (for gaming, say).
#   powershell -ExecutionPolicy Bypass -File scripts\stop-everything.ps1
#
# 1. The TODO loop and its Cline task. If an item was mid-way, its unfinished changes are undone the same way the loop
#    undoes a failed try: a patch and every new file go to data\rejected\<time>-stopped (nothing is deleted), and
#    an item the model had checked off without a commit is unchecked again. Finished items are already committed.
# 2. The model server listening on the configured port (on this PC), and its window.
# 3. Game test web servers (pygbag) started for the Play tab.
# The dashboard itself keeps running (it uses no GPU); close its window to stop it.
param([switch]$Quiet, [string]$Config = (Join-Path (Split-Path $PSScriptRoot) 'config.json'))
$ErrorActionPreference = 'Continue'
$root = Split-Path $PSScriptRoot
$cfg = if (Test-Path $Config) { Get-Content $Config -Raw -Encoding utf8 | ConvertFrom-Json } else { [pscustomobject]@{} }
$data = if ($cfg.data_dir) { [Environment]::ExpandEnvironmentVariables($cfg.data_dir) } else { 'data' }
if (-not [IO.Path]::IsPathRooted($data)) { $data = Join-Path $root $data }
$rejectedRoot = Join-Path $data 'rejected'
$stopFlag = Join-Path $data 'stop-after-item.flag'
$serverUrl = if ($cfg.server -and $cfg.server.url) { $cfg.server.url } else { 'http://127.0.0.1:8080' }
$port = ([Uri]$serverUrl).Port
function Say($m) { Write-Host $m }

function Get-Mem {
  $gpu = @(& nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits 2>$null | ForEach-Object { [int]$_ })
  $os = Get-CimInstance Win32_OperatingSystem
  [pscustomobject]@{ Vram = ($gpu | Measure-Object -Sum).Sum; RamUsedMb = [int](($os.TotalVisibleMemorySize - $os.FreePhysicalMemory) / 1024) }
}
$before = Get-Mem
$all = @(Get-CimInstance Win32_Process)

# ---------------------------------------------------------------- 1. loop + Cline
$loops = @($all | Where-Object { $_.Name -match '^(powershell|pwsh)\.exe$' -and $_.CommandLine -and $_.CommandLine.ToLower().Contains((Join-Path $PSScriptRoot 'run-todo.ps1').ToLower()) })
$projects = @()
foreach ($l in $loops) {
  $proj = $null
  if ($l.CommandLine -match '-Project\s+"([^"]+)"') { $proj = $Matches[1] } elseif ($l.CommandLine -match "-Project\s+'([^']+)'") { $proj = $Matches[1] }
  if ($proj) { $projects += $proj }
  Say "Stopping the TODO loop (process $($l.ProcessId)) for $proj"
  & taskkill /PID $l.ProcessId /T /F 2>$null | Out-Null
}
# (the loop's Cline task is part of the loop's process tree, so it stopped with it)
Start-Sleep -Seconds 1

foreach ($proj in ($projects | Select-Object -Unique)) {
  if (-not (Test-Path (Join-Path $proj '.git'))) { continue }
  $changed = @(& git -C $proj diff --name-only HEAD 2>$null | Where-Object { $_ -and $_ -ne 'TODO.md' })
  $new = @(& git -C $proj ls-files --others --exclude-standard 2>$null | Where-Object { $_ })
  if ($changed.Count -gt 0 -or $new.Count -gt 0) {
    $dest = Join-Path $rejectedRoot ((Get-Date -Format 'yyyyMMdd-HHmmss') + '-stopped')
    New-Item -ItemType Directory -Force $dest | Out-Null
    if ($changed.Count -gt 0) {
      $patch = & git -C $proj diff HEAD -- . ':(exclude)TODO.md'
      [System.IO.File]::WriteAllLines((Join-Path $dest 'failed-try.patch'), [string[]]$patch, [System.Text.Encoding]::UTF8)
      & git -C $proj checkout HEAD -- @changed 2>$null | Out-Null
    }
    foreach ($f in $new) {
      $to = Join-Path $dest $f
      New-Item -ItemType Directory -Force (Split-Path $to) | Out-Null
      Move-Item -LiteralPath (Join-Path $proj $f) -Destination $to -Force -ErrorAction SilentlyContinue
    }
    Say "Undid the unfinished item in $proj ($($changed.Count) changed, $($new.Count) new file(s)). Saved in $dest"
  }
  # An item Qwen checked off in this unfinished try (not committed) goes back to unchecked.
  $todo = Join-Path $proj 'TODO.md'
  $head = @(& git -C $proj show HEAD:TODO.md 2>$null)
  if ($head.Count -gt 0 -and (Test-Path $todo)) {
    $open = @{}; foreach ($h in $head) { if ($h -match '^- \[ \] (.+)$') { $open[$Matches[1]] = $true } }
    $lines = [System.Collections.Generic.List[string]](Get-Content $todo -Encoding utf8)
    $n = 0
    for ($i = 0; $i -lt $lines.Count; $i++) {
      if ($lines[$i] -match '^- \[x\] (.+)$' -and $open.ContainsKey($Matches[1])) { $lines[$i] = '- [ ] ' + $Matches[1]; $n++ }
    }
    if ($n -gt 0) {
      [System.IO.File]::WriteAllLines($todo, [string[]]$lines, (New-Object System.Text.UTF8Encoding($false)))
      Say "Unchecked $n item(s) that were checked off but not finished and committed."
    }
  }
  try { [System.IO.File]::AppendAllText((Join-Path $proj 'todo-run.log'), "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] STOPPED: Stop everything (gaming mode). Unfinished work was undone.`r`n") } catch {}
}
Remove-Item $stopFlag -Force -ErrorAction SilentlyContinue

# ---------------------------------------------------------------- 2. model server (only one running on this PC)
Remove-Item (Join-Path $data 'engine-state.json') -Force -ErrorAction SilentlyContinue   # a paid engine on that port is off too
$host_ = ([Uri]$serverUrl).Host
if ($host_ -in @('127.0.0.1', 'localhost', '::1', '0.0.0.0')) {
  $all = @(Get-CimInstance Win32_Process)
  $pids = @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | ForEach-Object OwningProcess | Select-Object -Unique)
  foreach ($procId in $pids) {
    $q = $all | Where-Object { $_.ProcessId -eq $procId } | Select-Object -First 1
    if (-not $q) { continue }
    $top = $q
    for ($k = 0; $k -lt 3; $k++) {
      $par = $all | Where-Object { $_.ProcessId -eq $top.ParentProcessId } | Select-Object -First 1
      if ($par -and $par.Name -match '^(cmd|powershell|pwsh)\.exe$') { $top = $par } else { break }
    }
    Say "Stopping the model server ($($q.Name), process $($q.ProcessId))"
    & taskkill /PID $top.ProcessId /T /F 2>$null | Out-Null
  }
}

# ---------------------------------------------------------------- 3. game test servers
$all = @(Get-CimInstance Win32_Process)
$all | Where-Object { ($_.Name -match '^python' -and $_.CommandLine -match 'pygbag') -or ($_.Name -match '^(powershell|cmd)\.exe$' -and $_.CommandLine -match 'serve_web') } | ForEach-Object {
  Say "Stopping the game web server (process $($_.ProcessId))"; & taskkill /PID $_.ProcessId /T /F 2>$null | Out-Null }

Start-Sleep -Seconds 3
$after = Get-Mem
Say ''
Say ("Freed about {0:N1} GB of graphics memory and {1:N1} GB of RAM. Graphics memory in use now: {2:N1} GB." -f (($before.Vram - $after.Vram) / 1024), (($before.RamUsedMb - $after.RamUsedMb) / 1024), ($after.Vram / 1024))
Say 'Everything is stopped. Start the model server again from the dashboard or your own launcher.'
