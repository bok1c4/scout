"""How promising a candidate is, and what we know about it, computed from what the pipeline stored.

Every point added or taken away comes with its reason, so the UI can show why a candidate sits where it does.
Nothing here calls a model or the network.
"""
import re

STAGE_BASE = {"go": 90, "maybe": 60, "manual": 35, "survived": 80, "probed": 50, "ranked": 60, "screened": 50, "new": 40,
              "untestable": 20, "killed": 10, "screened_out": 10}
STAGE_WHY = {"go": "triage GO (fair test, Haiku x4, Opus x2 in band)", "maybe": "triage MAYBE: one open question",
             "manual": "triage MANUAL: tools could not run its tests, check by hand", "survived": "survived the Haiku kill-test", "probed": "model runs exist", "ranked": "ranked by the ranker",
             "screened": "passed the mechanical screen", "new": "not judged yet", "untestable": "no working test environment",
             "killed": "too easy in the kill-test", "screened_out": "screened out"}
VERDICT_PTS = {"take": (25, "a scan said take"), "maybe": (15, "a scan said maybe"), "reconsider": (5, "marked reconsider"),
               "hold": (5, "on hold, not scored"), "weak": (-5, "a scan said weak"), "skip": (-25, "a scan said skip"),
               "drop": (-30, "dropped")}
GATE_NAMES = {"G1": "real fix", "G2": "bug, not a choice", "G3": "one symptom", "G4": "two places", "G5": "not documented",
              "G6": "media needed", "G7": "fair tests", "G8": "environment", "G9": "free on Helix"}


def gate_label(g):
    """'G7 fair tests' or 'G7' -> 'G7 fair tests' (screen.py already writes the name after the id)."""
    gid = (g or "")[:2]
    return g if len(g or "") > 2 else f"{gid} {GATE_NAMES.get(gid, '')}".strip()


def kill_result(d):
    """('survived'|'killed'|'inconclusive'|None, why) from the Haiku kill-test.
    The stage only counts passes, so a kill-test whose failures are mostly the fair test rejecting a correct fix
    (judged test_overspecified) looks 'survived' there; this reads the verdict and the judged runs too."""
    k = (d.get("probes") or {}).get("-kill") or (d.get("probes") or {}).get("kill")
    if not k or not k.get("runs"):
        return None, ""
    runs = k["runs"]
    passes = sum(1 for r in runs if r.get("reward") == 1)
    fails = [r for r in runs if r.get("reward") != 1]
    bad_test = sum(1 for r in fails if r.get("kind") in ("test_overspecified", "infra", "infra_fail"))
    head = f"Haiku {passes}/{len(runs)}"
    if d.get("stage") == "killed":
        return "killed", head + ": too easy for cheap models"
    if re.search(r"inconclusive", k.get("verdict") or "", re.I) or (fails and bad_test * 2 >= len(fails)):
        return "inconclusive", (f"{head}, but {bad_test} of {len(fails)} failures look like the fair test rejecting a correct fix"
                                " (test overspecified): fix the fair test and re-run")
    return ("survived", head + ": cheap side in band") if d.get("stage") in ("survived", "probed") else (None, head)


def verdict_word(text):
    m = re.match(r"\W*(take|maybe|reconsider|hold|weak|skip|drop|not available)\b", text or "", re.I)
    return m.group(1).lower() if m else ""


def last_verdict(d):
    """Most recent verdict word in the history (seen.txt lines and triage tables)."""
    for h in reversed(d.get("history") or []):
        w = verdict_word(h.get("verdict"))
        if w:
            return w, h.get("verdict", "")
    return verdict_word(d.get("verdict")), d.get("verdict") or ""


def gates(d):
    s = d.get("screen") or {}
    fails = [g["gate"] for g in s.get("gates") or [] if g.get("level") == "FAIL"]
    warns = [g["gate"] for g in s.get("gates") or [] if g.get("level") == "WARN"]
    return fails, warns


