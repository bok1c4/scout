# scout

Local web tool that decides which GitHub pull request to turn into an AI-training task next, with the reason for every verdict on screen. Python, SQLite, one HTML file.

`ai-systems` · `Python` `SQLite` `JavaScript` · [bok1c4.com](https://bok1c4.com/#work)

![Home: what to take now](docs/screens/home.jpg)

| Candidate | Candidates |
| --- | --- |
| ![One candidate with its proof, who has it and the next step](docs/screens/candidate.jpg) | ![Saved views and filters](docs/screens/candidates.jpg) |
| ![The same page, dark](docs/screens/candidate-dark.jpg) | ![My tasks: keep or drop](docs/screens/mytasks.jpg) |

## What it is

Scout is a local web tool that decides which merged GitHub pull request to turn into the next software-engineering task for training and evaluating AI models on micro1's Helix platform, where I write such tasks. A task starts from a merged GitHub pull request: the bug before the fix, the fix, and tests that tell a correct fix from a wrong one. Most PRs make bad tasks. The fix is too easy for a cheap model, or it cannot be tested fairly, or someone else has already claimed it. Finding out costs time and model credits.

Scout keeps everything known about each candidate PR in one place and answers three questions: is anything worth taking now, what is the next cheap step that would settle a candidate, and is a new idea better than a task I already hold. It sits on top of a pipeline of scripts (a GitHub radar, a mechanical screen, a Docker "spike" that builds the test environment, a kill-test that lets a cheap model try the fix) and reads what they wrote. It can start those scripts, but it never claims or submits anything on Helix: those are my clicks.

It was built in December 2026 and runs on one machine: a Python standard-library HTTP server on `127.0.0.1`, an SQLite file and a single HTML page with no libraries and no build step. Everything shown is computed locally; nothing is sent anywhere except the GitHub reads the screen makes.

## How it works

### Components

```mermaid
flowchart LR
  UI["static/index.html<br/>(one page, hash routes)"]
  SRV["server.py<br/>ThreadingHTTPServer"]
  DB[("scout.db<br/>SQLite")]
  SC["score.py<br/>verdict, next step"]
  MT["mytasks.py<br/>outlook, proof, keep/drop"]
  JB["jobs.py<br/>job queue + budget"]
  IMP["db.py import"]
  subgraph Pipeline["Pipeline scripts (workspace, not in this repo)"]
    RAD["radar / screen"]
    SPK["spike (Docker)"]
    KIL["kill-test / probe"]
  end
  FILES[("triage/, notes/, task folders")]
  BM["bookmarklet in the Helix tab"]

  UI --> SRV
  SRV --> DB
  SRV --> SC
  SRV --> MT
  SRV --> JB --> Pipeline --> FILES
  IMP --> FILES
  IMP --> DB
  BM -- "postMessage: idea list" --> UI -- "/api/helix-sync" --> SRV
```

- **`db.py`** is the store. A candidate is one PR (`owner/repo#N`) and every pipeline stage fills its own JSON column: `screen` (mechanical gates), `rank`, `judge` (the diff reading), `mech` (Docker environment, the PR's tests on base and fix), `probes` (model runs), `history`, `seed` (Helix's own screening). `db.py import` re-reads every file the pipeline wrote and is safe to run again; `db.py backfill` screens every candidate that has no screen yet.
- **`score.py`** turns what is stored into a verdict and one next step. Every point added or taken away carries its reason, so the page can say why a candidate sits where it does. The gates G1–G9 (real fix, bug not a choice, one symptom, two places, not documented, media needed, fair tests, environment, free on Helix) come from my selection rules.
- **`mytasks.py`** puts my open tasks next to the free candidates. It gives each one a proof level (L0 idea, L1 screened, L2 evidence, L3 kill-tested, L4 probed), an outlook from 0 to 100 built only from evidence, and for my own tasks the work already in them, read from the task folder. A free idea is suggested as a swap only when it beats my weakest task by 15 points.
- **`jobs.py`** runs the pipeline from the page, one fixed command per job type. Free jobs (radar, find, screen, re-import) start at once. Docker and model jobs (spike ~$0.25, kill-test ~$1.20, probe ~$5) go through one queue, one Docker run at a time, checked against a $3 daily budget. Every job writes a log; when it ends, Scout re-imports.
- **Triage, manual check and pre-upload gate** (added 2026-12-20). The old spike → kill-test → probe steps are one job now:
  **Triage** (`triage.sh`, ~$3, 15–30 min) builds the environment (Node, or Python with the CI's own service containers such as
  Postgres), writes a fair test and checks that every gold file is covered by it (strengthening it if not), runs Haiku ×4 and,
  only if Haiku survives, Opus ×2, drops failures a recording could never show, and writes one verdict: GO / MAYBE / DROP with
  the Helix unclaim category, or **MANUAL** when the tests cannot run. Scout imports every verdict (`triage/verdict/`) and turns
  it into the next step: GO → check existing work and claim; MAYBE → its one question; DROP → done; MANUAL → the **Manual sheet**
  job (`manual.py`, free), a one-page plan for the 40-minute manual check (`kb/manual-triage.md`, also in the Library).
  **Prewarm** builds only the environment before a match. For a task you hold, **Pre-upload gate** (`prebuild-gate.sh`) runs
  oracle ×3, Helix's checks, Opus ×4 on the local Helix stage and Haiku ×4 through Harbor, all with the media, and reports READY /
  NOT READY, including runs that passed without opening the media. Its result shows on the candidate and in its next step.
- **`server.py`** serves the page and a JSON API (`/api/candidates`, `/api/candidate`, `/api/mytasks`, `/api/snapshot`, `/api/run`, `/api/jobs`, `/api/doc`, …). The only writes it makes are my decision and note on a candidate.
- **`static/index.html`** is the whole interface: Home, Candidates, My tasks, Runs and Library, with saved views, filters kept in the URL, keyboard navigation (`j`/`k`, `/`, `g h`/`g c`/…), and light and dark themes.

### Reading Helix without an API key

Scout holds no Helix credentials: it reads Helix through my own signed-in browser tab. The Runs page offers a bookmarklet. On the Helix Ideas page it fetches the idea list with my session, opens Scout's `#/sync` page and hands the list over with `postMessage`, checking the origin on both sides. Scout stores the snapshot, screens new ideas and, for the few candidates worth it, asks the bookmarklet back for a read-only "who already has this?" search (`scoutCheck` / `scoutAvail` messages). Nothing in Scout can write to Helix.

### One candidate, from idea to verdict

1. The bookmarklet sync puts a new idea in the queue; Scout screens it (GitHub only, no tokens).
2. The candidate shows up in **Needs a diff read** or **Needs a kill-test** with the one missing step and its cost.
3. A spike or kill-test runs from the page. Its log is visible on Runs; when it ends, Scout re-imports.
4. The verdict strip updates: proof level, who has it, outlook, Helix's seed screening, whether it is testable. When two pieces of evidence disagree (a kill-test that "survived" only because the test rejected correct fixes, or a diff reading that says skip while Helix's seed is in the band), the page says so in the strip instead of averaging them.

