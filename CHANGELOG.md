# Changelog

All notable changes to Qwen Live are listed here. Versions follow [Semantic Versioning](https://semver.org/):
MAJOR for changes that need you to change your setup, MINOR for new features, PATCH for fixes.
Update with `update.ps1` (or the Update button on the Control tab).

## [1.17.0] - 2026-12-24

TODO loop
- Scope guard, for every model: a try that wanders far outside its item is stopped, for example when it changes three or
  more code files the item does not name. The stray files go back to how they were (with a patch in `data/rejected`), work
  in the item's own files stays, and the next try is told to stay in scope. Small edits in one or two other files are fine.
- On by default. Switch it off on the Learning tab, or with `loop.scope_guard` in config.json. Needs git and Python.

Projects tab
- Delete a project: its whole folder moves to **Recently deleted**, where you can restore it. **Remove for good** erases it
  after you type its name. The project the loop is working on, and folders outside `projects_root`, cannot be deleted.

## [1.16.0] - 2026-12-23

Learning
- Every model now has its own lessons, rules, planner rules and daily self-review, learned only from its own tries. Lessons
  in `data/lessons/shared.md` and the standing rules you had go to every model. The Learning tab has a button per model.
- Your existing lessons move to the model that did most of your recorded tries (a backup is kept in `data/lessons/backups`).

## [1.15.0] - 2026-12-23

Progress tab
- Models used: one tab per model that worked on the project, with its finished items, how often it was right on the first
  try, time per finished item and why tries failed, plus a Compare tab. Every try now records the model that did it.
  Older tries show as "Not recorded"; `data/history/model-periods.json` can match them to a model by date.

## [1.14.0] - 2026-12-23

Benchmark (Models tab)
- Test the models you pick on your own hardware: 8 or 20 coding tasks with hidden tests, plus reading and writing speed.
  1 to 3 runs, 4 to 60 minutes per task, one graphics card or all of them. Results are kept per model with your hardware
  and settings, and show which tasks were missed and which ran out of time.
- The answers are run in Node.js (20 or newer) without access to your files. The old four-item check is still there as
  Quick test.

Switching models
- The Local models card on the Control tab now has a list to switch between your default model and the ones you picked.
- Picture reading for the models you pick: choose the small or the full-quality vision file, for example for Muse Glimmer
  1.5 30B. It goes on a second graphics card when that has room, otherwise on the processor.
- Fixed: models that cannot switch thinking off (such as Muse Glimmer 1.5) could give no answer in chat, planning and
  goal ideas. They now think briefly and get room for it.
- For your own model files: spread one over several cards, and say how much free memory it needs. A switch that cannot fit is
  refused with the reason, for example when ComfyUI holds the memory.
- A running model that Qwen Live could not start again (no mode button yet) is never stopped.
- Add a model file that is already on your PC, from the Models tab or with `modellab.extra_models` in config.json.
- Fixed: when the running model was not served by llama.cpp's llama-server, it was not stopped before another one started,
  and the Models tab said no model was running.
- Fixed: a cancelled or failed switch always goes back to your default model.

## [1.13.0] - 2026-12-21

Paid engines (optional, off until you add a key and switch one on)
- Control tab, Paid engines: let DeepSeek V4.1 Flash or Claude Sonnet 5.5 do the work instead of your own model, with
  your own API key. A small relay takes the model server's port, so the loop, the planner, Cline and the chat keep working
  as they are. Windows only for now.
- Every engine has a daily limit and a per-project limit ($5 and $25 to start with; they can be changed, not switched
  off). At a limit, with a refused key or an empty balance, or after a long outage, your own model starts again.
- Keys are kept in Windows Credential Manager, never in a file or a log, and can only be added on the PC itself.
- Tested against pretend providers (tests/test_engines.py), not with large real bills: start with a low limit and compare
  the counted cost with the company's own usage page.

Mentor (optional, off by default)
- Before a failed item is tried again, one of those paid models reads what went wrong and gives your model a direction. It
  can also decide on lesson proposals; anything about security, permissions, deleting or skipping checks always waits for
  you. Own limits: calls a day, dollars a day, dollars a month.

Access from anywhere (optional, off by default)
- Control tab, Phone access (anywhere): a separate entrance with its own password for reaching the dashboard away from
  home through Tailscale. It is not on the public internet. Keys, limits, paid engines and access settings stay PC-only.

Loop
- A try that did not finish no longer loses good work: when your check passes with it, or only 1 to 3 checks fail, the code
  stays and the next try carries on from there (`loop.keep_work`, on by default). Needs `loop.check_command` and git.
- Long tasks go to the coding agent in a file. Windows refuses commands over 8,191 characters, which ended such tries at once.
- Items are split into 2 or 3 bigger pieces instead of up to 5 small ones, with code before its test; the last piece carries
  the whole original request so nothing is dropped. An item that fits one try is not split.
- The coding agent can leave short findings for its next try (.findings.md, kept out of git).
- Cline's own status lines no longer count as repeated actions, and a script update waits while a try's work is kept.
- Fixed: on a PC without a git name and email set, commits failed silently. The loop now signs its own commits there.

Dashboard
- Fixed: Restart always went back to the project the loop was already on. It now moves the loop to the project you picked,
  and asks first. Start says which project is being worked on.
- Fixed: server start commands that begin with a quoted path ("C:\Program Files\...") did not start.

## [1.12.0] - 2026-12-17

Safety
- Only Qwen Live's own pages can send it commands. Requests from other websites open in the same browser, and requests
  that reach it through a different host name (DNS rebinding), are refused with "Blocked". Scripts on the same PC and the
  phone page keep working.

Reliability
- After a dashboard restart during a long run, the loop now shows as running instead of "unknown" (the start of the run
  is found further back in the log, and a running loop process counts as running).
- The loop's todo-run.log rolls over between items once it passes 8 MB: the old part is kept as
  todo-run.<date-time>.log and the new file starts with a "Log continued" line. Stray NUL characters are left out.
- Finished loop windows close by themselves after 2 minutes instead of waiting for a key forever.
- Errors that were silently skipped are written to dashboard/dashboard-errors.log, and the Control tab shows a
  "problems" badge with the latest ones (show / mark as seen). Also at /api/errors.

Dashboard
- Game view shows the newest browser test pictures for web games (no more "no main.py" note for them).
- The Learning tab's scorecard fits phone screens; the Talk tab's buttons wrap on phones.
- Learning and Models tabs answer from a short cache (about 1 s to a few ms); one picture timer instead of two.
- Fixes for pages opened before the first project state arrives (Progress and GitHub cards).

## [1.11.0] - 2026-12-15

Models tab
- New Models tab (and a Local models card on the Control tab): reads this PC's graphics cards, memory and disk, and
  lists free open GGUF models from Hugging Face that fit, with what each is good at, published coding and agent scores
  (marked when self-reported) and real users' speed reports. Install one (size and free disk are shown first, files
  are checked with sha256), benchmark it against the current model on a test port with four loop-style tasks, switch
  to it, and go back to your usual mode in one click. Uninstall frees the disk; the running model can never be
  uninstalled. Nothing runs while the TODO loop runs. For llama.cpp servers. The list is only fetched once you open
  the tab, then refreshed every 6 hours (config `modellab`).

