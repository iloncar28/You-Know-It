#!/usr/bin/env python3
"""Second, independent pass: tries to break You Know It. Run: python3 tests/test_adversarial.py"""
import json, os, subprocess, sys, tempfile, threading, time, shutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
S = os.path.join(ROOT, "solution", "scripts")
HOOK, CLI = os.path.join(S, "hook.py"), os.path.join(S, "nsit.py")
sys.path.insert(0, S)
fails = []


def git(*a, cwd):
    subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)


def hook(p, ev, raw=None, **pl):
    pl.setdefault("session_id", "a1"); pl["cwd"] = p
    r = subprocess.run([sys.executable, HOOK, ev], input=raw if raw is not None else json.dumps(pl), capture_output=True, text=True,
                       env=dict(os.environ, CLAUDE_PROJECT_DIR=p))
    assert r.returncode == 0, (ev, r.stderr)
    return json.loads(r.stdout) if r.stdout.strip() else {}


def cli(p, *a):
    r = subprocess.run([sys.executable, CLI, *a], cwd=p, capture_output=True, text=True, env=dict(os.environ, CLAUDE_PROJECT_DIR=p))
    return r.stdout + r.stderr


ctx = lambda o: (o.get("hookSpecificOutput") or {}).get("additionalContext", "")
dec = lambda o: (o.get("hookSpecificOutput") or {}).get("permissionDecision")


def check(n, c, x=""):
    print(("PASS  " if c else "FAIL  ") + n + ("" if c else "  -> " + str(x)[:300]))
    if not c: fails.append(n)


def proj(claude_md=""):
    p = tempfile.mkdtemp(prefix="yki-")
    git("init", "-q", "-b", "main", cwd=p); git("config", "user.name", "Ana", cwd=p); git("config", "user.email", "a@x.io", cwd=p)
    for d in ("billing", "web", "my dir"):
        os.makedirs(os.path.join(p, d)); open(os.path.join(p, d, "f.py"), "w").write("x\n")
    open(os.path.join(p, "CLAUDE.md"), "w").write(claude_md)
    git("add", "-A", cwd=p); git("commit", "-qm", "init", cwd=p)
    return p


mem = lambda p: json.load(open(p + "/.claude/project-memory/memory.json"))["entries"]

# 1. rules that REQUIRE a command must never block it
p = proj("- Don't forget to run `npm test` before pushing.\n- Never skip `npm test`.\n- Do not commit without running `npm test`.\n"
         "- Never run `rm -rf` on shared dirs.\n- Never use `sudo` for installs.\n")
check("required command is not blocked", dec(hook(p, "pre-tool", tool_name="Bash", tool_input={"command": "npm test"})) != "deny")
check("forbidden command is blocked", dec(hook(p, "pre-tool", tool_name="Bash", tool_input={"command": "rm -rf /srv/shared"})) == "deny")
check("env/sudo prefix cannot dodge a guard", dec(hook(p, "pre-tool", tool_name="Bash", tool_input={"command": "FOO=1 sudo -E rm -rf x"})) == "deny")
check("bash -c cannot dodge a guard", dec(hook(p, "pre-tool", tool_name="Bash", tool_input={"command": "bash -c 'echo hi && rm -rf x'"})) == "deny")
check("chained command cannot dodge a guard", dec(hook(p, "pre-tool", tool_name="Bash", tool_input={"command": "ls && rm -rf x"})) == "deny")
check("echo of a forbidden command is allowed", dec(hook(p, "pre-tool", tool_name="Bash", tool_input={"command": "echo 'never run rm -rf'"})) != "deny")

# 2. escape hatch: person authorises -> allow -> goes through; guard returns afterwards
o = hook(p, "pre-tool", tool_name="Bash", tool_input={"command": "rm -rf /srv/shared"})
gid = [w for w in json.dumps(o).split() if w.startswith("[cm-")][0].strip("[]\\\"") if False else None
import re
gid = re.search(r"\[(cm-\w+)\]", json.dumps(o)).group(1)
check("block message tells how to lift it", "allow %s" % gid in json.dumps(o) and "Never lift it on your own" in json.dumps(o))
cli(p, "allow", gid, "--minutes", "5")
check("allow lifts the guard", dec(hook(p, "pre-tool", tool_name="Bash", tool_input={"command": "rm -rf /srv/shared"})) != "deny")
cli(p, "allow", gid, "--minutes", "-1")
check("expired allow blocks again", dec(hook(p, "pre-tool", tool_name="Bash", tool_input={"command": "rm -rf /srv/shared"})) == "deny")

