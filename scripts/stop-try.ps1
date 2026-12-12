# Stops the TODO loop's current try right now, undoes it safely, and (with -Restart) starts the loop again so the same
# item is retried from the last good code, following any Redirect note. Used by the dashboard's Redirect.
# The model server keeps running.
#   powershell -ExecutionPolicy Bypass -File scripts\stop-try.ps1 [-Restart]
param([switch]$Restart, [string]$Config = (Join-Path (Split-Path $PSScriptRoot) 'config.json'))
$ErrorActionPreference = 'Continue'
$root = Split-Path $PSScriptRoot
$cfg = if (Test-Path $Config) { Get-Content $Config -Raw -Encoding utf8 | ConvertFrom-Json } else { [pscustomobject]@{} }
$data = if ($cfg.data_dir) { [Environment]::ExpandEnvironmentVariables($cfg.data_dir) } else { 'data' }
if (-not [IO.Path]::IsPathRooted($data)) { $data = Join-Path $root $data }
$rejectedRoot = Join-Path $data 'rejected'
$stopFlag = Join-Path $data 'stop-after-item.flag'
$all = @(Get-CimInstance Win32_Process)
$loops = @($all | Where-Object { $_.Name -match '^(powershell|pwsh)\.exe$' -and $_.CommandLine -and $_.CommandLine.ToLower().Contains((Join-Path $PSScriptRoot 'run-todo.ps1').ToLower()) })
if ($loops.Count -eq 0) { Write-Output 'No TODO loop is running.'; exit 1 }
$projects = @()
foreach ($l in $loops) {
  $proj = $null
  if ($l.CommandLine -match '-Project\s+"([^"]+)"') { $proj = $Matches[1] }
  if ($proj) { $projects += $proj }
  # the loop's console window (cmd.exe running a loop .bat) closes with it
  $top = $l
  $par = $all | Where-Object { $_.ProcessId -eq $l.ParentProcessId } | Select-Object -First 1
  if ($par -and $par.Name -eq 'cmd.exe' -and $par.CommandLine -match 'TODO Loop|run-loop\.bat') { $top = $par }
  Write-Output "Stopping the TODO loop (process $($l.ProcessId)) for $proj"
  & taskkill /PID $top.ProcessId /T /F 2>$null | Out-Null
}
Start-Sleep -Seconds 1
Remove-Item $stopFlag -Force -ErrorAction SilentlyContinue

foreach ($proj in ($projects | Select-Object -Unique)) {
  if (Test-Path (Join-Path $proj '.git')) {
    $changed = @(& git -C $proj diff --name-only HEAD 2>$null | Where-Object { $_ -and $_ -ne 'TODO.md' })
    $new = @(& git -C $proj ls-files --others --exclude-standard 2>$null | Where-Object { $_ })
    if ($changed.Count -gt 0 -or $new.Count -gt 0) {
      $dest = Join-Path $rejectedRoot ((Get-Date -Format 'yyyyMMdd-HHmmss') + '-redirected')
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
      Write-Output "Undid the try ($($changed.Count) changed, $($new.Count) new file(s)). Saved in $dest"
    } else { Write-Output 'The try had not changed any code yet.' }
    $todo = Join-Path $proj 'TODO.md'
    $head = @(& git -C $proj show HEAD:TODO.md 2>$null)
    if ($head.Count -gt 0 -and (Test-Path $todo)) {
      $open = @{}; foreach ($h in $head) { if ($h -match '^- \[ \] (.+)$') { $open[$Matches[1]] = $true } }
      $lines = [System.Collections.Generic.List[string]](Get-Content $todo -Encoding utf8)
      $n = 0
      for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -match '^- \[x\] (.+)$' -and $open.ContainsKey($Matches[1])) { $lines[$i] = '- [ ] ' + $Matches[1]; $n++ }
      }
      if ($n -gt 0) { [System.IO.File]::WriteAllLines($todo, [string[]]$lines, (New-Object System.Text.UTF8Encoding($false))); Write-Output "Unchecked $n item(s) again." }
    }
  }
  try { [System.IO.File]::AppendAllText((Join-Path $proj 'todo-run.log'), "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] STOPPED: redirected from the dashboard. The try was undone$(if ($Restart) {'; restarting the loop'}).`r`n") } catch {}
  if ($Restart) {
    Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', "`"$PSScriptRoot\run-loop.bat`" `"$proj`" `"$Config`""
    Write-Output "Restarted the loop for $proj. It retries the same item from the last good code."
  }
}
