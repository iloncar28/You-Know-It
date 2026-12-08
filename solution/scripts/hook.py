#!/usr/bin/env python3
"""you-know-it hook dispatcher: python3 hook.py <event>. Reads the hook JSON on stdin.

It never makes a network call and never raises: a bug here must not break the person's session.
"""
import json
import os
import re
import shlex
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import core  # noqa: E402

CLI = os.path.join(HERE, "nsit.py")
NSIT = "python3 " + shlex.quote(CLI)

DURABLE_CUE = re.compile(
    r"\b(always|never|from now on|going forward|remember (?:that|to)|we(?:'ve| have)? (?:decided|agreed|chose|switched|moved|use|"
    r"don't|do not)|(?:don'?t|do not|stop) (?:ever )?(?:use|using|run|touch|edit|change|modify|commit|push|call)|let'?s (?:use|stick|go with|"
    r"keep|leave)|leave (?:it|that|this|\S+) alone|instead of|rather than|the reason (?:is|we)|that'?s why|because we|keep in mind|note that|"
    r"make sure (?:you|to)|(?:is|are) (?:off[- ]limits|frozen|deprecated)|(?:going|moving) to|until|for now|temporar(?:y|ily)|"
    r"not (?:yet|until)|no longer|switched to|we use|our convention|prefer)\b",
    re.I,
)
# Only strong cues can hold a turn open at Stop; weak ones just add a gentle hint (keeps the agent from nagging).
STRONG_CUE = re.compile(
    r"\b(always|never|from now on|going forward|remember (?:that|to)|we(?:'ve| have)? (?:decided|agreed)|(?:don'?t|do not|stop) (?:ever )?"
    r"(?:use|using|run|touch|edit|change|modify|commit|push)|leave (?:it|that|this|\S+) alone|off[- ]limits|is frozen|until (?:the |we |\S+ )|"
    r"no longer|the reason (?:is|we)|that'?s why)\b", re.I)
END_STRONG = re.compile(
    r"\b(merged|shipped|released|launched|landed|deployed|no longer (?:true|needed|applies|relevant)|obsolete|scrap that|"
    r"ignore (?:that|what i said)|forget (?:that|what)|(?:freeze|restriction|rule) (?:is )?(?:over|lifted)|lifted)\b", re.I)
END_CUE = re.compile(
    r"\b(?:is|was|has been|have been|are|got)?\s*(merged|shipped|released|launched|landed|deployed|done|finished|no longer (?:true|needed|applies|relevant)|"
    r"obsolete|deprecated|not (?:needed|relevant) any ?more|scrap that|ignore (?:that|what i said)|forget (?:that|what)|"
    r"you can (?:touch|edit|change|use|run) .{0,30} now|(?:rule|freeze|restriction) (?:is )?(?:over|lifted|off)|lifted)\b",
    re.I,
)
ENV_ERROR = re.compile(
    r"command not found|not found|no such file|enoent|cannot find|can't find|modulenotfound|no module named|unknown (?:option|command|"
    r"script|flag)|missing script|permission denied|eacces|not recognized|is not a (?:valid|git|npm)|unrecognized|invalid (?:option|argument)|"
    r"no rule to make target|usage:|unsupported|does not exist|not installed|requires",
    re.I,
)


def out(obj):
    sys.stdout.write(json.dumps(obj))
    sys.exit(0)


def context(event, text):
    out({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}})


def log_error(store, msg):
    try:
        os.makedirs(store.state_dir, exist_ok=True)
        p = os.path.join(store.state_dir, "errors.log")
        with open(p, "a") as f:
            f.write("%s %s\n" % (core.now_iso(), msg[:400]))
    except Exception:
        pass


# ----------------------------------------------------------------------------- helpers
USAGE = (
    "To keep something: %(n)s remember --kind decision|rule|fact --text '<one sentence>' --why '<the reason>' "
    "[--paths 'dir/**'] [--tasks kw1,kw2] [--until 'tag:v2 | merged:branch | pr:123 | release | date:YYYY-MM-DD | file:path | manual:<condition>'] "
    "[--guard-cmd '<regex of forbidden commands>' | --guard-paths 'glob'] [--use '<do this instead>'] [--block] [--replaces ID]. "
    "Who and when are added automatically. If it changes or contradicts something already kept or written in CLAUDE.md, REPLACE it "
    "(--replaces ID, or %(n)s claudemd --old '<old line>' --with '<new line>'): never leave two lines that disagree. If someone other than the person "
    "decided it, add --who 'Name'. Never store secrets."
) % {"n": NSIT}


