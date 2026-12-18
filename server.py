#!/usr/bin/env python3
"""Scout web UI: a local server over scout.db. Binds to 127.0.0.1 only.

  server.py [--port 8765]     then open http://127.0.0.1:8765

Read-only toward GitHub and Helix. The only writes are Boris's decision and note on a candidate
(stored in scout.db and mirrored to triage/seen.txt).
"""
import argparse, datetime, importlib.util, json, pathlib, re, subprocess, sys, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import db, jobs  # noqa: E402
import score  # noqa: E402
import mytasks  # noqa: E402

HOME = pathlib.Path.home()
import config  # noqa: E402
_r = importlib.util.spec_from_file_location("radar", config.RADAR / "radar.py")
radar = importlib.util.module_from_spec(_r); _r.loader.exec_module(radar)
SCRATCH = config.SCRATCH
ALLOWED = [SCRATCH.resolve(), db.TRIAGE.resolve(), db.NOTES.resolve()]
KB = config.KB
DOCS = config.DOCS


def knowledge(c):
    """Gates from the §2 table of task-selection.md, with how many candidates each one failed."""
    gates = []
    for line in DOCS["selection"].read_text().splitlines():
        m = re.match(r"\|\s*(G\d)\s+([^|]+)\|([^|]+)\|([^|]*)\|", line)
        if m:
            gates.append({"id": m.group(1), "name": m.group(2).strip(), "rule": m.group(3).strip(),
                          "checked_by": m.group(4).strip(), "failed": [], "warned": []})
    by = {g["id"]: g for g in gates}
    for (k,) in c.execute("SELECT key FROM candidates"):
        d = db.get(c, k)
        for g in (d.get("screen") or {}).get("gates") or []:
            gid = g.get("gate", "")[:2]
            if gid in by and g.get("level") in ("FAIL", "WARN"):
                by[gid]["failed" if g["level"] == "FAIL" else "warned"].append({"key": k, "text": g.get("text", "")})
    return gates


def activity(c):
    log = (db.POLLER / "poller.log")
    lines = log.read_text().splitlines()[-300:] if log.exists() else []
    state = json.loads((db.POLLER / "state.json").read_text()) if (db.POLLER / "state.json").exists() else {}
    ev = [dict(r) for r in c.execute("SELECT key, ts, kind, text FROM events ORDER BY ts DESC LIMIT 200")]
    runs = []
    for (k,) in c.execute("SELECT key FROM candidates WHERE probes IS NOT NULL"):
        for tag, p in (db.get(c, k).get("probes") or {}).items():
            runs.append({"key": k, "tag": tag, "verdict": p.get("verdict", ""), "when": p.get("when") or p.get("date") or "",
                         "cost": round(sum(float(r.get("cost") or 0) for r in p.get("runs") or []), 2),
                         "runs": len(p.get("runs") or [])})
    return {"log": lines[::-1], "state": state, "events": ev, "probes": runs}


def calibration():
    out = []
    for f in sorted(db.POLLER.glob("backtest-*.md")):
        out.append({"name": f.name, "text": f.read_text()})
    return out
STATIC = HERE / "static"
SUMMARY = ("key", "repo", "number", "url", "title", "pr_title", "source", "helix_idea", "helix_title", "idea_created", "helix_state", "helix_drops", "seed",
           "first_seen", "updated", "stage", "verdict", "decision", "note")


def split_diff(raw):
    """Split a unified diff into (production, tests, other) file sections."""
    prod, tests, other, cur, kind = [], [], [], [], None
    def flush():
        if cur:
            {"p": prod, "t": tests, "o": other}[kind].append("\n".join(cur))
    for line in raw.splitlines():
        if line.startswith("diff --git"):
            flush(); cur = [line]
            m = re.search(r" b/(.+)$", line); path = m.group(1) if m else ""
            kind = "t" if radar.TEST_PATH.search(path) else ("o" if radar.NON_PROD.search(path) else "p")
        elif cur:
            cur.append(line)
    flush()
    return "\n".join(prod), "\n".join(tests), "\n".join(other)


