# scout

Local web tool that decides which GitHub pull request to turn into an AI-training task next, with the reason for every verdict on screen. Python, SQLite, one HTML file.

`ai-systems` · `Python` `SQLite` `JavaScript` · [bok1c4.com](https://bok1c4.com/#work)

![One candidate: what is known, who has it, and the one next step](docs/screens/candidate.jpg)

| Triage verdict | Candidates |
| --- | --- |
| ![A triage verdict on the candidate page: GO, the model runs behind it and test coverage](docs/screens/triage.jpg) | ![Saved views: Take now, Triage GO, Needs triage, Manual check and the rest](docs/screens/candidates.jpg) |
| **My tasks** | **Runs** |
| ![My tasks: keep, watch or drop, with the evidence](docs/screens/mytasks.jpg) | ![Runs: recent jobs, spend against the daily budget, Helix sync](docs/screens/runs.jpg) |
| **Home** | **Dark** |
| ![Home, with a Helix sync that is nine days old: the page says so first](docs/screens/home.jpg) | ![The candidate page, dark](docs/screens/candidate-dark.jpg) |

More: [Library](docs/screens/library.jpg) · [Home, dark](docs/screens/home-dark.jpg)

## What it is

I write software-engineering tasks that are used to train and evaluate AI coding models, on micro1's Helix platform. Every task is built from a real, merged GitHub pull request. Scout is the tool that tells me which pull request to pick next, and why.

It is a web page that runs on my own machine. It keeps everything known about each candidate pull request in one place and answers three questions:

1. Is anything worth taking right now?
2. For a candidate that is not settled yet, what is the one next step that would settle it, and what does that step cost?
3. Is a new idea better than a task I already hold?

Scout reads and advises. It can start the scripts that test a candidate, but it never claims or submits anything on Helix: those stay my clicks.

It was built in December 2026: a Python standard-library HTTP server on `127.0.0.1`, an SQLite file and a single HTML page with no libraries and no build step. Everything shown is computed locally; nothing is sent anywhere except the GitHub reads the screen makes.

## The problem

### What a task is

A task takes one bug that a real project fixed and asks a model to fix it again, without seeing the real fix.

```mermaid
flowchart LR
  PR["Merged pull request<br/>on GitHub"]
  subgraph Task["One task"]
    direction TB
    BASE["The code before the fix"]
    ASK["A short report of what a user saw,<br/>plus a screenshot or recording (the media)"]
    TESTS["Hidden tests that tell<br/>a correct fix from a wrong one"]
    GOLD["The real fix (the gold patch),<br/>never shown to the model"]
  end
  MODEL["A model<br/>writes its own fix"]
  GRADE{"Tests pass?"}
  PR --> Task
  BASE --> MODEL
  ASK --> MODEL
  MODEL --> GRADE
  TESTS --> GRADE
  GOLD -. "proves the task can be solved" .-> TESTS
```

### Why most pull requests make bad tasks

A task is only useful at the right difficulty. Helix measures that by letting two kinds of model try it four times each: a cheap one (Claude Haiku) and a frontier one (Claude Opus). The range it accepts is called **the band**.

```mermaid
flowchart LR
  EASY["Too easy<br/>the cheap model fixes it<br/>2 or more times out of 4"]
  BAND["In the band<br/>cheap model: at most 1 of 4<br/>frontier model: 1 or 2 of 4"]
  HARD["Too hard<br/>the frontier model<br/>never fixes it"]
  EASY --- BAND --- HARD
  classDef bad fill:#fde2e2,stroke:#c0392b,color:#5b1a12
  classDef good fill:#dff3e4,stroke:#2e8b57,color:#12381f
  class EASY,HARD bad
  class BAND good
```

Difficulty is one way to fail. There are four more:

- **The tests are not fair.** The pull request's own tests often accept only the exact fix its author wrote and reject other correct ones. Then a model that solved the bug is marked wrong.
- **The media is not needed.** These tasks are multimodal: the screenshot or recording is supposed to carry something the words do not. If a model can fix the bug from the words alone, the media adds nothing.
- **The environment cannot be built.** The project's tests have to run in a Docker container, before and after the fix.
- **Someone else already has it.** Another author claimed the same pull request.

Most pull requests fail at least one of these. On 2026-12-28 Scout knew 737 candidates, and 428 of them had been rejected by the first free check alone. Finding out the rest costs time and model credits, so the order of the checks matters: free ones first, paid ones only for what survives.

### Words used here

| Word | Meaning |
| --- | --- |
| **Helix** | micro1's platform where tasks are claimed, built, checked and reviewed. |
| **Idea** | A pull request Helix suggests as a possible task. Ideas wait in a queue until an author claims one. |
| **Candidate** | Any pull request Scout knows about: a Helix idea, or one my own GitHub search found. Written `owner/repo#N`. |
| **Gold patch** | The real fix from the pull request. |
| **Fair test** | A test that passes for every correct fix and fails for a wrong one, not only for the gold patch. |
| **Media** | The screenshot or recording of the bug that goes with the task. |
| **Cheap / frontier model** | Claude Haiku / Claude Opus. |
| **The band** | The accepted difficulty: cheap model at most 1 pass in 4, frontier model 1 or 2 in 4. |
| **Seed** | Helix's own first screening of an idea: a few frontier runs, with the media and without. |
| **Screen** | Scout's free first check: nine mechanical gates, G1–G9, read from GitHub. |
| **Triage** | One paid run that tests a candidate end to end and ends in one verdict. Explained [below](#triage). |
| **Kill-test** | The cheap-model part on its own: if Haiku fixes it 2 or more times in 4, the candidate is "killed". |

## How a candidate moves through Scout

Every candidate follows the same path. The cheap steps come first, each step either rejects the candidate with a reason or passes it on, and the two steps that touch Helix are done by hand.

```mermaid
flowchart TD
  Q["Helix idea queue<br/>read through my own browser tab"]
  R["GitHub radar<br/>my own search of watched repos"]
  S{"Screen<br/>free, about 10 s<br/>gates G1–G9"}
  T{"Triage<br/>about $3, 15–30 min"}
  MAYBE["Read the verdict,<br/>answer its one question"]
  MAN{"Manual check<br/>by hand, 40 min"}
  CLAIM["Check existing work,<br/>then claim on Helix<br/>my click"]
  BUILD["Build the task:<br/>report, media, tests"]
  GATE{"Pre-upload gate<br/>30–90 min"}
  UP["Upload to Helix<br/>my click"]
  DONE["Done: rejected,<br/>with the reason on screen"]

  Q --> S
  R --> S
  S -- "fails a gate" --> DONE
  S -- "passes" --> T
  T -- "DROP" --> DONE
  T -- "MAYBE" --> MAYBE -- "rerun" --> T
  T -- "MANUAL" --> MAN
  T -- "GO" --> CLAIM
  MAN -- "no" --> DONE
  MAN -- "yes" --> CLAIM
  CLAIM --> BUILD --> GATE
  GATE -- "NOT READY" --> BUILD
  GATE -- "READY" --> UP

  classDef mine fill:#e6e9fb,stroke:#3b52d9,color:#1a2466
  classDef stop fill:#f1f1ee,stroke:#8a8a85,color:#33332f
  class CLAIM,UP mine
  class DONE stop
```

Each step has a view on the Candidates page, so the list always shows what is waiting where:

| Where the candidate is | View in Scout | What I do there |
| --- | --- | --- |
| Screened, not tested yet | **Needs triage** | Press **Run triage** |
| Triage said GO | **Triage GO** | Check existing work on Helix, then claim |
| Triage said MANUAL | **Manual check** | Make the manual sheet and follow it |
| Claimed by me, or with Helix review | **Mine** | Build, then run the pre-upload gate |
| Rejected at any step | **Done** | Nothing: the reason is kept |
| Left the Helix queue | **Maybe claimed** | Check before spending anything |

Three more views cut across these. **Take now** holds only what is free on Helix and has already survived a kill-test. **Features** is a pilot for pull requests that add a feature instead of fixing a bug. **All** is everything.

## Triage

Triage is the step that answers "is this pull request worth my hours?" in one run. It builds the project, writes a test, lets both kinds of model try the fix, and ends in one word: **GO**, **MAYBE**, **DROP** or **MANUAL**.

Before 2026-12-20 this was three separate paid steps that I started one after another (a "spike", a "kill-test" and a "probe"), deciding after each whether the next was worth its cost. Triage runs them as one job and stops as early as it can.

### What one triage run does

```mermaid
flowchart TD
  A["1 · Environment<br/>build the project in Docker,<br/>run its tests before and after the fix"]
  F["2 · Fair test<br/>Opus writes a test that<br/>accepts any correct fix"]
  K["3 · Coverage<br/>undo the fix one file at a time:<br/>the test must fail each time"]
  B["4 · Cheap model<br/>Haiku × 4, words alone"]
  C["5 · Frontier model<br/>Opus × 2, words alone"]
  MANUAL(["MANUAL<br/>the tools cannot test it"])
  MAYBE(["MAYBE<br/>one open question"])
  DROP(["DROP<br/>too easy"])
  GO(["GO<br/>in the band"])
  GOQ(["GO?<br/>may be too hard"])

  A -- "tests cannot run" --> MANUAL
  A --> F
  F -- "no valid test" --> MAYBE
  F --> K --> B
  B -- "2 or more pass" --> DROP
  B -- "0 or 1 pass" --> C
  C -- "both pass" --> DROP
  C -- "one passes" --> GO
  C -- "none pass" --> GOQ

  classDef go fill:#dff3e4,stroke:#2e8b57,color:#12381f
  classDef drop fill:#fde2e2,stroke:#c0392b,color:#5b1a12
  classDef maybe fill:#fdf0d5,stroke:#b7791f,color:#4a3208
  classDef manual fill:#e6e9fb,stroke:#3b52d9,color:#1a2466
  class GO,GOQ go
  class DROP drop
  class MAYBE maybe
  class MANUAL manual
```

Three things in this picture need a sentence each:

- **Why "from the words alone".** In triage the models get the user's report as text, without the media. If they can fix the bug that way, the media is not needed and the task is too easy. The media comes back in at the pre-upload gate.
- **Why the test is checked before any model runs.** A weak test makes an easy bug look hard and a hard one look easy. Step 3 removes the fix from one production file at a time and expects the test to fail each time. If it does not, that file is not really tested, and Opus adds the missing cases.
- **Why it stops early.** Haiku stops at its second pass, and Opus runs only if Haiku failed. An easy candidate costs about $1.50; a full run can reach $5.

Two rules keep the verdict honest. A run that fails only on something a recording could never show counts as a pass, because a fair task would not grade that. And when a pass or a failure looks like the test's fault (a model fixed only half of the files the gold patch touches and still passed, or a correct fix was rejected), the verdict is MAYBE with that one question, not a guess.

### The four verdicts

| Verdict | What happened | Next step Scout shows |
| --- | --- | --- |
| **GO** | Haiku passed at most once in 4, Opus once in 2. | Check existing work on Helix and claim. After building, run the pre-upload gate. |
| **GO?** | Same, but Opus never passed. Worth it only if what Opus missed is fair and the media can show it. | The same, after reading what it missed. |
| **MAYBE** | The run could not decide: one named question about the test or the runs. | Read the verdict, answer the question, rerun on the same test (about 20 min). |
| **DROP** | Too easy: Haiku passed twice or more, or Opus passed both times. | Done. The verdict names the Helix category to give if I had already claimed it. |
| **MANUAL** | The tools could not get the project's tests running. This says nothing about the task itself. | Make the manual sheet and check by hand. |

The verdict is a short text file in `triage/verdict/`. Scout imports it and shows it as a card on the candidate page: the pass counts, how many gold files the test covers, what was left out as not visible, and links to the verdict file, the manual sheet and the gate report.

### Around triage

| Job | Script | Cost | What it is for |
| --- | --- | --- | --- |
| **Triage** | `triage.sh` | ~$3, 15–30 min | The verdict above. |
| **Prewarm** | `triage.sh --prewarm` | ~$0.25 | Builds only the environment, so a later triage starts at the fair test. Useful as soon as an idea passes the screen. |
| **Manual sheet** | `manual.py` | free | For MANUAL: one page with why the tools failed, the diff reading, the gold files, how the project's CI runs its tests and the commands to try. |
| **Pre-upload gate** | `prebuild-gate.sh` | subscription, 30–90 min | For a task I hold: is it ready to upload? |

**The manual check** is triage done by hand in the same 40 minutes, following `kb/manual-triage.md` (also in the Library): answer five questions on paper from the diff and the issue, get the pull request's tests running by hand, give one Haiku and one Opus session a try from the words alone, and write the verdict in the same format.

**The pre-upload gate** is the last check before a finished task goes to Helix. It runs in the task folder, with the media this time:

1. Helix status and static checks: the media is there and referenced, nothing Helix would refuse.
2. The gold patch three times. It must pass every time, which rules out flaky tests.
3. Helix's own checks, run locally.
4. Opus × 4 and Haiku × 4 on the finished task.
5. A report per run: passed or not, and whether the model opened the media at all.

The result is **READY** or **NOT READY** against the band, and it flags runs that passed without looking at the media. It never uploads and changes no task file.

The older spike, kill-test and probe jobs are still under **More actions** on a candidate, and their results still count as evidence.

## How Scout decides what to show

Scout does not add a score of its own on top of the evidence. It reads what the steps above wrote and applies fixed rules, and every point carries the sentence that produced it.

- **Next step.** One per candidate, with its cost. A triage verdict, when there is one, decides it; otherwise the furthest step the candidate has reached does.
- **Proof level**, 0 to 4, for ideas that are free on Helix: 0 no evidence, 1 evidence but testable only on a GPU, 2 evidence and testable, 3 survived the kill-test, 4 survived and nobody has it (checked in the last 6 hours).
- **Outlook**, 0 to 100, built only from evidence: Helix's seed result, the kill-test, whether the tests run without a browser, whether the fix spans more than one place.
- **Keep or drop.** My open tasks sit next to the free ideas. A free idea is suggested as a swap only when it is at proof level 4 and beats my weakest task by 15 outlook points.
- **Disagreement is shown, not averaged.** When two pieces of evidence contradict each other (a kill-test that "survived" only because the test rejected correct fixes, or my diff reading saying skip while Helix's seed is in the band), the page says so in a banner.

## How it is built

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
    TRI["triage.sh<br/>(Docker, Haiku, Opus)"]
    MAN["manual.py"]
    GATE["prebuild-gate.sh"]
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

The scripts write files; Scout imports the files into SQLite and computes everything else on request. That is why a job always ends with a re-import, and why the import is safe to run again.

- **`db.py`** is the store. A candidate is one pull request and every pipeline stage fills its own JSON column: `screen` (the gates), `rank`, `judge` (the diff reading), `mech` (Docker environment, the tests on base and fix), `probes` (model runs), `triage` (the latest verdict, its manual sheet and gate report), `history`, `seed` (Helix's own screening). `db.py import` re-reads every file the pipeline wrote; `db.py backfill` screens every candidate that has no screen yet.
- **`score.py`** turns what is stored into a verdict and one next step. The gates G1–G9 (real fix, bug not a choice, one symptom, two places, not documented, media needed, fair tests, environment, free on Helix) come from my selection rules.
- **`mytasks.py`** computes proof level and outlook, and reads the work already in my task folders for the keep-or-drop advice.
- **`jobs.py`** runs the pipeline from the page, one fixed command per job type. Free jobs (radar, find, feature search, screen, re-import, manual sheet) start at once. Docker and model jobs go through one queue, one Docker run at a time, and paid ones are checked against the daily budget. The budget is the limit the poller already enforces, read from its source on every call, so one edit changes both.
- **`server.py`** serves the page and a JSON API (`/api/candidates`, `/api/candidate`, `/api/mytasks`, `/api/snapshot`, `/api/run`, `/api/jobs`, `/api/doc`, `/api/file`, …). What it stores of mine is a decision and a note on a candidate; besides that it caches diffs and keeps the last Helix snapshot.
- **`static/index.html`** is the whole interface: Home, Candidates, My tasks, Runs and [Library](docs/screens/library.jpg), with saved views, filters kept in the URL, keyboard navigation (`j`/`k`, `/`, `g h`/`g c`/…), and light and dark themes.

### Reading Helix without an API key

Scout holds no Helix credentials. It reads Helix through my own signed-in browser tab, with a bookmarklet that the Runs page offers.

```mermaid
sequenceDiagram
  actor Me
  participant H as Helix tab (signed in)
  participant P as Scout sync page
  participant S as Scout server (127.0.0.1)
  Me->>H: click the "Scout sync" bookmark
  H->>H: fetch the idea list with my session
  H->>P: open Scout, postMessage the list
  P->>S: POST /api/helix-sync
  S->>S: store the snapshot, screen new ideas
  S-->>P: up to 8 candidates worth checking
  P->>H: scoutCheck: who already has these?
  H->>H: read-only search on Helix
  H->>P: scoutAvail: the answers
  P->>S: POST /api/avail
```

Both sides check the origin of every message. Nothing in Scout can write to Helix.

A snapshot older than 45 minutes turns the header pill amber, and Home leads with a warning, because "nobody has it" may no longer be true.

## Design decisions

- **Reasons inline, never "see file X".** Every number on the page comes with the sentence that produced it. A verdict I cannot check in one glance is one I will not trust when deciding where to spend an hour.
- **One run, one verdict.** Three steps meant three decisions about whether the next one was worth its cost, and half-settled candidates in between. Triage costs more per run than a spike, but it ends in GO, MAYBE, DROP or MANUAL, and each of those has exactly one next step.
- **Evidence over the old score.** The first version sorted by a "promise score" built from pipeline stages. It put a pull request with real evidence at the bottom of the list. The list now sorts by proof level, then outlook; the old score is still shown as "pipeline score" with its parts.
- **An inconclusive kill-test is not a survival.** If at least half of a cheap model's failures are the test rejecting a correct fix, the kill-test proved nothing: outlook gets +5 instead of +25, proof stays at level 2 and the next step is "fix the fair test and re-run".
- **A tool that cannot run the tests says so.** MANUAL is a verdict of its own, with a sheet for the hand check, instead of a failed job or a silent "untestable".
- **One file, no build.** The page is one HTML file with plain JavaScript. It loads instantly, needs nothing installed and can be read top to bottom.
- **Data stays out of the code.** Paths and the Helix pipeline come from `scout.local.json`, which is not in git. The repository holds only code, a mockup and screenshots.
- **Local only.** The server binds to `127.0.0.1`, file reads are limited to the workspace folders, and Helix actions stay manual.

## Running it

Scout needs Python 3.11+ and nothing else to show what is in the database. The jobs need the pipeline scripts in the workspace (`tools/pr-radar`, `tools/ideas-poller`), which are not part of this repository.

```bash
cp scout.example.json scout.local.json   # set the workspace folder and the Helix pipeline
python3 -I db.py import                  # build scout.db from what the pipeline wrote
python3 -I server.py --port 8765         # then open http://127.0.0.1:8765
```

`bin/scout` wraps this: `scout start | stop | restart | status | logs | import | backfill`. With [Herdr](https://github.com/bok1c4/herdr-config) it keeps the server in a background terminal; without it, `scout start` runs it in the foreground.

The redesign was planned on a mockup first: [`docs/mockup/index.html`](docs/mockup/index.html) opens straight from disk, on a snapshot of real candidate data. It predates triage, so it still shows the spike and kill-test steps.

## Scaling and next steps

### Known limits

- The jobs call scripts that live outside this repository, so on another machine only the reading side works.
- Two paths are still fixed in the code instead of `scout.local.json`: the poller source that `jobs.py` reads the daily budget from, and the triage blueprint shown in the Library (`config.py`).
- `/api/candidates` builds every row in Python on each request and sends all of them: about 0.1 s and 1.3 MB for 737 candidates. Fine at hundreds, not at tens of thousands.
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