def score(d):
    """(0–100, [(points, reason), …])."""
    parts = [(STAGE_BASE.get(d.get("stage"), 30), "stage: " + STAGE_WHY.get(d.get("stage"), d.get("stage") or "?"))]
    if d.get("stage") == "survived" and kill_result(d)[0] == "inconclusive":
        parts[0] = (55, "stage: kill-test inconclusive (the fair test may reject correct fixes)")
    w, _ = last_verdict(d)
    if w in VERDICT_PTS:
        parts.append(VERDICT_PTS[w])
    s = d.get("screen") or {}
    fails, warns = gates(d)
    for g in fails:
        parts.append((-12, f"{gate_label(g)} failed"))
    if warns:
        parts.append((-2 * len(warns), "warnings: " + ", ".join(warns)))
    prod = s.get("prod_files") or []
    if 2 <= len(prod) <= 6:
        parts.append((6, f"fix spans {len(prod)} production files"))
    elif len(prod) == 1:
        parts.append((-4, "fix is in one production file"))
    if s.get("test_files"):
        parts.append((4, f"PR has {len(s['test_files'])} test file(s)"))
    if len(s.get("issues") or []) == 1:
        parts.append((3, "exactly one linked issue"))
    title = (d.get("helix_title") or "") + " " + (d.get("title") or "")
    if re.search(r"hard seed|Opus 0/4|Opus 1/4", title, re.I):
        parts.append((10, "hard seed (frontier failed when seeded)"))
    hist = " ".join(h.get("verdict", "") for h in d.get("history") or [])
    if re.search(r"too easy", hist, re.I) and d.get("stage") != "killed":
        parts.append((-15, "called too easy before"))
    j = d.get("judge") or {}
    if (j.get("verdict") or "").lower() == "skip":
        parts.append((-25, "diff reading says skip: " + (j.get("top_risk") or "")[:140]))
    elif (j.get("verdict") or "").lower() in ("take", "maybe"):
        parts.append((8, "diff reading says " + j["verdict"].lower()))
    if j.get("obvious_fix_leaves_visible_breakage") is True:
        parts.append((10, "diff reading: the obvious fix leaves part of the symptom broken"))
    probes = d.get("probes") or {}
    easy = [t for t, p in probes.items() if re.search(r"too easy", p.get("verdict") or "", re.I)]
    ns = note_state(d)
    if easy and not (ns and ns[0] == "review"):
        parts.append((-40, "model runs say too easy (" + ", ".join(easy) + ")"))
    if ns:
        parts.append({"dropped": (-40, "task note: dropped / duplicate / no-go"), "review": (15, "task note: submitted or in review"),
                      "active": (5, "task note: work in progress")}[ns[0]])
    dec = d.get("decision")
    if dec:
        parts.append({"take": (30, "you marked take"), "watch": (10, "you marked watch"),
                      "skip": (-40, "you marked skip")}.get(dec, (0, "")))
    sd = d.get("seed") or {}
    if "with_media" in sd:
        a, n = sd["with_media"], sd.get("with_n", 4)
        if 1 <= a <= 2:
            parts.append((20, f"Helix seed: Opus {a}/{n} with media, already in the frontier band"))
        elif a == 0:
            parts.append((5, f"Helix seed: Opus 0/{n} with media, too hard as screened: needs a fair lever (media or one fact)"))
        else:
            parts.append((-25, f"Helix seed: Opus {a}/{n} with media, too easy for the frontier band"))
        if sd.get("without_media"):
            parts.append((-10, f"Helix seed: solved {sd['without_media']}/{sd.get('without_n', 2)} without media (G6)"))
    if seed_overrides(d):
        parts.append((35, "Helix seed in band with the idea still free: outweighs the mechanical G4/G7 penalties"))
    hs = d.get("helix_state") or ""
    ns_ = note_state(d)
    if hs.startswith(("left", "not in")) and not (ns_ and re.search(r"(created|claimed) by Boris", ns_[1], re.I)):
        parts.append((-20, "Helix: idea " + hs))
    elif hs.startswith("in the queue"):
        parts.append((5, "Helix: idea still free in the queue"))
    total = max(0, min(100, sum(p for p, _ in parts)))
    return total, [p for p in parts if p[0] or p[1].startswith("stage")]


def note_state(d):
    """('dropped'|'review'|'active', line) from the task's own notes, newest status line wins."""
    lines = [l for n in d.get("notes") or [] for l in n.get("status") or []]
    for line in reversed(lines):
        if re.search(r"(created|claimed) by Boris|\(In progress", line, re.I):
            return "active", line
        if re.search(r"helix status|administrative review|manager review|submitted|accepted", line, re.I):
            return "review", line
        if re.search(r"dropped|\bduplicate\b(?! check)|cancel|no-go|too easy|withdrawn|evaluation failed|rejected|not available", line, re.I):
            return "dropped", line
    return ("active", lines[-1]) if lines else None



def seed_overrides(d):
    """Helix seed screening already in the frontier band, idea still free, and only the
    mechanical G4/G7 heuristics (or our advisory skip) stand against it."""
    sd = d.get("seed") or {}
    a = sd.get("with_media")
    if a is None or not 1 <= a <= 2 or sd.get("without_media"):
        return False
    if not (d.get("helix_state") or "").startswith("in the queue") or d.get("decision") == "skip":
        return False
    fails, _ = gates(d)
    return {f.split()[0] for f in fails} <= {"G4", "G7"}


