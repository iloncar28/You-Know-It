#!/usr/bin/env python3
"""Regression tests for bugs found by scanning You Know It. Run: python3 tests/test_regressions.py"""
import json, os, re, shutil, subprocess, sys, tempfile, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
S = os.path.join(ROOT, "solution", "scripts")
HOOK, CLI = os.path.join(S, "hook.py"), os.path.join(S, "nsit.py")
sys.path.insert(0, S)
fails = []


def git(*a, cwd):
    subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)


def run(script, args, p, payload=None, env=None):
    e = dict(os.environ, CLAUDE_PROJECT_DIR=p); e.update(env or {})
    r = subprocess.run([sys.executable, script, *args], cwd=p, input=payload, capture_output=True, text=True, env=e)
    return r


def hook(p, ev, script=HOOK, env=None, **pl):
    pl.setdefault("session_id", "r1"); pl.setdefault("cwd", p)
    r = run(script, [ev], p, json.dumps(pl), env)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout) if r.stdout.strip() else {}


def cli(p, *a, script=CLI):
    r = run(script, list(a), p)
    return r.stdout + r.stderr


ctx = lambda o: (o.get("hookSpecificOutput") or {}).get("additionalContext", "")
dec = lambda o: (o.get("hookSpecificOutput") or {}).get("permissionDecision")


def check(n, c, x=""):
    print(("PASS  " if c else "FAIL  ") + n + ("" if c else "  -> " + str(x)[:260]))
    if not c: fails.append(n)


def proj(md=""):
    p = os.path.realpath(tempfile.mkdtemp(prefix="yki-"))
    git("init", "-q", "-b", "main", cwd=p); git("config", "user.name", "Ana", cwd=p); git("config", "user.email", "a@x.io", cwd=p)
    for d in ("billing", "web"):
        os.makedirs(p + "/" + d); open(p + "/%s/f.py" % d, "w").write("x\n")
    open(p + "/CLAUDE.md", "w").write(md)
    git("add", "-A", cwd=p); git("commit", "-qm", "init", cwd=p)
    return p


mem = lambda p: json.load(open(p + "/.claude/project-memory/memory.json"))["entries"]
commit = lambda p, f, m: (open(p + "/" + f, "a").write("n\n"), git("add", "-A", cwd=p), git("commit", "-qm", m, cwd=p))

# A. merged: with fast-forward merges and freshly cut branches
p = proj(); git("checkout", "-qb", "feature", cwd=p); git("checkout", "-q", "main", cwd=p)
cli(p, "remember", "--text", "Freeze web until feature merges", "--why", "refactor", "--until", "merged:feature")
hook(p, "prompt", prompt="please carry on with the task at hand")
check("fresh branch (no work yet) does not end the rule", len(mem(p)) == 1, mem(p))
git("checkout", "-q", "feature", cwd=p); commit(p, "web/f.py", "work")
hook(p, "prompt", prompt="please carry on with the task at hand")
check("rule survives while still ON the branch", len(mem(p)) == 1, mem(p))
git("checkout", "-q", "main", cwd=p); git("merge", "-q", "--ff-only", "feature", cwd=p)
hook(p, "prompt", prompt="please carry on with the task at hand")
check("fast-forward merge ends the rule", len(mem(p)) == 0, mem(p))

# B/C. history noise must not end rules
p = proj(); git("commit", "-q", "--allow-empty", "-m", "Merge branch 'legacy-x'", cwd=p); git("commit", "-q", "--allow-empty", "-m", "fixes #12 typo", cwd=p)
cli(p, "remember", "--text", "Hold legacy-x API", "--why", "w", "--until", "merged:legacy-x")
cli(p, "remember", "--text", "Hold the mobile API for PR 12", "--why", "w", "--until", "pr:12")
hook(p, "prompt", prompt="please carry on with the task at hand")
check("an OLD merge mentioning the branch does not end a new rule", any("legacy-x" in e["text"] for e in mem(p)), mem(p))
check("'fixes #12' is not the PR merging", any("PR 12" in e["text"] for e in mem(p)), mem(p))
git("commit", "-q", "--allow-empty", "-m", "Add thing (#12)", cwd=p)
hook(p, "prompt", prompt="please carry on with the task at hand")
check("squash-merge '(#12)' does end it", not any("PR 12" in e["text"] for e in mem(p)), mem(p))

