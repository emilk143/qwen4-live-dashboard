# Changelog

All notable changes to Qwen Live are listed here. Versions follow [Semantic Versioning](https://semver.org/):
MAJOR for changes that need you to change your setup, MINOR for new features, PATCH for fixes.
Update with `update.ps1` (or the Update button on the Control tab).

## [1.0.0] - 2026-12-12

First public release.

- Live view of a local Qwen 4 coding loop: current TODO item, phase, plan, live agent actions, live git diff,
  commits, undone tries, check results, tokens per second and context fill (llama.cpp).
- TODO loop for the Cline CLI with a planning step, an optional check command, git commit on pass, safe undo on
  fail, retry notes and self-written lessons.
- Verify, don't rebuild: before planning an item the model searches the code; a feature that already exists is
  checked and ticked off as "Already done" instead of being built again.
- Controls: start the loop, stop after this task, restart from any item, redirect notes, stop everything, and
  start or switch the model server through your own launcher commands.
- TODO editor with backups, undo, split-into-parts and "Ask Qwen" task breakdown.
- Talk tab: chat with the model about its work, with optional offline voice (faster-whisper + Piper) or the
  browser's own speech.
- Play tab for web, Python, Node, Godot and .exe projects; optional headless renders of pygame projects.
- System stats (CPU, RAM, NVIDIA GPUs, disks), one-hour charts, item history and ETA, Windows notifications.
- Optional phone access on your home network with a PIN.
- Works with any OpenAI-compatible server: llama.cpp, LM Studio, Ollama, vLLM, SGLang.
- Setup tab: checks this PC (graphics cards, RAM, processor, PCIe, disk), finds what is already installed and
  says keep or replace for each part (llama.cpp builds, Qwen 4 GGUF files, drivers, Python, Node.js, Cline, git,
  other model servers, ComfyUI), recommends the Qwen 4 quant that fits, downloads only what is missing from
  official sources (SHA-256 checked, resumable), and autotunes llama.cpp for this PC (expert placement, expert
  cache, batch size, plus a long-prompt stability test).
- The Control tab's mode buttons are made for this PC: only downloaded models, All GPUs only with two or more
  NVIDIA cards, Light + ComfyUI on a one-card PC and Qwen + ComfyUI on the second card of a two-card PC.
- Optional extras with a "can run / limited / can't run" rating from the specs and the benchmark: Qwen vision,
  ComfyUI, Comfy MCP (Qwen's media tools), music and sound (ACE-Step 1.5) and video (Wan 2.2 5B).
- ComfyUI card on the Control tab (start, stop, ComfyUI only). The TODO loop gives Qwen the ComfyUI tools only for
  items that ask to generate images, sound, music or video, and tells Cline the server's context size and vision.
- The loaded Qwen 4 version (quant, size, context, mode, vision, llama.cpp build) in the top bar and Control tab.
- Everything is set in one config.json; update check against GitHub releases and update.ps1.
