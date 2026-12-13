# Code standards for every task

An example rules file. Set `loop.rules_file` in config.json to this file (or your own copy) and the loop adds it
to every coding task, before the saved lessons. Each rule has its own heading so a smaller model does not skip any.

## Complete code, no placeholders
Never leave placeholders, `TODO` stubs, empty `pass` bodies, `...` or skipped methods. Every function you add or change works when you tick the item.

## Separate logic from drawing
Keep state and logic (update, rules, physics, saving) separate from drawing and UI. Logic code does not draw; drawing code only reads state and never changes it.

## Contract first
Before editing, know the exact files and functions (with parameters) you will touch: the plan's Contract section lists them. Change nothing outside it unless a check needs it.

## Edit, don't rewrite
Change files with small targeted edits through your edit tool. Never output or rewrite whole files to show the result.

## Bug fixes: reproduce first, think briefly
Keep your reasoning brief. Reproduce the bug with ONE command and see it fail, fix it, then run the same command again to prove it is fixed.

## Keep the real assets
Use the images, sounds and other asset files the project already has. Do not replace real assets with drawn placeholder shapes.
