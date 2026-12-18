"""Scout job runner: runs the pipeline scripts from the UI, one fixed command per job type.

Light jobs (GitHub reads, local imports) start at once. Docker/model jobs (spike, kill-test,
probe) go through one queue so only one Docker run happens at a time, and paid jobs are
checked against the daily budget the poller keeps in triage/poller/state.json.
Every job writes its output to triage/poller/jobs/<id>.log; when it ends, Scout re-imports.
Nothing here touches Helix: Helix is read only through the browser sync (see helix_sync).
"""
import datetime as dt, json, pathlib, queue, re, subprocess, sys, threading, time

SCOUT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(SCOUT))
import config  # noqa: E402

RADAR = config.RADAR
POLLER_PY = config.POLLER_PY
OUT = config.TRIAGE / "poller"
JOBDIR = OUT / "jobs"
REG = JOBDIR / "jobs.json"
DAILY_BUDGET = 3.0
PY = [sys.executable, "-I"]
KEY = re.compile(r"^[\w.-]+/[\w.-]+#\d+$")

# kind -> (label, needs key, heavy (Docker queue), cost estimate USD, argv builder, what it does)
JOBS = {
    "radar":    ("GitHub radar", False, False, 0.0,
                 lambda k: PY + [str(RADAR / "radar.py"), "--hours", "24", "--notify", "99"],
                 "Freshly merged bug fixes (last 24 h) in the watched repos, mechanical gates. Free (GitHub only)."),
    "find":     ("Find PR leads (24 h)", False, False, 0.0,
                 lambda k: PY + [str(RADAR / "find.py"), "--mode", "wider", "--hours", "24", "--harness", "none", "--compact"],
                 "Wider one-pass search over the watched repos for the last 24 h, no AI. Free."),
    "backfill": ("Screen unscreened", False, False, 0.0,
                 lambda k: PY + [str(SCOUT / "db.py"), "backfill"],
                 "Runs screen.py for every candidate without a screen. Free (GitHub only)."),
    "import":   ("Re-import", False, False, 0.0,
                 lambda k: PY + [str(SCOUT / "db.py"), "import"],
                 "Re-reads poller, spike, probe, triage tables and notes into the database. Free."),
    "spike":    ("Spike", True, True, 0.25,
                 lambda k: PY + [str(RADAR / "spike.py"), k],
                 "Diff reading (Opus) + Docker test environment with the PR's tests on base and gold."),
    "kill":     ("Kill-test", True, True, 1.2,
                 lambda k: PY + [str(POLLER_PY), "kill", k],
                 "Fair test (Opus) + 4 Haiku runs; 2+ passes = too easy."),
    "probe":    ("Probe 4+4", True, True, 5.0,
                 lambda k: PY + [str(RADAR / "probe.py"), k, "--runs-cheap", "4", "--runs-opus", "4", "--reuse-test", "--tag", "x44"],
                 "4 Haiku + 4 Opus runs against the fair test: the band check before claiming."),
}

_lock = threading.Lock()
_heavy = queue.Queue()
_procs = {}


def now():
    return dt.datetime.now().astimezone()


def _load():
    try:
        return json.loads(REG.read_text())
    except (OSError, ValueError):
        return []


def _save(jobs):
    JOBDIR.mkdir(parents=True, exist_ok=True)
    tmp = REG.with_suffix(".tmp")
    tmp.write_text(json.dumps(jobs[-200:], indent=1))
    tmp.replace(REG)


def _update(jid, **kw):
    with _lock:
        jobs = _load()
        for j in jobs:
            if j["id"] == jid:
                j.update(kw)
        _save(jobs)


def spent_today():
    try:
        st = json.loads((OUT / "state.json").read_text())
    except (OSError, ValueError):
        return 0.0
    return float(st.get("spend", {}).get(f"{now():%Y-%m-%d}", 0))


def add_spend(cost):
    f = OUT / "state.json"
    with _lock:
        try:
            st = json.loads(f.read_text())
        except (OSError, ValueError):
            st = {}
        day = f"{now():%Y-%m-%d}"
        st.setdefault("spend", {})[day] = round(st["spend"].get(day, 0) + cost, 3)
        f.write_text(json.dumps(st, indent=1))


def catalogue():
    return [{"kind": k, "label": v[0], "needs_key": v[1], "heavy": v[2], "cost": v[3], "what": v[5]} for k, v in JOBS.items()]


