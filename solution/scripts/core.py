"""you-know-it: core library. Python 3 standard library only, no network calls.

Storage (all inside the project, nothing outside it):
  .claude/project-memory/memory.json    active + stale entries (canonical)
  .claude/project-memory/archive.json   ended / superseded entries, with the reason
  .claude/project-memory/MEMORY.md      human-readable view of memory.json (regenerated on every write)
  .claude/project-memory/state/         local counters and per-session state (git-ignored)
"""
import datetime
import fnmatch
import hashlib
import json
import os
import re
import shlex
import subprocess
import tempfile
import time

STORE_REL = os.path.join(".claude", "project-memory")
STOPWORDS = set(
    "the a an and or to of in on for with is are be use using do not dont never always it this that we you our "
    "as at by from if then when so can will should must any all your their them its into than also".split()
)


# ----------------------------------------------------------------------------- basics
def sh(args, cwd, timeout=6):
    try:
        r = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout.strip()
    except Exception:
        return 1, ""


def find_root(cwd=None):
    d = os.environ.get("CLAUDE_PROJECT_DIR") or cwd or os.getcwd()
    rc, out = sh(["git", "rev-parse", "--show-toplevel"], d)
    return os.path.realpath(out if rc == 0 and out else d)


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def today_str():
    return datetime.date.today().isoformat()


def git_user(root):
    rc, out = sh(["git", "var", "GIT_AUTHOR_IDENT"], root)  # honours env, config and defaults
    m = re.match(r"^(.*?)\s*<", out or "")
    if rc == 0 and m and m.group(1).strip():
        return m.group(1).strip()
    rc, out = sh(["git", "config", "user.name"], root)
    if rc == 0 and out:
        return out
    return os.environ.get("GIT_AUTHOR_NAME") or os.environ.get("USER") or "the person"


def read_json(p, default):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def write_json(p, data):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p), prefix=".tmp-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, p)


def read_text(p):
    try:
        with open(p, encoding="utf-8") as f:
            return f.read()
    except Exception:
        return ""


# ----------------------------------------------------------------------------- secrets
SECRET_PATTERNS = [
    r"sk-(?:ant-)?[A-Za-z0-9_-]{16,}",
    r"(?:ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{20,}",
    r"github_pat_[A-Za-z0-9_]{20,}",
    r"npm_[A-Za-z0-9]{20,}",
    r"AKIA[0-9A-Z]{16}",
    r"xox[abprs]-[A-Za-z0-9-]{10,}",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)",
    r"[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@\S+",
    r"[Bb]earer\s+[A-Za-z0-9._~+/=-]{16,}",
    r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}",
]
KV_SECRET = re.compile(
    r"(?i)\b([A-Z0-9_]*(?:SECRET|TOKEN|PASSWORD|PASSWD|API_?KEY|PRIVATE_?KEY|ACCESS_?KEY|CREDENTIAL)[A-Z0-9_]*)"
    r"\s*[=:]\s*(['\"]?)([^\s'\"]{4,})\2"
)
LONG_TOKEN = re.compile(r"\b[A-Za-z0-9+/_-]{32,}\b")


def redact(text):
    """Return (clean_text, changed). Secrets never reach disk."""
    if not text:
        return text, False
    out = text
    for p in SECRET_PATTERNS:
        out = re.sub(p, "[redacted]", out)

    def kv(m):
        key, quote, val = m.group(1), m.group(2), m.group(3)
        # env-style names (API_TOKEN) or values that look like secrets; plain prose ("token: refresh daily") is left alone
        if key == key.upper() or quote or re.search(r"\d", val) or re.search(r"[_\-/+=@#$%^&*!]", val):
            return key + "=[redacted]"
        return m.group(0)

    out = KV_SECRET.sub(kv, out)

    def long_tok(m):
        t = m.group(0)
        if "/" in t or re.fullmatch(r"[0-9a-fA-F]{32,64}", t):  # paths and git SHAs / checksums
            return t
        up, lo, dg = (len(re.findall(r, t)) for r in (r"[A-Z]", r"[a-z]", r"\d"))
        if (up >= 4 and lo >= 4 and dg >= 4) or (dg >= 8 and up + lo >= 8):  # camelCase identifiers have few digits
            return "[redacted]"
        return t

    out = LONG_TOKEN.sub(long_tok, out)
    return out, out != text


def clean(text, limit=320):
    t, _ = redact(re.sub(r"\s+", " ", (text or "")).strip())
    return t if len(t) <= limit else t[: limit - 1].rstrip() + "…"


# ----------------------------------------------------------------------------- text similarity
def toks(text):
    return {w for w in re.findall(r"[a-z0-9][a-z0-9_.:/-]{2,}", (text or "").lower()) if w not in STOPWORDS}


def sim(a, b):
    ta, tb = toks(a), toks(b)
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    j = inter / float(len(ta | tb))
    # containment ("A is a subset of B") only counts when the smaller text has enough words to mean something
    return max(j, 0.9 * inter / float(min(len(ta), len(tb)))) if min(len(ta), len(tb)) >= 4 else j


def jac(a, b):
    ta, tb = toks(a), toks(b)
    return len(ta & tb) / float(len(ta | tb)) if ta and tb else 0.0


def backticks(text):
    return [t.strip() for t in re.findall(r"`([^`\n]+)`", text or "")]


# ----------------------------------------------------------------------------- paths & globs
def glob_to_regex(pat):
    pat = pat.strip().lstrip("./")
    if pat.endswith("/"):
        pat += "**"
    i, out = 0, ""
    while i < len(pat):
        c = pat[i]
        if pat[i:i + 3] == "**/":
            out += "(?:.*/)?"
            i += 3
            continue
        if pat[i:i + 2] == "**":
            out += ".*"
            i += 2
            continue
        out += "[^/]*" if c == "*" else "[^/]" if c == "?" else re.escape(c)
        i += 1
    return re.compile("^" + out + "$")


