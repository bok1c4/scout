"""Your open Helix tasks next to the free candidates: is a new idea better than a task you have,
and is a task you have not really started worth dropping?

Two numbers per task, each with its reasons:
- outlook (0-100): how likely the task can reach the band (frontier 1-2/4, cheap <=1/4) with fair tests.
  Built only from evidence: Helix seed screening, our kill-test, whether a fair grader can be built, the shape.
- progress: how much work is already in it (downloaded, author session, task files edited, media added),
  read from the task folder and the author-session transcripts. Nothing is sent anywhere.

Dropping or claiming stays Boris's click: this only advises.
Run directly for a text report:  python3 -I mytasks.py
"""
import datetime, pathlib, re, sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import db, score  # noqa: E402

HOME = pathlib.Path.home()
TASKS = db.config.TASKS
PROJECTS = HOME / ".claude/projects"
FREE_KINDS = {"kill", "probe", "read", "spike", "check"}
MARGIN = 15           # a challenger must beat your weakest task by this many outlook points
STARTED_LEVEL = 3     # from here on real work is in the task (files edited)
MAX_OPEN = 3          # open tasks Boris wants at most (tasks in review do not count)


def outlook(d):
    """(0-100, [(points, reason)])."""
    parts = [(30, "base")]
    sd = d.get("seed") or {}
    a, n = sd.get("with_media"), sd.get("with_n", 4)
    if a is None:
        parts.append((0, "no frontier evidence yet (no Helix seed screening)"))
    elif 1 <= a <= 2:
        parts.append((30, f"Helix seed: Opus {a}/{n} with media, already in the frontier band"))
    elif a == 0:
        parts.append((10, f"hard seed: Opus 0/{n} with media, needs a fair lever (clearer media or one fact)"))
    else:
        parts.append((-30, f"Helix seed: Opus {a}/{n} with media, too easy for frontier"))
    st = d.get("stage")
    kill = [t for t in (d.get("probes") or {}) if t.endswith("kill")]
    kr, kwhy = score.kill_result(d)
    if kr == "inconclusive":
        parts.append((5, "kill-test inconclusive: " + kwhy))
    elif st == "survived":
        parts.append((25, "survived our Haiku kill-test (cheap side in band)"))
    elif st == "killed":
        parts.append((-40, "Haiku kill-test: too easy for cheap models"))
    elif not kill:
        parts.append((0, "cheap-model rate not measured yet"))
    fails, _ = score.gates(d)
    first = {f.split()[0] for f in fails}
    tk, twhy = testability(d)
    if tk == "gpu":
        parts.append((-25, "GPU: " + twhy))
    elif tk == "browser":
        parts.append((-5, "browser: " + twhy))
    elif d.get("screen"):
        parts.append((10, "unit: " + twhy))
    if "G4" in first:
        parts.append((-10, "G4: fix sits in one place, the obvious fix is likely the whole fix"))
    elif d.get("screen"):
        parts.append((10, "fix spans more than one place"))
    if ((d.get("judge") or {}).get("verdict") or "").lower() == "skip":
        parts.append((-5, "our diff reading said skip (advisory)"))
    notes = " ".join(l for x in d.get("notes") or [] for l in (x.get("status") or []) + [x.get("text") or ""])
    if re.search(r"\blever\b", notes, re.I):
        parts.append((5, "a fair lever is written down in the notes"))
    return max(0, min(100, sum(p for p, _ in parts))), parts


GPU_REPOS = {"three.js", "engine", "cesium", "itwinjs-core", "3dtilesrendererjs", "editor"}
GPU_WORDS = re.compile(r"\b(webgl|webgpu|shader|glsl|wgsl|render target|framebuffer|msaa|mipmap|splat|lightmap|taa)\b", re.I)
AVAIL = db.POLLER / "avail.json"
AVAIL_TTL_H = 6