def slug(key):
    repo, n = key.split("#")
    return repo.replace("/", "-") + "-pr" + n


def run_files(key, probes):
    """Attach the saved fair test, prompt and per-run patch paths to each probe for the UI."""
    base = SCRATCH / slug(key)
    out = {}
    for tag, p in (probes or {}).items():
        p = dict(p)
        fair = p.get("fair") or {}
        tf = fair.get("test_file") or (str(base / "fair" / "test") if (base / "fair" / "test").exists() else None)
        p["test_path"] = tf
        runs = []
        for r in p.get("runs", []):
            r = dict(r)
            pf = r.get("patch_file")
            if not pf:  # runs before per-run names: only the newest run of each model/number is on disk
                legacy = base / "out" / f"probe-{r.get('model')}-{r.get('run')}.diff"
                pf = str(legacy) if legacy.exists() else None
                r["patch_note"] = "older run: this file may belong to a later run with the same number"
            r["patch_path"] = pf
            runs.append(r)
        p["runs"] = runs
        out[tag] = p
    return out



POLLER_PY = config.POLLER_PY
IDEA_ID = re.compile(r"^[0-9a-f]{8}$")
PR_KEY = re.compile(r"^[\w.-]+/[\w.-]+#\d+$")


def to_check(extra=()):
    """Candidates worth a 'who has it?' search: free ideas with evidence (proof L2+) and the newly ranked ones,
    skipping any checked in the last 6 h. At most 8 (each costs two read-only Helix searches)."""
    try:
        cmp = mytasks.compare()
    except Exception:
        return []
    want = list(extra) + [f["key"] for f in cmp["challengers"] if f.get("proof", 0) >= 2]  # new ideas first
    out = []
    for k in want:
        st, _, fresh = mytasks.availability(k)
        if k not in out and not fresh and PR_KEY.match(k):
            out.append(k)
    return out[:8]


def snapshot():
    """Everything needed to decide what to take now, in one object."""
    cmp = mytasks.compare()
    q = json.loads((db.POLLER / "helix-queue.json").read_text()) if (db.POLLER / "helix-queue.json").exists() else {}
    at = q.get("at")
    age = None
    if at:
        age = round((datetime.datetime.now().astimezone() - datetime.datetime.fromisoformat(at)).total_seconds() / 60)
    rows = []
    for f in cmp["challengers"]:
        st, det, fresh = mytasks.availability(f["key"])
        rows.append(dict(f, who=st or "not checked", who_detail=det, who_fresh=fresh))
    return {"synced_at": at, "age_min": age, "stale": age is None or age > 45, "queue": len(q.get("ideas", [])),
            "open_slots": cmp["open_slots"], "max_open": cmp["max_open"], "take_now": cmp["take_now"],
            "tasks": [{k: t[k] for k in ("key", "outlook", "verdict", "progress_label") if k in t} for t in cmp["tasks"]],
            "candidates": rows[:12], "to_check": to_check()}


