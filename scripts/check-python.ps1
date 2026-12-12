# Example check for a Python (or pygame) project. Prints a short PASS/FAIL summary and never hangs.
#   powershell -ExecutionPolicy Bypass -File scripts\check-python.ps1 -Project "D:\Projects\My Game"                       (all checks)
#   powershell -ExecutionPolicy Bypass -File scripts\check-python.ps1 -Project "D:\Projects\My Game" -Script results_test.py (one)
# Use it as loop.check_command in config.json:
#   "powershell -NoProfile -ExecutionPolicy Bypass -File \"{root}\\scripts\\check-python.ps1\" -Project \"{project}\""
# Every script runs headless (SDL dummy video/audio) and is killed after -Timeout seconds, so nothing can hang.
# All checks = compile every .py, then run smoke_test.py and every *_test.py in the project folder.
# Exit code 0 = all passed, 1 = something failed. Output is capped: only the last lines of a failing script are shown.
param(
  [string]$Project = (Get-Location).Path,
  [string]$Script  = '',
  [int]$Timeout    = 90,
  [int]$TailLines  = 15
)
$ErrorActionPreference = 'Continue'
$env:SDL_VIDEODRIVER = 'dummy'
$env:SDL_AUDIODRIVER = 'dummy'
$env:PYTHONUNBUFFERED = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
$tmp = Join-Path ([IO.Path]::GetTempPath()) 'qwen-check'
New-Item -ItemType Directory -Force $tmp | Out-Null

function Invoke-Limited([string[]]$PyArgs, [string]$Label) {
  $out = Join-Path $tmp ($Label -replace '[^\w\.-]', '_') ; $err = "$out.err"; $out = "$out.out"
  $quoted = $PyArgs | ForEach-Object { if ($_ -match '\s') { '"' + $_ + '"' } else { $_ } }
  $p = Start-Process -FilePath python -ArgumentList $quoted -WorkingDirectory $Project -NoNewWindow -PassThru `
         -RedirectStandardOutput $out -RedirectStandardError $err
  $null = $p.Handle    # Windows PowerShell only reports ExitCode if the handle was opened early
  $timedOut = -not $p.WaitForExit($Timeout * 1000)
  if ($timedOut) {
    # kill the script and anything it started
    & taskkill /PID $p.Id /T /F 2>$null | Out-Null
  }
  $lines = @(Get-Content $out, $err -ErrorAction SilentlyContinue | Where-Object { $_ -notmatch '^pygame-ce \d|^Hello from the pygame' })
  [pscustomobject]@{ Label = $Label; TimedOut = $timedOut; Code = $(if ($timedOut) { -1 } else { $p.ExitCode }); Lines = $lines }
}

$scripts = @()
if ($Script) { $scripts = @($Script) }
else {
  $scripts = @(Get-ChildItem $Project -File -Filter '*.py' | Where-Object { $_.Name -eq 'smoke_test.py' -or $_.Name -like '*_test.py' } |
               Sort-Object { if ($_.Name -eq 'smoke_test.py') { 0 } else { 1 } }, Name | ForEach-Object Name)
}

$failed = 0
if (-not $Script) {
  $py = @(Get-ChildItem $Project -File -Filter '*.py' | ForEach-Object FullName)
  $r = Invoke-Limited (@('-m', 'py_compile') + $py) 'compile'
  if ($r.Code -eq 0) { Write-Output 'PASS compile (all .py files)' }
  else { $failed++; Write-Output 'FAIL compile:'; $r.Lines | Select-Object -Last $TailLines | ForEach-Object { "   $_" } }
}
foreach ($s in $scripts) {
  if (-not (Test-Path (Join-Path $Project $s))) { $failed++; Write-Output "FAIL $s (file not found)"; continue }
  $start = Get-Date
  $r = Invoke-Limited @('-u', $s) $s
  $secs = [math]::Round(((Get-Date) - $start).TotalSeconds, 1)
  if ($r.TimedOut) {
    $failed++
    Write-Output "FAIL $s : HUNG, killed after $Timeout s. A screen loop waiting for a key, or a loop that never ends. Last output:"
    $r.Lines | Select-Object -Last $TailLines | ForEach-Object { "   $_" }
  } elseif ($r.Code -ne 0) {
    $failed++
    Write-Output "FAIL $s (exit code $($r.Code), $secs s). Last output:"
    $r.Lines | Select-Object -Last $TailLines | ForEach-Object { "   $_" }
  } else {
    $last = ($r.Lines | Where-Object { $_.Trim() } | Select-Object -Last 1)
    Write-Output "PASS $s ($secs s): $last"
  }
}
if ($failed -eq 0) { Write-Output "ALL CHECKS PASSED"; exit 0 } else { Write-Output "CHECKS FAILED: $failed"; exit 1 }