def testability(d):
    """('unit'|'browser'|'gpu', why): what a fair grader for this bug needs."""
    key = d.get("key") or ""
    repo = key.split("/")[-1].split("#")[0].lower()
    sd = d.get("seed") or {}
    text = " ".join([d.get("pr_title") or "", d.get("helix_title") or "", sd.get("root_cause") or ""])
    if repo in GPU_REPOS or GPU_WORDS.search(text):
        return "gpu", "the bug is in GPU rendering: a fair grader needs WebGL/WebGPU output"
    fails, _ = score.gates(d)
    if "G7" in {f.split()[0] for f in fails} or d.get("stage") == "untestable":
        return "browser", "no runnable unit tests: a fair grader needs a real browser (Playwright)"
    return "unit", "PR tests run in our container (jsdom/unit)"


_AV = {"mtime": None, "data": {}}


def _avail_data():
    """avail.json, re-read only when it changes (the candidate list asks for every free idea)."""
    import json
    m = AVAIL.stat().st_mtime
    if _AV["mtime"] != m:
        try:
            _AV["data"], _AV["mtime"] = json.loads(AVAIL.read_text()), m
        except ValueError:
            return {}
    return _AV["data"]


def availability(key):
    """(status, detail, fresh) from the poller's last 'who has it?' search."""
    if not AVAIL.exists():
        return None, "not checked", False
    a = _avail_data().get(key)
    if not a:
        return None, "not checked", False
    try:
        age = (datetime.datetime.now().astimezone() - datetime.datetime.fromisoformat(a["at"])).total_seconds() / 3600
    except ValueError:
        age = 99
    return a.get("status"), a.get("detail", ""), age < AVAIL_TTL_H


def proof(d):
    """Proof ladder for a free idea: (level 0-4, label, missing step).
    0 no evidence · 1 evidence but GPU-only · 2 evidence, testable, cheap rate unmeasured ·
    3 survived the kill-test · 4 survived and nobody has it (fresh check) = provably better."""
    ev = evidence(d)
    kind, why = testability(d)
    if not ev:
        return 0, "no evidence", "needs Helix seed in band or a kill-test"
    if kind == "gpu":
        return 1, "evidence, GPU-only", why
    if score.kill_result(d)[0] == "inconclusive":
        return 2, f"evidence, {kind}-testable; kill-test inconclusive", "fix the fair test and re-run the kill-test"
    if d.get("stage") != "survived":
        return 2, f"evidence, {kind}-testable", ("kill-test (4 Haiku runs)" if kind == "unit"
                                                  else "kill-test with the browser grader (Playwright, slower: build + Chromium)")
    st, det, fresh = availability(d.get("key"))
    if st == "free" and fresh:
        return 4, "proven: survived kill-test, nobody has it", ""
    return 3, "survived kill-test", ("someone has it: " + det) if st == "taken" else "Check existing work (who has it?)"


def evidence(d):
    """Real evidence the idea can reach the band, or None. Only this lets a free idea count as stronger."""
    sd = d.get("seed") or {}
    a = sd.get("with_media")
    if d.get("stage") == "survived" and score.kill_result(d)[0] != "inconclusive":
        return "survived our Haiku kill-test"
    if a is not None and 1 <= a <= 2:
        return f"Helix seed Opus {a}/{sd.get('with_n', 4)} with media (in band)"
    return None


def task_folder(key):
    m = re.match(r"([\w.-]+)/([\w.-]+)#(\d+)$", key or "")
    if not m or not TASKS.is_dir():
        return None
    repo, n = m.group(2).lower().split(".")[0], m.group(3)
    for f in sorted(TASKS.iterdir()):
        name = f.name.lower()
        if f.is_dir() and re.search(rf"pr-?{n}(\b|-|$)", name) and repo in name:
            return f
    return None