def path_match(pattern, rel):
    pattern = (pattern or "").strip().lstrip("./")
    rel = (rel or "").lstrip("./")
    if not pattern or not rel:
        return False
    if not any(ch in pattern for ch in "*?"):
        p = pattern.rstrip("/")
        return rel == p or rel.startswith(p + "/")
    if glob_to_regex(pattern).match(rel):
        return True
    if pattern.rstrip("/").endswith("**") and rel == glob_base(pattern):
        return True  # the directory itself, e.g. Glob/Grep on `billing` for `billing/**`
    return "/" not in pattern and bool(glob_to_regex(pattern).match(os.path.basename(rel)))


def glob_base(pattern):
    parts = []
    for seg in pattern.strip().lstrip("./").split("/"):
        if any(ch in seg for ch in "*?"):
            break
        parts.append(seg)
    return "/".join(p for p in parts if p)


def rel_path(root, cwd, p):
    if not p or not isinstance(p, str):
        return None
    p = os.path.expanduser(p)
    ap = p if os.path.isabs(p) else os.path.join(cwd or root, p)
    ap, rr = os.path.realpath(ap), os.path.realpath(root)
    if ap == rr or ap.startswith(rr + os.sep):
        return os.path.relpath(ap, rr)
    return None


# ----------------------------------------------------------------------------- store
class Store:
    def __init__(self, root):
        self.root = root
        self.dir = os.path.join(root, STORE_REL)
        self.f_mem = os.path.join(self.dir, "memory.json")
        self.f_arc = os.path.join(self.dir, "archive.json")
        self.f_md = os.path.join(self.dir, "MEMORY.md")
        self.state_dir = os.path.join(self.dir, "state")

    # entries ---------------------------------------------------------------
    def entries(self):
        return read_json(self.f_mem, {"entries": []}).get("entries", [])

    def archive(self):
        return read_json(self.f_arc, {"entries": []}).get("entries", [])

    def save(self, entries, archive=None):
        write_json(self.f_mem, {"version": 1, "entries": entries})
        if archive is not None:
            write_json(self.f_arc, {"version": 1, "entries": archive[-200:]})
        gi = os.path.join(self.dir, ".gitignore")
        if not os.path.exists(gi):
            with open(gi, "w") as f:
                f.write("state/\n")
        with open(self.f_md, "w", encoding="utf-8") as f:
            f.write(render_md(entries, archive if archive is not None else self.archive()))

    def retire(self, entries, archive, entry, status, reason, by=None):
        entry["status"] = status
        entry["ended"] = now_iso()
        entry["ended_reason"] = reason
        if by:
            entry["superseded_by"] = by
        archive.append(entry)
        entries[:] = [e for e in entries if e["id"] != entry["id"]]

    # state ----------------------------------------------------------------
    def project_state(self):
        return read_json(os.path.join(self.state_dir, "project.json"), {"strikes": {}, "failures": {}})

    def save_project_state(self, st):
        write_json(os.path.join(self.state_dir, "project.json"), st)

    def session(self, sid):
        name = re.sub(r"[^A-Za-z0-9_-]", "", sid or "nosession")[:60] or "nosession"
        return os.path.join(self.state_dir, "session-%s.json" % name)

    def load_session(self, sid):
        return read_json(self.session(sid), {"injected": [], "pending": None, "stop_nudges": 0, "last_fail": None,
                                             "last_sweep": 0})

    def save_session(self, sid, st):
        write_json(self.session(sid), st)


def new_id(kind, text):
    h = hashlib.sha1((text + now_iso() + os.urandom(4).hex()).encode()).hexdigest()[:4]
    return "%s-%s" % ({"decision": "d", "rule": "r", "lesson": "l", "fact": "f"}.get(kind, "r"), h)


# ----------------------------------------------------------------------------- git helpers
def git_tags(root):
    rc, out = sh(["git", "tag", "--list"], root)
    return set(out.split()) if rc == 0 and out else set()


def git_head(root):
    rc, out = sh(["git", "rev-parse", "HEAD"], root)
    return out if rc == 0 else ""


def git_renames(root, limit=300):
    """Map old path -> newest path from git rename history."""
    m = {}
    rc, cur = sh(["git", "diff", "--name-status", "-M", "HEAD"], root, 8)  # staged / uncommitted renames first
    for line in (cur.splitlines() if rc == 0 else []):
        parts = line.split("\t")
        if len(parts) == 3 and parts[0].startswith("R"):
            m[parts[1]] = parts[2]
    rc, out = sh(["git", "log", "-M", "--name-status", "--diff-filter=R", "--format=", "-n", str(limit)], root, 10)
    if rc != 0:
        return m
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[0].startswith("R"):
            m.setdefault(parts[1], parts[2])  # log is newest-first
    return m


def moved_path(root, old, renames):
    old = old.rstrip("/")
    if old in renames and os.path.exists(os.path.join(root, renames[old])):
        return renames[old]
    for o, n in renames.items():  # directory rename: infer from a file inside it
        if o.startswith(old + "/"):
            suffix = o[len(old):]
            if n.endswith(suffix):
                cand = n[: -len(suffix)]
                if cand and os.path.exists(os.path.join(root, cand)):
                    return cand
    return None


# ----------------------------------------------------------------------------- expiry conditions
TEMPORAL_CUE = re.compile(
    r"\b(until|till|after (?:the )?(?:\w+ )?(?:release|merge|launch|ship|migration|redesign|deploy|freeze|sprint)|"
    r"once (?:\S+ ){0,6}(?:ships?|shipped|merged|released|lands?|landed|done|finished|complete)|"
    r"before (?:the )?(?:release|launch|freeze)|for now|temporar(?:y|ily)|this sprint|until further notice)\b",
    re.I,
)