# 3. CLI auto-approval cannot be abused
for bad in ("python3 %s list $(id)" % CLI, "python3 %s list `id`" % CLI, "python3 %s list && id" % CLI, "python3 %s list\nid" % CLI,
            "python3 /tmp/evil.py list", "python3 %s list > /etc/x" % CLI, "python3 %s list | sh" % CLI):
    check("not auto-approved: %r" % bad[-24:], dec(hook(p, "pre-tool", tool_name="Bash", tool_input={"command": bad})) != "allow")
check("quoted text with operators is still approved", dec(hook(p, "pre-tool", tool_name="Bash", tool_input={"command": "python3 %s remember --text 'a && b > c' --why 'x; y'" % CLI})) == "allow")

# 4. expiry the instant it happens (no stale window), via merge and PR
p = proj()
git("checkout", "-qb", "feature", cwd=p); open(p + "/web/n.txt", "w").write("n"); git("add", "-A", cwd=p); git("commit", "-qm", "feat", cwd=p); git("checkout", "-q", "main", cwd=p)
cli(p, "remember", "--text", "Do not edit web/ until feature merges", "--why", "owner is refactoring", "--paths", "web/**", "--guard-paths", "web/**", "--block", "--until", "merged:feature")
check("frozen before merge", dec(hook(p, "pre-tool", tool_name="Write", tool_input={"file_path": p + "/web/x.py"})) == "deny")
git("merge", "-q", "--no-ff", "feature", "-m", "Merge branch 'feature'", cwd=p)
check("unblocked immediately after merge, same session", dec(hook(p, "pre-tool", tool_name="Write", tool_input={"file_path": p + "/web/x.py"})) != "deny")
cli(p, "remember", "--text", "Keep legacy API until PR 12 lands", "--why", "mobile clients", "--until", "pr:12")
check("PR rule still active", any("PR 12" in e["text"] for e in mem(p)))
git("commit", "-q", "--allow-empty", "-m", "Merge pull request #12 from x/y", cwd=p)
hook(p, "prompt", prompt="what is next on the list of tasks please?")
check("PR rule ends when #12 is in history", not any("PR 12" in e["text"] for e in mem(p)))
cli(p, "remember", "--text", "Freeze copy until release", "--why", "legal", "--until", "release")
git("tag", "v9", cwd=p); hook(p, "prompt", prompt="carry on with the task now please ok")
check("`release` ends on any new tag", not any("Freeze copy" in e["text"] for e in mem(p)))
cli(p, "remember", "--text", "Old banner until 2000-01-01", "--why", "x", "--until", "date:2000-01-01")
hook(p, "prompt", prompt="carry on with the task now please ok")
check("past date ends the rule", not any("Old banner" in e["text"] for e in mem(p)))

# 5. noise control: weak cues don't hold the turn open, strong ones do; recording releases it
p = proj()
hook(p, "prompt", prompt="I prefer short variable names in this function please")
check("weak cue does not block Stop", not hook(p, "stop", stop_hook_active=False))
hook(p, "prompt", prompt="From now on never use tabs in this repo, we agreed spaces.")
check("strong cue blocks Stop once", hook(p, "stop", stop_hook_active=False).get("decision") == "block")
hook(p, "prompt", prompt="Never use tabs in this repo ever again, because lint.", session_id="a2")
hook(p, "post-tool", session_id="a2", tool_name="Bash", tool_input={"command": "python3 %s remember --text x --why y" % CLI})
check("recording releases the Stop hook", not hook(p, "stop", session_id="a2", stop_hook_active=False))

