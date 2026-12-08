#!/usr/bin/env python3
"""nsit: the project-memory command. Run from inside the project.

  remember  keep a decision / rule / fact with who, when, why and where it applies
  learn     keep a lesson about how the project really works (after something failed)
  end       a rule no longer applies          confirm   a flagged rule is still true
  list      show what is kept                 audit     check CLAUDE.md for stale / duplicate / misplaced lines
  claudemd  replace or remove one CLAUDE.md line (instead of adding a contradicting one)
  allow     lift one guard for a few minutes, only after the person said so
  dismiss   the last thing the person said was not lasting
"""
import argparse
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import core  # noqa: E402


def split(v):
    return [x for x in re.split(r"[,\n]", v or "") if x.strip()]


def last_cue_source(store):
    st = store.project_state().get("last_cue") or {}
    if st and time.time() - st.get("t", 0) < 3600:
        return st.get("excerpt", "")
    return ""


def make_guard(a):
    if not (a.guard_cmd or a.guard_paths):
        return None
    g = {"mode": "block" if a.block else "warn", "escalate_after": 1}
    if a.guard_cmd:
        g["cmd"] = a.guard_cmd
        g["label"] = a.guard_cmd
        g["anchored"] = False
    if a.guard_paths:
        g["paths"] = split(a.guard_paths)
    if a.use:
        g["use"] = a.use
    return g


def cmd_remember(a, store, kind=None):
    kind = kind or a.kind
    guard = make_guard(a)
    if kind == "lesson" and getattr(a, "avoid", None) and not guard:
        guard = {"cmd": core.cmd_regex(a.avoid), "label": a.avoid, "mode": "block" if a.block else "warn", "escalate_after": 1}
        if a.use:
            guard["use"] = a.use
    e, notes = core.add_entry(
        store, kind, a.text, why=a.why, who=a.who, source=a.source or last_cue_source(store),
        paths=split(a.paths), tasks=split(a.tasks), until=a.until or [], guard=guard,
        replaces=split(a.replaces), claudemd=a.claudemd,
    )
    print("kept %s [%s]: %s" % (e["id"], e["kind"], e["text"]))
    print("  who: %s | when: %s | why: %s" % (e["who"], e["when"], e["why"] or "(none given: ask or add --why)"))
    sc = e["scope"]
    print("  applies to: %s | ends when: %s" % (", ".join(sc["paths"] + ["task:" + t for t in sc["tasks"]]) or "everywhere",
                                                  "; ".join(e["until"]) or "never (until you end it)"))
    if e.get("guard"):
        print("  guard: %s %s" % (e["guard"]["mode"], e["guard"].get("cmd") or e["guard"].get("paths")))
    for n in notes:
        print("  note: " + n)
    mark_done(store)


def mark_done(store):
    st = store.project_state()
    st.pop("last_cue", None)
    store.save_project_state(st)


def cmd_end(a, store):
    entries, archive = store.entries(), store.archive()
    e = next((x for x in entries if x["id"] == a.id), None)
    if not e:
        print("no active entry %s" % a.id)
        return 1
    store.retire(entries, archive, e, "ended", a.reason or "ended by request")
    store.save(entries, archive)
    print("ended %s: %s (%s)" % (a.id, e["text"], a.reason or "ended by request"))
    mark_done(store)


def cmd_confirm(a, store):
    entries, archive = store.entries(), store.archive()
    e = next((x for x in entries if x["id"] == a.id), None)
    if not e:
        print("no entry %s" % a.id)
        return 1
    e["status"] = "active"
    e.pop("stale_reason", None)
    e["anchors"] = [x for x in e.get("anchors", []) if core.anchor_ok(store.root, x)]
    e["history"].append({"when": core.now_iso(), "change": "confirmed still true"})
    store.save(entries, archive)
    print("confirmed %s" % a.id)
    mark_done(store)


def cmd_list(a, store):
    entries = store.entries()
    if not entries:
        print("nothing kept yet")
    for e in entries:
        print(("STALE " if e.get("status") == "stale" else "") + core.describe(e))
    if a.ended:
        for e in store.archive()[-10:]:
            print("ENDED [%s] %s — %s" % (e["id"], e["text"][:90], e.get("ended_reason", "")))


def cmd_sweep(a, store):
    ev = core.sweep(store)
    for k, v in ev.items():
        for item in v:
            print(k, *item)
    if not any(ev.values()):
        print("nothing changed")