def eval_cond(root, cond, entry):
    """True = met, False = not yet, None = cannot be checked by code (a person/Claude must judge)."""
    kind, _, arg = cond.partition(":")
    kind, arg = kind.strip().lower(), arg.strip()
    base = entry.get("baseline", {})
    try:
        if kind == "tag":
            return any(fnmatch.fnmatch(t, arg) for t in git_tags(root))
        if kind == "release":
            return bool(git_tags(root) - set(base.get("tags", [])))
        if kind == "merged":
            cur = sh(["git", "rev-parse", "--abbrev-ref", "HEAD"], root)[1]
            if cur == arg:
                return False  # still working on that very branch
            for ref in (arg, "origin/" + arg):
                rc, tip = sh(["git", "rev-parse", "--verify", "--quiet", ref], root)
                if rc != 0 or not tip:
                    continue
                if sh(["git", "merge-base", "--is-ancestor", tip, "HEAD"], root)[0] != 0:
                    continue
                bh, bt = base.get("head"), base.get("refs", {}).get(arg)
                if bh and sh(["git", "merge-base", "--is-ancestor", tip, bh], root)[0] == 0 and (bt is None or bt == tip):
                    continue  # already in HEAD when the rule was made (e.g. a branch just cut from it): nothing merged yet
                return True  # works for fast-forward and merge-commit merges alike
            # branch deleted after merging: look for a merge commit made since the rule existed
            rng = (base["head"] + "..HEAD") if base.get("head") else "HEAD"
            rc, out = sh(["git", "log", "--merges", "-n", "1", "-i", "-F", "--grep", arg, "--format=%h", rng], root)
            return bool(out)
        if kind == "pr":
            n = re.sub(r"\D", "", arg)
            rc, out = sh(["git", "log", "-n", "1", "-E", "--grep", r"(Merge pull request #%s([^0-9]|$))|\(#%s\)" % (n, n), "--format=%h"], root)
            return bool(out)
        if kind == "commit":
            return sh(["git", "merge-base", "--is-ancestor", arg, "HEAD"], root)[0] == 0
        if kind == "file":
            return os.path.exists(os.path.join(root, arg))
        if kind in ("nofile", "removed", "gone"):
            return not os.path.exists(os.path.join(root, arg))
        if kind == "date":
            return today_str() >= arg[:10]
        if kind == "grep":
            pat, _, path = arg.partition("@")
            return bool(re.search(pat, read_text(os.path.join(root, path))))
        if kind == "nogrep":
            pat, _, path = arg.partition("@")
            return not re.search(pat, read_text(os.path.join(root, path)))
    except Exception:
        return None
    return None


# ----------------------------------------------------------------------------- anchors (what a rule's truth depends on)
BUILTIN_NPM = {"install", "i", "ci", "test", "t", "start", "stop", "restart", "publish", "init", "run", "pack", "version"}


def pkg_scripts(root):
    p = os.path.join(root, "package.json")
    if not os.path.exists(p):
        return None
    return set((read_json(p, {}).get("scripts") or {}).keys())


def make_targets(root):
    t = read_text(os.path.join(root, "Makefile"))
    if not t:
        return None
    return set(re.findall(r"^([A-Za-z0-9_.-]+)\s*:(?!=)", t, re.M))


def looks_like_path(t):
    if not t or " " in t or t.startswith(("http", "-", "~", "$", "<")) or re.search(r"[*?<>${}|]", t):
        return False
    return "/" in t or bool(re.search(r"\.(py|js|ts|tsx|jsx|json|md|yml|yaml|toml|sh|rb|go|rs|java|sql|css|html|cfg|ini|txt)$", t))


def anchors_from_text(root, text):
    out = []
    for t in backticks(text):
        m = re.match(r"^(?:npm|pnpm|yarn|bun)(?:\s+run)?\s+([\w:.-]+)$", t)
        if m and m.group(1) not in BUILTIN_NPM:
            s = pkg_scripts(root)
            if s is not None and m.group(1) in s:
                out.append({"type": "script", "value": m.group(1)})
            continue
        m = re.match(r"^make\s+([\w.-]+)$", t)
        if m:
            mt = make_targets(root)
            if mt is not None and m.group(1) in mt:
                out.append({"type": "make", "value": m.group(1)})
            continue
        if looks_like_path(t) and os.path.exists(os.path.join(root, t.rstrip("/"))):
            out.append({"type": "path", "value": t.rstrip("/")})
    seen, uniq = set(), []
    for a in out:
        k = (a["type"], a["value"])
        if k not in seen:
            seen.add(k)
            uniq.append(a)
    return uniq


def anchor_ok(root, a):
    if a["type"] == "path":
        return os.path.exists(os.path.join(root, a["value"]))
    if a["type"] == "script":
        s = pkg_scripts(root)
        return True if s is None else a["value"] in s
    if a["type"] == "make":
        mt = make_targets(root)
        return True if mt is None else a["value"] in mt
    return True


def anchor_label(a):
    return {"path": "`%s`", "script": "script `%s`", "make": "make target `%s`"}.get(a["type"], "%s") % a["value"]