Safety
- Kill guard (`loop.kill_guard`, on by default): a Cline hook stops the coding agent from killing processes by name,
  wildcard or pipeline, or by the ID of a program its task did not start (the model server, ComfyUI, the dashboard,
  your browser...). The command is replaced by a message telling the model so, and the try carries on. A second layer
  in the loop ends a try that still runs such a command. Only active for the loop's own Cline; a PreToolUse hook of
  your own is never replaced. Blocked commands are logged in data/killguard.log.

Dashboard
- "N need you" light in the header (and on the browser tab and its icon) for items parked with "Needs you", items
  skipped after failed tries in any project, and learning proposals waiting for your OK. Click one to jump to it.
- 10 faces to choose from on the Talk tab (Choose a face); the choice is saved, so every device shows the same face.
- You can answer a "Needs you" item, or edit any other item, while the loop runs: only the item being tried right now
  is locked.
- The page asks the server only for what changed (a few KB per update instead of about 100 KB), which helps on a phone.
- Phone: one swipeable stats row, the last tabs under "More", folding cards, and a goal list that shows 10 checks first.
- Goal checks show "not checked yet" until the first goal review, instead of 0 of N passing.
- TODO status boxes: an item that is not done yet is an empty grey box (red read as failed).
- A Needs-you suggestion that only points elsewhere ("split into two items below") offers the split tool, not "Use this".

Loop
- An item with "(no split)" in its text is never split into smaller items.
- Plans may name a new file without the word "new" when the item itself says it is new, and new test files are fine.