TRIAGE_COST = "~$3, 15-30 min"


def next_step(d):
    """the single next step; the older spike / kill-test / probe steps are all one triage.sh run now"""
    kind, step = _next_step(d)
    tri = d.get("triage") or {}
    if kind == "mine":
        g = tri.get("gate")
        step += (f" Pre-upload gate: {g['result']}" + (f" ({'; '.join(g['fails'][:2])})" if g.get("fails") else "") + "."
                 if g else " Before upload: run the pre-upload gate (oracle x3, Helix checks, Opus x4 + Haiku x4 with media).")
        return kind, step
    if kind in ("spike", "kill", "probe"):
        base = step.rsplit("Next:", 1)[0]
        base = re.sub(r"[:,;]?\s*(read the diff, )?(then )?run (the )?(spike|kill-test|probe)\b(?:[^.]|\.\d)*\.?", ".", base, flags=re.I)
        base = re.sub(r"\s*\.\s*\.", ".", base).strip(" .:") + "."
        return "triage", base + f" Next: triage ({TRIAGE_COST}): environment, fair test with coverage, Haiku x4, Opus x2, one verdict."
    if kind == "blocked":
        if tri.get("verdict") == "MANUAL" or tri.get("manual_sheet"):
            return "manual", "Triage MANUAL: no test environment the tools could build. Follow the manual sheet (40 min, kb/manual-triage.md)."
        return "triage", (f"Earlier spike had no test environment; triage now supports Python/pytest and CI services: run triage "
                          f"({TRIAGE_COST}), and if it says MANUAL, follow the manual sheet.")
    return kind, step


def _triage_step(d):
    tri = d.get("triage") or {}
    v = tri.get("verdict")
    if not v or v == "PREWARM":
        return None
    why = (tri.get("why") or "")[:220]
    if v.startswith("DROP"):
        return "done", f"Nothing to do: triage {v}" + (f" ({tri['category']})" if tri.get("category") else "") + f": {why}"
    if v.startswith("GO"):
        return "claim", (f"Triage {v}: {why}. Next: Check existing work on Helix and claim it; fill the 5 lines in the verdict "
                         "(symptom, obvious fix, media); after building, run the pre-upload gate.")
    if v == "MAYBE":
        return "read", f"Triage MAYBE: {why}. Read the verdict block, answer its one question, then rerun triage with --reuse-test."
    if v == "MANUAL":
        return "manual", f"Triage MANUAL: {why[:160]}. Follow the manual sheet (40 min, kb/manual-triage.md)."
    return None


