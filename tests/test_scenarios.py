#!/usr/bin/env python3
"""Drives the hooks with the same JSON Claude Code sends. Run: python3 tests/test_scenarios.py"""
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
S = os.path.join(ROOT, "solution", "scripts")
HOOK, CLI = os.path.join(S, "hook.py"), os.path.join(S, "nsit.py")
fails = []


def git(*a, cwd):
    subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True,
                   env=dict(os.environ, GIT_AUTHOR_NAME="Ana", GIT_AUTHOR_EMAIL="a@x.io", GIT_COMMITTER_NAME="Ana", GIT_COMMITTER_EMAIL="a@x.io"))


def hook(proj, event, **payload):
    payload.setdefault("session_id", "s1")
    payload["cwd"] = proj
    r = subprocess.run([sys.executable, HOOK, event], input=json.dumps(payload), capture_output=True, text=True,
                       env=dict(os.environ, CLAUDE_PROJECT_DIR=proj))
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout) if r.stdout.strip() else {}


def cli(proj, *args):
    r = subprocess.run([sys.executable, CLI, *args], cwd=proj, capture_output=True, text=True,
                       env=dict(os.environ, CLAUDE_PROJECT_DIR=proj, GIT_AUTHOR_NAME="Ana"))
    return r.stdout + r.stderr


def ctx(o):
    return (o.get("hookSpecificOutput") or {}).get("additionalContext", "")


def decision(o):
    return (o.get("hookSpecificOutput") or {}).get("permissionDecision")


def check(name, cond, extra=""):
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else "  -> " + str(extra)[:300]))
    if not cond:
        fails.append(name)


def mkproj():
    p = tempfile.mkdtemp(prefix="nsit-")
    git("init", "-q", "-b", "main", cwd=p)
    git("config", "user.name", "Ana", cwd=p)
    git("config", "user.email", "a@x.io", cwd=p)
    for d, f in (("billing", "invoice.py"), ("web", "page.tsx"), ("docs", "a.md")):
        os.makedirs(os.path.join(p, d))
        open(os.path.join(p, d, f), "w").write("x\n")
    open(os.path.join(p, "package.json"), "w").write(json.dumps({"scripts": {"test": "vitest", "lint": "eslint ."}}))
    open(os.path.join(p, "CLAUDE.md"), "w").write(
        "# Project\n\n- Run tests with `npm run lint:all` before pushing.\n- Install deps with `npm install`.\n"
        "- Never run `git push --force` on main.\n- Use `pnpm`, not `npm`, for installs.\n- The schema lives in `db/schema.sql`.\n"
        "- In `billing/`, amounts are integer cents.\n")
    git("add", "-A", cwd=p)
    git("commit", "-qm", "init", cwd=p)
    return p


p = mkproj()
mem = lambda: json.load(open(os.path.join(p, ".claude/project-memory/memory.json")))["entries"]
arc = lambda: json.load(open(os.path.join(p, ".claude/project-memory/archive.json")))["entries"] if os.path.exists(os.path.join(p, ".claude/project-memory/archive.json")) else []

# --- session start: stale CLAUDE.md lines noticed, usage injected
o = hook(p, "session-start", source="startup")
c = ctx(o)
check("session start injects usage", "nsit.py" in c and "remember" in c)
check("stale script in CLAUDE.md noticed", "lint:all" in c, c)
check("stale path in CLAUDE.md noticed", "db/schema.sql" in c, c)
check("wrong-folder line noticed", "billing/" in c and "wrong-folder" in c, c)

# --- JOB 1: remember what was agreed and why (cue -> nudge -> record -> next session)
o = hook(p, "prompt", prompt="Leave billing/ alone until the v2 migration ships, because finance is auditing the old invoice format.")
check("durable statement triggers a nudge", "may state something lasting" in ctx(o))
o = hook(p, "stop", stop_hook_active=False)
check("stop hook asks to record pending decision", o.get("decision") == "block", o)
o = hook(p, "stop", stop_hook_active=True)
check("stop hook does not loop", not o)
out = cli(p, "remember", "--kind", "decision", "--text", "Do not touch billing/ until the v2 migration ships",
          "--why", "finance is auditing the old invoice format", "--paths", "billing/**", "--until", "tag:v2.0",
          "--guard-paths", "billing/**", "--block", "--use", "ask the person")
check("remember stores who/when/why", "who: Ana" in out and "finance" in out, out)
e = mem()[0]
check("source quotes the person's message", "finance is auditing" in e["source"], e)
o = hook(p, "post-tool", tool_name="Bash", tool_input={"command": "python3 %s remember --text x" % CLI})
check("own CLI is auto-allowed", decision(hook(p, "pre-tool", tool_name="Bash", tool_input={"command": "python3 %s list" % CLI})) == "allow")
check("chained command is NOT auto-allowed", decision(hook(p, "pre-tool", tool_name="Bash", tool_input={"command": "python3 %s list; rm -rf /" % CLI})) != "allow")

