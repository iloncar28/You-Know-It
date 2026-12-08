---
name: project-memory
description: How to keep, end, scope and enforce project memory (decisions with who/when/why, lessons from failures, rules that expire). Use when the person states a lasting decision, rule or reason, when a rule stops applying, or after a command fails and you learn how the project really works.
---

The plugin injects the current memory at session start and the right entries when you touch the folder or task they belong to.
Record things with the CLI (path is given in the injected context; it is `scripts/nsit.py` in this plugin):

- `remember --kind decision|rule|fact --text "<one sentence>" --why "<reason>"` keeps something. Add `--paths 'dir/**'` or `--tasks kw`
  so it only shows up where it belongs, `--until 'tag:v2 | merged:branch | pr:123 | release | date:YYYY-MM-DD | file:path'` so it ends by itself,
  and `--guard-cmd '<regex>'` or `--guard-paths '<glob>'` (+ `--block`, `--use`) so the action is blocked instead of reminded.
- `learn --text ... --why ... --avoid "<failing cmd>" --use "<working cmd>"` after something failed and you found what works.
- `end ID --reason ...` when a rule no longer applies; `confirm ID` when a flagged rule is still true.
- `claudemd --old "<line>" --with "<new line>"` (or `--remove`) to change a CLAUDE.md line instead of adding a contradicting one.
- `allow ID` lifts one guard for 10 minutes, only after the person said the blocked action is fine.
- `audit [--fix]` lists stale, duplicated and misplaced CLAUDE.md lines.

Never store secrets. Replace instead of adding: if a new instruction changes an old one, use `--replaces ID`.