Fixed
- Passing tries were not recorded in the try history (Windows PowerShell drops an empty argument), so the scorecard
  under-counted first-try passes.
- Saving the names on the Talk tab, and choosing which open tab speaks, failed with a server error.
- After a redirect, the loop could fail to restart: the dashboard now restarts it itself.
- A second copy of the dashboard on the same port is refused instead of sharing the port.


ComfyUI on demand
- For an item that needs ComfyUI, the loop now starts ComfyUI itself when it is set up and the current mode leaves it
  a graphics card (never in a mode that closes ComfyUI, such as All GPUs). Jobs a try leaves queued are dropped
  afterwards (jobs that were there before are left alone), and when the loop started ComfyUI it closes it again once
  the next item does not need it, or when the run ends, so its memory comes back. loop.comfy_on_demand turns it off.
  Before, such an item was set aside until you started ComfyUI by hand.

Planning and review
- The planner's recipes from earlier passing items come from the same project only.
- The goal review sees the project's own file list, its language and its top-level documents (README, CHANGELOG...),
  and NEXT items that name a folder the project does not have, or switch it to another language, are sent back.
- Plans name the file and the function with its parameters in every step, and .plan.md gets a Contract section (the
  files and functions the plan changes), short Code rules, and for bug fixes a reproduce-first rule.
- New rules/code-standards.md, given to every coding task (loop.rules_file; empty leaves it out).
- Fixed: switching projects could briefly show the previous project's pictures.
- Fixed: spoken updates cut each other off ("Starting a new task" stopped "Done!" mid-sentence). They now wait in turn.

## [1.9.0] - 2026-12-13

Refine & Polish packs
- New packs/ folder with 19 ready-made goal check packs: 6 for any product (Bug hunt, Performance, Code quality,
  Tests, Security basics, Release ready) plus add-ons for games, websites, apps and APIs. Adding a pack is adding a
  JSON file.
- Visual refinement packs: three passes in order (consistency & layout, then colour, type & spacing, then motion &
  feedback) with before/after screenshots the model compares, plus visual add-ons for games, websites and apps.
  They have their own section on the card with a "Pick all visual passes" button. 25 packs in all.
- A Refine & Polish card on the Goal tab detects what kind of product the project is, shows the packs that fit
  (or all of them), lets you tick checks or whole packs, marks checks the goal already has, and adds them to
  GOAL.md (duplicates skipped; a goal with goal mode on is made if there is none). "Suggest packs for this project"
  asks the model which packs would help most and ticks them for you to review.
- TODO list reordering: drag an item by its ⠿ handle (with drop markers and auto-scroll), or use ⤒ / ⤓ to send it to
  the top or bottom. Notes move with their item, and the item the loop is working on stays locked. While the loop runs,
  "top" means right after the current item.
- Name your assistant: Assistant name and Your name fields on the Talk tab (saved as assistant_name / user_name in
  config.json). The new name shows across the dashboard and the tab title, is used in chat, and helps voice input
  hear it. An optional offline "Listen for <name>" wake word keeps the mic open and answers when you say the name
  (small mishearings are allowed).
- Learning tab (scripts/learn.py): a scorecard by kind of item and by day; lessons written in one direct request with
  a rough before/after measure; a playbook of recipes from passing items that the planner sees for similar items;
  weekly lesson consolidation that retires lessons with no measurable benefit; a daily self-review that proposes
  rule, planner or lesson changes that wait for your approval; and training examples logged as chat JSONL. Files
  live in the data folder.
- ComfyUI card on the Live tab (when ComfyUI is set up): up or off, the queue, the running job's progress with a live
  preview, the latest finished picture, and which art tool call it is for. It only reads from ComfyUI (its /queue,
  /history and websocket, at comfyui.url). Fixed height, so the page does not jump.
- Fixed: saved lessons and approved standing rules never reached the coding agent. They are now added to every coding
  task (standing rules first, up to loop.lessons_chars characters, default 6000). Your own Cline settings are not touched.
- Fixed: `import math, random, pygame` style imports were not recognised as pygame games.
- Fixed: with the dashboard open in several tabs or devices, replies could be spoken twice. Now only the dashboard
  used last speaks.
- Fixed: long text on the Live tab could widen a column or make the page jump while it updated.
- Fixed: plans that named files by their full path (including paths with spaces) or by a bare file name in a
  subfolder were rejected as "files do not exist".