# ----------------------------------------------------------------------------- sweep: expiry + staleness
def sweep(store):
    """End rules whose condition is met; flag/repair rules whose anchors moved. Returns an events dict."""
    root = store.root
    entries, archive = store.entries(), store.archive()
    ev = {"ended": [], "stale": [], "moved": [], "revived": [], "manual": []}
    if not entries:
        return ev
    renames = None
    changed = False
    for e in list(entries):
        # 1. expiry
        unknown = []
        for cond in e.get("until", []):
            if cond.lower().startswith("manual:"):
                continue
            res = eval_cond(root, cond, e)
            if res is True:
                store.retire(entries, archive, e, "ended", "condition met: " + cond)
                ev["ended"].append((e["id"], e["text"], cond))
                changed = True
                break
            if res is None:
                unknown.append(cond)
        else:
            # 2. staleness of anchors (paths, scripts) and scope folders
            anchors = list(e.get("anchors", []))
            for p in e.get("scope", {}).get("paths", []):
                b = glob_base(p)
                if b and e.get("scope_existed", {}).get(p):
                    anchors.append({"type": "path", "value": b})
            broken = [a for a in anchors if not anchor_ok(root, a)]
            if broken:
                if renames is None:
                    renames = git_renames(root)
                fixed = []
                for a in broken:
                    if a["type"] == "path":
                        new = moved_path(root, a["value"], renames)
                        if new:
                            apply_path_move(e, a["value"], new)
                            fixed.append((a["value"], new))
                if fixed:
                    for old, new in fixed:
                        e.setdefault("history", []).append({"when": now_iso(), "change": "path moved %s -> %s (git rename)" % (old, new)})
                        ev["moved"].append((e["id"], old, new))
                    changed = True
                    broken = [a for a in e.get("anchors", []) if not anchor_ok(root, a)]
            if broken:
                if e.get("status") != "stale":
                    e["status"] = "stale"
                    e["stale_reason"] = "no longer true: %s is gone" % anchor_label(broken[0])
                    e["flagged"] = now_iso()
                    changed = True
                ev["stale"].append((e["id"], e["text"], e["stale_reason"]))
            elif e.get("status") == "stale":
                e["status"] = "active"
                e.pop("stale_reason", None)
                ev["revived"].append((e["id"], e["text"]))
                changed = True
        if e in entries and e.get("status") != "stale":
            for cond in e.get("until", []):
                if cond.lower().startswith("manual:"):
                    ev["manual"].append((e["id"], e["text"], cond[7:].strip()))
            for cond in unknown:
                ev["manual"].append((e["id"], e["text"], cond))
    if changed:
        store.save(entries, archive)
    return ev


def apply_path_move(e, old, new):
    def sub(s):
        return re.sub(r"(?<![\w./-])" + re.escape(old) + r"(?![\w-])", new, s)

    e["text"] = sub(e["text"])
    e["why"] = sub(e.get("why", ""))
    e["scope"]["paths"] = [sub(p) if glob_base(p).startswith(old) else p for p in e["scope"]["paths"]]
    for a in e.get("anchors", []):
        if a["type"] == "path" and a["value"] == old:
            a["value"] = new
    sc = e.get("scope_existed", {})
    e["scope_existed"] = {sub(k): v for k, v in sc.items()}


# ----------------------------------------------------------------------------- adding entries
CHANGE_PATTERNS = [
    re.compile(r"\b(?:use|run|switch(?:ed)? to|migrat(?:e|ed) to|now)\s+`?(?P<new>[^`,.;]+?)`?\s+(?:instead of|rather than|not|over|and not)\s+`?(?P<old>[^`,.;]+?)`?(?=[,.;)]|$|\s(?:because|since|as|for|from))", re.I),
    re.compile(r"\b(?:from)\s+`(?P<old>[^`]+)`\s+to\s+`(?P<new>[^`]+)`", re.I),
    re.compile(r"`(?P<old>[^`]+)`\s*(?:→|->|=>)\s*`(?P<new>[^`]+)`"),
    re.compile(r"\b(?:no longer|stop|don'?t|do not|never)\s+(?:use|using|run|running)\s+`?(?P<old>[^`,.;]+?)`?(?=[,.;)]|$|\s(?:because|since|as|for))(?P<new>)", re.I),
]


def change_terms(text):
    out = []
    for rx in CHANGE_PATTERNS:
        for m in rx.finditer(text or ""):
            old = m.group("old").strip().lower()
            new = (m.group("new") or "").strip()
            if len(old) >= 3 and old != new.lower():
                out.append((old, new or None))
    return out


KNOWN_CONDS = {"tag", "release", "merged", "pr", "commit", "file", "nofile", "removed", "gone", "date", "grep", "nogrep", "manual"}


def norm_scope(root, p):
    p = p.strip()
    if os.path.isabs(p):
        r = rel_path(root, root, p)
        if r and r != ".":
            p = r + ("/" if p.endswith("/") else "")
    while p.startswith("./"):
        p = p[2:]
    return p


def guard_label(e):
    g = e.get("guard") or {}
    return g.get("label") or g.get("cmd") or ",".join(g.get("paths", []))


def same_subject(a, b):
    """Two entries about different commands/files must never overwrite each other."""
    ga, gb = guard_label(a), guard_label(b)
    if ga and gb and ga != gb:
        return False
    ca, cb = set(backticks(a["text"])), set(backticks(b["text"]))
    return not (ca and cb and not (ca & cb))


def same_scope(a, b):
    return sorted(a["scope"]["paths"]) == sorted(b["scope"]["paths"]) and sorted(a["scope"]["tasks"]) == sorted(b["scope"]["tasks"])