def submit(kind, key=None, force=False):
    if kind not in JOBS:
        return {"error": f"unknown job {kind}"}
    label, needs_key, heavy, cost, argv, _ = JOBS[kind]
    if needs_key and not (key and KEY.match(key)):
        return {"error": "this job needs a PR key like owner/repo#123"}
    if cost and spent_today() + cost > DAILY_BUDGET and not force:
        return {"error": f"daily budget: ${spent_today():.2f} of ${DAILY_BUDGET:.0f} spent, this job costs ~${cost:.2f}",
                "budget": True}
    with _lock:
        jobs = _load()
        if any(j["kind"] == kind and j.get("key") == key and j["status"] in ("queued", "running") for j in jobs):
            return {"error": f"{label} for {key or 'all'} is already queued or running"}
        jid = f"{now():%Y%m%d-%H%M%S}-{kind}"
        jobs.append({"id": jid, "kind": kind, "label": label, "key": key, "cost": cost, "status": "queued",
                     "queued": now().isoformat(timespec="seconds"), "log": str(JOBDIR / f"{jid}.log")})
        _save(jobs)
    if heavy:
        _heavy.put(jid)
    else:
        threading.Thread(target=_run, args=(jid,), daemon=True).start()
    return {"ok": True, "id": jid, "queued_behind": _heavy.qsize() - 1 if heavy else 0}


def _run(jid):
    j = next((x for x in _load() if x["id"] == jid), None)
    if not j or j["status"] != "queued":
        return
    label, _, heavy, cost, argv, _ = JOBS[j["kind"]]
    _update(jid, status="running", started=now().isoformat(timespec="seconds"))
    t0 = time.time()
    with open(j["log"], "w") as log:
        log.write(f"$ {' '.join(argv(j.get('key')))}\n\n")
        log.flush()
        p = subprocess.Popen(argv(j.get("key")), stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             cwd=str(RADAR), start_new_session=True)
        _procs[jid] = p
        rc = p.wait()
    _procs.pop(jid, None)
    status = "stopped" if rc < 0 else ("done" if rc == 0 else "failed")
    if cost and j["kind"] != "kill":            # the poller books its own kill-test cost
        add_spend(_cost_from_log(j["log"]) or cost)
    if j["kind"] not in ("import",):
        subprocess.run(PY + [str(SCOUT / "db.py"), "import"], capture_output=True, timeout=600)
    if j["kind"] in ("radar", "find") and rc == 0:   # new leads: screen them right away (GitHub only, free)
        with open(j["log"], "a") as log:
            log.write("\n--- screening new leads ---\n")
            log.flush()
            subprocess.run(PY + [str(SCOUT / "db.py"), "backfill"], stdout=log, stderr=subprocess.STDOUT, timeout=3600)
    _update(jid, status=status, rc=rc, ended=now().isoformat(timespec="seconds"), secs=int(time.time() - t0),
            tail=_tail(j["log"], 6))


def _cost_from_log(path):
    try:
        t = pathlib.Path(path).read_text(errors="replace")
    except OSError:
        return 0
    return round(sum(float(x) for x in re.findall(r"\(\$(\d+\.\d+)\)", t)), 3)


def _tail(path, n):
    try:
        return pathlib.Path(path).read_text(errors="replace").splitlines()[-n:]
    except OSError:
        return []


def stop(jid):
    p = _procs.get(jid)
    if p:
        import os, signal
        os.killpg(p.pid, signal.SIGTERM)
        return {"ok": True}
    jobs = _load()
    for j in jobs:
        if j["id"] == jid and j["status"] == "queued":
            _update(jid, status="cancelled")
            return {"ok": True}
    return {"error": "not running"}


def listing():
    jobs = _load()
    for j in jobs:
        if j["status"] == "running":
            j["tail"] = _tail(j["log"], 6)
    return {"jobs": list(reversed(jobs[-60:])), "catalogue": catalogue(), "spent": spent_today(),
            "budget": DAILY_BUDGET, "queue": _heavy.qsize()}


def _worker():
    while True:
        jid = _heavy.get()
        try:
            _run(jid)
        except Exception as e:  # keep the queue alive
            _update(jid, status="failed", error=str(e)[:300])


def start():
    """Mark jobs left 'running' by an earlier server as interrupted, re-queue queued ones, start the worker."""
    with _lock:
        jobs = _load()
        for j in jobs:
            if j["status"] == "running":
                j["status"] = "interrupted"
        _save(jobs)
    for j in jobs:
        if j["status"] == "queued":
            if JOBS[j["kind"]][2]:
                _heavy.put(j["id"])
            else:
                threading.Thread(target=_run, args=(j["id"],), daemon=True).start()
    threading.Thread(target=_worker, daemon=True).start()
