# Optional: ComfyUI for audio and video generation, plus Comfy MCP so Qwen can use it as a tool.

# The Setup tab runs this for you; you can also run it yourself:

#   powershell -ExecutionPolicy Bypass -File setup-comfyui.ps1

#   powershell -ExecutionPolicy Bypass -File setup-comfyui.ps1 -Gpu amd

# Installs from official sources only: comfy-cli and comfy-mcp (Comfy-Org, from PyPI), which install ComfyUI from

# github.com/comfyanonymous/ComfyUI and PyTorch from pytorch.org. Everything goes into data\ (data\comfy-venv and

# data\comfyui). About 6-8 GB. Models for audio and video are downloaded separately by the Setup tab.

# Telemetry in comfy-cli is switched off.

param([ValidateSet('nvidia', 'amd', 'cpu')][string]$Gpu = 'nvidia', [string]$Python = 'python', [string]$Workspace = '', [switch]$McpOnly)

$ErrorActionPreference = 'Stop'

$root = $PSScriptRoot

$venv = Join-Path $root 'data\comfy-venv'

if (-not $Workspace) { $Workspace = Join-Path $root 'data\comfyui' }

$env:DO_NOT_TRACK = '1'

$env:COMFY_NO_TELEMETRY = '1'



if (-not (Test-Path "$venv\Scripts\python.exe")) {

  Write-Host 'Creating the ComfyUI environment (data\comfy-venv)...'

  & $Python -m venv $venv

  if ($LASTEXITCODE -ne 0) { Write-Host 'Could not create a Python environment. Python 3.10-3.12 works best for ComfyUI.'; exit 1 }

}

$py = "$venv\Scripts\python.exe"

& $py -m pip install --upgrade pip

& $py -m pip install "comfy-cli>=1.14.0" comfy-mcp

if ($LASTEXITCODE -ne 0) { Write-Host 'Installing comfy-cli / comfy-mcp failed.'; exit 1 }

$comfy = "$venv\Scripts\comfy.exe"

$env:VIRTUAL_ENV = $venv            # ComfyUI's own packages go into data\comfy-venv too

$env:Path = "$venv\Scripts;$env:Path"

& $comfy --skip-prompt tracking disable | Out-Null

if ($McpOnly) {
  if (-not (Test-Path (Join-Path $Workspace 'main.py'))) { Write-Host "No ComfyUI (main.py) in $Workspace"; exit 1 }
  & $comfy --skip-prompt set-default "$Workspace"
  Write-Host ''
  Write-Host "Comfy MCP is installed and points at $Workspace. Press Re-check on the Setup tab."
  exit 0
}



Write-Host "Installing ComfyUI into $Workspace (with PyTorch for $Gpu; this takes a while)..."

& $comfy --skip-prompt --workspace="$Workspace" install "--$Gpu"

if ($LASTEXITCODE -ne 0) { Write-Host 'The ComfyUI install failed. Scroll up for the reason, then run this script again.'; exit 1 }



if ($Gpu -eq 'nvidia') {

  $ok = & $py -c "import torch; print(torch.cuda.is_available())"

  if ("$ok".Trim() -ne 'True') { Write-Host 'Warning: PyTorch cannot see the NVIDIA card. Update the graphics driver, then run this again.' }

}

Write-Host ''

Write-Host 'ComfyUI is installed. In the dashboard press Re-check on the Setup tab, then Save launcher + buttons:'

Write-Host 'the Control tab then gets ComfyUI buttons, and the TODO loop gives Qwen the ComfyUI tools for media items.'