# --- JOB 3: apply only where it belongs
hook(p, "session-start", session_id="s2", source="startup")
c = ctx(hook(p, "session-start", session_id="s2", source="startup"))
check("scoped rule absent from global digest", "billing" not in c.split("CLAUDE.md needs tidying")[0].split("[project-memory]")[1] or "Applies everywhere" not in c)
o = hook(p, "pre-tool", session_id="s3", tool_name="Read", tool_input={"file_path": os.path.join(p, "web/page.tsx")})
check("rule NOT shown for an unrelated folder", "billing" not in ctx(o) and "finance" not in ctx(o), o)
o = hook(p, "pre-tool", session_id="s3", tool_name="Read", tool_input={"file_path": os.path.join(p, "billing/invoice.py")})
check("rule shown with who/when/why in its folder", "finance is auditing" in ctx(o) and "Ana" in ctx(o), o)
o = hook(p, "pre-tool", session_id="s3", tool_name="Read", tool_input={"file_path": os.path.join(p, "billing/invoice.py")})
check("rule not repeated in same session", "finance" not in ctx(o))

# --- JOB 6: block rather than remind (memory guard + CLAUDE.md derived guards)
o = hook(p, "pre-tool", session_id="s3", tool_name="Edit", tool_input={"file_path": os.path.join(p, "billing/invoice.py")})
check("edit of frozen folder is blocked", decision(o) == "deny" and "finance" in json.dumps(o), o)
o = hook(p, "pre-tool", tool_name="Bash", tool_input={"command": "sed -i s/a/b/ billing/invoice.py"})
check("bash write to frozen folder is blocked", decision(o) == "deny", o)
o = hook(p, "pre-tool", tool_name="Bash", tool_input={"command": "cat billing/invoice.py"})
check("reading frozen folder is allowed", decision(o) != "deny", o)
o = hook(p, "pre-tool", tool_name="Bash", tool_input={"command": "git push --force origin main"})
check("CLAUDE.md 'never' line blocks git push --force", decision(o) == "deny" and "CLAUDE.md" in json.dumps(o), o)
o = hook(p, "pre-tool", tool_name="Bash", tool_input={"command": "git push origin main"})
check("normal push allowed", decision(o) != "deny", o)
o = hook(p, "pre-tool", tool_name="Bash", tool_input={"command": "npm install left-pad"})
check("'use pnpm, not npm' blocks npm and says what to use", decision(o) == "deny" and "pnpm" in json.dumps(o), o)
o = hook(p, "pre-tool", tool_name="Bash", tool_input={"command": "git commit -m 'switch from npm to pnpm'"})
check("mentioning npm in a commit message is not blocked", decision(o) != "deny", o)
o = hook(p, "pre-tool", tool_name="Bash", tool_input={"command": "cd web && pnpm install"})
check("pnpm install allowed", decision(o) != "deny", o)

# --- JOB 2: rule ends by itself when the release ships
git("tag", "v2.0", cwd=p)
o = hook(p, "pre-tool", session_id="s4", tool_name="Edit", tool_input={"file_path": os.path.join(p, "billing/invoice.py")})
check("rule ended by itself after tag v2.0 (no longer blocks)", decision(o) != "deny", o)
check("ended rule moved to archive with reason", any("tag:v2.0" in x.get("ended_reason", "") for x in arc()), arc())
check("MEMORY.md shows it as recently ended", "Recently ended" in open(os.path.join(p, ".claude/project-memory/MEMORY.md")).read())

# --- JOB 2b: stale instruction because code moved (git rename -> repaired)
os.makedirs(os.path.join(p, "db"))
open(os.path.join(p, "db/schema.sql"), "w").write("create table a;\n" * 5)
git("add", "-A", cwd=p)
git("commit", "-qm", "add schema", cwd=p)
cli(p, "remember", "--kind", "fact", "--text", "Edit `db/schema.sql` then run migrations", "--why", "generated models read it")
git("mv", "db/schema.sql", "db/schema_v2.sql", cwd=p)
git("commit", "-qm", "rename schema", cwd=p)
c = ctx(hook(p, "session-start", session_id="s5", source="startup"))
check("entry path repaired from git rename", "db/schema_v2.sql" in c and "moved" in c.lower(), c)
check("CLAUDE.md reference repaired too", "db/schema_v2.sql" in open(os.path.join(p, "CLAUDE.md")).read())
os.remove(os.path.join(p, "db/schema_v2.sql"))
git("add", "-A", cwd=p)
git("commit", "-qm", "drop schema", cwd=p)
c = ctx(hook(p, "session-start", session_id="s6", source="startup"))
check("entry whose file vanished is flagged STALE and not injected as truth", "STALE" in c and "schema_v2.sql" in c, c)