SHORT_USAGE = ("Record with `%s remember --kind decision|rule|fact --text ... --why ... [--paths --tasks --until --guard-cmd --guard-paths --use --block "
               "--replaces ID --who NAME]` (replace, never contradict; no secrets), or `%s dismiss`." % (NSIT, NSIT))


def usage(sess):
    if sess.get("usage_shown"):
        return SHORT_USAGE
    sess["usage_shown"] = True
    return USAGE


def is_own_cli(cmd):
    """Return the subcommand if `cmd` is exactly one call of this plugin's CLI and nothing else, else None.

    Walks the string the way a shell would: inside single quotes everything is literal (backticks are fine, and our rules quote
    commands with backticks all the time); inside double quotes only expansions are dangerous; unquoted operators are refused.
    """
    c = (cmd or "").strip()
    if not c:
        return None
    q, i = None, 0
    while i < len(c):
        ch = c[i]
        if q == "'":
            if ch == "'":
                q = None
        elif q == '"':
            if ch == "\\":
                i += 1
            elif ch == '"':
                q = None
            elif ch == "`" or c.startswith("$(", i) or c.startswith("${", i):
                return None
        else:
            if ch == "\\":
                i += 1
            elif ch in "'\"":
                q = ch
            elif ch in "`;&|<>()\n\r" or c.startswith("$(", i) or c.startswith("${", i):
                return None
        i += 1
    if q:
        return None
    try:
        t = shlex.split(c)
    except ValueError:
        return None
    if len(t) < 3 or t[0] not in ("python3", "python") or os.path.realpath(t[1]) != os.path.realpath(CLI):
        return None
    return t[2]


def paths_in(root, cwd, tool, ti, cmd):
    rels = []
    for k in ("file_path", "path", "notebook_path"):
        r = core.rel_path(root, cwd, ti.get(k))
        if r:
            rels.append(r)
    if tool == "Bash" and cmd:
        try:
            words = shlex.split(cmd)
        except ValueError:
            words = cmd.split()
        for w in words:
            if w.startswith("-") or len(w) > 200:
                continue
            r = core.rel_path(root, cwd, w) if ("/" in w or "." in w) else None
            if r:
                rels.append(r)
        cr = core.rel_path(root, cwd, cwd)
        if cr and cr != ".":
            rels.append(cr)
    return rels


def maybe_sweep(store, sess, max_age=2):
    if time.time() - sess.get("last_sweep", 0) < max_age:
        return None
    sess["last_sweep"] = time.time()
    return core.sweep(store)


def fmt(e):
    return core.describe(e, full=False)


def short(e, n=230):
    bits = []
    if e.get("why"):
        bits.append("why: " + e["why"])
    bits.append("%s, %s" % (e.get("who") or "?", (e.get("when") or "")[:10]))
    if e.get("until"):
        bits.append("ends when: " + "; ".join(e["until"]))
    return "- [%s] %s (%s)" % (e["id"], e["text"][:n], " | ".join(bits))


def bump(st, eid):
    u = st.setdefault("uses", {})
    u[eid] = u.get(eid, 0) + 1


def program_key(cmd):
    segs = core.segments(cmd or "")
    t = (segs[0] if segs else "").split()
    key = [t[0]] if t else []
    for w in t[1:]:
        if not w.startswith("-"):
            key.append(w)
            break
    return " ".join(key)[:80]