- Direct goal review: when goal mode reviews the project, the loop runs the project check and then makes ONE
  request (planner.py --mode review) that judges every check PASS/FAIL against the code as it is now and writes the
  next 3 to 6 TODO items. Incomplete answers are retried once; if it still gives nothing usable, the agent review runs
  as before. Uses loop.direct_plan.
- Redesigned Goal screen: a compact header that stays in view (switch, goal, progress bar, short stats) and sub-tabs
  for Checklist, Refine & Polish, Reviews & limits and Edit goal (the last one is remembered). Checks sit in a grid
  and open on click to show the latest evidence and their items; pack checks are folded until opened.

 - 2026-12-12

- Play finds games whose start file is inside a package (<package>/main.py, __main__.py or game.py that uses pygame)
  and runs them as `python -m package.main`, so their `from package import ...` lines work.
- The browser version is only offered for games whose loop is async (what pygbag needs). Other pygame games get a
  "Browser version: not possible yet" card with a button that adds a ready TODO item to make the game browser-ready.
- Make a Godot or Unity version: a card on the Play tab makes a NEW project next to the game ("<name> Godot" or
  "<name> Unity", the original is never changed) with a 6-step port TODO list, a GOAL.md with 7 checks that the port
  plays the same (goal mode on), PORT_SOURCE.md and a .gitignore. A confirm dialog shows the whole plan first, and
  says if the editor is not installed. Editors are found on the PATH, in standard install folders, or via
  `godot_exe` / `unity_exe` in config.json. Nothing runs until you pick the new project and start the loop.
- Game engines box on the Play tab: shows the Godot and Unity editors found (with version), lets you paste a path or
  Browse for it (Browse only on the PC itself), or go back to auto-detect. The paths go into config.json and
  <projects folder>/_tools/engines.json, which port projects' tests read. Unity projects get an "Open the Unity
  project" option on Play.
 - 2026-12-12

- Tidier new tasks: command words like "add a task:" or "todo:" are removed, a "Check:" line or a wrapped sentence
  stays with its task, and a numbered list becomes one task per number. Used by the TODO Add box, Talk, Suggest
  split and the review box.
- The breakdown prompt keeps each check on its item's line, one item per number.
- Goal mode is on by default: a saved goal with checks is used unless you untick it ("goal_mode: off" in GOAL.md).
- Goal mode is easy to see: a goal pill and Live banner (review N of up to M, checks passing), a gold face state,
  a tab-title prefix, review output in Watch, a Talk message and spoken line, goal-cycle labels on items, and
  notifications when the goal review starts, reports, and when the goal is reached.
- Rebuilt Goal tab: a big on/off switch that saves at once, the goal with a progress bar and stats, a checklist
  showing each check's state (passes, being worked on, items done and waiting for the next review, planned, not yet)
  with the latest review note and the items that serve it, filters, review history, limits, and the editor folded
  away. A short goal checklist also shows on Live and Talk. Progress pictures follow the newest render.
- The header wraps instead of scrolling sideways (no more grey scroll bar), and the goal pill is shorter.

## [1.8.0] - 2026-12-12

Always work with a plan
- New scripts/planner.py: before every try it gathers the code that matters for the item without any AI (names and
  files in the item, the best-matching functions by Python's own parser, keyword windows, the closest test, qtest's
  API, the earlier plan and what went wrong, your redirect note, the item above) into .plan-context.md, then asks the
  model for the plan in ONE direct request: ALREADY DONE, TOO BIG (with smaller items), NEEDS YOU, or a 2-5 step PLAN
  where every step ends with "Done when". It checks the answer's shape (and that named files exist), asks once more if
  it is off, and writes .plan.md. Context size follows the server's context window. Turn off with loop.direct_plan.
- A retry gets a revised plan that keeps what was right and fixes what failed.
- If the direct request fails, the loop falls back to the Cline planning task, and as a last resort to a basic plan
  built from the item text, so every try has a plan. TOO BIG and NEEDS YOU work for every plan source.
- The model marks each step "STEP n DONE" or "STEP n FAILED: why" in .plan.md; the Live view ticks steps from those
  marks and shows the plan's type (direct, revised, planning task, auto).
- New lessons files start with a standing rule to follow the plan and mark its steps.