def add_entry(store, kind, text, why="", who=None, source="", paths=None, tasks=None, until=None, guard=None,
              replaces=None, claudemd=False):
    """Create or update an entry. Replaces instead of piling up contradictions. Returns (entry, notes)."""
    root = store.root
    notes = []
    raw = (text or "") + (why or "") + (source or "")
    text, why, source = clean(text, 300), clean(why, 300), clean(source, 240)
    if redact(raw)[1]:
        notes.append("secret-looking text was redacted before saving; never store secrets")
    if not text:
        raise ValueError("--text is required")
    who = clean(who or git_user(root), 80)
    paths = [norm_scope(root, p) for p in (paths or []) if p.strip()]
    tasks = [t.strip().lower() for t in (tasks or []) if t.strip()]
    raw_until, until, fixed = list(until or []), [], []
    for u in raw_until:
        u = clean(u, 160)
        if not u:
            continue
        k = u.partition(":")[0].strip().lower()
        if k in KNOWN_CONDS and (":" in u or k == "release"):
            until.append(u)
        else:
            until.append("manual:" + u)
            fixed.append(u)
    if fixed:
        notes.append("--until '%s' is not a checkable condition, so it was kept as a manual check. Use tag:v1 | release | merged:branch | pr:123 | "
                     "commit:sha | file:path | nofile:path | date:YYYY-MM-DD | grep:regex@path" % "; ".join(fixed))
    if not until and (TEMPORAL_CUE.search(text) or TEMPORAL_CUE.search(why)):
        m = TEMPORAL_CUE.search(text) or TEMPORAL_CUE.search(why)
        phrase = (text if TEMPORAL_CUE.search(text) else why)[m.start():][:100]
        until = ["manual:" + phrase.strip()]
        notes.append("wording sounds temporary: it will end when '%s' is true. Pass --until with a checkable condition "
                     "(tag:v1.2, merged:branch, pr:123, release, date:YYYY-MM-DD, file:path, nofile:path) to make it end by itself" % phrase.strip())
    entries, archive = store.entries(), store.archive()
    scope_existed = {p: os.path.exists(os.path.join(root, glob_base(p))) for p in paths if glob_base(p)}
    scope_existed = {p: v for p, v in scope_existed.items() if v}
    new = {
        "id": new_id(kind, text), "kind": kind, "text": text, "why": why, "who": who, "when": now_iso(),
        "source": source, "scope": {"paths": paths, "tasks": tasks}, "scope_existed": scope_existed,
        "until": until, "guard": guard, "anchors": anchors_from_text(root, text + " " + why),
        "status": "active", "history": [],
        "baseline": {"tags": sorted(git_tags(root)), "head": git_head(root), "refs": {}},
    }
    for u in until:
        if u.lower().startswith("merged:"):
            b = u[7:].strip()
            rc, tip = sh(["git", "rev-parse", "--verify", "--quiet", b], root)
            if rc == 0 and tip:
                new["baseline"]["refs"][b] = tip
    ids_by = {e["id"]: e for e in entries}
    superseded = []
    for rid in replaces or []:
        if rid in ids_by:
            superseded.append((ids_by[rid], "replaced explicitly"))
        else:
            notes.append("--replaces %s: no such active entry" % rid)
    cterms = change_terms(text)
    for e in entries:
        if any(e is s for s, _ in superseded):
            continue
        s = sim(text, e["text"])
        hit = [o for o, _n in cterms if re.search(r"(?<![\w-])" + re.escape(o) + r"(?![\w-])", e["text"].lower())
               and (re.search(r"[^a-z]", o) or jac(text, e["text"]) >= 0.34)]  # a bare prose word alone is not enough
        if s >= 0.55 and same_scope(new, e) and same_subject(new, e):
            # same subject, same place: update in place, keep a history of the old wording
            e["history"].append({"when": now_iso(), "change": "reworded", "was": e["text"], "was_why": e.get("why", "")})
            e["history"] = e["history"][-5:]
            for k, v in (("text", text), ("why", why), ("source", source)):
                if v:
                    e[k] = v
            e["who"], e["when"] = who, now_iso()
            if until:
                e["until"] = until
            if guard:
                e["guard"] = guard
            e["anchors"] = new["anchors"] or e.get("anchors", [])
            e["status"] = "active"
            e.pop("stale_reason", None)
            store.save(entries, archive)
            notes.append("updated existing %s instead of adding a duplicate" % e["id"])
            return e, notes
        if hit:
            superseded.append((e, "changed: no longer " + hit[0]))
        elif s >= 0.3:
            notes.append("RELATED %s: \"%s\". If the new entry contradicts or replaces it, run: end %s --reason 'superseded' "
                         "(or re-add with --replaces %s)" % (e["id"], e["text"][:100], e["id"], e["id"]))
    for e, why_ in superseded:
        store.retire(entries, archive, e, "superseded", why_, by=new["id"])
        new.setdefault("supersedes", []).append(e["id"])
        notes.append("replaced %s (%s)" % (e["id"], why_))
    entries.append(new)
    store.save(entries, archive)
    notes.extend(sync_claudemd(root, new, cterms, claudemd))
    return new, notes


# ----------------------------------------------------------------------------- CLAUDE.md hygiene
def claudemd_files(root):
    out = []
    rc, o = sh(["git", "ls-files", "-co", "--exclude-standard", "-z", "--", "CLAUDE.md", "*/CLAUDE.md"], root, 8)
    if rc == 0:
        out = [os.path.join(root, f) for f in o.split("\0") if f and os.path.basename(f) == "CLAUDE.md" and not f.startswith(".worklog")]
    else:
        for dp, dns, fns in os.walk(root):
            dns[:] = [d for d in dns if d not in (".git", "node_modules", ".venv", "venv", "dist", "build", "__pycache__", ".worklog")]
            if "CLAUDE.md" in fns:
                out.append(os.path.join(dp, "CLAUDE.md"))
            if dp.count(os.sep) - root.count(os.sep) > 4:
                dns[:] = []
    rules = os.path.join(root, ".claude", "rules")
    if os.path.isdir(rules):
        for f in sorted(os.listdir(rules)):
            if f.endswith(".md"):
                out.append(os.path.join(rules, f))
    return sorted(set(out))


def sync_claudemd(root, entry, cterms, force_line):
    """Edit CLAUDE.md when the new entry changes a command/name, and optionally add the line itself."""
    notes = []
    files = claudemd_files(root)
    for path in files:
        lines = read_text(path).split("\n")
        edited = False
        for i, line in enumerate(lines):
            for old, new in cterms:
                rx = re.compile(r"(?<![\w-])" + re.escape(old) + r"(?![\w-])", re.I)
                if not rx.search(line):
                    continue
                if new and new.lower() in line.lower():
                    continue  # already says the new thing
                if new:
                    hit = []

                    def rep(m, rx=rx, new=new, hit=hit):
                        if rx.search(m.group(1)):
                            hit.append(1)
                            return "`" + rx.sub(new.replace("\\", "\\\\"), m.group(1)) + "`"
                        return m.group(0)

                    newline = re.sub(r"`([^`\n]+)`", rep, line)
                    if hit:
                        lines[i] = newline
                        edited = True
                        notes.append("CLAUDE.md updated (%s:%d): `%s` -> `%s`" % (os.path.relpath(path, root), i + 1, old, new))
                        continue
                notes.append("CLAUDE.md may CONFLICT (%s:%d): \"%s\" — if it is outdated: claudemd --old '%s' --with '<new line>' (or --remove)"
                             % (os.path.relpath(path, root), i + 1, line.strip()[:110], line.strip()[:40]))
        if edited:
            with open(path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines))
    if force_line:
        notes.append(add_claudemd_line(root, entry))
    else:
        for path in files:
            for i, line in enumerate(read_text(path).split("\n")):
                if line.strip().startswith(("-", "*", "1", "2", "3")) and sim(entry["text"], line) >= 0.5:
                    notes.append("CLAUDE.md has a similar line (%s:%d): \"%s\" — if it is outdated or duplicated, fix it with: "
                                 "claudemd --old '%s' --with '<new line>'" % (os.path.relpath(path, root), i + 1, line.strip()[:110], line.strip()[:40]))
                    break
    return notes


