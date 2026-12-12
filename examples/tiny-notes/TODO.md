# Tiny Notes - build plan

**Notes for the coding agent**
- Do ONE unchecked item per task, then stop.
- Keep it to the Python standard library. Every feature gets a *_test.py.

## Items

- [ ] Create notes.py with `add` and `list` commands that keep notes in memory, plus notes_test.py
- [ ] Save notes to notes.json so they survive a restart (test: notes_test.py adds, reloads, lists)
- [ ] Add a `search <word>` command that prints matching notes, case-insensitive (test: search_test.py)
- [ ] Add `#tags` to notes and a `tags` command that lists every tag with its count (test: tags_test.py)
- [ ] Add `done <id>` to tick a note off; `list` shows ticked notes greyed out with [x]
- [ ] Add `export --md` that writes all notes to notes.md, grouped by tag
- [ ] Show a friendly message (not a traceback) when notes.json is broken, and keep a backup of it