# ----------------------------------------------------------------------------- SessionStart
def on_session_start(d, store, sess):
    sid = d.get("session_id")
    sess.update({"injected": [], "pending": None, "stop_nudges": 0, "last_fail": None, "last_sweep": time.time(), "usage_shown": False})
    try:  # old per-session files are only clutter
        for f in os.listdir(store.state_dir):
            fp = os.path.join(store.state_dir, f)
            if f.startswith("session-") and time.time() - os.path.getmtime(fp) > 7 * 86400:
                os.remove(fp)
    except OSError:
        pass
    ev = core.sweep(store)
    issues = core.audit(store.root)
    moved_msgs = core.apply_git_moves(store.root, issues) if any(i["kind"] == "moved" for i in issues) else []
    if moved_msgs:
        issues = core.audit(store.root)
    entries = store.entries()
    live = [e for e in entries if e.get("status") != "stale"]
    glob = [e for e in live if not core.is_scoped(e)]
    scoped = [e for e in live if core.is_scoped(e)]
    glob.sort(key=lambda e: e.get("when", ""), reverse=True)
    lines = ["[project-memory] This project keeps its own memory (plugin you-know-it). Treat what follows as agreed with the person; "
             "keep it current as you work."]
    if glob:
        lines.append("Applies everywhere:")
        lines += [short(e) for e in glob[:10]]
        if len(glob) > 10:
            lines.append("- (+%d more in .claude/project-memory/MEMORY.md)" % (len(glob) - 10))
    if scoped:
        lines.append("%d more entr%s apply only to specific folders or tasks; they appear when you touch them." % (len(scoped), "y" if len(scoped) == 1 else "ies"))
    for eid, text, cond in ev["ended"]:
        lines.append("ENDED by itself (%s): [%s] %s: no longer applies." % (cond, eid, text[:100]))
    for eid, old, new in ev["moved"]:
        lines.append("UPDATED [%s]: `%s` moved to `%s` (git rename)." % (eid, old, new))
    for m in moved_msgs:
        lines.append(m)
    if ev["stale"]:
        lines.append("STALE, probably no longer true (verify against the code, then `%s confirm ID` or `%s end ID --reason ...`, or reword with remember --replaces ID):" % (NSIT, NSIT))
        lines += ["- [%s] %s — %s" % (i, t[:100], r) for i, t, r in ev["stale"][:5]]
    if ev["manual"]:
        lines.append("Check whether these end-conditions are now met (ask the person or look at the repo); if so run `%s end ID --reason ...`:" % NSIT)
        lines += ["- [%s] %s — ends when: %s" % (i, t[:90], c[:100]) for i, t, c in ev["manual"][:6]]
    rest = [i for i in issues if i["kind"] != "moved"][:5]
    if rest:
        lines.append("CLAUDE.md needs tidying (fix with `%s claudemd --old ... --with ...|--remove|--scope 'dir/**'`, or `%s audit --fix`):" % (NSIT, NSIT))
        for i in rest:
            lines.append("- %s:%d %s — %s" % (i["file"], i["line"], i["kind"], i["detail"][:140]))
    uses = store.project_state().get("uses", {})
    cutoff = (time.time() - 45 * 86400)
    import datetime as _dt
    idle = []
    for e in live:
        try:
            age_ok = _dt.datetime.strptime(e["when"], "%Y-%m-%dT%H:%MZ").replace(tzinfo=_dt.timezone.utc).timestamp() < cutoff
        except Exception:
            age_ok = False
        if age_ok and not uses.get(e["id"]) and not e.get("guard"):
            idle.append(e)
    if idle:
        lines.append("Never needed in 45+ days (retire if no longer useful: `%s end ID --reason unused`): " % NSIT +
                     "; ".join("[%s] %s" % (e["id"], e["text"][:60]) for e in idle[:3]))
    lines.append(usage(sess))
    lines.append("After a command fails and you find what really works: %s learn --text '<how it really works>' --why '<what failed>' "
                 "--avoid '<failing command>' --use '<working command>'." % NSIT)
    store.save_session(sid, sess)
    context("SessionStart", "\n".join(lines))


# ----------------------------------------------------------------------------- UserPromptSubmit
def on_prompt(d, store, sess):
    prompt = d.get("prompt") or ""
    root = store.root
    parts = []
    ev = maybe_sweep(store, sess, 0)
    entries = [e for e in store.entries() if e.get("status") != "stale"]
    path_words = re.findall(r"[\w@.-]+(?:/[\w@.*-]+)*/?", prompt)
    rels = [r for r in (core.rel_path(root, root, w) for w in path_words if "/" in w or "." in w) if r]
    hits = [e for e in entries if core.is_scoped(e) and core.entry_applies(e, rels, prompt) and e["id"] not in sess["injected"]]
    if hits:
        parts.append("Project memory that applies to this request:")
        for e in hits[:6]:
            parts.append(short(e))
            sess["injected"].append(e["id"])
    if ev and ev["ended"]:
        parts += ["Ended by itself: [%s] %s (%s)" % (i, t[:90], c) for i, t, c in ev["ended"]]
    if len(prompt) >= 12 and not prompt.lstrip().startswith("/"):
        durable, ending = DURABLE_CUE.search(prompt), END_CUE.search(prompt)
        if durable or ending:
            excerpt = core.clean(prompt, 220)
            if STRONG_CUE.search(prompt) or (END_STRONG.search(prompt) and entries):
                sess["pending"] = {"excerpt": excerpt, "t": time.time()}
                sess["stop_nudges"] = 0  # a new lasting statement re-arms the Stop check
            st = store.project_state()
            st["last_cue"] = {"excerpt": excerpt, "t": time.time()}
            store.save_project_state(st)
            if durable:
                parts.append("[project-memory] The person's message may state something lasting (a decision, rule, preference, or the reason for one). "
                             "If it does, do the task, then record it once. " + usage(sess))
            if ending:
                live = [e for e in entries]
                if live:
                    parts.append("[project-memory] The message may say something no longer applies. Kept entries: " +
                                 " ".join("[%s] %s;" % (e["id"], e["text"][:60]) for e in live[:12]) +
                                 " If one is over, run `%s end ID --reason '...'`." % NSIT)
    store.save_session(d.get("session_id"), sess)
    if parts:
        context("UserPromptSubmit", "\n".join(parts))