def claudemd_line_for(entry):
    meta = []
    if entry.get("why"):
        meta.append("why: " + entry["why"])
    meta.append("%s, %s" % (entry.get("who") or "?", entry["when"][:10]))
    return "- %s (%s)" % (entry["text"].rstrip("."), "; ".join(meta))


def add_claudemd_line(root, entry):
    path = os.path.join(root, "CLAUDE.md")
    text = read_text(path)
    lines = text.split("\n") if text else ["# Project notes", ""]
    new_line = claudemd_line_for(entry)
    for i, line in enumerate(lines):
        if line.strip().startswith(("-", "*")) and sim(entry["text"], line) >= 0.55:
            lines[i] = new_line
            with open(path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines))
            return "CLAUDE.md: replaced the similar line %d with the new wording (no duplicate added)" % (i + 1)
    head = "## Learned conventions"
    if head not in lines:
        if lines and lines[-1].strip():
            lines.append("")
        lines += [head, ""]
    idx = lines.index(head) + 1
    while idx < len(lines) and lines[idx].strip() and lines[idx].startswith(("-", "*")):
        idx += 1
    lines.insert(idx, new_line)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines).rstrip("\n") + "\n")
    return "CLAUDE.md: added one line under '%s'" % head


def claudemd_edit(root, old, new=None, remove=False):
    """Replace or remove ONE line (matched by line number or text) in the best-matching CLAUDE.md file."""
    best = None
    for path in claudemd_files(root):
        lines = read_text(path).split("\n")
        for i, line in enumerate(lines):
            if not line.strip():
                continue
            s = 1.0 if old.strip().lower() in line.lower() else sim(old, line)
            if s >= 0.5 and (best is None or s > best[0]):
                best = (s, path, i, lines)
    if not best:
        return "no CLAUDE.md line matches '%s'" % old
    _s, path, i, lines = best
    rel = os.path.relpath(path, root)
    was = lines[i].strip()
    if remove:
        del lines[i]
        msg = "removed %s:%d: \"%s\"" % (rel, i + 1, was[:100])
    else:
        dup = next((j for j, l in enumerate(lines) if j != i and l.strip() == new.strip()), None)
        if dup is not None:
            del lines[i]
            msg = "removed outdated %s:%d (the new wording already exists)" % (rel, i + 1)
        else:
            lines[i] = new
            msg = "replaced %s:%d: \"%s\" -> \"%s\"" % (rel, i + 1, was[:70], new[:70])
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return msg


def claudemd_move_to_scope(store, old, paths):
    """Wrong folder: take one line out of CLAUDE.md and keep it as a rule scoped to `paths`."""
    root = store.root
    best = None
    for path in claudemd_files(root):
        for i, line in enumerate(read_text(path).split("\n")):
            if line.strip() and (old.lower() in line.lower() or sim(old, line) >= 0.6):
                best = (path, i, line)
                break
        if best:
            break
    if not best:
        return "no CLAUDE.md line matches '%s'" % old
    path, i, line = best
    text = re.sub(r"^[-*\s]+", "", line).strip()
    e, notes = add_entry(store, "rule", text, why="moved out of %s: it only concerns %s" % (os.path.relpath(path, root), ", ".join(paths)),
                         who="CLAUDE.md (moved)", source="%s:%d" % (os.path.relpath(path, root), i + 1), paths=paths)
    lines = read_text(path).split("\n")
    del lines[i]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return "moved to scoped rule %s (applies to %s) and removed from %s" % (e["id"], ", ".join(paths), os.path.relpath(path, root))