def helix_sync(ideas):
    """Full idea list from the browser sync: store the snapshot, record ideas that left, ingest new ones."""
    rows = []
    for i in ideas[:500]:
        iid, pr = str(i.get("id", "")), str(i.get("pr", ""))
        if not IDEA_ID.match(iid):
            continue
        rows.append({"id": iid, "pr": pr if PR_KEY.match(pr) else "?", "drops": int(i.get("drops") or 0),
                     "created": str(i.get("created", ""))[:10], "available": str(i.get("available", ""))[:16],
                     "title": re.sub(r"[|\n\r]+", " ", str(i.get("title", "")))[:200]})
    if not rows:
        return {"error": "no ideas in the sync payload"}
    out = db.POLLER
    seeds = out / "seeds"
    seeds.mkdir(exist_ok=True)
    for i in ideas[:500]:
        pr, desc = str(i.get("pr", "")), str(i.get("desc", ""))
        if PR_KEY.match(pr) and desc.strip():
            (seeds / (pr.replace("/", "__").replace("#", "__") + ".txt")).write_text(
                f"title: {str(i.get('title',''))[:200]}\nsynced: {datetime.datetime.now().astimezone():%Y-%m-%d %H:%M}\n\n{desc[:8000]}")
    at = datetime.datetime.now().astimezone().isoformat(timespec="minutes")
    prev = json.loads((out / "helix-queue.json").read_text()) if (out / "helix-queue.json").exists() else {}
    (out / "helix-queue.json").write_text(json.dumps({"at": at, "ideas": rows}, indent=1))
    known = {l.split("|")[0] for l in (out / "known.txt").read_text().splitlines() if "|" in l} if (out / "known.txt").exists() else set()
    cur = {r["id"] for r in rows}
    gone_before = {l.split("|")[1] for l in (out / "gone.txt").read_text().splitlines() if l.count("|") >= 2} if (out / "gone.txt").exists() else set()
    gone = sorted((known | {r["id"] for r in prev.get("ideas", [])}) - cur - gone_before)
    # make sure ids only the previous snapshot knew can be named in gone.txt
    with open(out / "known.txt", "a") as f:
        for r in prev.get("ideas", []):
            if r["id"] not in known and r["id"] not in cur:
                f.write(f"{r['id']}|{r['pr']}\n")
    new = [r for r in rows if r["id"] not in known]
    text = f"NEW {len(new)} OF {len(rows)}\nGONE {','.join(gone)}\n" + "\n".join(
        f"{r['id']}|{r['pr']}|d{r['drops']}|{r['created']}|{r['title'][:90]}" for r in new) + "\n"
    p = subprocess.run([sys.executable, "-I", str(POLLER_PY), "ingest", "-"], input=text, capture_output=True,
                       text=True, timeout=900)
    db.cmd_import()
    return {"ok": True, "total": len(rows), "new": len(new), "gone": len(gone),
            "new_prs": [r["pr"] for r in new][:20], "ingest": (p.stdout or p.stderr)[-600:],
            "check": to_check([r["pr"] for r in new if r["pr"] != "?"][:2])}


