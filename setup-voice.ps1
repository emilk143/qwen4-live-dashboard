# Optional: offline voice for the Talk tab (speech-to-text with faster-whisper, text-to-speech with Piper).
# Without it the dashboard uses your browser's own speech, which also works.
#   powershell -ExecutionPolicy Bypass -File setup-voice.ps1
#   powershell -ExecutionPolicy Bypass -File setup-voice.ps1 -Voice en_US-amy-medium
# Downloads: Python packages (~300 MB), one Piper voice (~63 MB), and the Whisper base.en model (~145 MB, on first use).
# Everything goes into data\ (data\voice-venv and data\voice-models). Runs on the CPU only.
param([string]$Voice = 'en_US-ryan-medium', [string]$Python = 'python')
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$venv = Join-Path $root 'data\voice-venv'
$piperDir = Join-Path $root 'data\voice-models\piper'
New-Item -ItemType Directory -Force $piperDir | Out-Null

if (-not (Test-Path "$venv\Scripts\python.exe")) {
  Write-Host 'Creating the voice environment (data\voice-venv)...'
  & $Python -m venv $venv
}
& "$venv\Scripts\python.exe" -m pip install --upgrade pip
& "$venv\Scripts\python.exe" -m pip install "faster-whisper==1.2.1" "av<16" "piper-tts==1.9.1" psutil
if ($LASTEXITCODE -ne 0) { Write-Host 'Installing the voice packages failed. Python 3.10-3.12 works best for this.'; exit 1 }

# Piper voice names look like en_US-ryan-medium: <lang>_<REGION>-<name>-<quality>
if ($Voice -notmatch '^([a-z]{2})_([A-Z]{2})-([a-z_]+)-(x_low|low|medium|high)$') { throw "Unexpected voice name: $Voice" }
$lang = $Matches[1]; $region = $Matches[2]; $name = $Matches[3]; $q = $Matches[4]
$base = "https://huggingface.co/rhasspy/piper-voices/resolve/main/$lang/${lang}_$region/$name/$q/$Voice"
foreach ($ext in '.onnx', '.onnx.json') {
  $out = Join-Path $piperDir ($Voice + $ext)
  if (-not (Test-Path $out)) { Write-Host "Downloading $Voice$ext..."; Invoke-WebRequest "$base$ext" -OutFile $out -UseBasicParsing }
}
Write-Host ''
Write-Host "Offline voice is ready. Restart the dashboard; voices are picked on the Talk tab."
Write-Host 'More voices: https://huggingface.co/rhasspy/piper-voices (run this script again with -Voice <name>).'
