# Updates Qwen Live to the latest release on GitHub. Your config.json and data folder are never touched.
#   powershell -ExecutionPolicy Bypass -File update.ps1            (update now)
#   powershell -ExecutionPolicy Bypass -File update.ps1 -Check     (only say whether an update is out)
# If this folder is a git clone, it runs "git pull". Otherwise it downloads the latest release zip and copies it over.
param([switch]$Check, [switch]$Restart, [int]$DashboardPid = 0)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
Set-Location $root

$repo = 'emilk143/qwen4-live-dashboard'
if (Test-Path "$root\config.json") {
  try { $c = Get-Content "$root\config.json" -Raw | ConvertFrom-Json; if ($c.update_check.repo) { $repo = $c.update_check.repo } } catch {}
}
$current = (Get-Content "$root\VERSION" -ErrorAction SilentlyContinue | Select-Object -First 1).Trim()
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
try {
  $rel = Invoke-RestMethod "https://api.github.com/repos/$repo/releases/latest" -Headers @{ 'User-Agent' = 'qwen-live-dashboard' } -TimeoutSec 20
} catch { Write-Host "Could not reach GitHub to check for updates: $($_.Exception.Message)"; if (-not $Check) { pause }; exit 1 }
$latest = $rel.tag_name.TrimStart('v')
function Convert-Ver($v) { try { [version]($v -replace '[^\d.].*$', '') } catch { [version]'0.0.0' } }
Write-Host "Installed: $current    Latest release: $latest"
if ((Convert-Ver $latest) -le (Convert-Ver $current)) { Write-Host 'You already have the latest version.'; if (-not $Check -and $Restart) { pause }; exit 0 }
if ($Check) { Write-Host "Update available: $($rel.html_url)"; exit 0 }

if ($DashboardPid) {
  Write-Host 'Closing the dashboard while it updates (the TODO loop and the model server keep running)...'
  & taskkill /PID $DashboardPid /T /F 2>$null | Out-Null
  Start-Sleep -Seconds 2
}

if ((Test-Path "$root\.git") -and (Get-Command git -ErrorAction SilentlyContinue)) {
  Write-Host 'Updating with git...'
  & git -C $root fetch --tags origin
  & git -C $root pull --ff-only origin main
  if ($LASTEXITCODE -ne 0) { Write-Host 'git could not update cleanly (did you change files in this folder?). Your files were left as they were.'; pause; exit 1 }
} else {
  Write-Host "Downloading $($rel.tag_name)..."
  $tmp = Join-Path ([IO.Path]::GetTempPath()) ('qwen-live-update-' + [guid]::NewGuid().ToString('N'))
  New-Item -ItemType Directory -Force $tmp | Out-Null
  $zip = Join-Path $tmp 'release.zip'
  Invoke-WebRequest $rel.zipball_url -OutFile $zip -UseBasicParsing -Headers @{ 'User-Agent' = 'qwen-live-dashboard' }
  Expand-Archive $zip -DestinationPath "$tmp\x" -Force
  $src = Get-ChildItem "$tmp\x" -Directory | Select-Object -First 1
  Get-ChildItem $src.FullName -Force | Where-Object { $_.Name -notin @('config.json', 'data', '.git') } | ForEach-Object {
    Copy-Item $_.FullName -Destination $root -Recurse -Force
  }
  Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
}
Write-Host "Updated to $latest. What's new: $($rel.html_url)"
if ($Restart) {
  Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', "`"$root\start-dashboard.bat`"" -WorkingDirectory $root
} else { pause }