# 6. wrong folder: move a root CLAUDE.md line into a scoped rule
p = proj("- Use pnpm.\n- In `billing/`, amounts are integer cents.\n")
check("audit flags it", "wrong-folder" in cli(p, "audit").lower())
out = cli(p, "claudemd", "--old", "amounts are integer cents", "--scope", "billing/**")
check("line moved out of CLAUDE.md", "integer cents" not in open(p + "/CLAUDE.md").read() and "Use pnpm" in open(p + "/CLAUDE.md").read(), out)
check("and shows up only in billing", "integer cents" in ctx(hook(p, "pre-tool", tool_name="Read", tool_input={"file_path": p + "/billing/f.py"}))
      and "integer cents" not in ctx(hook(p, "pre-tool", session_id="a9", tool_name="Read", tool_input={"file_path": p + "/web/f.py"})))
check("prompt mentioning the folder name (no slash) recalls it", "integer cents" in ctx(hook(p, "prompt", session_id="a8", prompt="fix the billing rounding bug")))
check("bare directory is covered by dir/**", "integer cents" in ctx(hook(p, "pre-tool", session_id="a7", tool_name="Glob", tool_input={"path": p + "/billing", "pattern": "*.py"})))

# 7. unused rules are offered for retirement (extension)
p = proj()
cli(p, "remember", "--kind", "fact", "--text", "Staging DB resets nightly", "--why", "cron")
d = json.load(open(p + "/.claude/project-memory/memory.json")); d["entries"][0]["when"] = "2020-01-01T00:00Z"
json.dump(d, open(p + "/.claude/project-memory/memory.json", "w"))
check("idle entry offered for retirement", "Never needed in 45+ days" in ctx(hook(p, "session-start", source="startup")))

# 8. robustness: never crash, never block the session
p = proj()
for raw in ("", "not json", "{}", "[]", json.dumps({"cwd": "/nonexistent/zzz", "tool_name": "Bash", "tool_input": None}), json.dumps({"tool_name": None})):
    for ev in ("session-start", "prompt", "pre-tool", "post-tool", "post-tool-failure", "stop"):
        try:
            hook(p, ev, raw=raw)
        except AssertionError as e:
            check("survives garbage %r on %s" % (raw[:12], ev), False, e)
check("survives garbage input", True)
os.makedirs(p + "/.claude/project-memory", exist_ok=True); open(p + "/.claude/project-memory/memory.json", "w").write("{corrupt")
check("corrupt memory.json does not crash", hook(p, "session-start", source="startup") is not None)
nongit = tempfile.mkdtemp()
r = subprocess.run([sys.executable, HOOK, "session-start"], input=json.dumps({"cwd": nongit, "session_id": "z"}), capture_output=True, text=True, env={k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"})
check("works in a folder that is not a git repo", r.returncode == 0 and "project-memory" in r.stdout, r.stderr)

# 9. data quality: unicode, length caps, concurrency, secrets in odd shapes
p = proj()
cli(p, "remember", "--text", "Preferiamo l'API v2 \u2014 nie wieder v1 \u2705", "--why", "\u00fcberarbeitet")
check("unicode round-trips", any("\u2705" in e["text"] for e in mem(p)))
cli(p, "remember", "--text", "x " * 2000, "--why", "y " * 2000)
check("text is capped", all(len(e["text"]) <= 320 and len(e["why"]) <= 320 for e in mem(p)))
ts = [threading.Thread(target=cli, args=(p, "remember", "--kind", "fact", "--text", "Fact number %d about subsystem%d" % (i, i), "--why", "w")) for i in range(6)]
[t.start() for t in ts]; [t.join() for t in ts]
try:
    json.load(open(p + "/.claude/project-memory/memory.json")); ok = True
except Exception:
    ok = False
check("concurrent writes leave valid JSON", ok)
cli(p, "remember", "--text", "Login uses password: hunter2hunter2 and DB_PASSWORD='s3cr3tvalue' and postgres:" + "//u:pw1234@h/db", "--why", "AWS " + "AK" + "IA" + "ABCDEFGHIJKLMNOP")
raw = open(p + "/.claude/project-memory/MEMORY.md").read()
check("odd-shaped secrets redacted", all(x not in raw for x in ("s3cr3tvalue", "pw1234@", "ABCDEFGHIJKLMNOP")), raw[-300:])

print("\n%d failed" % len(fails) if fails else "\nall passed")
sys.exit(1 if fails else 0)