Smarter task breakdown
- Code-aware splitting (planner.py --mode split): each piece is one file, at most two real functions, the change, and a
  ready-to-run "Check: command -> expected output". Pieces are validated (files and functions must exist, 2-5 pieces,
  a feature item is not split into tests alone) with up to 3 retries. Test work is test-first; after a crash the first
  piece fixes that exact error. A TOO BIG plan gets these pieces too. The older Cline split task stays as the fallback.
- Try history: every try is recorded in data/history/tries.jsonl (stays on your PC). Items that look like past
  failures (risk 0.5 or more from at least 6 look-alikes) are split before their first try. tools/seed_history.py fills
  the history from your existing todo-run.log files.
- Keep the work after a failed try when a changed test or Python file fails with a clear error: the next try gets
  "FIRST FIX THIS ERROR" with the exact output instead of starting over. Kept work is undone before a stop, a reload,
  the end of a run or moving to another item.
- PLANNER_DEBUG=1 prints the model's raw split answers.
- Fixed: on Windows PowerShell the after-try run read a blank exit code, so passing tests counted as failures.
- Pieces of a split are never split again up front, and the splitter rejects pieces that change nothing.
- Shared tools are protected: known-good copies in tools-backup are put back before each round and before the check
  if a try changed them (see loop.tools_dir).

## [1.7.0] - 2026-12-12

Dashboard
- Remembers the open tab across reloads (and in the address, e.g. #progress).
- Keyboard shortcuts: 1-9 and 0 switch tabs, / or T types to Qwen, S shows or hides the stats bar, R refreshes the
  tab, Esc closes pictures and boxes, ? lists them (also the ⌨ button). 📊 hides the stats bar.
- Compact stats grid, single-column layout on phones, shorter disk figures, long values cut off cleanly.
- Polls less while the tab is in the background; a red banner when the dashboard server can't be reached.
- Failed tries in the history show why at a glance: ⟲ going in circles, ⚠ checks failed, ⏱ out of time.
- Starts on the project the TODO loop is working on, when it is running.

TODO loop
- More patient guard: reading code or output (Get-Content, Select-String, git diff...) no longer counts as going in
  circles, the cycle limits are higher (6, or 7 for cut-off lines), and planning gets extra patience.
- New stop for endless probing: 18 commands in a row without any code edit. Each stop records its reason.
- The lessons file may grow to 30,000 characters (new lessons were being rejected at 12,000).
- When the loop script is updated (for example by update.ps1), a running loop restarts into the new version between
  items, if the new script parses cleanly.
- tools/qtest.py: a headless test helper for pygame projects (scripted keys, mouse, fixed time step, screenshots,
  pixel checks, a hard time limit). The loop copies it into pygame projects that don't have it (loop.add_qtest, on by
  default) and points the model to it instead of one-off probe scripts.
- Items that obviously have several parts (a)/(b), 1./2., a chain of arrows, or very long) are split before their
  first try; the model may answer KEEP if it is one small change after all.
- Lessons cleanup: when the lessons pass 28 entries or 10,000 characters (at most once a day), or when you press
  "Clean up lessons now" on the Lessons tab, the model merges and trims them between items. The header is kept word
  for word, the old file is backed up in lessons\backups, and a result that doesn't look like a lessons list is thrown away.

## [1.6.2] - 2026-12-12

- The loop's helper files (.codemap.md, .split.md, .goal-review.md, .plan.md) are all kept out of git, and any that a
  project had committed are untracked once.
- The cycle guard no longer counts cut-off read, search and list lines (reading a long file in chunks is not looping).

## [1.6.1] - 2026-12-12

- Goal ideas: five starter templates (RPG, racing, platformer, web app, tool) and "Suggest from this project", where the
  model reads the project (code map, README, finished items) and proposes goals and checks. Click a goal to use it,
  click checks to add them, or "Add all".
- A failed try no longer touches GOAL.md: undoing a try restores and moves only the model's own changes.
- Save goal says when the dashboard server is older than the page (restart it) instead of a bare "Could not save".

## [1.6.0] - 2026-12-12

- Goal mode (new Goal tab): describe the finished project and list checks the model can test. When the TODO list
  runs out, the model reviews the project against the checks and writes PASS/FAIL with evidence; the loop ticks the
  passing checks in GOAL.md, adds the next 3-6 TODO items under "## Goal cycle N" and keeps going. It stops when every
  check passes (and the project check, if set, passes too) or when the cycle or hour limit is reached. Saved as
  GOAL.md in the project, with a backup before every change. Off unless you turn it on for a project.