def cmd_audit(a, store):
    issues = core.audit(store.root)
    if a.fix:
        for m in core.apply_git_moves(store.root, issues):
            print(m)
        for it in sorted((i for i in issues if i["kind"] == "duplicate"), key=lambda i: (i["file"], -i["line"])):
            print(core.remove_line(store.root, it["file"], it["line"]))  # the later copy, bottom-up so numbers stay valid
        issues = core.audit(store.root)
    if not issues:
        print("instruction files look clean")
    for it in issues:
        print("%s %s:%d  %s" % (it["kind"].upper(), it["file"], it["line"], it["detail"]))


def cmd_claudemd(a, store):
    if a.scope:
        print(core.claudemd_move_to_scope(store, a.old, split(a.scope)))
    elif a.remove:
        print(core.claudemd_edit(store.root, a.old, remove=True))
    elif a.with_:
        print(core.claudemd_edit(store.root, a.old, a.with_))
    else:
        print("give --with 'new line' or --remove")
        return 1
    mark_done(store)


def cmd_allow(a, store):
    st = store.project_state()
    st.setdefault("allow", {})[a.id] = time.time() + 60 * a.minutes
    store.save_project_state(st)
    print("guard %s is lifted for %d minutes (the person authorised it); it applies again afterwards" % (a.id, a.minutes))


def cmd_dismiss(a, store):
    mark_done(store)
    print("ok, nothing to keep")


def main():
    p = argparse.ArgumentParser(prog="nsit", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = p.add_subparsers(dest="cmd", required=True)

    def entry_args(s):
        s.add_argument("--text", required=True, help="the decision/rule in one short sentence")
        s.add_argument("--why", default="", help="the reason behind it")
        s.add_argument("--who", help="who said it (default: git user)")
        s.add_argument("--source", default="", help="where it came from (default: the person's last message)")
        s.add_argument("--paths", help="comma-separated folders/globs it applies to, e.g. 'billing/**,docs/'")
        s.add_argument("--tasks", help="comma-separated task keywords it applies to, e.g. 'release,migration'")
        s.add_argument("--until", action="append", help="ends when: tag:v1 | release | merged:branch | pr:123 | commit:sha | "
                                                        "file:path | nofile:path | date:YYYY-MM-DD | grep:regex@path | manual:text")
        s.add_argument("--guard-cmd", help="regex of shell commands this rule forbids")
        s.add_argument("--guard-paths", help="comma-separated paths this rule forbids editing")
        s.add_argument("--use", help="what to do instead (shown when the guard fires)")
        s.add_argument("--block", action="store_true", help="block on the first attempt (default: warn once, then block)")
        s.add_argument("--replaces", help="ids this entry replaces (comma-separated)")
        s.add_argument("--claudemd", action="store_true", help="also write one line into CLAUDE.md (permanent, project-wide conventions only)")

    r = sp.add_parser("remember")
    r.add_argument("--kind", choices=["decision", "rule", "fact", "lesson"], default="decision")
    entry_args(r)
    r.set_defaults(fn=cmd_remember)
    l = sp.add_parser("learn")
    entry_args(l)
    l.add_argument("--avoid", help="the failing command to steer away from")
    l.set_defaults(fn=lambda a, s: cmd_remember(a, s, "lesson"))
    e = sp.add_parser("end")
    e.add_argument("id")
    e.add_argument("--reason", default="")
    e.set_defaults(fn=cmd_end)
    c = sp.add_parser("confirm")
    c.add_argument("id")
    c.set_defaults(fn=cmd_confirm)
    ls = sp.add_parser("list")
    ls.add_argument("--ended", action="store_true")
    ls.set_defaults(fn=cmd_list)
    sp.add_parser("sweep").set_defaults(fn=cmd_sweep)
    au = sp.add_parser("audit")
    au.add_argument("--fix", action="store_true", help="apply git-recorded renames and drop exact duplicate lines")
    au.set_defaults(fn=cmd_audit)
    cm = sp.add_parser("claudemd")
    cm.add_argument("--old", required=True, help="text (or part) of the line to change")
    cm.add_argument("--with", dest="with_", help="the new line")
    cm.add_argument("--remove", action="store_true")
    cm.add_argument("--scope", help="move the line out of CLAUDE.md into a rule scoped to these paths")
    cm.set_defaults(fn=cmd_claudemd)
    al = sp.add_parser("allow")
    al.add_argument("id", help="guard id from a BLOCKED message")
    al.add_argument("--minutes", type=int, default=10)
    al.set_defaults(fn=cmd_allow)
    sp.add_parser("dismiss").set_defaults(fn=cmd_dismiss)

    a = p.parse_args()
    store = core.Store(core.find_root(os.getcwd()))
    try:
        sys.exit(a.fn(a, store) or 0)
    except ValueError as ex:
        print("error: %s" % ex)
        sys.exit(1)


if __name__ == "__main__":
    main()
