<p align="center"><img src="docs/qwen-face.png" width="160" alt="Qwen Live"></p>

# Qwen Live

**A local dashboard and hands-off coding loop for Qwen 4.** Watch your local Qwen 4 work through a TODO list in real
time, steer it, talk to it, and let it set itself up and tune itself for your PC.

![Live view](docs/screenshots/live.png)

Qwen Live runs on your own PC. It talks to a local model server (llama.cpp, or any OpenAI-compatible server) and
drives the [Cline](https://github.com/cline/cline) CLI through a TODO list: one small item at a time, with a plan, a
check, a git commit when it passes and a clean undo when it fails. The dashboard shows everything as it happens.

- **Live**: the current item, its plan and progress, every action the agent takes, the live code diff, tokens per
  second, context fill, CPU, RAM and GPU use.
- **Setup**: checks your PC, finds what is already installed, recommends the right Qwen 4 build, downloads it (after
  you confirm) and benchmarks llama.cpp settings to find the fastest ones for your hardware. Optional extras (Qwen
  vision, ComfyUI with music, sound and video models) each say whether your PC can run them.
- **TODO list**: add, edit, reorder and split items; "Ask Qwen" breaks a big request into small, testable items.
- **Talk**: chat with the model about what it is doing, by text or voice; redirect it mid-task.
- **Goal mode**: give a project a goal and a checklist; when the TODO list runs out, the model reviews its work
  against the checks and writes the next items until every check passes or a limit is reached.
- **Progress tab**: a picture after every passing item, a timeline to play through, a before/after slider and a
  timelapse video/GIF.
- **GitHub (optional)**: connect your account, link or clone a repository, and push the model's passing work to a
  branch or a pull request. Off by default.
- **Drop files into Talk**: drag in images, files or folders (or paste a screenshot) and ask about them; turn them into
  TODO tasks or copy them into the project.
- **Checks before building**: new items are checked against finished work and the code, the model verifies a feature
  that already exists instead of rebuilding it, and an item that does not fit the project comes back as
  "Needs you" with suggested rewordings.
- **Control**: start the loop, stop after the current task, restart from any item, switch between the modes your PC
  can run (Normal, Fast, All GPUs, Light + ComfyUI), start and stop ComfyUI, stop everything to free the GPU.
- **Always visible**: the top bar shows which Qwen 4 is loaded (quant, context, mode); the Control tab adds its size,
  vision and the llama.cpp build.
- **History**: every try with its time and result, an ETA for the rest of the list, one-hour charts.
- **Models**: find free open models that fit your PC, install one or add a model file you already have, switch between
  them, and go back to your usual mode in one click.
- **Benchmark**: tick your models and see which one really solves coding tasks on your hardware, and how fast.
- **Need-you light**: a red "N need you" pill on every tab when an item waits for your answer in any project.
- **Paid engines (optional)**: hand the work to DeepSeek or Claude Sonnet with your own API key and hard spending limits,
  and fall back to your own model at the limit. Off until you switch one on.
- **Mentor (optional)**: a bigger paid model looks at a failed try and gives your model a direction for the next one.
- **Access from anywhere (optional)**: open the dashboard on your phone away from home through Tailscale, with a password.
- **Play**: run what it built (web builds, Python, Node, Godot, .exe) straight from the dashboard.

Version **1.14.0** · [Changelog](CHANGELOG.md) · MIT licence

## Which release should I use?

Two releases are kept on the [Releases page](https://github.com/emilk143/qwen4-live-dashboard/releases):

| | **1.14.0** (latest) | **1.9.0** (older, kept on purpose) |
|---|---|---|
| Best for | Most people: one graphics card for Qwen and a second one free for ComfyUI (art, music, sound), or a single card | Running Qwen spread over all your graphics cards, with ComfyUI started and stopped by hand |
| ComfyUI | Started **automatically** for items that need it (when the current mode leaves it a card), leftover jobs dropped after each try, closed again afterwards to give its memory back | Started and stopped by you (Control tab or the mode buttons); an item that needs ComfyUI waits until you start it |
| Modes | All the modes the Setup tab makes (Normal, Fast, All GPUs, Light + ComfyUI). In All GPUs ComfyUI is never started automatically, because that mode uses its card | The same modes, switched by hand |
| Also in it | Models tab (find, install, benchmark and switch local models), kill guard, "need you" light, 10 faces, answering Needs-you items while the loop runs, lighter page updates for phones, plan contracts and a code standards file, project-scoped planning and review, fixes (try history, saving names, redirect restart), 1.12.0's safety and reliability fixes (only its own pages can send commands, error log and badge, log roll-over, self-closing loop windows), and 1.13.0's optional paid engines, mentor and access from anywhere, kept work between tries, Restart moving to the project you picked, and 1.14.0's benchmark and picking your own model files | – |

Both have everything up to 1.9.0 (Refine & Polish, Learning tab, goal mode, Play, ports). If you mostly run in
All GPUs mode and do not use ComfyUI, 1.9.0 behaves the same as before; 1.14.0 also works in that mode.

## Supported Qwen 4 models

Qwen 4 is currently released as one open-weight model: **Qwen4-35B-A3B**, a mixture-of-experts model (35B
parameters in total, about 3B active per token). Because only a few experts run per token, much of the model can
stay in system RAM while the graphics card does the heavy work, so it runs well on ordinary gaming PCs.

The Setup tab uses the GGUF builds from [unsloth/Qwen4-35B-A3B-GGUF](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF).
Each quant is two files: the weights and an 11.5 GB n-gram ("engram") table. Most quants share the same table, so a
second quant costs only its weights (Setup links the shared file instead of downloading it again).

| Quant | Weights | Good for | Rough minimum |
|---|---|---|---|
| UD-Q8_K_XL / Q6_K_XL / Q5_K_XL | 40.5 / 30.5 / 27.8 GB | Highest quality, when the weights fit on your graphics card(s) | 32-48 GB of VRAM |
| **UD-Q4_K_XL** | 24.7 GB | The clear quality step above Q3 | 16 GB VRAM + 48-64 GB RAM |
| **UD-Q3_K_XL** (recommended) | 19.4 GB | Best balance for 12-16 GB cards with 32 GB RAM | 12 GB VRAM + 32 GB RAM |
| UD-IQ2_M | 15.1 GB | Fast profile; lower quality | 8 GB VRAM + 32 GB RAM |
| UD-IQ1_M | 10.8 GB | Last resort for small PCs | 8 GB VRAM + 16-24 GB RAM |

Plus 11.5 GB on disk for the n-gram table, and 0.9 GB if you want vision (`mmproj-F16.gguf`, lets Qwen read
screenshots). Other GGUF builds of Qwen4-35B-A3B (ggml-org, bartowski and others) also work if you start the
server yourself; the Setup tab's downloads and tuning use the Unsloth files.

**Measured** (llama.cpp b13132, Windows 11, PCIe 3.0, 128K context, 49K-token prompt):

| Hardware | Profile | Reading | Writing |
|---|---|---|---|
| RTX 4070 Ti SUPER 16 GB + 32 GB RAM | UD-Q3_K_XL, 24 expert layers in RAM, 3 GB expert cache | ~1,260 tok/s | ~66 tok/s |
| same + RTX 3070 Ti 8 GB (on a PCIe x1 riser) | UD-Q3_K_XL split over both cards by layer | ~2,565 tok/s | ~76 tok/s |
| RTX 4070 Ti SUPER 16 GB + 32 GB RAM | UD-IQ2_M (Fast profile) | not measured | ~127 tok/s |
| RTX 4070 Ti SUPER 16 GB + 32 GB RAM | UD-Q3_K_XL Light (room for ComfyUI) | ~710 tok/s | ~34 tok/s |

Your numbers will differ; the Setup tab's autotune measures your own.

## Supported model servers

| Server | Works | Notes |
|---|---|---|
| **llama.cpp** (`llama-server`) | Fully | Recommended. Live tokens per second and context fill (from `/slots`), server profiles, Setup and autotune. Use build b13132 or newer. |
| LM Studio | Yes | Start its local server (default `http://127.0.0.1:1234`) with a Qwen 4 GGUF loaded. Speed is shown for the dashboard's own chats only. |
| Ollama | Yes | `http://127.0.0.1:11434`. Needs an Ollama version with Qwen 4 support and a Qwen 4 model pulled. Set `server.model` to its name. |
| vLLM, SGLang, others | Yes | Any server with an OpenAI-compatible `/v1/chat/completions` and `/v1/models`. |

Set the address in `config.json` (`server.url`), or press **Use this server** on the Setup tab when it finds one.

## Requirements

- **Windows 10 or 11** (the TODO loop and the Setup tab's downloads and tuning use PowerShell and Windows builds of
  llama.cpp). The dashboard itself also runs on Linux and macOS, pointed at a server you start yourself; that is untested.
- **Python 3.10 or newer** ([python.org](https://www.python.org/downloads/), tick "Add python.exe to PATH").
- For the TODO loop: **Node.js 20+**, **git** and the **Cline CLI** (`npm install -g cline`). The Setup tab can install all three.
- A graphics card helps a lot: NVIDIA (CUDA build) is tuned and tested; AMD and Intel cards use the Vulkan build; without one,
  the CPU build runs, slowly.

## Quick start

1. Download the [latest release](https://github.com/emilk143/qwen4-live-dashboard/releases/latest) and unzip it, or
   `git clone https://github.com/emilk143/qwen4-live-dashboard.git` (cloning makes updates a one-liner).
2. Double-click **`start-dashboard.bat`**. It opens `http://127.0.0.1:8765` in your browser.
3. Open the **Setup** tab and press **Check this PC**.

![Setup tab](docs/screenshots/setup.png)

4. Read the **Already installed** list. For each part it says **keep** (current and suitable, it is reused as it is),
   **replace** (out of date or the wrong build: a new copy is put next to it; your files are never deleted), or **install**.
5. Check the recommendation, pick another quant if you like, and press **Download**. You see the exact files and sizes
   before anything starts. Downloads come only from github.com/ggml-org/llama.cpp and huggingface.co/unsloth, are checked
   against their SHA-256, and resume if interrupted.
6. Install any missing tools (Node.js, git, Cline) with the buttons under **Tools for the TODO loop**.
7. Press **Start autotune** (5-15 minutes per profile, with the model server stopped), then **Save launcher + buttons**.
   This writes `start-qwen4.ps1` and puts one button per profile on the Control tab.
8. Optional: in **5. Optional extras**, add Qwen vision, ComfyUI, Comfy MCP and the music or video models your PC can run
   (see below). Press **Save launcher + buttons** again afterwards so the Control tab gets the ComfyUI modes.
9. On the **Control** tab start the server with one of those buttons, pick a project at the top, and press **Start the loop**.

Already running Qwen 4 in llama.cpp, LM Studio or Ollama? Skip the downloads: set `server.url` (or press **Use this
server**), and go straight to step 9.

### Try it on the example project

`examples/tiny-notes/TODO.md` is a small Python project with seven items. Copy the folder somewhere, set
`projects_root` in `config.json` to its parent folder, pick it at the top of the dashboard, and start the loop.

## Optional extras: vision, ComfyUI, music and video

The Setup tab's last section lists these. Each gets a rating for **your** PC: **can run** (next to Qwen), **limited**
(slowly, or only with Qwen stopped) or **can't run**, with the reason. The rating uses your graphics cards and RAM, and
after autotune the graphics memory and free RAM it measured while Qwen was running.

| Extra | What it adds | Download | Where it runs |
|---|---|---|---|
| **Qwen vision** | Qwen can look at screenshots and pictures of what it built. | 0.9 GB (`mmproj-F16.gguf`, Unsloth) | On the processor in the normal modes (no graphics memory, roughly 5-20 s per screenshot); on the second card in All GPUs mode. |
| **ComfyUI** | The engine for the models below. Installed with Comfy-Org's `comfy-cli` into `data\comfyui`. An existing ComfyUI is found and reused. | ~7 GB with PyTorch | On the second NVIDIA card of a two-card PC; on a one-card PC it shares the card while Qwen runs in **Light** mode. |
| **Comfy MCP** | Comfy-Org's official MCP server, so Qwen can generate media during a TODO item. | small | The TODO loop gives these tools to Qwen only for items that ask to generate images, sound, music or video; code items keep a small prompt. |
| **Music and sound** | ACE-Step 1.5 turbo: songs, loops and sound effects from a description. | 10 GB (Comfy-Org) | Wants about 6 GB of free graphics memory. |
| **Video** | Wan 2.2 5B: short 720p clips from text or a picture. | 18 GB (Comfy-Org) | Wants about 8 GB of free graphics memory and 16 GB of free RAM; several minutes per clip. |

Graphics memory needs for the ComfyUI models are estimates from the ComfyUI documentation; ComfyUI moves what does
not fit into RAM, which is slower but works. The **Stop Qwen, start ComfyUI only** button on the Control tab frees
the whole PC for a heavy job.

How the modes share the hardware:

- **Two or more NVIDIA cards**: Qwen runs on the first card, ComfyUI gets the second. **All GPUs** puts Qwen on every
  card (fastest) and closes ComfyUI first.
- **One card**: **Light + ComfyUI** keeps all of Qwen's experts in RAM so it needs only about 5-7 GB of graphics memory
  and ComfyUI gets the rest. It is roughly half as fast as Normal (measured on a 16 GB card: ~710 read / 34 write
  tok/s against ~1,260 / 66). Normal and Fast close ComfyUI first.

## How the TODO loop works

Each project is a folder with a `TODO.md`:

```markdown
# My game

**Notes for the coding agent**
- Do ONE unchecked item per task, then stop.

## Items

- [ ] Add a pause menu with Resume and Quit (test: pause_test.py)
- [ ] Save the high score to scores.json
```

For every unchecked item, the loop (`scripts/run-todo.ps1`):

1. **Plans**: a short Cline task writes `.plan.md` with 2-5 steps, each with a "Done when" check.
2. **Works**: a fresh Cline task does only that item, following the plan, and ticks it off when it works.
3. **Checks**: your `loop.check_command` runs (for example your tests). The item only counts if it passes.
4. **Commits** the change with git, or **undoes** a failed try: changed files go back to the last good commit and new
   files are moved (never deleted) to `data/rejected/<time>`, with a patch of the try.
5. **Learns**: after a failed or slow item the model writes a one-line lesson to `data/lessons/lessons.md`, and a retry
   note for its next try. The standing rules and lessons are given to the coding agent with every task. Each passing item saves a short recipe (`data/learn/playbook.jsonl`) that the planner is
   shown for similar items later, plus training examples (`data/dataset/*.jsonl`, chat format, nothing is trained).
   Once a day the model reviews its own failures and proposes rule or planner changes; nothing changes until you
   approve them on the **Learning** tab, which also shows a scorecard and what each lesson did.

A try that ends without ticking its item keeps its code for the next try when your check passes with it, or when only 1 to
3 lines starting with `FAIL` are left (`loop.keep_work`). Anything that no longer builds or starts is undone as before.

Put `(no split)` in an item to keep the loop from splitting it into smaller items.

A try is also stopped if the same action repeats several times in a row, or if it tries to kill processes by name
(kill guard, `loop.kill_guard`). **Stop after this task** stops the loop
between items, so nothing is cut off halfway. **Redirect** (Talk tab) gives the model a note for its next try.

The loop uses its own Cline settings folder (`data/cline-data`) pointed at your server, so your normal Cline setup in
VS Code is left alone. Set `loop.cline_data_dir` to `"user"` to use your own Cline settings (and MCP servers) instead.

## Goal mode

![Goal tab](docs/screenshots/goal.png)

Open the **Goal** tab, describe the finished project, list checks the model can test (one per line), set a limit
(review cycles or hours) and turn goal mode on. It is saved as `GOAL.md` in the project. Each time the TODO list runs
out, the model reviews the project against the checks (without changing code), the loop ticks what passes with a
short note, and adds the next items for the rest under `## Goal cycle N` in `TODO.md`. The loop stops when every
check passes (and your `check_command`, if you set one) or a limit is reached.

## Switching models and the benchmark

**Switch.** On the Control tab, the *Local models* card has a list of the models you can pick. Choose one and press
**Switch**; **Back to default** starts your usual model again. Models you install in the Models tab are in the list by
themselves. For a file you already have, open the Models tab and press **+ Add a model file I already have** (the file
is not moved, and Qwen Live never deletes it). Switching needs llama.cpp's `llama-server`, and waits while the loop runs.

**Picture reading.** Many models can look at screenshots with a second "vision" file from the same maker. In the Models
tab press **Picture reading** next to a model: when its maker offers them, you can choose a small file (less memory) or
the full-quality one. For Muse Glimmer 1.5 30B that is 1.7 GB or 3.9 GB. It is used from the next time you switch to that
model. It runs on your second graphics card when that has room, otherwise on the processor, which is slower.

**Benchmark.** In the Models tab, tick the models, choose the length and press **Start benchmark**:

- *Short* has 8 tasks, *Full* has 20: writing code, fixing bugs in a small game that was made for this test, adding a
  feature, planning in strict JSON, calling tools, leaving correct code alone, and (Full) two tasks with about 30,000
  tokens of code to read.
- Every answer is run against hidden tests, so the score is what the model got right, not how good it sounds. Reading and
  writing speed are measured too, and the result is kept with your hardware and settings.
- A task that takes longer than the time you allow (4 to 60 minutes) counts as not solved, and is listed separately.
- Your default model is measured with its own settings. Others are started one at a time, on your biggest graphics card or
  on all of them, and your usual model is started again at the end, also when you cancel.
- Time: on a 16 GB graphics card one full run took 5 minutes with a fast model and 28 minutes with a slower one.
- Scores can move by a task or two between runs. Use 2 or 3 runs when two models are close.
- It needs [Node.js](https://nodejs.org) 20 or newer to check the answers. The tested code cannot read your files, write
  files or start programs.

To check the benchmark itself without a model: `python dashboard/fullbench.py selftest`.

## Paid engines and the mentor (optional)

Everything works with your local model alone. If you want a bigger model for a hard stretch, the **Control** tab has:

- **Paid engines**: DeepSeek V4.1 Flash or Claude Sonnet 5.5, with your own API key from that company. Press **Add key**,
  check the limits, then **Use this engine**. Your own model stops, and a small relay answers on its port until you press
  **Back to your own model** or a limit is reached.
- **Mentor**: your own model keeps doing the work; the paid model is only asked before a failed item is tried again.

What to know first:

- It costs real money on your account with that company. The start limits are $5 a day and $25 per project for each engine,
  and $1 a day and $10 a month for the mentor. The answer that crosses a limit is still finished, so the total can end
  slightly above it. Set a limit on the company's own site as well.
- Costs are counted from the token numbers the company reports and the prices in `data/engine-prices.json` (made when you first
  change a limit; correct it there if prices change). The company's bill is what counts.
- Your prompts, code and tool results are sent to that company. DeepSeek's service is hosted in China.
- It was tested with pretend providers rather than long paid runs, so start with a low limit.
- Windows only for now, with the model server on the same PC and at least one server mode from the Setup tab to go back to.

## Refine & Polish

The **Goal** tab has ready-made check packs for making a product solid: bug hunt, performance, code quality, tests,
security basics and release readiness, plus add-ons for games, websites, apps and APIs. A separate **Visual refinement** set runs
three passes in order (layout, then colour/type/spacing, then motion and feedback), with before/after screenshots. Pick packs or single checks
(or let the model suggest some) and they are added to `GOAL.md`, so goal mode works through them. Packs are JSON files
in `dashboard/packs/`: add your own the same way.

## Progress pictures

With `snapshot.enabled` set to `true`, the dashboard renders the project after every item that passes (from exactly
that commit, in the background) and adds the picture to the **Progress** tab. Compare any two with the before/after
slider, play through them, or make a timelapse (needs FFmpeg). It finds the start file itself (`main.py`, `game.py`,
`run.py`, `app.py`, or a package's `main.py` that uses pygame); set `snapshot.entries` to `{"Project name": "path/to/start.py"}`
if it can't.

![Progress tab](docs/screenshots/progress.png)

## More screenshots

| TODO list | Talk |
|---|---|
| ![TODO list](docs/screenshots/todo.png) | ![Talk](docs/screenshots/talk.png) |
| **Control** | **History** |
| ![Control](docs/screenshots/control.png) | ![History](docs/screenshots/history.png) |

## Configuration

Everything is in **`config.json`** (created from `config.example.json` on first start; it is never overwritten by updates).

| Key | What it does |
|---|---|
| `port` | Dashboard port (default 8765). |
| `user_name`, `assistant_name` | How the model addresses you in chat, and its name. |
| `server.url` | Model server, e.g. `http://127.0.0.1:8080` (llama.cpp), `:1234` (LM Studio), `:11434` (Ollama). |
| `server.model` | Model id to request. Empty = the first one the server lists. |
| `server.api_key` | Only if your server needs one. |
| `launchers` | Server start buttons: `[{"id": "fast", "label": "Fast", "command": "C:\\path\\start.bat"}]`. Setup writes these for you. Optional `"comfyui": "start"` or `"stop"` per button. |
| `vision` | Load Qwen's vision file in the launchers Setup writes. |
| `comfyui` | `path` (the folder with main.py), `url`, `python` (empty = found automatically), `cuda_device` (which card, nvidia-smi numbering), `extra_args`, `mcp` (give Qwen the ComfyUI tools for media items). Setup fills this in. |
| `projects_root` | Folder whose sub-folders (with a TODO.md or .git) show up as projects. New projects are made here. |
| `project` | The project shown at start. |
| `loop.check_command` | Command that must pass before an item counts. `{project}` and `{root}` are filled in. Example for Python: `powershell -NoProfile -ExecutionPolicy Bypass -File "{root}\\scripts\\check-python.ps1" -Project "{project}"`. For Node: `npm test`. |
| `loop.round_timeout_s`, `loop.max_attempts`, `loop.max_split_depth`, `loop.max_skips`, `loop.plan`, `loop.direct_plan`, `loop.learn`, `loop.use_git` | Loop limits and steps (how deep a failing item may be split, how many set-aside items stop a run, and whether plans come from one direct request with the code gathered for it, `scripts/planner.py`). |
| `loop.keep_work` | Carry unfinished but working code into the next try (see above). Default on. |
| `loop.kill_guard` | Stop the coding agent from killing processes by name or wildcard, or by the ID of a program its task did not start (installs `hooks/PreToolUse.js` as Cline's PreToolUse hook; a hook of your own is left alone). Default on. |
| `modellab` | Models tab settings, all optional: `models_dir` (where downloads go; default next to the running model), `llama_server_exe`, `bench_port` (8091), `gpus` (`"largest"` or `"all"`), `protected` (model folders that need an extra confirmation to uninstall), `refresh_hours` (6), `trusted_authors`, `extra_models` (model files you already have, with their own settings: `[{"file": "D:\\models\\name.gguf", "name": "My model", "ctx": 65536, "args": ["-ngl", "999", "--jinja"]}]`; `args` replaces the automatic settings and is optional; `"llama_server_exe"` gives that model its own llama.cpp; `"gpus": "all"` shows it every card, biggest first, for models you spread yourself with `-ts`; `"needs_gb": [14, 7]` is the free memory it needs per card, so a switch is refused with a reason, for example while ComfyUI holds the memory). |
| `loop.comfy_on_demand` | Start ComfyUI for items that need it (when it is set up and the current mode leaves it a graphics card) and close it again afterwards if the loop started it. Default on. |
| `loop.rules_file` | A rules file given in full to every coding task, before the lessons. Default `rules/code-standards.md` (complete code, logic apart from drawing, contract first, edit don't rewrite, reproduce bugs first, keep real assets). Empty to leave it out. |
| `loop.lessons_chars` | How much of `data/lessons/lessons.md` (standing rules first, then the lessons) goes into every coding task. Default 6000 characters; 0 leaves them out. |
| `loop.tools_dir` | Where shared tools the loop uses live (default `tools`). Put known-good copies in `tools-backup` next to `dashboard`: if a try changes one of them, the loop puts the good copy back before each round and before the check, and keeps the changed copy in `data/changed-tools`. |
| `godot_exe`, `unity_exe` | Where the Godot 4 or Unity editor is. Easiest to set in the Play tab's **Game engines** box (paste a path or Browse). Leave empty to look on the PATH and in the standard install folders. The paths are also written to `<projects folder>/_tools/engines.json` so port projects' tests find the same editors. |
| `loop.cline_path`, `loop.cline_data_dir` | Where Cline is, and which settings it uses (see above). |
| `media_folders`, `screenshot_folders` | Extra folders whose pictures and sounds show in the dashboard. `{project}` works here too. |
| `snapshot` | Headless screenshots of pygame projects after code changes (`enabled`, `entry`, `captures`, `keys`). |
| `lan` | Phone access on your home network with a PIN (set it on the Control tab). Off by default. |
| `remote` | Access from anywhere through Tailscale: `enabled`, `port` (8767), `host`, and optionally `login` (only this Tailscale account may sign in). Set it on the Control tab. Off by default. |
| `notify` | Windows notifications when an item passes or fails or the loop stops. |
| `update_check` | Checks GitHub for a new release twice a day. Set `enabled` to false to turn it off. |
| `data_dir` | Where everything the dashboard writes goes (default `data`). |

### Offline voice (optional)

The Talk tab works with your browser's own speech out of the box. For fully offline voice (faster-whisper for speech
to text, Piper for text to speech, CPU only, about 500 MB) run:

```powershell
powershell -ExecutionPolicy Bypass -File setup-voice.ps1
```

## Updating

Releases follow [semantic versioning](https://semver.org/) and are listed in the [changelog](CHANGELOG.md). When a new
release is out, the dashboard shows **⬆ vX.Y.Z is out** next to its version. Press **Update now** on the Control tab, or run:

```powershell
powershell -ExecutionPolicy Bypass -File update.ps1
```

It uses `git pull` in a clone, or downloads the release zip otherwise. Your `config.json` and `data` folder are kept.
The TODO loop and the model server keep running while the dashboard updates.

## Privacy and safety

- The dashboard listens on `127.0.0.1` only. Phone access is off until you set a PIN and turn it on.
- Access from anywhere is off until you set a password and turn it on. It listens on `127.0.0.1:8767` for Tailscale Serve.
  Only ever point Tailscale at that port: the normal port trusts this PC and has no password. Never use Tailscale Funnel.
- Paid engines and the mentor are off by default. When you switch one on, your code and prompts go to that company
  (api.deepseek.com or api.anthropic.com) and nowhere else. Keys are kept in Windows Credential Manager.
- It sends nothing about you anywhere. The only requests it makes on its own are the update check (one anonymous
  request to api.github.com) and the model server you configured. Once you open the Models tab, it also reads
  Hugging Face's public model list and public speed reports (huggingface.co and api.github.com, anonymous) every
  6 hours. Downloads only start when you press Download or Install.
- The ComfyUI installer switches comfy-cli's usage tracking off.
- It never deletes your files: failed tries are moved to `data/rejected`, TODO.md is backed up before every edit, and
  Setup never removes existing llama.cpp builds or models.
- The coding agent runs commands in your project folder without asking (that is what makes it hands-off). Use it on
  projects under git, and keep anything precious out of those folders.

## Troubleshooting

- **"The model server is not answering"**: start it (Control tab buttons, or your own script) and check `server.url`.
- **Out of graphics memory / the server closes when loading**: run Setup's autotune, or raise `--n-cpu-moe` in your launcher.
- **Crashes on long prompts with flash attention**: autotune's stability test falls back to `-fa off` automatically; you
  can also remove `-fa on` from the launcher.
- **PowerShell says scripts are disabled**: always run the scripts with `powershell -ExecutionPolicy Bypass -File ...`
  (the dashboard does this for you).
- **Cline not found**: `npm install -g cline`, or set `loop.cline_path`.

## Project layout

```
start-dashboard.bat     start the dashboard
update.ps1              update to the latest release
setup-voice.ps1         optional offline voice
setup-comfyui.ps1       optional ComfyUI + Comfy MCP (the Setup tab runs it)
config.example.json     all settings with defaults (copied to config.json)
dashboard/              the web server (Python standard library + psutil) and the page
scripts/                the TODO loop, stop scripts, an example check script
hooks/                  the kill guard (Cline PreToolUse hook the loop installs)
rules/                  code-standards.md, given to every coding task
tests/                  offline tests for the paid engines, the mentor, remote access, model switching and the benchmark
examples/tiny-notes/    a small project to try the loop on
data/                   created on first start: logs, lessons, backups, downloads (not in git)
```

## Licence

MIT. See [LICENSE](LICENSE). Qwen 4 itself is released by the Qwen team under its own licence; llama.cpp is MIT.
ComfyUI is GPL-3.0, Comfy MCP is AGPL-3.0 (or commercial), and the audio and video models have their own licences;
they are downloaded from their official sources, not shipped here.
This project is not affiliated with the Qwen team, Alibaba, Unsloth, Cline, Comfy-Org or the llama.cpp project.