def progress(key):
    """(level 0-4, label, details)."""
    f = task_folder(key)
    if not f:
        return 0, "not downloaded", []
    ws = f / ".helix-workspace"
    t0 = (ws.stat().st_mtime if ws.exists() else f.stat().st_mtime) + 120
    edited = sorted({str(p.relative_to(f)) for p in f.rglob("*")
                     if p.is_file() and p.stat().st_mtime > t0 and "environment/repo" not in str(p)
                     and "__pycache__" not in str(p) and p.name != ".helix-workspace"})
    media = [p.name for p in (f / "environment/media").glob("*") if p.is_file() and not p.name.startswith(".template")] \
        if (f / "environment/media").is_dir() else []
    proj = PROJECTS / ("-" + re.sub(r"[^A-Za-z0-9]", "-", str(f).lstrip("/")))
    sess = list(proj.glob("*.jsonl")) if proj.is_dir() else []
    details = []
    if sess:
        starts = []
        for s in sess:
            with open(s, errors="replace") as fh:
                for line in fh:
                    m = re.search(r'"timestamp":"([^"]+)"', line)
                    if m:
                        try:
                            starts.append(datetime.datetime.fromisoformat(m.group(1).replace("Z", "+00:00")).timestamp())
                        except ValueError:
                            pass
                        break
        first = min(starts) if starts else min(s.stat().st_mtime for s in sess)
        mins = int((max(s.stat().st_mtime for s in sess) - first) / 60)
        details.append(f"{len(sess)} author session(s), ~{mins} min")
    if edited:
        details.append("changed since download: " + ", ".join(edited[:6]) + (" …" if len(edited) > 6 else ""))
    if media:
        details.append("media: " + ", ".join(media[:4]))
    if media:
        return 4, "media added", details
    if edited:
        return 3, "task files changed", details
    if sess:
        return 2, "author session started (planning)", details
    return 1, "downloaded, untouched", details


def free_info(d, kind=None):
    """Proof, outlook and who-has-it for a free Helix idea, or None if it is not a free idea that needs work."""
    kind = kind or score.next_step(d)[0]
    if kind not in FREE_KINDS or not (d.get("helix_state") or "").startswith("in the queue"):
        return None
    o, parts = outlook(d)
    lvl, lab, miss = proof(d)
    st, det, fresh = availability(d.get("key"))
    return {"outlook": o, "outlook_parts": parts, "proof": lvl, "proof_label": lab, "proof_missing": miss,
            "evidence": evidence(d), "testability": testability(d)[0], "testability_why": testability(d)[1],
            "who": st or "not checked", "who_detail": det, "who_fresh": fresh}


def conflicts(d):
    """Evidence that disagrees with itself, in sentences the UI shows next to the verdict."""
    out = []
    kr, kwhy = score.kill_result(d)
    if kr == "inconclusive" and d.get("stage") == "survived":
        out.append("Stage says 'survived the kill-test', but the kill-test is inconclusive: " + kwhy + ".")
    sd = d.get("seed") or {}
    j = ((d.get("judge") or {}).get("verdict") or "").lower()
    if j == "skip" and sd.get("with_media") is not None and 1 <= sd["with_media"] <= 2:
        out.append(f"Our diff reading said skip, but Helix's seed screening (Opus {sd['with_media']}/{sd.get('with_n', 4)} with media) "
                   "puts it in the band; the seed outranks the diff reading.")
    return out


def _title(d):
    return (d.get("pr_title") or d.get("title") or "")[:90]