## [1.5.0] - 2026-12-12

- Progress tab: a picture of the project after every item that passes, rendered in the background from exactly the
  committed version (so it never disturbs the work in progress). A timeline you can click or play through, a
  before/after slider to compare any two pictures, a timelapse button that makes an MP4 and a GIF (needs FFmpeg),
  and a "Take a picture now" button. Automatic pictures follow snapshot.enabled in config.json (off by default,
  because it runs the project to draw it). The start file is detected (main.py, game.py, run.py, app.py, or a
  package's main.py that uses pygame), or set it per project with snapshot.entries. Pictures live in data/progress.

## [1.4.0] - 2026-12-12

- TODO status boxes: green ✓ done, a blue spinning box on a highlighted row for the item being worked on now, red ✕ not
  done yet, amber ! needs you, orange ⏭ skipped. Click a box to mark an item done or not done. A key above the TODO
  list and the Talk tab's list shows the counts and the percent complete. Finished items are shown by default, and
  Talk lists them in a fold-out.
- Optional GitHub card on the Control tab: connect an account through Git Credential Manager (sign-in in the browser,
  the token stays in Windows Credential Manager), link a project to one of your repositories or create a new private
  one, clone a repository as a new project, and push passing work to its own branch or a pull request, by hand or
  after each passing item. Pushing is off by default, never touches the default branch unless you allow it, only
  sends committed work, and never overwrites GitHub's history. Settings live in data/github.json (no secrets). The
  card can only be changed on the PC itself, not from a phone.

## [1.3.0] - 2026-12-12

- Auto-split: the planning step can judge an item too big for one try and split it into 2 to 4 smaller "(split)" items
  before any code is written.
- A failing item is broken down again and again (up to `loop.max_split_depth`, default 3 levels) instead of being set
  aside after one rethink; only an item still failing at the deepest level is set aside.
- The "two stuck items in a row" stop is gone: a run now stops only after `loop.max_skips` set-aside items (default 8)
  or `loop.max_rounds`. `.split.md` is kept out of git like `.codemap.md`.

## [1.2.0] - 2026-12-12

- The loop keeps going on its own: items that need you ("Needs you" notes, or ComfyUI not running) and items that kept
  failing are parked, and the loop carries on with the rest. At the end it lists what needs you.
- Rethink step: when an item fails all its tries, the model splits it into 2 or 3 smaller "(split)" items, or asks you
  with a "Needs you" note. An item that is still stuck is skipped; two stuck items in a row stop the loop.
- Code map: before each try the loop writes `.codemap.md` (files, classes and functions with line numbers, and the
  tests) for Python, JavaScript/TypeScript, GDScript, C#, Lua, Go and Rust, so the model spends less time searching.
- The model reviews its own diff before ticking an item, and a try that changed code without ticking gets one short
  review task to decide whether it is done.
- If the model server drops, the loop waits up to 20 minutes for it, and a try lost that way does not count.
- The verdict checks the exact item, so editing other items during a try no longer confuses it.
- TODO tab: skipped items show "⏭ Skipped" with a "Try again next run" button.

## [1.1.0] - 2026-12-12

- New face: Qwen is a rounded robot head with a glowing visor. The eyes and mouth change colour and expression with
  what it is doing (coding, thinking, checking, learning, passed, failed, talking, resting), it blinks, follows the
  mouse, and its mouth moves with the offline voice. The browser tab title shows its state and the TODO progress.
- Drag and drop in Talk: drop images, files or whole folders into the chat, use the 📎 / 📁 buttons, or paste a
  screenshot with Ctrl+V. They are saved in the project's `_inbox` folder (kept out of git) and sent to the model
  with your message: images go to Qwen vision, text and code are read in. Under the answer you can turn the request
  into TODO tasks or copy the files into the project.
- Duplicate check: a new TODO item that looks like a finished item, or like code that is already there, gets a
  warning before it is added (a quick local check, no model call).
- "Needs you": when an item does not fit the project (it assumes something the project does not have), the model
  writes a `> Needs you: why | Try: ... | Try: ...` note instead of building it, and the loop stops. The TODO tab shows
  the suggestions with "Use this" / "Keep it as is" buttons.
- The loop also stops a try that goes round in circles (the same action again and again with no edit in between),
  and commit messages no longer break on double quotes.
- Optional `user_name` in config.json: the voice and the chat use your name.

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
