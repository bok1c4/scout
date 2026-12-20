"""Where Scout finds its data, and which Helix pipeline it reads.

Nothing here is a secret, but it is specific to one workspace, so it is kept out of git:
copy scout.example.json to scout.local.json and fill it in. SCOUT_WORKSPACE overrides "workspace".
Every path in the file is relative to the workspace unless it starts with / or ~.
"""
import json, os, pathlib

HERE = pathlib.Path(__file__).resolve().parent
_f = HERE / "scout.local.json"
_c = json.loads(_f.read_text()) if _f.exists() else {}

WORKSPACE = pathlib.Path(os.path.expanduser(os.environ.get("SCOUT_WORKSPACE") or _c.get("workspace") or "~/scout-workspace"))


def path(key, default):
    p = os.path.expanduser(_c.get("paths", {}).get(key, default))
    return pathlib.Path(p) if os.path.isabs(p) else WORKSPACE / p


TRIAGE = path("triage", "triage")                       # seen.txt, verdict tables, spike/, poller/
NOTES = path("notes", "notes")                          # per-PR notes: <owner>-<repo>-pr<N>*.md
KB = path("kb", "kb")                                   # the selection rules and reference docs
SCRATCH = path("scratch", "scratch/spike")              # spike and probe work folders
TASKS = path("tasks", "tasks")                          # your claimed task folders
RADAR = path("radar", "tools/pr-radar")                 # radar.py, screen.py
POLLER_PY = path("poller", "tools/ideas-poller/poller.py")

DOCS = {k: path("doc_" + k, v) for k, v in {
    "selection": "kb/task-selection.md", "gold": "kb/gold-examples.md", "anchors": "tools/ideas-poller/anchors.md",
    "slack": "kb/slack-analysis.md", "review": "kb/review-outcomes.md", "manual": "kb/manual-triage.md",
    "blueprint": "~/Work/micro-1/blueprint-40min-triage.md"}.items()}

_h = _c.get("helix", {})
# What the page needs: links into Helix and the bookmarklet that reads the idea list (see static/index.html).
CLIENT = {"helix_origin": _h.get("origin", "https://helix.example.com"),
          "helix_api": _h.get("api", "https://api.helix.example.com"),
          "pipeline": _h.get("pipeline", "00000000-0000-0000-0000-000000000000"),
          "domain": _h.get("domain", "")}