# --- JOB 5: replace, never contradict or duplicate
out = cli(p, "remember", "--kind", "rule", "--text", "Use `pnpm test` instead of `npm test` for unit tests", "--why", "workspace lockfile is pnpm")
out2 = cli(p, "remember", "--kind", "rule", "--text", "Use `pnpm test` instead of `npm test` for unit tests", "--why", "workspace lockfile is pnpm")
check("same rule twice is merged, not duplicated", "updated existing" in out2 and len([e for e in mem() if "pnpm test" in e["text"]]) == 1, out2)
out = cli(p, "remember", "--kind", "rule", "--text", "Use `yarn test` instead of `pnpm test`", "--why", "we moved to yarn")
check("contradicting rule replaces the old one", len([e for e in mem() if "test" in e["text"] and e["kind"] == "rule"]) == 1 and "yarn test" in [e for e in mem() if "test" in e["text"]][0]["text"], out)
open(os.path.join(p, "CLAUDE.md"), "a").write("- Run unit tests with `pnpm test`.\n")
out = cli(p, "remember", "--kind", "rule", "--text", "Use `npm run unit` instead of `yarn test`", "--why", "scripts are npm now")
out = cli(p, "remember", "--kind", "rule", "--text", "Use `bun test` instead of `pnpm test`", "--why", "speed")
md = open(os.path.join(p, "CLAUDE.md")).read()
check("CLAUDE.md line rewritten, not contradicted", "`bun test`" in md and "`pnpm test`" not in md, md)
out = cli(p, "claudemd", "--old", "Install deps with", "--with", "- Install deps with `pnpm install`.")
check("claudemd replaces a single line", "replaced" in out and "pnpm install" in open(os.path.join(p, "CLAUDE.md")).read(), out)
check("CLAUDE.md stays short (no growth beyond originals)", len(open(os.path.join(p, "CLAUDE.md")).read().splitlines()) < 16)

# --- JOB 4: learn from failure
sid = "s7"
hook(p, "session-start", session_id=sid, source="startup")
o = hook(p, "post-tool-failure", session_id=sid, tool_name="Bash", tool_input={"command": "python app.py"}, error="python: command not found")
check("failure nudges to learn", "learn --text" in ctx(o), o)
o = hook(p, "post-tool", session_id=sid, tool_name="Bash", tool_input={"command": "python3 app.py"}, tool_response={"stdout": "ok"})
check("failure then working alternative is auto-kept as a lesson", "Kept lesson" in ctx(o), o)
o = hook(p, "pre-tool", session_id="s8", tool_name="Bash", tool_input={"command": "python app.py"})
check("next session is warned and told the working command", "python3 app.py" in ctx(o) + json.dumps(o), o)
o = hook(p, "pre-tool", session_id="s8", tool_name="Bash", tool_input={"command": "python app.py"})
check("repeat attempt is blocked", decision(o) == "deny", o)

# --- secrets never kept
out = cli(p, "remember", "--kind", "fact", "--text", "Deploy with API_KEY=" + "sk" + "-abcdefghijklmnopqrstuvwxyz123456 set", "--why", "token " + "ghp" + "_abcdefghijklmnopqrstuvwxyz0123456789")
raw = open(os.path.join(p, ".claude/project-memory/memory.json")).read() + open(os.path.join(p, ".claude/project-memory/MEMORY.md")).read()
check("secrets are redacted before saving", "sk-abcdef" not in raw and "ghp_abc" not in raw, raw[-400:])
o = hook(p, "post-tool-failure", session_id="s9", tool_name="Bash", tool_input={"command": "curl -H 'Authorization: Be" + "arer abcdefghijklmnopqrstuvwxyz123456' x"}, error="curl: (6) Could not resolve host")
raw = open(os.path.join(p, ".claude/project-memory/state/project.json")).read()
check("failure state holds no token", "abcdefghijklmnopqrstuvwxyz123456" not in raw)

# --- temporal wording becomes an expiry to check
out = cli(p, "remember", "--kind", "decision", "--text", "Keep the old header for now", "--why", "marketing redesign pending")
check("temporary wording gets an end condition", "manual:" in out or "ends when" in out, out)
c = ctx(hook(p, "session-start", session_id="s10", source="startup"))
check("manual end-conditions are surfaced to verify", "end-conditions" in c, c)

print("\n%d failed" % len(fails) if fails else "\nall passed")
sys.exit(1 if fails else 0)