## Design decisions

- **Reasons inline, never "see file X".** Every number on the page comes with the sentence that produced it. A verdict I cannot check in one glance is one I will not trust when deciding where to spend an hour.
- **Evidence over the old score.** The first version sorted by a "promise score" built from pipeline stages. It put a PR with real evidence at the bottom of the list. The list now sorts by proof level, then outlook; the old score is still shown as "pipeline score" with its parts.
- **An inconclusive kill-test is not a survival.** If at least half of a cheap model's failures are the test rejecting a correct fix, the kill-test proved nothing: outlook gets +5 instead of +25, proof stays at L2 and the next step is "fix the fair test and re-run".
- **One file, no build.** The page is one HTML file with plain JavaScript. It loads instantly, needs nothing installed and can be read top to bottom.
- **Data stays out of the code.** All paths and the Helix pipeline come from `scout.local.json`, which is not in git. The repository holds only code, a mockup and screenshots.
- **Local only.** The server binds to `127.0.0.1`, file reads are limited to the workspace folders, and Helix actions stay manual.

## Running it

Scout needs Python 3.11+ and nothing else to show what is in the database. The jobs need the pipeline scripts in the workspace (`tools/pr-radar`, `tools/ideas-poller`), which are not part of this repository.

```bash
cp scout.example.json scout.local.json   # set the workspace folder and the Helix pipeline
python3 -I db.py import                  # build scout.db from what the pipeline wrote
python3 -I server.py --port 8765         # then open http://127.0.0.1:8765
```

`bin/scout` wraps this: `scout start | stop | restart | status | logs | import | backfill`. With [Herdr](https://github.com/bok1c4/herdr-config) it keeps the server in a background terminal; without it, `scout start` runs it in the foreground.

The redesign was planned on a mockup first: [`docs/mockup/index.html`](docs/mockup/index.html) opens straight from disk, on a snapshot of real candidate data.

## Scaling and next steps

### Known limits

- The jobs call scripts that live outside this repository, so on another machine only the reading side works.
- `/api/candidates` builds every row in Python on each request (about 0.03 s for 356 candidates). Fine at hundreds, not at tens of thousands.
- Kill-tests started by the poller run outside Scout's job queue, so the header's "running" count does not include them; they show up in the activity log.
- A running job shows the tail of its log, not its steps.

### Next steps

- Step chips on Runs (environment built, fair test written, Haiku 2/4) parsed from the job log.
- Tests for `score.py` and `mytasks.py` on fixed candidate records, so a rule change shows which verdicts move.
- Move the pipeline scripts into this repository so the whole loop runs from one checkout.

## Repository layout

```
server.py            HTTP server and JSON API
db.py                SQLite store and the importer
score.py             verdict, next step, gate names
mytasks.py           proof, outlook, keep/drop advice
jobs.py              job queue and daily budget
config.py            paths and Helix settings from scout.local.json
scout.example.json   template for scout.local.json
static/index.html    the whole interface
bin/scout            launcher
docs/screens/        screenshots
docs/mockup/         the redesign mockup with sample data
```