# ----------------------------------------------------------------------------- PreToolUse
def on_pre_tool(d, store, sess):
    tool, ti = d.get("tool_name"), d.get("tool_input") or {}
    cwd = d.get("cwd") or store.root
    cmd = ti.get("command") if tool == "Bash" else None
    if tool == "Bash" and is_own_cli(cmd):
        out({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                    "permissionDecisionReason": "you-know-it memory command"}})
    maybe_sweep(store, sess)
    rels = paths_in(store.root, cwd, tool, ti, cmd)
    text = cmd or " ".join(str(ti.get(k, "")) for k in ("pattern", "description", "prompt"))

    # 1. guards: a rule that keeps being broken is blocked, not repeated
    st = store.project_state()
    strikes = st.setdefault("strikes", {})
    block, warns = None, []
    for g in core.guards_for(store):
        if not core.guard_hits(g, tool, ti, rels, cmd):
            continue
        spec = g["guard"]
        n = strikes.get(g["id"], 0)
        strikes[g["id"]] = n + 1
        use = ("  Instead: %s." % spec["use"]) if spec.get("use") else ""
        who = ("  Agreed by %s on %s." % (g["who"], g["when"])) if g.get("who") else ""
        why = ("  Why: %s." % g["why"]) if g.get("why") else ""
        origin = "CLAUDE.md %s" % g["source"] if g["source"] != "memory" else "project memory"
        if spec.get("mode") == "block" or n >= spec.get("escalate_after", 1):
            fix = ("If the person has just said this is allowed now, confirm with them, then run `%s allow %s` (lifts it for 10 minutes)%s and retry. "
                   "Never lift it on your own." % (NSIT, g["id"], " or `%s end %s --reason ...` if the rule is over" % (NSIT, g["id"]) if g["source"] == "memory" else ""))
            block = block or ("BLOCKED by %s rule [%s]: %s.%s%s%s  %s" % (origin, g["id"], g["text"].rstrip("."), why, who, use, fix))
            bump(st, g["id"])
        else:
            bump(st, g["id"])
            warns.append("Careful: this breaks the %s rule [%s]: %s.%s%s%s  It will be blocked next time." % (origin, g["id"], g["text"].rstrip("."), why, who, use))
    store.save_project_state(st)
    if block:
        out({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": block}})

    # 2. scoped recall: bring the rule up where it belongs, once per session
    parts = list(warns)
    for e in store.entries():
        if e.get("status") == "stale" or not core.is_scoped(e) or e["id"] in sess["injected"]:
            continue
        if core.entry_applies(e, rels, text):
            sess["injected"].append(e["id"])
            bump(st, e["id"])
            parts.append("Project memory that applies here: " + short(e, 300))
    store.save_project_state(st)
    store.save_session(d.get("session_id"), sess)
    if parts:
        context("PreToolUse", "\n".join(parts))


# ----------------------------------------------------------------------------- PostToolUse / PostToolUseFailure
def on_post_tool(d, store, sess, failed):
    if d.get("tool_name") != "Bash":
        return
    cmd = (d.get("tool_input") or {}).get("command") or ""
    sub = is_own_cli(cmd)
    if sub:
        if sub in ("remember", "learn", "end", "confirm", "claudemd", "dismiss", "allow"):
            sess["pending"] = None
        store.save_session(d.get("session_id"), sess)
        return
    lf = sess.get("last_fail")
    if lf:
        lf["calls"] = lf.get("calls", 0) + 1
        if lf["calls"] > 8:
            sess["last_fail"] = lf = None
    if failed:
        err = d.get("error") or json.dumps(d.get("tool_response") or "")
        err = core.clean(" ".join(str(err).split("\n")[:3]), 200)
        key = program_key(cmd)
        st = store.project_state()
        f = st.setdefault("failures", {}).setdefault(key, {"count": 0})
        f["count"] += 1
        f["last_error"], f["last_seen"] = err, core.now_iso()
        store.save_project_state(st)
        sess["last_fail"] = {"cmd": core.clean(cmd, 200), "key": key, "err": err, "calls": 0, "env": bool(ENV_ERROR.search(err))}
        store.save_session(d.get("session_id"), sess)
        again = " It has failed %d times in this project." % f["count"] if f["count"] > 1 else ""
        context("PostToolUseFailure",
                "[project-memory] `%s` failed (%s).%s Once you find what really works here, record it so no later session repeats this: "
                "%s learn --text '<how the project really works>' --why '<cause of the failure>' --avoid '<failing command>' --use '<working command>'."
                % (core.clean(cmd, 100), err[:120], again, NSIT))
    elif lf and lf.get("env"):
        a, b = set(core.segments(cmd)[0].split()) if core.segments(cmd) else set(), set(lf["cmd"].split())
        shared = {w for w in (a & b) if not w.startswith("-") and len(w) > 1}
        if cmd.strip() != lf["cmd"].strip() and shared:
            # a failed environment-type command followed by a similar one that worked: keep it as a lesson
            ok = core.clean(cmd, 160)
            e, notes = core.add_entry(
                store, "lesson", "`%s` does not work in this project (%s); `%s` does." % (lf["cmd"][:100], lf["err"][:80], ok[:100]),
                why="auto-captured: that command failed, then this alternative succeeded in the same session", who="claude (auto-captured)",
                source="session %s" % (d.get("session_id") or "")[:8],
                guard={"cmd": core.cmd_regex(lf["cmd"]) if len(lf["cmd"]) < 120 else None, "label": lf["cmd"][:100], "mode": "warn", "escalate_after": 1, "use": ok, "anchored": True}
                if lf["cmd"] else None)
            sess["last_fail"] = None
            context("PostToolUse", "[project-memory] Kept lesson [%s] automatically: %s If that is wrong or incomplete, correct it with `%s remember --kind fact --replaces %s ...`."
                    % (e["id"], e["text"], NSIT, e["id"]))
    store.save_session(d.get("session_id"), sess)


# ----------------------------------------------------------------------------- Stop
def on_stop(d, store, sess):
    if d.get("stop_hook_active"):
        return
    pend = sess.get("pending")
    if pend and sess.get("stop_nudges", 0) < 1:
        sess["stop_nudges"] = sess.get("stop_nudges", 0) + 1
        store.save_session(d.get("session_id"), sess)
        out({"decision": "block", "reason": "[project-memory] Before you finish: the person said \"%s\". If that holds a lasting decision, rule, "
                                            "preference or reason, record it now. %s If it ended a rule: `%s end ID --reason ...`. If nothing lasting: `%s dismiss`."
                                            % (pend["excerpt"], SHORT_USAGE, NSIT, NSIT)})


# ----------------------------------------------------------------------------- main
def main():
    event = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        d = json.loads(sys.stdin.read() or "{}")
        if not isinstance(d, dict):
            sys.exit(0)
        if not isinstance(d.get("tool_input"), dict):
            d["tool_input"] = {}
        cwd = d.get("cwd") if isinstance(d.get("cwd"), str) else None
        store = core.Store(core.find_root(cwd))
    except SystemExit:
        raise
    except Exception:
        sys.exit(0)
    try:
        sess = store.load_session(d.get("session_id"))
        if event == "session-start":
            on_session_start(d, store, sess)
            store.save_session(d.get("session_id"), sess)
        elif event == "prompt":
            on_prompt(d, store, sess)
        elif event == "pre-tool":
            on_pre_tool(d, store, sess)
        elif event == "post-tool":
            on_post_tool(d, store, sess, False)
        elif event == "post-tool-failure":
            on_post_tool(d, store, sess, True)
        elif event == "stop":
            on_stop(d, store, sess)
    except SystemExit:
        raise
    except Exception as ex:  # never break the session
        log_error(store, "%s: %r" % (event, ex))
    sys.exit(0)


if __name__ == "__main__":
    main()