# D. Stop hook noise and re-arming
p = proj()
hook(p, "prompt", prompt="ok I'm done with that, thanks for everything so far")
check("'done' with nothing kept does not hold the turn open", not hook(p, "stop", stop_hook_active=False))
hook(p, "prompt", prompt="From now on never touch the lockfile by hand.")
check("first strong cue nudges", hook(p, "stop", stop_hook_active=False).get("decision") == "block")
hook(p, "prompt", prompt="Also always run the linter before committing, we agreed.")
check("a LATER strong cue in the same session nudges again", hook(p, "stop", stop_hook_active=False).get("decision") == "block")

# E. different lessons must not overwrite each other
p = proj()
cli(p, "learn", "--text", "`npm test` does not work in this project (command not found)", "--why", "pnpm only", "--avoid", "npm test", "--use", "pnpm test")
cli(p, "learn", "--text", "`npm run lint` does not work in this project (command not found)", "--why", "pnpm only", "--avoid", "npm run lint", "--use", "pnpm lint")
check("two different lessons both kept", len(mem(p)) == 2, [e["text"] for e in mem(p)])

# F. redaction precision
from core import redact
check("prose 'token: refresh...' not mangled", redact("Auth token: refresh every ten minutes")[0] == "Auth token: refresh every ten minutes", redact("Auth token: refresh every ten minutes"))
check("real KV secret still redacted", "abcd1234efgh" not in redact("API_TOKEN: abcd1234efgh")[0])
check("password with digits redacted", "hunter2xyz" not in redact("password: hunter2xyz")[0])
check("long identifier kept", redact("call getUserAccountPreferencesFromCacheManagerV2 first")[0].endswith("V2 first"))
check("long path kept", "src/components/UserProfileSettingsPanel2/index.tsx" in redact("edit src/components/UserProfileSettingsPanel2/index.tsx")[0])

# G. no over-eager rewriting of CLAUDE.md / other entries
p = proj("- Use tabs for Makefiles.\n- Indent Python with tabs never.\n")
cli(p, "remember", "--kind", "fact", "--text", "Tabs in Makefiles are mandatory", "--why", "make syntax")
out = cli(p, "remember", "--text", "Use spaces instead of tabs in source files", "--why", "style guide")
check("prose word 'tabs' does not rewrite unrelated CLAUDE.md lines", "Use tabs for Makefiles" in open(p + "/CLAUDE.md").read(), open(p + "/CLAUDE.md").read())
check("unrelated entry mentioning 'tabs' is not superseded", any("Makefiles are mandatory" in e["text"] for e in mem(p)), [e["text"] for e in mem(p)])
p = proj("- Run tests with `npm test`.\n")
cli(p, "remember", "--text", "Use `pnpm test` instead of `npm test`", "--why", "lockfile")
check("backticked command change still rewrites CLAUDE.md", "`pnpm test`" in open(p + "/CLAUDE.md").read())

# H. CLI auto-approval: backticks in single quotes (common!), spaces in plugin path
p = proj()
good = "python3 %s remember --text 'Use `pnpm`, not `npm`' --why 'lockfile; see `pnpm-lock.yaml`'" % CLI
check("single-quoted backticks are approved", dec(hook(p, "pre-tool", tool_name="Bash", tool_input={"command": good})) == "allow")
for bad in ('python3 %s remember --text "a `id` b"' % CLI, "python3 %s list; id" % CLI, 'python3 %s remember --text "$(id)"' % CLI):
    check("still refused: %s" % bad[-22:], dec(hook(p, "pre-tool", tool_name="Bash", tool_input={"command": bad})) != "allow")
