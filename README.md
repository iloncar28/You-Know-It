# You Know It: a project memory for Claude Code

A Claude Code plugin that learns a project while you work, notices when something stops being true, and brings the right thing back at the moment it matters. Python 3 standard library only. **No network calls, no model calls of its own**: Claude, already running in your session, does the understanding; the plugin does the remembering, expiring, scoping and enforcing.

## Install

```
/plugin marketplace add <owner>/<repo>
/plugin install you-know-it@you-know-it
```

Needs `python3` and `git` on the PATH. To try it without installing: `./try-plugin ~/some-project`.

## The six jobs

| Job | How it works |
| --- | --- |
| **Remember what was agreed, and why** | A `UserPromptSubmit` hook spots lasting statements ("always", "until", "because we", "leave X alone"…) and tells Claude to record them. A `Stop` hook asks once more if Claude forgot. Each entry keeps *text, why, who (git user), when, source (the person's own words), scope, end condition*. Next session's `SessionStart` brings it back. |
| **Know when a rule stops applying** | `--until` takes checkable conditions: `tag:v2`, `release` (any new tag), `merged:branch`, `pr:123`, `commit:sha`, `file:`/`nofile:`, `date:`, `grep:`. They are evaluated on session start, on every prompt and before tool use, so a rule ends the moment the tag/merge appears. Wording like "until"/"for now" with no condition becomes a `manual:` condition that Claude is asked to verify each session. **Staleness:** entries record the paths/scripts/folders they depend on. If one vanishes, git's rename history repairs it automatically (entry *and* CLAUDE.md line); otherwise the entry is flagged STALE, taken out of circulation and shown for review. |
| **Apply a rule only where it belongs** | Entries carry `--paths` (globs) and/or `--tasks` (keywords). They are *not* in the session digest: they appear once per session when Claude reads/edits a matching file, runs a matching command, or the prompt mentions that folder or keyword. Elsewhere they stay silent. |
| **Learn from what went wrong** | `PostToolUseFailure` on Bash nudges Claude to `learn` the cause, and counts repeat failures. If an environment-type failure ("command not found", "missing script"…) is followed by a similar command that works, the plugin keeps the lesson itself, with a warn-then-block guard that tells the next session the working command. |
| **Keep the instructions clean** | Adding an entry that is ≥55% similar to an existing one in the same scope updates it in place (old wording kept in `history`). "Use `A` instead of `B`" retires entries that mention `B` and rewrites `B`→`A` in CLAUDE.md lines. `claudemd --old … --with …` swaps exactly one line, and `claudemd --old … --scope 'dir/**'` moves a root line that only concerns one folder into a rule scoped to that folder (wrong folder → right folder). `audit [--fix]` finds stale paths/scripts, duplicate lines, and root-level lines that only concern one folder (wrong folder). Ended and superseded entries leave `MEMORY.md` for `archive.json`. |
| **Stop a rule being broken again** | `PreToolUse` checks every Bash/Edit/Write call against *guards*: ones attached to memory entries (`--guard-cmd`, `--guard-paths`) **and ones derived from prohibitions already written in CLAUDE.md** ("Never run `git push --force`", "Use `pnpm`, not `npm`"). Hard prohibitions block immediately with the rule, the why, who agreed it and what to do instead; softer ones warn once, then block. The parser understands that "Don't forget to run `npm test`", "Never skip `npm test`" and "Don't commit without running `npm test`" *require* the command and never blocks it. Commands are matched per segment, through `sudo`/`env` prefixes, chains and `bash -c`. **Escape hatch:** if the person says the action is fine now, Claude runs `allow ID` (lifts that one guard for 10 minutes); the block message says never to do so on its own. Matching is on command position, so a commit message mentioning `npm` is not blocked. Guards disappear when their rule ends. |

## What it writes, and where

Everything lives inside the project; nothing is written outside it.

| Path | What |
| --- | --- |
| `.claude/project-memory/memory.json` | Canonical entries (active + stale). Commit it to share with the team. |
| `.claude/project-memory/MEMORY.md` | Readable view, regenerated on each write: decisions, rules, lessons, facts, needs-review, recently ended. |
| `.claude/project-memory/archive.json` | Ended / superseded entries with the reason (last 200). |
| `.claude/project-memory/state/` | Strike counts, failure counters, per-session state. Git-ignored automatically. |
| `CLAUDE.md` (project) | Only edited to *fix* a line (a renamed path, a changed command, a replaced rule) or, with `--claudemd`, to add one line under `## Learned conventions`. Every edit is reported in the session. |

**Secrets:** everything is passed through a redactor (API keys, tokens, JWTs, bearer headers, URLs with credentials, `*_SECRET=`/`*_TOKEN=` style assignments, long mixed-case tokens) before it is written. Failure state keeps only a redacted, truncated error line, never command output.

**Permissions:** the plugin auto-approves *only* its own memory CLI (exact interpreter + script path, no shell operators), so recording a decision never needs a prompt.

## Extra

* **Retire what never matters:** recalls and guard hits are counted (git-ignored state). Entries older than 45 days that were never needed are offered for retirement at session start.
* **Quiet by design:** only strong cues ("always", "never", "from now on", "until…", "we agreed") can hold a turn open at Stop, once; weak cues ("prefer", "instead of") only add a gentle hint. The full recording syntax is shown once per session, then a one-line reminder.
* **Fresh expiry:** end-conditions are re-checked within 2 s before each tool call, so a rule is gone the moment the tag or merge exists.
* **Hardened:** hooks swallow every internal error (corrupt `memory.json`, non-git folders, malformed hook input); writes are atomic.

## Commands

`/you-know-it:memory` shows what is kept. The CLI (`scripts/nsit.py`: `remember`, `learn`, `end`, `confirm`, `allow`, `list`, `sweep`, `audit`, `claudemd`, `dismiss`) is what Claude calls; you can run it yourself too.

## Network

None. `git` is invoked locally (tags, merge ancestry, rename history). Hooks never raise: any internal error is logged to `state/errors.log` and the session carries on.

## Develop

```
python3 tests/test_scenarios.py     # the six jobs end to end, driving the hooks with the JSON Claude Code sends
python3 tests/test_adversarial.py   # attacks: false-positive guards, CLI-approval abuse, garbage input, concurrency, secrets
python3 tests/test_regressions.py   # one test per bug found in review (merge/PR expiry, redaction, symlinks, quoting, stop-hook re-arming…)
./check                            # pre-submission checks
```

Layout: `solution/hooks/hooks.json` (six events) → `solution/scripts/hook.py` (dispatcher) → `solution/scripts/core.py` (store, expiry, staleness, guards, CLAUDE.md hygiene) ← `solution/scripts/nsit.py` (CLI).