def avail_ingest(lines):
    """Results of the read-only 'Check existing work' search, run by the bookmarklet in the Helix tab."""
    clean = [l for l in lines[:20] if isinstance(l, str) and "|" in l and PR_KEY.match(l.split("|", 1)[0].strip())
             and re.fullmatch(r"[\w:,.\- T]*|ERROR \d+", l.split("|", 1)[1].strip())]
    if not clean:
        return {"error": "no availability lines"}
    tmp = db.POLLER / "avail-input.txt"
    tmp.write_text("AVAIL %d\n" % len(clean) + "\n".join(clean) + "\n")
    p = subprocess.run([sys.executable, "-I", str(POLLER_PY), "avail", str(tmp)], capture_output=True, text=True, timeout=600)
    tmp.unlink(missing_ok=True)
    db.cmd_import()
    return {"ok": True, "checked": len(clean), "out": (p.stdout or p.stderr)[-800:]}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json"):
        b = body if isinstance(body, bytes) else (json.dumps(body, default=str) if ctype == "application/json" else body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if "text" in ctype or "json" in ctype else ""))
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        try:
            if u.path in ("/", "/index.html"):
                page = (STATIC / "index.html").read_text().replace("/*SCOUT_CONFIG*/{}", json.dumps(config.CLIENT), 1)
                return self.send(200, page.encode(), "text/html")
            if u.path == "/api/candidates":
                c = db.connect()
                rows = []
                for r in c.execute("SELECT key FROM candidates ORDER BY updated DESC"):
                    full = db.get(c, r["key"])
                    row = {k: full.get(k) for k in SUMMARY}
                    row.update(score.summary_extra(full))
                    row["shape"] = (full.get("rank") or {}).get("shape")
                    row["probe_tags"] = list((full.get("probes") or {}).keys())
                    try:  # proof, outlook and who-has-it for every free Helix idea (the "Take now" view sorts by them)
                        fi = mytasks.free_info(full, row["next_kind"])
                    except Exception:
                        fi = None
                    if fi:
                        fi.pop("outlook_parts", None)
                        row.update(fi)
                    rows.append(row)
                return self.send(200, rows)
            if u.path == "/api/candidate":
                c = db.connect()
                d = db.get(c, q.get("key", ""))
                if not d:
                    return self.send(404, {"error": "unknown candidate"})
                d.pop("diff", None)
                d.update(score.summary_extra(d))
                d["brief"] = score.brief(d)
                d["probes"] = run_files(d["key"], d["probes"])
                d["kill_result"] = score.kill_result(d)
                d["conflicts"] = mytasks.conflicts(d)
                d["free"] = mytasks.free_info(d, d["next_kind"])
                d["events"] = [dict(e) for e in c.execute("SELECT ts, kind, text FROM events WHERE key=? ORDER BY id", (d["key"],))]
                try:
                    cmp = mytasks.compare()
                    mine = next((t for t in cmp["tasks"] if t["key"] == d["key"]), None)
                    d["my_task"] = mine
                    d["vs_mine"] = None if mine else mytasks.versus(db.get(c, d["key"]), cmp)
                    d["my_tasks_n"] = len(cmp["tasks"])
                except Exception as e:  # advice only: never break the detail view
                    d["vs_mine_error"] = str(e)[:200]
                return self.send(200, d)
            if u.path == "/api/snapshot":
                return self.send(200, snapshot())
            if u.path == "/api/mytasks":
                return self.send(200, mytasks.compare())
            if u.path == "/api/diff":
                c = db.connect()
                key = q.get("key", "")
                d = db.get(c, key)
                if not d:
                    return self.send(404, {"error": "unknown candidate"})
                raw = c.execute("SELECT diff FROM candidates WHERE key=?", (key,)).fetchone()[0] or ""
                if "diff --git" not in raw or q.get("refresh"):
                    repo, n = key.split("#")
                    raw = subprocess.run(["gh", "pr", "diff", n, "-R", repo], capture_output=True, text=True,
                                         timeout=120).stdout
                    if raw:
                        with c:
                            c.execute("UPDATE candidates SET diff=? WHERE key=?", (raw, key))
                prod, tests, other = split_diff(raw)
                return self.send(200, {"prod": prod, "tests": tests, "other": other})
            if u.path == "/api/doc":
                f = DOCS.get(q.get("name", ""))
                if not f or not f.exists():
                    return self.send(404, {"error": "unknown document"})
                return self.send(200, {"name": q["name"], "path": str(f), "text": f.read_text()})
            if u.path == "/api/knowledge":
                return self.send(200, knowledge(db.connect()))
            if u.path == "/api/activity":
                return self.send(200, activity(db.connect()))
            if u.path == "/api/calibration":
                return self.send(200, calibration())
            if u.path == "/api/screen":
                key = q.get("key", "")
                c = db.connect()
                if not db.get(c, key):
                    return self.send(404, {"error": "unknown candidate"})
                res = db.run_screen(key)
                with c:
                    db.upsert(c, key, screen=res)
                    db.event(c, key, "screen", f"screen.py: {res.get('mechanical')}")
                return self.send(200, {"ok": True, "mechanical": res.get("mechanical")})
            if u.path == "/api/file":
                p = pathlib.Path(q.get("path", "")).resolve()
                if not any(str(p).startswith(str(a) + "/") for a in ALLOWED) or not p.is_file():
                    return self.send(403, {"error": "not allowed"})
                return self.send(200, p.read_text(errors="replace")[:400000], "text/plain")
            if u.path == "/api/jobs":
                return self.send(200, jobs.listing())
            if u.path == "/api/joblog":
                j = next((x for x in jobs._load() if x["id"] == q.get("id")), None)
                if not j:
                    return self.send(404, {"error": "unknown job"})
                return self.send(200, pathlib.Path(j["log"]).read_text(errors="replace")[-200000:] if pathlib.Path(j["log"]).exists() else "", "text/plain")
            if u.path == "/api/helix":
                f = db.POLLER / "helix-queue.json"
                snap = json.loads(f.read_text()) if f.exists() else {"at": None, "ideas": []}
                c = db.connect()
                for i in snap["ideas"]:
                    d = db.get(c, i["pr"]) if PR_KEY.match(i["pr"]) else None
                    if d:
                        d.update(score.summary_extra(d))
                    i["cand"] = {k: d.get(k) for k in ("key", "score", "next_kind", "next_step", "stage", "fails")} if d else None
                gone = []
                if (db.POLLER / "gone.txt").exists():
                    for l in reversed((db.POLLER / "gone.txt").read_text().splitlines()):
                        p = l.split("|")
                        if len(p) >= 3:
                            d = db.get(c, p[2]) if PR_KEY.match(p[2]) else None
                            gone.append({"when": p[0], "id": p[1], "pr": p[2], "title": (d or {}).get("helix_title") or (d or {}).get("pr_title")})
                state = json.loads((db.POLLER / "state.json").read_text()) if (db.POLLER / "state.json").exists() else {}
                return self.send(200, {"snapshot": snap, "gone": gone[:80], "last_check": state.get("last_check"),
                                       "pipeline": config.CLIENT["pipeline"]})
            if u.path == "/api/stats":
                c = db.connect()
                st = dict(c.execute("SELECT stage, COUNT(*) FROM candidates GROUP BY stage").fetchall())
                src = dict(c.execute("SELECT COALESCE(source,'?'), COUNT(*) FROM candidates GROUP BY source").fetchall())
                state = {}
                try:
                    state = json.loads((db.POLLER / "state.json").read_text())
                except (OSError, ValueError):
                    pass
                return self.send(200, {"stages": st, "sources": src, "spend": state.get("spend", {}),
                                       "last_check": state.get("last_check"), "queue_size": state.get("queue_size")})
            return self.send(404, {"error": "not found"})
        except Exception as e:  # keep the UI alive
            return self.send(500, {"error": str(e)[:300]})

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        if self.headers.get("Origin") not in (None, f"http://{self.headers.get('Host')}"):
            return self.send(403, {"error": "cross-origin"})
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self.send(400, {"error": "bad json"})
        if u.path == "/api/run":
            r = jobs.submit(body.get("kind", ""), body.get("key") or None, bool(body.get("force")))
            return self.send(200 if r.get("ok") else 400, r)
        if u.path == "/api/stop":
            r = jobs.stop(body.get("id", ""))
            return self.send(200 if r.get("ok") else 400, r)
        if u.path == "/api/avail":
            try:
                r = avail_ingest(body.get("lines") or [])
            except Exception as e:
                r = {"error": str(e)[:300]}
            return self.send(200 if r.get("ok") else 400, r)
        if u.path == "/api/helix-sync":
            try:
                r = helix_sync(body.get("ideas") or [])
            except Exception as e:
                r = {"error": str(e)[:300]}
            return self.send(200 if r.get("ok") else 400, r)
        if u.path == "/api/decision":
            key, dec, note = body.get("key", ""), body.get("decision"), body.get("note")
            if dec not in (None, "", "take", "watch", "skip"):
                return self.send(400, {"error": "decision must be take, watch or skip"})
            c = db.connect()
            d = db.get(c, key)
            if not d:
                return self.send(404, {"error": "unknown candidate"})
            with c:
                if dec is not None:
                    c.execute("UPDATE candidates SET decision=? WHERE key=?", (dec, key))
                    db.event(c, key, "decision", dec or "cleared")
                    if dec:
                        with open(db.TRIAGE / "seen.txt", "a") as f:
                            f.write(f"{db.now()[:10]} | {(d['title'] or '')[:80]} | {d['url']} | {dec} (scout UI)\n")
                if note is not None:
                    c.execute("UPDATE candidates SET note=? WHERE key=?", (note[:4000], key))
            return self.send(200, {"ok": True})
        return self.send(404, {"error": "not found"})


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args()
    jobs.start()
    db.cmd_import()  # pick up whatever the poller, spike and probe wrote since the last start
    print(f"Scout UI on http://127.0.0.1:{a.port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", a.port), H).serve_forever()