sp = tempfile.mkdtemp(prefix="my plugin ") + "/scripts"; shutil.copytree(S, sp)
o = hook(p, "session-start", script=sp + "/hook.py", source="startup")
m = re.search(r"python3 (\S+|'[^']+')\s+remember", ctx(o))
cmd = "python3 " + m.group(1) + " list"
check("plugin path with a space is quoted in the instructions", m.group(1).startswith("'"), m.group(1))
check("and that quoted command is auto-approved", dec(hook(p, "pre-tool", script=sp + "/hook.py", tool_name="Bash", tool_input={"command": cmd})) == "allow", cmd)

# I. symlinked project root (macOS /tmp -> /private/tmp)
p = proj(); link = tempfile.mkdtemp() + "/lnk"; os.symlink(p, link)
cli(p, "remember", "--text", "Do not edit web/", "--why", "frozen", "--guard-paths", "web/**", "--block")
o = hook(link, "pre-tool", env={"CLAUDE_PROJECT_DIR": link}, tool_name="Edit", tool_input={"file_path": link + "/web/f.py"}, cwd=link)
check("guard still fires when paths arrive via a symlink", dec(o) == "deny", o)

# J/K. bad end-conditions and path forms
p = proj()
out = cli(p, "remember", "--text", "Keep banner", "--why", "w", "--until", "after the release")
check("unparseable --until becomes a manual check with a note", mem(p)[0]["until"][0].startswith("manual:") and "manual" in out.lower(), (mem(p)[0]["until"], out))
cli(p, "remember", "--text", "Billing is audited", "--why", "w", "--paths", "./billing/**," + p + "/web/")
check("scope paths normalised (./ and absolute)", mem(p)[1]["scope"]["paths"] == ["billing/**", "web/"], mem(p)[1]["scope"])

# L. audit --fix removes the DUPLICATE, not the original
p = proj("# A\n- Use pnpm for every install here.\n# B\n- Use pnpm for every install here.\n")
cli(p, "audit", "--fix")
lines = open(p + "/CLAUDE.md").read().split("\n")
check("duplicate (second copy) removed, first kept under its heading", lines[:2] == ["# A", "- Use pnpm for every install here."] and lines.count("- Use pnpm for every install here.") == 1, lines)

# M. uncommitted rename is repaired too
p = proj("- Money helpers are in `billing/f.py`.\n"); git("mv", "billing/f.py", "billing/money.py", cwd=p)
c = ctx(hook(p, "session-start", source="startup"))
check("staged (uncommitted) rename is repaired", "billing/money.py" in open(p + "/CLAUDE.md").read(), c)

# N. readable MEMORY.md
p = proj()
cli(p, "remember", "--text", "Never run the seed script", "--why", "wipes data", "--guard-cmd", "npm run seed", "--block")
cli(p, "learn", "--text", "npm test fails here", "--why", "pnpm", "--avoid", "npm test", "--use", "pnpm test")
md = open(p + "/.claude/project-memory/MEMORY.md").read()
check("guards are described in words, not regex", "(?!" not in md and "\\s" not in md and "npm run seed" in md, md)

# P. performance in a big tree
p = proj("- Never run `rm -rf` here.\n")
for i in range(150):
    for j in range(20):
        os.makedirs(p + "/pkg%d/sub%d" % (i, j), exist_ok=True)
t = time.time()
for _ in range(5):
    hook(p, "pre-tool", tool_name="Bash", tool_input={"command": "ls"})
ms = (time.time() - t) / 5 * 1000
check("PreToolUse stays fast in a 3000-dir tree (%.0f ms)" % ms, ms < 250, ms)

# Q. old per-session state is pruned
p = proj(); os.makedirs(p + "/.claude/project-memory/state"); old = p + "/.claude/project-memory/state/session-old.json"
open(old, "w").write("{}"); os.utime(old, (1, 1))
hook(p, "session-start", source="startup")
check("stale session files pruned", not os.path.exists(old))

# R. audit noise: 'read/write' is not a path
p = proj("- Use `read/write` locks and `a/b` style names.\n- Edit `billing/f.py`.\n")
check("`read/write` not flagged as a missing path", "read/write" not in cli(p, "audit"), cli(p, "audit"))

print("\n%d failed" % len(fails) if fails else "\nall passed")
sys.exit(1 if fails else 0)