def remove_line(root, rel, lineno):
    p = os.path.join(root, rel)
    lines = read_text(p).split("\n")
    if 0 < lineno <= len(lines):
        del lines[lineno - 1]
        with open(p, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        return "removed duplicate %s:%d" % (rel, lineno)
    return "line %d not found in %s" % (lineno, rel)


GENERATED = {"dist", "build", "node_modules", "coverage", ".next", "out", "target", "tmp", "logs", "vendor", ".venv", "venv",
             "__pycache__", ".env", ".cache"}
SCOPED_LINE = re.compile(r"\b(?:in|for|inside|under|within|when (?:editing|touching|working (?:in|on)))\s+`([\w./-]+/)`", re.I)


def audit(root):
    """Problems in the project's instruction files: stale references, duplicates, rules in the wrong folder."""
    issues, seen = [], {}
    renames = None
    for path in claudemd_files(root):
        rel = os.path.relpath(path, root)
        base = os.path.dirname(path)
        in_fence = False
        for i, line in enumerate(read_text(path).split("\n")):
            s = line.strip()
            if s.startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence or not s or s.startswith("#"):
                continue
            key = re.sub(r"\W+", " ", s.lower()).strip()
            if len(key) > 20:
                if key in seen:
                    issues.append({"file": rel, "line": i + 1, "kind": "duplicate", "detail": "same as %s:%d" % seen[key], "text": s})
                else:
                    seen[key] = (rel, i + 1)
            if re.search(r"\b(generated|output|created|artifact|ignored|optional|local|will be|e\.g\.)\b", s, re.I):
                pass
            else:
                for t in backticks(s):
                    m = re.match(r"^(?:npm|pnpm|yarn|bun)(?:\s+run)?\s+([\w:.-]+)$", t)
                    if m and m.group(1) not in BUILTIN_NPM and pkg_scripts(root) is not None and m.group(1) not in pkg_scripts(root):
                        issues.append({"file": rel, "line": i + 1, "kind": "stale-script", "detail": "script '%s' is not in package.json" % m.group(1), "text": s})
                    elif looks_like_path(t) and t.split("/")[0] not in GENERATED:
                        tt = t.rstrip("/")
                        if not (re.search(r"\.\w{1,6}$", tt) or t.endswith("/") or os.path.isdir(os.path.join(root, tt.split("/")[0]))):
                            continue  # `read/write`, `a/b`: not a project path
                        if not (os.path.exists(os.path.join(base, tt)) or os.path.exists(os.path.join(root, tt))):
                            if renames is None:
                                renames = git_renames(root)
                            mv = moved_path(root, tt, renames)
                            issues.append({"file": rel, "line": i + 1, "kind": "moved" if mv else "stale-path",
                                           "detail": "`%s` %s" % (tt, "moved to `%s`" % mv if mv else "does not exist any more"),
                                           "text": s, "old": tt, "new": mv})
            m = SCOPED_LINE.search(s)
            if m and rel == "CLAUDE.md" and os.path.isdir(os.path.join(root, m.group(1))):
                issues.append({"file": rel, "line": i + 1, "kind": "wrong-folder",
                               "detail": "only concerns `%s`: move it with claudemd --old '<line>' --scope '%s**'" % (m.group(1), m.group(1)),
                               "text": s})
    return issues


def apply_git_moves(root, issues):
    """Rewrite references in CLAUDE.md files for renames git itself recorded. Returns messages."""
    msgs = []
    by_file = {}
    for it in issues:
        if it["kind"] == "moved":
            by_file.setdefault(it["file"], []).append(it)
    for rel, its in by_file.items():
        p = os.path.join(root, rel)
        lines = read_text(p).split("\n")
        for it in its:
            i = it["line"] - 1
            if i < len(lines) and it["old"] in lines[i]:
                lines[i] = lines[i].replace(it["old"], it["new"])
                msgs.append("CLAUDE.md updated (%s:%d): `%s` moved to `%s`" % (rel, it["line"], it["old"], it["new"]))
        with open(p, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
    return msgs


# ----------------------------------------------------------------------------- guards (blocking rules)
CMD_WORDS = set(
    "git npm npx pnpm yarn bun node pip pip3 python python3 poetry uv pytest make docker docker-compose kubectl terraform rm sudo "
    "curl wget cargo go gradle mvn dotnet rails rake bundle gem brew apt apt-get ssh scp psql mysql redis-cli aws gcloud az helm "
    "chmod chown mv cp dd flask django-admin alembic prisma sequelize knex".split()
)
NEG_STRONG = re.compile(r"\b(never|must not|mustn't|do not|don't|dont|forbidden|prohibited|not allowed|under no circumstances)\b", re.I)
NEG_TOKEN = re.compile(
    r"\b(never|must not|mustn't|do not|don't|dont|forbidden|prohibited|not allowed|under no circumstances|avoid|shouldn't|should not|stop)"
    r"\b((?:\s+[\w'-]+){0,3}?)\s+`([^`\n]+)`", re.I)
SOFT_NEG = {"avoid", "shouldn't", "should not", "stop"}
# "don't forget to run X", "never skip X", "don't commit without running X": X is *required*, not forbidden
NOT_A_BAN = {"forget", "skip", "omit", "miss", "bypass", "neglect", "without", "before", "after", "unless", "until", "if", "when", "fail",
             "failing", "forgetting", "skipping", "ignore", "ignoring"}
USE_NOT = re.compile(r"`(?P<use>[^`]+)`\s*[,;]?\s*\(?\s*(?:not|instead of|rather than|over)\s+`(?P<bad>[^`]+)`", re.I)
CONDITIONAL = re.compile(r"\b(unless|except|only if|only when|without asking|ask first|ask before|if you need)\b", re.I)


def looks_cmd(t):
    first = t.split()[0] if t.split() else ""
    return first in CMD_WORDS and not re.search(r"[<{]", t)


def cmd_regex(tok):
    parts = []
    for p in tok.split():
        if p == "--force":
            parts.append(r"(?:--force(?![\w-])|-f(?![\w-]))")
        else:
            parts.append(re.escape(p))
    return r"\s+".join(parts) + r"(?![\w-])"


def derive_guards(root):
    """Turn prohibitions already written in CLAUDE.md (`never run X`, `use A not B`) into guards."""
    out = []
    for path in claudemd_files(root):
        rel = os.path.relpath(path, root)
        in_fence = False
        for i, line in enumerate(read_text(path).split("\n")):
            s = line.strip()
            if s.startswith("```"):
                in_fence = not in_fence
            if in_fence or not s or s.startswith("#"):
                continue
            gid = "cm-" + hashlib.sha1((rel + s).encode()).hexdigest()[:4]
            m = USE_NOT.search(s)
            if m and looks_cmd(m.group("bad")):
                out.append({"id": gid, "text": s.lstrip("-* "), "source": "%s:%d" % (rel, i + 1),
                            "guard": {"cmd": cmd_regex(m.group("bad")), "label": m.group("bad"), "mode": "block", "use": m.group("use")}})
                continue
            for m in NEG_TOKEN.finditer(s):
                between = set(re.findall(r"[\w']+", m.group(2).lower()))
                tok = m.group(3)
                if between & NOT_A_BAN or not looks_cmd(tok):
                    continue
                soft = m.group(1).lower() in SOFT_NEG or bool(CONDITIONAL.search(s))
                out.append({"id": gid, "text": s.lstrip("-* "), "source": "%s:%d" % (rel, i + 1),
                            "guard": {"cmd": cmd_regex(tok), "label": tok, "mode": "warn" if soft else "block", "escalate_after": 2}})
                break
    return out


def segments(cmd):
    segs = [s.strip() for s in re.split(r"&&|\|\||[;|\n]|\$\(", cmd) if s.strip()]
    extra = []
    for s in segs:
        if re.match(r"^(?:ba|z|da)?sh\s+-c\s", s):
            try:
                t = shlex.split(s)
                if len(t) >= 3:
                    extra += segments(t[2])
            except ValueError:
                pass
    out = []
    for s in segs + extra:
        s = re.sub(r"^(?:\w+=\S*\s+)+", "", s)
        s = re.sub(r"^(?:sudo|env|time|nohup|command|exec)\s+(?:-\S+\s+)*", "", s)
        out.append(s)
    return out


WRITE_VERBS = re.compile(r"^(?:rm|mv|cp|touch|truncate|tee|chmod|chown|sed\s+-i|git\s+(?:checkout|restore|rm|mv|add|reset|clean))\b")


def guard_hits(entry_or_derived, tool, tinput, rels, cmd):
    """Does this tool call break the guard? Returns True/False."""
    g = entry_or_derived.get("guard") or {}
    if g.get("cmd") and tool == "Bash" and cmd:
        for seg in segments(cmd):
            try:
                if re.match(g["cmd"], seg) or (not g.get("anchored", True) and re.search(g["cmd"], seg)):
                    return True
            except re.error:
                if g["cmd"] in seg:
                    return True
    if g.get("paths"):
        if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
            return any(path_match(p, r) for p in g["paths"] for r in rels)
        if tool == "Bash" and cmd:
            for seg in segments(cmd):
                if WRITE_VERBS.match(seg) or re.search(r"(?<![<-])>{1,2}\s*\S", seg):
                    try:
                        words = shlex.split(seg)
                    except ValueError:
                        words = seg.split()
                    for w in words[1:]:
                        r = rel_path_simple(w)
                        if r and any(path_match(p, r) for p in g["paths"]):
                            return True
    return False


def rel_path_simple(w):
    w = w.lstrip(">")
    if not w or w.startswith("-"):
        return None
    return os.path.normpath(w).lstrip("./") if not os.path.isabs(w) else None


def guards_for(store):
    """All guards in force: memory entries first, then ones derived from CLAUDE.md."""
    out = []
    allow = {k: v for k, v in store.project_state().get("allow", {}).items() if v > time.time()}
    for e in store.entries():
        if e.get("status") == "active" and e.get("guard") and e["id"] not in allow:
            g = e["guard"]
            out.append({"id": e["id"], "text": e["text"], "why": e.get("why", ""), "who": e.get("who"), "when": e.get("when", "")[:10],
                        "guard": g, "kind": e["kind"], "source": "memory"})
    for d in derive_guards(store.root):
        if d["id"] not in allow:
            out.append(dict(d, why="", who=None, when="", kind="rule"))
    return out


# ----------------------------------------------------------------------------- scoping
def entry_applies(e, rels, text):
    sc = e.get("scope", {})
    if sc.get("paths") and any(path_match(p, r) for p in sc["paths"] for r in rels):
        return True
    low = (text or "").lower()
    names = [os.path.basename(glob_base(p)).lower() for p in sc.get("paths", [])]
    words = sc.get("tasks", []) + [n for n in names if len(n) >= 4]  # "fix the billing bug" reaches billing/**
    return any(re.search(r"(?<![\w-])" + re.escape(t) + r"(?![\w-])", low) for t in words)


def is_scoped(e):
    return bool(e.get("scope", {}).get("paths") or e.get("scope", {}).get("tasks"))


# ----------------------------------------------------------------------------- rendering
def describe(e, full=True):
    bits = []
    if e.get("why"):
        bits.append("why: " + e["why"])
    bits.append("%s, %s" % (e.get("who") or "?", (e.get("when") or "")[:10]))
    if e.get("source") and full:
        bits.append("from: " + e["source"])
    sc = e.get("scope", {})
    if sc.get("paths") or sc.get("tasks"):
        bits.append("applies to: " + ", ".join(sc.get("paths", []) + ["task:" + t for t in sc.get("tasks", [])]))
    else:
        bits.append("applies to: everywhere")
    if e.get("until"):
        bits.append("ends when: " + "; ".join(e["until"]))
    if e.get("guard"):
        g = e["guard"]
        what = g.get("label") or ", ".join(g.get("paths", [])) or "matching commands"
        bits.append("enforced: %s %s%s" % ("blocks" if g.get("mode") == "block" else "warns, then blocks", what,
                                          (" (use: %s)" % g["use"]) if g.get("use") else ""))
    return "[%s] %s  (%s)" % (e["id"], e["text"], " | ".join(bits))


def render_md(entries, archive):
    act = [e for e in entries if e.get("status") != "stale"]
    stale = [e for e in entries if e.get("status") == "stale"]
    out = ["# Project memory", "",
           "Kept by the you-know-it plugin. Every line says who, when, why and where it applies. "
           "Edit by hand if you like; ended entries move to archive.json.", ""]
    for title, kinds in (("Decisions", ("decision",)), ("Rules", ("rule",)), ("Lessons (what actually happened)", ("lesson",)), ("Facts", ("fact",))):
        items = [e for e in act if e["kind"] in kinds]
        if items:
            out += ["## " + title, ""] + ["- " + describe(e) for e in items] + [""]
    if stale:
        out += ["## Needs review (probably no longer true)", ""] + ["- %s — %s" % (describe(e, False), e.get("stale_reason", "")) for e in stale] + [""]
    recent = [e for e in archive if e.get("ended")][-5:]
    if recent:
        out += ["## Recently ended", ""] + ["- [%s] %s — %s (%s)" % (e["id"], e["text"][:90], e.get("ended_reason", ""), e["ended"][:10]) for e in reversed(recent)] + [""]
    if not (act or stale or recent):
        out += ["_Nothing kept yet._", ""]
    return "\n".join(out)