def _next_step(d):
    st, dec = d.get("stage"), d.get("decision")
    ns = note_state(d)
    if ns and ns[0] == "dropped":
        return "done", "Nothing to do: " + ns[1][:220]
    sd = d.get("seed") or {}
    if ns and ns[0] == "active" and re.search(r"(created|claimed) by Boris", ns[1], re.I):
        if "with_media" in sd:
            a, n = sd["with_media"], sd.get("with_n", 4)
            tip = (f"seed Opus {a}/{n} with media is in the frontier band: check the cheap-model rate (kill-test), then write fair tests"
                   if 1 <= a <= 2 else
                   f"seed Opus 0/{n}: find a fair lever (clearer media or one fact the media cannot show); read why the runs failed in the seed card"
                   if a == 0 else f"seed Opus {a}/{n} is too easy: needs a harder fair cut or drop it")
        else:
            tip = "no seed screening recorded: run the kill-test, then probe 4+4"
        return "mine", "Your Helix task: " + tip + "."
    if ns and ns[0] == "review":
        return "review", "Task is with Helix: " + ns[1][:220]
    ts = _triage_step(d)
    if ts and not (d.get("helix_state") or "").startswith("taken"):
        return ts
    easy = [p.get("verdict") for p in (d.get("probes") or {}).values() if re.search(r"too easy", p.get("verdict") or "", re.I)]
    if easy:
        return "done", "Nothing to do: model runs say too easy (" + easy[-1][:160] + ")"
    w, why = last_verdict(d)
    fails, _ = gates(d)
    hs = d.get("helix_state") or ""
    if hs.startswith("taken"):
        return "done", "Nothing to do: " + hs[:220]
    if seed_overrides(d) and w != "not available":
        fails_txt = ", ".join(fails) or "none"
        return "kill", (f"Helix seed: Opus {sd['with_media']}/{sd.get('with_n', 4)} with media, 0 without = already in the frontier band. "
                        f"That outranks our mechanical gates ({fails_txt}: we write our own fair tests anyway) and earlier verdict '{(why or w or '')[:80]}'. "
                        "Next: kill-test for the cheap-model rate (~$1.20).")
    if dec == "skip" or st in ("screened_out", "killed") or w in ("skip", "drop", "not available"):
        reason = ", ".join(gate_label(g) for g in fails) or why or STAGE_WHY.get(st, "")
        return "done", "Nothing to do: " + reason[:220]
    if hs.startswith("taken"):
        return "done", "Nothing to do: " + hs[:220]
    if hs.startswith(("left", "not in")) and dec != "take":
        return "check", "Idea " + hs + ": run Helix 'Check existing work' before spending anything (Helix tab)."
    if st == "untestable":
        return "blocked", "Needs a test environment the tools can't build yet (non-Node runner or build step)."
    probes = d.get("probes") or {}
    if any(t.endswith("kill") for t in probes) and st == "survived" and kill_result(d)[0] == "inconclusive":
        return "kill", "Kill-test inconclusive: " + kill_result(d)[1] + " (~$1.20)."
    if any(t.endswith("kill") for t in probes) and st == "survived":
        return "probe", "Survived the kill-test: run probe 4 Haiku + 4 Opus, then Helix 'Check existing work' before claiming."
    if probes:
        return "read", "Model runs exist: read the probe verdict and the misses in the Model runs tab."
    j = d.get("judge") or {}
    sd = d.get("seed") or {}
    if "with_media" in sd and (j.get("verdict") or "").lower() == "skip" and sd["with_media"] <= 2:
        return "kill", (f"Helix seed screening: Opus {sd['with_media']}/{sd.get('with_n', 4)} with media "
                        f"(outranks our diff reading, which said skip). Next: kill-test for the cheap-model rate (~$1.20).")
    if (j.get("verdict") or "").lower() == "skip":
        return "done", "Diff reading says skip: " + (j.get("top_risk") or "")[:200] + " (advisory; run the kill-test only if you disagree)"
    if j:
        return "kill", "Diff already read: run the kill-test (4 Haiku runs, ~$1)."
    if (d.get("screen") or {}).get("mechanical") == "PASS":
        return "spike", "Passed the screen only: read the diff, then run spike (diff reading + test environment, ~$0.25)."
    return "screen", "Not screened yet."


def brief(d):
    """What we actually know about the task, in a few fields."""
    # (seed screening is returned whole as d["seed"]; the UI shows it in its own card)
    s, j = d.get("screen") or {}, d.get("judge") or {}
    issues = s.get("issues") or []
    probes = d.get("probes") or {}
    fair = next((p.get("fair") for p in probes.values() if p.get("fair")), None) or {}
    ns = note_state(d)
    known = ["screen"] + (["diff reading"] if j else []) + (["model runs"] if probes else [])
    return {
        "bug": j.get("symptom") or (issues[0]["title"] if issues else "") or d.get("pr_title") or d.get("title") or "",
        "issue": f"#{issues[0]['number']}" if issues else "",
        "causes": j.get("causes"),
        "obvious_fix": j.get("obvious_first_fix"),
        "pr_tests": s.get("test_files") or [],
        "prod_files": [f["path"] for f in s.get("prod_files") or []],
        "fair_test": {"file": fair.get("fair_rel"), "f2p": len(fair.get("f2p") or []), "p2p": len(fair.get("p2p") or [])} if fair else None,
        "fair_test_sketch": j.get("fair_test_sketch"),
        "media": j.get("media_must_show"),
        "known": known + (["task notes"] if d.get("notes") else []),
        "note_state": ns,
        "notes": [{"name": n["name"], "file": n["file"], "status": n["status"][-3:]} for n in d.get("notes") or []],
    }


def summary_extra(d):
    sc, parts = score(d)
    fails, warns = gates(d)
    w, _ = last_verdict(d)
    kind, step = next_step(d)
    sd = d.get("seed") or {}
    seed_band = seed_txt = None
    if "with_media" in sd:
        a = sd["with_media"]
        seed_band = "in" if 1 <= a <= 2 else "hard" if a == 0 else "easy"
        seed_txt = f"{a}/{sd.get('with_n', 4)}"
    s = d.get("screen") or {}
    issues = s.get("issues") or []
    return {"seed_band": seed_band, "seed_txt": seed_txt, "score": sc, "score_parts": parts, "fails": fails, "warns": warns, "verdict_word": w,
            "next_kind": kind, "next_step": step, "n_prod": len(s.get("prod_files") or []),
            "n_tests": len(s.get("test_files") or []), "has_judge": bool(d.get("judge")),
            "issue_title": issues[0]["title"] if issues else "", "licence": s.get("licence"),
            "repo_mb": s.get("repo_mb"), "has_notes": bool(d.get("notes"))}
