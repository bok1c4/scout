#!/usr/bin/env python3
"""Scout store: one SQLite file that every stage writes to and the web UI reads.

A candidate is one GitHub PR ("owner/repo#N"). Stages fill its JSON columns:
  screen  - screen.py --json (mechanical gates)
  rank    - the batch ranker's entry (shape, obvious fix, what it misses)
  judge   - spike.py step 1 reading (optional)
  mech    - spike.py step 2 (Docker env, PR tests, F2P/P2P)
  probes  - {tag: probe.py result} (fair test, prompt, model runs)
  history - verdict lines from triage/seen.txt
Stage and decision are derived/stored as plain text so the inbox can filter on them.

  db.py import     (re)import everything the pipeline has written so far (idempotent)
  db.py backfill   run screen.py for every candidate that has no screen yet (GitHub only, no tokens)
"""
import datetime, json, pathlib, re, sqlite3, subprocess, sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import config  # noqa: E402

HOME = pathlib.Path.home()
TRIAGE = config.TRIAGE
SPIKE = TRIAGE / "spike"
POLLER = TRIAGE / "poller"
DB = POLLER / "scout.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS candidates (
  key TEXT PRIMARY KEY,          -- owner/repo#N
  repo TEXT, number INTEGER, url TEXT,
  title TEXT,                    -- PR title (or the best title we have)
  source TEXT,                   -- helix-idea | radar | backlog | seen | backtest | manual
  helix_idea TEXT, helix_title TEXT, idea_created TEXT,
  first_seen TEXT, updated TEXT,
  stage TEXT,                    -- new | screened_out | screened | ranked | killed | survived | untestable | probed
  verdict TEXT,                  -- short one-line reason for the stage
  decision TEXT DEFAULT '',      -- Boris: take | watch | skip
  note TEXT DEFAULT '',
  screen TEXT, rank TEXT, judge TEXT, mech TEXT, probes TEXT, history TEXT,
  diff TEXT                      -- cached `gh pr diff`
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT, ts TEXT, kind TEXT, text TEXT
);
CREATE INDEX IF NOT EXISTS ev_key ON events(key);
"""

JSON_COLS = ("screen", "rank", "judge", "mech", "probes", "history", "notes", "seed", "triage")
NOTES = config.NOTES


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec="minutes")


def connect():
    POLLER.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB, timeout=30)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    cols = {r[1] for r in c.execute("PRAGMA table_info(candidates)")}
    if "pr_title" not in cols:  # added after the first version
        c.execute("ALTER TABLE candidates ADD COLUMN pr_title TEXT")
    if "notes" not in cols:
        c.execute("ALTER TABLE candidates ADD COLUMN notes TEXT")
    if "seed" not in cols:
        c.execute("ALTER TABLE candidates ADD COLUMN seed TEXT")
    for col in ("helix_state", "helix_drops", "triage"):
        if col not in cols:
            c.execute(f"ALTER TABLE candidates ADD COLUMN {col} TEXT")
    return c


def norm_key(s):
    m = re.search(r"([\w.-]+/[\w.-]+?)(?:#|/pull/)(\d+)", s or "")
    return f"{m.group(1)}#{m.group(2)}" if m else None


def get(c, key):
    r = c.execute("SELECT * FROM candidates WHERE key=?", (key,)).fetchone()
    if not r:
        return None
    d = dict(r)
    for k in JSON_COLS:
        d[k] = json.loads(d[k]) if d[k] else None
    return d


def upsert(c, key, **fields):
    """Insert or update; JSON columns are serialised; `probes` and `history` are merged, not replaced."""
    cur = get(c, key)
    repo, n = key.split("#")
    if cur is None:
        c.execute("INSERT INTO candidates(key, repo, number, url, first_seen, updated, stage) VALUES (?,?,?,?,?,?,?)",
                  (key, repo, int(n), f"https://github.com/{repo}/pull/{n}", fields.pop("first_seen", now()), now(), "new"))
        cur = get(c, key)
    if "probes" in fields and fields["probes"] is not None:
        fields["probes"] = {**(cur["probes"] or {}), **fields["probes"]}
    if "history" in fields and fields["history"] is not None:
        old = cur["history"] or []
        fields["history"] = old + [h for h in fields["history"] if h not in old]
    sets, vals = [], []
    for k, v in fields.items():
        if v is None:
            continue
        sets.append(f"{k}=?")
        vals.append(json.dumps(v) if k in JSON_COLS else v)
    if sets:
        c.execute(f"UPDATE candidates SET {', '.join(sets)}, updated=? WHERE key=?", (*vals, now(), key))
    derive_stage(c, key)


def event(c, key, kind, text):
    c.execute("INSERT INTO events(key, ts, kind, text) VALUES (?,?,?,?)", (key, now(), kind, text))


def derive_stage(c, key):
    d = get(c, key)
    stage, why = "new", ""
    s = d["screen"] or {}
    probes = d["probes"] or {}
    if s.get("mechanical") == "FAIL":
        stage = "screened_out"
        why = "; ".join(f"{g['gate']}: {g['text']}" for g in s.get("gates", []) if g["level"] == "FAIL")
    elif s.get("mechanical") == "PASS":
        stage, why = "screened", "passed the mechanical screen"
        last = (d["history"] or [{}])[-1].get("verdict", "")
        if re.match(r"\W*skip", last, re.I):  # a person or judge read it later and skipped it
            stage, why = "screened_out", last
    if d["rank"]:
        stage, why = "ranked", f"shape {d['rank'].get('shape')}; misses: {d['rank'].get('what_obvious_fix_misses', '')}"
    mech = d["mech"] or {}
    if mech.get("verdict_env") and stage not in ("screened_out",):
        stage, why = "untestable", str(mech["verdict_env"])
    kill = probes.get("-kill") or probes.get("kill")
    if kill and kill.get("runs"):
        passes = sum(1 for r in kill["runs"] if r.get("reward") == 1)
        es = (kill.get("fair") or {}).get("early_stop") or ""
        m = re.search(r"kill line (\d+)", es)
        line = int(m.group(1)) if m else (1 if len(kill["runs"]) <= 2 and passes and "kill line" not in es else 2)
        stage = "killed" if passes >= line else "survived"
        why = f"Haiku {passes}/{len(kill['runs'])}" + (f" (early stop {es})" if es else "")
    full = [p for t, p in probes.items() if t not in ("-kill", "kill") and p.get("runs")]
    if full:
        stage, why = "probed", full[-1].get("verdict", "")
    tri = d.get("triage") or {}
    if tri.get("verdict") and tri["verdict"] != "PREWARM":   # triage.sh decides over the older single steps
        v = tri["verdict"].rstrip("?")
        stage = {"GO": "go", "MAYBE": "maybe", "DROP": "killed", "MANUAL": "manual"}.get(v, stage)
        why = f"triage {tri['verdict']}" + (f" ({tri['category']})" if tri.get("category") else "") + f": {tri.get('why', '')}"
    if stage == "new" and d["history"]:
        last = d["history"][-1]
        why = last.get("verdict", "")
        m = re.match(r"\W*(\w+)", why or "")
        v = m.group(1).lower() if m else ""
        stage = {"skip": "screened_out", "take": "screened", "maybe": "screened", "hold": "screened",
                 "weak": "screened", "reconsider": "screened"}.get(v, "new")
    c.execute("UPDATE candidates SET stage=?, verdict=? WHERE key=?", (stage, why[:400], key))


# ---------------------------------------------------------------- import of what the pipeline wrote so far
def import_seen(c):
    n = 0
    for line in (TRIAGE / "seen.txt").read_text().splitlines():
        parts = [p.strip() for p in line.split(" | ")]
        if len(parts) < 4:
            continue
        key = norm_key(parts[2])
        if not key:
            continue
        upsert(c, key, title=None, history=[{"date": parts[0], "title": parts[1], "verdict": " | ".join(parts[3:])}],
               first_seen=parts[0])
        r = get(c, key)
        if not r["title"]:
            c.execute("UPDATE candidates SET title=?, source=COALESCE(source,'seen') WHERE key=?", (parts[1], key))
        n += 1
    return n


VERDICT = re.compile(r"^\**\s*(take|maybe|skip|hold|weak|reconsider|drop|not read further)\b", re.I)


def import_triage_md(c):
    """Rows of the verdict tables in triage/*.md: the per-PR reasons that seen.txt only points to."""
    keys = [r[0] for r in c.execute("SELECT key FROM candidates")]
    by_name, by_slug = {}, {}
    for k in keys:
        repo, n = k.split("#")
        by_name.setdefault(f"{repo.split('/')[1].lower()}#{n}", set()).add(k)
        by_slug[f"{repo.replace('/', '-')}-pr{n}".lower()] = k
    n_rows = 0
    for f in sorted(TRIAGE.glob("*.md")):
        date = f.stem if re.match(r"\d{4}-\d{2}-\d{2}$", f.stem) else ""
        section = ""
        for line in f.read_text().splitlines():
            if line.startswith("#"):
                section = line.lstrip("# ").strip()
                continue
            if not line.startswith("|") or set(line) <= set("|-: "):
                continue
            cells = [x.strip() for x in line.strip().strip("|").split("|")]
            vi = next((i for i, x in enumerate(cells) if VERDICT.match(x)), None)
            if vi is None:
                continue
            found = set()
            row = " ".join(cells)
            for m in re.finditer(r"github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)", row):
                found.add(f"{m.group(1)}#{m.group(2)}")
            for m in re.finditer(r"\b([\w.-]+/[\w.-]+)#(\d+)\b", cells[0] if vi else row):
                found.add(f"{m.group(1)}#{m.group(2)}")
            for m in re.finditer(r"\b([\w.-]+-pr\d+)\b", cells[0]):
                k = by_slug.get(m.group(1).lower())
                if k:
                    found.add(k)
            for m in re.finditer(r"(?<![\w/.-])([\w.-]+)#(\d+)\b", cells[0]):
                hits = by_name.get(f"{m.group(1).lower()}#{m.group(2)}", set())
                if len(hits) == 1:
                    found |= hits
            # case-insensitive owner/repo: map onto an existing key when one matches
            lower = {k.lower(): k for k in keys}
            found = {lower.get(k.lower(), k) for k in found}
            if not found:
                continue
            verdict = cells[vi]
            reason = " · ".join(x for i, x in enumerate(cells) if i not in (0, vi) and x)
            what = cells[0] if vi else ""
            for k in found:
                upsert(c, k, history=[{"date": date or "", "title": section[:80],
                                       "verdict": f"{verdict}: {reason}"[:900], "src": f.name,
                                       "what": re.sub(r"\s+", " ", what)[:200]}])
                c.execute("UPDATE candidates SET source=COALESCE(source,'triage') WHERE key=?", (k,))
                if f.name == "radar-features.md":   # feature pilot leads: always marked as features
                    c.execute("UPDATE candidates SET source='feature' WHERE key=?", (k,))
                n_rows += 1
    return n_rows


NOTE_STATUS = re.compile(r"^(?:- Status:|> \d{4}-\d{2}-\d{2}:|\| \d{4}-\d{2}-\d{2} \||.*\bRecommendation:)", re.I)


def note_status(text):
    """Status lines a task note keeps (template lines with every option listed are skipped)."""
    out = []
    for line in text.splitlines():
        if (NOTE_STATUS.match(line.strip()) or re.search(r"too easy|out of band|no-go", line, re.I)) and line.count(" | ") < 3:
            line = re.sub(r"[*`]", "", line.strip().lstrip("-> ").strip())
            if line.startswith("|"):
                line = " · ".join(x.strip() for x in line.strip("|").split("|") if x.strip())
            out.append(line[:300])
    return out


def import_notes(c):
    """notes/<owner>-<repo>-pr<N>*.md → the candidate with that number whose owner/repo shares a name token."""
    by_num = {}
    for (k,) in c.execute("SELECT key FROM candidates"):
        by_num.setdefault(k.split("#")[1], []).append(k)
    found = {}
    for f in sorted(NOTES.glob("*.md")):
        m = re.match(r"(.+?)-pr(\d+)\b", f.name)
        if not m:
            continue
        tokens = {t for t in re.split(r"[-_.]", m.group(1).lower()) if len(t) >= 3}
        for k in by_num.get(m.group(2), []):
            hay = re.split(r"[-_./]", k.split("#")[0].lower())
            if tokens & set(hay) or any(t in k.lower() for t in tokens):
                found.setdefault(k, []).append({"file": str(f), "name": f.name, "status": note_status(f.read_text(errors="replace"))})
    for k, notes in found.items():
        c.execute("UPDATE candidates SET notes=? WHERE key=?", (json.dumps(notes), k))
        derive_stage(c, k)
    return sum(len(v) for v in found.values())


def import_spike(c):
    n = 0
    for f in sorted(SPIKE.glob("*.json")):
        try:
            d = json.loads(f.read_text())
        except ValueError:
            continue
        key = norm_key(d.get("pr", ""))
        if not key:
            continue
        probes = {k[len("probe"):] or "text": v for k, v in d.items() if k.startswith("probe")}
        upsert(c, key, judge=d.get("judge") or None, mech=d.get("mech") or None, probes=probes or None)
        c.execute("UPDATE candidates SET source=COALESCE(source,'spike') WHERE key=?", (key,))
        n += 1
    return n


def import_poller(c):
    n = 0
    known = {}
    if (POLLER / "known.txt").exists():
        for l in (POLLER / "known.txt").read_text().splitlines():
            if "|" in l:
                idea, pr = l.split("|")[:2]
                known[norm_key(pr)] = idea
    for key, idea in known.items():
        if key:
            upsert(c, key, helix_idea=idea, source="helix-idea")
            c.execute("UPDATE candidates SET source='helix-idea' WHERE key=?", (key,))
    for f in sorted(POLLER.glob("batch-*.tsv")):
        for row in f.read_text().splitlines():
            p = (row.split("|") + [""] * 5)[:5]
            key = norm_key(p[1])
            if key:
                upsert(c, key, helix_idea=p[0], helix_title=p[4], idea_created=p[3], source="helix-idea")
    lj = POLLER / "latest.json"
    if lj.exists():
        d = json.loads(lj.read_text())
        rank = {e["id"]: e for e in d.get("ranking", [])}
        for cand in d.get("candidates", []):
            key = norm_key(cand.get("pr", ""))
            if key:
                upsert(c, key, screen=cand.get("screen"), rank=rank.get(cand.get("idea")),
                       title=(cand.get("screen") or {}).get("title"))
                n += 1
    bc = POLLER / "backtest-cands.json"
    if bc.exists():
        for key, cand in json.loads(bc.read_text()).items():
            k = norm_key(key)
            if k:
                upsert(c, k, screen=cand.get("screen"), title=(cand.get("screen") or {}).get("title"),
                       diff=cand.get("diff"))
                c.execute("UPDATE candidates SET source=COALESCE(source,'backtest') WHERE key=?", (k,))
                n += 1
    return n


def fetch_titles(c, limit=400):
    """Real PR titles from GitHub (one GraphQL call per 40 PRs) for rows that still lack one."""
    keys = [r[0] for r in c.execute("SELECT key FROM candidates WHERE pr_title IS NULL LIMIT ?", (limit,))]
    got = 0
    for i in range(0, len(keys), 40):
        chunk = keys[i:i + 40]
        parts = []
        for j, k in enumerate(chunk):
            repo, n = k.split("#")
            o, name = repo.split("/")
            parts.append(f'p{j}: repository(owner: {json.dumps(o)}, name: {json.dumps(name)}) '
                         f'{{ pullRequest(number: {int(n)}) {{ title }} }}')
        r = subprocess.run(["gh", "api", "graphql", "-f", "query={" + " ".join(parts) + "}"],
                           capture_output=True, text=True, timeout=120)
        try:
            data = json.loads(r.stdout).get("data") or {}
        except ValueError:
            data = {}
        for j, k in enumerate(chunk):
            t = (((data.get(f"p{j}") or {}).get("pullRequest")) or {}).get("title")
            c.execute("UPDATE candidates SET pr_title=? WHERE key=?", (t or "", k))
            got += bool(t)
    return got


SCREEN = config.RADAR / "screen.py"


def run_screen(key):
    """screen.py --json for one PR (GitHub only, ~5 s, no tokens)."""
    r = subprocess.run([sys.executable, "-I", str(SCREEN), "--json", key], capture_output=True, text=True, timeout=240)
    try:
        return json.loads(r.stdout)
    except ValueError:
        return {"pr": key, "mechanical": "ERROR", "error": (r.stderr or r.stdout)[-300:]}


def cmd_backfill(workers=4):
    import concurrent.futures as cf
    c = connect()
    keys = [r[0] for r in c.execute("SELECT key FROM candidates WHERE screen IS NULL")]
    print(f"screening {len(keys)} PRs with {workers} workers", flush=True)
    done = 0
    with cf.ThreadPoolExecutor(workers) as ex:
        for key, res in zip(keys, ex.map(run_screen, keys)):
            with c:
                upsert(c, key, screen=res)
            done += 1
            if done % 25 == 0:
                print(f"  {done}/{len(keys)}", flush=True)
    print("done", flush=True)



WAS_IDEA = re.compile(r"hard seed|\(avail \d|generated media|helix idea", re.I)


def import_helix(c):
    """Helix queue state per candidate: in the queue (from the last full sync), or gone (claimed or withdrawn)."""
    snap_f = POLLER / "helix-queue.json"
    snap = json.loads(snap_f.read_text()) if snap_f.exists() else None
    in_queue = {}
    if snap:
        for i in snap.get("ideas", []):
            key = norm_key(i.get("pr", ""))
            if key:
                in_queue[key] = i
                upsert(c, key, helix_idea=i.get("id"), helix_title=i.get("title"), idea_created=i.get("created"),
                       helix_drops=str(i.get("drops", "")), helix_state=f"in the queue ({snap['at'][:16]})")
                c.execute("UPDATE candidates SET source=COALESCE(source,'helix-idea') WHERE key=?", (key,))
    gone = {}
    if (POLLER / "gone.txt").exists():
        for l in (POLLER / "gone.txt").read_text().splitlines():
            p = l.split("|")
            if len(p) >= 3 and norm_key(p[2]):
                gone[norm_key(p[2])] = p[0]
    n = 0
    for key, when in gone.items():
        if key not in in_queue and get(c, key):
            c.execute("UPDATE candidates SET helix_state=? WHERE key=?", (f"left the queue {when} (claimed or withdrawn)", key))
            n += 1
    av = POLLER / "avail.json"  # 'who has it?' searches (Helix Check existing work) run by the poller
    if av.exists():
        for key, a in json.loads(av.read_text()).items():
            key = norm_key(key)
            if not key or not get(c, key):
                continue
            when = (a.get("at") or "")[:16].replace("T", " ")
            if a.get("status") == "taken":
                c.execute("UPDATE candidates SET helix_state=? WHERE key=?", (f"taken: {a.get('detail')} (checked {when})", key))
            elif a.get("status") == "free" and key in in_queue:
                c.execute("UPDATE candidates SET helix_state=? WHERE key=?",
                          (f"in the queue ({snap['at'][:16]}) · nobody has it: {a.get('detail')} (checked {when})", key))
    if snap:  # older ideas we saw by hand (scan-ideas) that the last full sync no longer lists
        for r in c.execute("SELECT key, helix_idea, history, source FROM candidates").fetchall():
            k = r["key"]
            if k in in_queue or k in gone:
                continue
            hist = " ".join(h.get("verdict", "") + " " + h.get("title", "") for h in json.loads(r["history"] or "[]"))
            if r["helix_idea"] or r["source"] == "helix-idea" or WAS_IDEA.search(hist):
                c.execute("UPDATE candidates SET helix_state=? WHERE key=?",
                          (f"not in the queue at {snap['at'][:16]} (claimed or withdrawn)", k))
                n += 1
    return n



SEED_LABELS = r"(?:Media:|Root cause:|Screening:|Observed failure|Author review|Issue:|Expected result|Success criteria|Starting material|Constraints|Why the runs)"


def parse_seed(text):
    """Helix seed description -> screening facts (with/without media, why runs failed, root cause)."""
    def grab(pat):
        m = re.search(pat, text, re.S)
        return re.sub(r"\s+", " ", m.group(1)).strip() if m else None
    d = {"kind": "hard seed" if re.search(r"HARD SEED", text) else "generated media" if re.search(r"GENERATED MEDIA", text) else "seed"}
    m = re.search(r"passed (\d+)/(\d+) valid runs with media and (\d+)/(\d+) without media", text)
    if m:
        d["with_media"], d["with_n"], d["without_media"], d["without_n"] = map(int, m.groups())
    m = re.search(r"Opus[\w. ]*?(\d)/(\d)", text[:400]) if "with_media" not in d else None
    if m:
        d["with_media"], d["with_n"] = int(m.group(1)), int(m.group(2))
    d["model"] = grab(r"Screening: ([A-Z][\w. ]+?) passed")
    d["media"] = grab(r"Media: (.+?)\. ")
    d["root_cause"] = grab(r"Root cause: (.+?)(?=\n\s*" + SEED_LABELS + r"|What the media shows|$)")
    d["media_shows"] = grab(r"What the media shows: (.+?)(?=\n\s*" + SEED_LABELS + r"|$)")
    d["observed"] = grab(r"Observed failure[^:]*: (.+?)(?=\n\s*" + SEED_LABELS + r"|$)")
    fails = re.search(r"Why the runs with media failed[^\n]*\n(.+?)(?=\n\s*Media:)", text, re.S)
    d["failures"] = [re.sub(r"\s+", " ", x).strip() for x in re.findall(r"^\s*\w{6,8}: (.+)$", fails.group(1), re.M)] if fails else []
    d["target"] = grab(r"(?:HARD SEED[^\n]*?|)(The task author has to bring it into band[^.]*\.)")
    return {k: v for k, v in d.items() if v not in (None, [], "")}


def import_seeds(c):
    n = 0
    for f in sorted((POLLER / "seeds").glob("*.txt")) if (POLLER / "seeds").exists() else []:
        parts = f.stem.split("__")
        if len(parts) != 3:
            continue
        key = norm_key(f"{parts[0]}/{parts[1]}#{parts[2]}")
        if not key or not get(c, key):
            continue
        t = f.read_text(errors="replace")
        sd = parse_seed(t)
        sd["synced"] = (re.search(r"^synced: (.+)$", t, re.M) or [None, ""])[1]
        sd["file"] = str(f)
        c.execute("UPDATE candidates SET seed=? WHERE key=?", (json.dumps(sd), key))
        derive_stage(c, key)
        n += 1
    return n


def import_features(c):
    """Feature-pilot leads from radar.py --features (triage/radar-features.md): one candidate per row."""
    f = TRIAGE / "radar-features.md"
    if not f.exists():
        return 0
    n = 0
    for line in f.read_text().splitlines():
        m = re.match(r"\|\s*(\d+)\s*\|\s*\[([\w.-]+/[\w.-]+)#(\d+)\]\([^)]*\)\s*\|\s*([^|]*)\|\s*([^|]*)\|\s*([^|]*)\|\s*([^|]*)\|", line)
        if not m:
            continue
        score, repo, num, merged, title, prod, why = m.groups()
        key = f"{repo}#{num}"
        cur = get(c, key)
        upsert(c, key, title=title.strip(), history=[] if cur else [{"date": merged.strip()[:10], "title": "Feature radar",
               "verdict": f"feature lead (radar score {score}): {prod.strip()}; {why.strip()}"[:900], "src": f.name, "what": ""}])
        c.execute("UPDATE candidates SET source='feature' WHERE key=?", (key,))
        n += 1
    return n


TRIAGE_FILE = re.compile(r"^(.+)-(\d{8}-\d{6})\.md$")


def _slug(key):
    return key.replace("/", "-").replace("#", "-pr")


def task_matches(name, key):
    """a Helix task folder name (scalar-scalar-pr8906-..., tanstack-virtual-pr1465, https-github-com-x-y-pull-19751) -> key?"""
    name = name.lower()
    repo, n = key.split("#")[0].split("/")[1].lower(), key.split("#")[1]
    return name.startswith(_slug(key).lower()) or (repo in name and re.search(rf"(pr|pull)-?{n}(\D|$)", name) is not None)


def import_triage(c):
    """triage.sh verdicts (triage/verdict/), manual sheets (triage/manual/), pre-upload gate reports (triage/gate/),
    and the coverage/visibility checks spike json keeps -> the `triage` column (latest verdict wins)."""
    keys = {_slug(r["key"]).lower(): r["key"] for r in c.execute("SELECT key FROM candidates")}
    found = {}
    for f in sorted((TRIAGE / "verdict").glob("*.md")):
        m = TRIAGE_FILE.match(f.name)
        if not m or m.group(1).lower() not in keys:
            continue
        t = f.read_text(errors="replace")
        v = re.search(r"^VERDIKT\s+(\S+)", t, re.M)
        if not v:
            continue
        cat = re.search(r"^Helix kategorija \(ako DROP\):\s*(.+)$", t, re.M)
        why = re.search(r"^- Zašto:\s*(.+)$", t, re.M)
        block = re.search(r"```\n(.*?)```", t, re.S)
        key = keys[m.group(1).lower()]
        rec = {"verdict": v.group(1), "category": (cat.group(1).split("+")[0].strip(" —-") if cat else ""),
               "why": why.group(1).strip()[:400] if why else "", "ts": m.group(2), "file": str(f),
               "block": block.group(1).strip()[:2500] if block else "", "report_only": "report-only" in t[:300]}
        if key not in found or rec["ts"] >= found[key]["ts"]:
            found[key] = rec
    for f in sorted((TRIAGE / "manual").glob("*.md")):
        key = keys.get(f.stem.lower())
        if key:
            found.setdefault(key, {})["manual_sheet"] = str(f)
    for f in sorted((TRIAGE / "gate").glob("*.md")):
        m = TRIAGE_FILE.match(f.name)
        name = (m.group(1) if m else f.stem).lower()
        key = next((k for sl, k in keys.items() if task_matches(name, k)), None)
        if not key:
            continue
        t = f.read_text(errors="replace")
        g = re.search(r"^GATE (READY|NOT READY)", t, re.M)
        rec = found.setdefault(key, {})
        if not rec.get("gate") or (m and m.group(2) >= rec["gate"].get("ts", "")):
            rec["gate"] = {"result": g.group(1) if g else "?", "file": str(f), "ts": m.group(2) if m else "",
                           "fails": re.findall(r"^- FAIL (.+)$", t, re.M)[:6]}
    for f in sorted(SPIKE.glob("*.json")):
        key = keys.get(f.stem.lower())
        if not key:
            continue
        try:
            d = json.loads(f.read_text())
        except ValueError:
            continue
        cov, vis = d.get("coverage") or {}, d.get("visibility") or {}
        if cov or vis:
            rec = found.setdefault(key, {})
            if cov:
                rec["coverage"] = {"gold": len(cov.get("gold_files") or []), "uncovered": cov.get("uncovered") or [],
                                   "untestable": cov.get("untestable_files") or [], "strengthened": bool(cov.get("test_strengthened"))}
            if vis:
                tests = vis.get("tests") or {}
                items = tests.items() if isinstance(tests, dict) else ((t.get("id"), t) for t in tests)
                rec["not_visible"] = [i for i, t in items if isinstance(t, dict) and not t.get("visible")][:10]
    for key, rec in found.items():
        c.execute("UPDATE candidates SET triage=? WHERE key=?", (json.dumps(rec), key))
        derive_stage(c, key)
    return len(found)


def cmd_import():
    c = connect()
    with c:
        a, b, d = import_seen(c), import_spike(c), import_poller(c)
        t = import_triage_md(c)
        ft = fetch_titles(c)
        nn = import_notes(c)
        hx = import_helix(c)
        sn = import_seeds(c)
        import_features(c)
        tr = import_triage(c)
    total = c.execute("SELECT COUNT(*) FROM candidates").fetchone()[0]
    stages = c.execute("SELECT stage, COUNT(*) FROM candidates GROUP BY stage ORDER BY 2 DESC").fetchall()
    print(f"triage records {tr}, seen lines {a}, spike files {b}, poller entries {d}, triage table rows {t}, PR titles fetched {ft}, note files {nn}, helix gone {hx}, seeds {sn}; {total} candidates: "
          + ", ".join(f"{s} {k}" for s, k in stages))


if __name__ == "__main__":
    if sys.argv[1:2] == ["import"]:
        cmd_import()
    elif sys.argv[1:2] == ["backfill"]:
        cmd_backfill()
    else:
        sys.exit(__doc__)