def compare():
    c = db.connect()
    keys = [r["key"] for r in c.execute("SELECT key FROM candidates")]
    mine, free = [], []
    for k in keys:
        d = db.get(c, k)
        kind, step = score.next_step(d)
        if kind == "mine":
            o, parts = outlook(d)
            lvl, lab, det = progress(k)
            mine.append({"key": k, "title": _title(d), "outlook": o, "parts": parts,
                         "progress": lvl, "progress_label": lab, "progress_details": det})
        elif kind in FREE_KINDS and (d.get("helix_state") or "").startswith("in the queue"):
            o, parts = outlook(d)
            lvl, lab, miss = proof(d)
            free.append({"key": k, "title": _title(d), "outlook": o, "parts": parts, "next_step": step,
                         "evidence": evidence(d), "proof": lvl, "proof_label": lab, "proof_missing": miss,
                         "testability": testability(d)[0]})
    free.sort(key=lambda x: (-x["proof"], -x["outlook"]))
    for t in mine:
        better = [f for f in free if f["proof"] >= 4 and f["outlook"] >= t["outlook"] + MARGIN]
        t["challengers"] = [f["key"] for f in better[:3]]
        if t["outlook"] >= 60:
            t["verdict"], t["why"] = "keep", "evidence says it can reach the band"
        elif t["outlook"] >= 40:
            t["verdict"], t["why"] = "watch", "uncertain: measure it (kill-test / probe) before more work"
        else:
            t["verdict"], t["why"] = "doubt", "weak evidence it can reach the band with fair tests"
        if t["verdict"] != "keep" and t["progress"] < STARTED_LEVEL:
            if better:
                t["verdict"] = "consider dropping"
                t["why"] += f"; not started yet, and {better[0]['key']} (outlook {better[0]['outlook']}) is free and stronger"
            elif t["verdict"] == "doubt":
                t["why"] += "; not started yet, so dropping costs little; no free idea is proven better yet (survived kill-test and nobody has it)"
        elif t["progress"] >= STARTED_LEVEL and t["verdict"] != "keep":
            t["why"] += f"; {t['progress_label']}, so weigh the work already in it"
    mine.sort(key=lambda x: x["outlook"])
    slots = max(0, MAX_OPEN - len(mine))
    best = [f for f in free if f["proof"] >= 4]
    return {"at": datetime.datetime.now().astimezone().isoformat(timespec="minutes"),
            "margin": MARGIN, "tasks": mine, "challengers": free[:10], "max_open": MAX_OPEN, "open_slots": slots,
            "take_now": [f["key"] for f in best[:slots]]}


def versus(d, cmp=None):
    """For one free candidate: which of your tasks it beats, if any."""
    cmp = cmp or compare()
    o, _ = outlook(d)
    kind, _ = score.next_step(d)
    free = kind in FREE_KINDS and (d.get("helix_state") or "").startswith("in the queue")
    ev = evidence(d)
    lvl, lab, miss = proof(d)
    beats = [t for t in cmp["tasks"] if free and lvl >= 4 and o >= t["outlook"] + MARGIN]
    return {"outlook": o, "free": free, "evidence": ev, "proof": lvl, "proof_label": lab, "proof_missing": miss,
            "beats": [{"key": t["key"], "outlook": t["outlook"], "progress": t["progress_label"]} for t in beats]}


def report_lines(keys=None):
    """Markdown lines for the poller report: your tasks, and new candidates that beat one of them."""
    cmp = compare()
    out = ["", "## Compared with your tasks", ""]
    for t in cmp["tasks"]:
        out.append(f"- {t['key']}: outlook {t['outlook']}, {t['progress_label']} -> **{t['verdict']}** ({t['why']})")
    if keys:
        c = db.connect()
        for k in keys:
            d = db.get(c, k)
            if not d:
                continue
            v = versus(d, cmp)
            if v["beats"]:
                out.append(f"- NEW {k} (outlook {v['outlook']}) beats: "
                           + ", ".join(f"{b['key']} ({b['outlook']}, {b['progress']})" for b in v["beats"]))
    return out


if __name__ == "__main__":
    r = compare()
    for t in r["tasks"]:
        print(f"{t['outlook']:>3}  {t['key']:<32} {t['progress_label']:<34} {t['verdict']}: {t['why']}")
        for p, why in t["parts"]:
            print(f"       {p:+d} {why}")
        for x in t["progress_details"]:
            print("       ·", x)
    print("\nfree ideas (with real evidence first):")
    for f in r["challengers"]:
        print(f"L{f['proof']} {f['outlook']:>3}  {f['key']:<38} {f['proof_label']:<34} next: {f['proof_missing'][:60]}")
    print(f"\nopen slots: {r['open_slots']} of {r['max_open']}; proven and free to take now: {r['take_now'] or 'none'}")
