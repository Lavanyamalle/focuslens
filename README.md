# FocusLens

**A multi-cloud FinOps prototype built on the [FOCUS](https://focus.finops.org/) open billing specification.**
It covers the FinOps Framework's *Understand Usage & Cost* domain end-to-end: ingest
synthetic AWS / Azure / GCP billing → normalize to one FOCUS dataset over partitioned
Parquet → query with DuckDB → show a Streamlit dashboard (spend + provider filter, tag
allocation + coverage %, anomaly feed) → a daily 08:00 job detects cost spikes, has an
LLM explain them, and posts to a webhook.

**Synthetic data only · $0 to run · local-first.** The repo is the portfolio piece; the
running demo is the proof.

![FocusLens demo — dashboard surfaces and a webhook alert](docs/demo.gif)

---

## What it is (30 seconds)

Every cloud bills differently. **FOCUS** is an open standard schema for billing data,
so if your tool reads FOCUS columns (`BilledCost`, `ProviderName`, `ServiceName`…), the
*same code works for every cloud* — multi-cloud becomes a filter, not three parsers.

FocusLens takes three synthetic *native-shaped* exports (AWS CUR-like, Azure export-like,
GCP billing-like), normalizes them **once** into a single FOCUS 1.2 dataset, and builds
the whole *Understand* domain on top of that one dataset:

- **Allocation** — spend by team / environment, and an **allocation coverage %** that
  names how much spend is untagged (unowned).
- **Reporting** — daily trends, top movers, period comparisons.
- **Anomaly management** — a z-score detector finds cost spikes, an LLM explains each in
  plain English (with a templated fallback so it works offline), and the results are
  persisted, surfaced in the dashboard, delivered to a webhook, and **run automatically
  at 08:00**.

---

## Architecture

```mermaid
flowchart LR
    subgraph ingest["1 · Ingest — synthetic native exports"]
        A1["AWS<br/>(CUR-like)"]
        A2["Azure<br/>(export-like)"]
        A3["GCP<br/>(billing-like)"]
    end

    N["2 · Normalize — ingest/normalize.py<br/>map each native shape → FOCUS 1.2 core (12 cols)<br/><b>[R2]</b> reconcile: Σ BilledCost per provider = native total"]
    P[("3 · Parquet — data/focus/BillingMonth=*<br/>month-partitioned, columnar")]

    subgraph query["4 · DuckDB query modules — analytics/ (all SQL lives here)"]
        Q1["allocation.py<br/>spend-by-* + coverage %"]
        Q2["reporting.py<br/>trends · movers · periods"]
        Q3["detection.py<br/>z-score anomalies (z &gt; 3)"]
    end

    subgraph dash["5 · Streamlit dashboard — dashboard/app.py (imports functions · no SQL)"]
        D1["Overview<br/>+ provider filter"]
        D2["Allocation<br/>+ coverage meter"]
        D3["Anomaly feed"]
    end

    subgraph job["6 · Daily 08:00 — Windows Task Scheduler"]
        J1["daily.py<br/>orchestrator (chdir to repo root)"]
        J2["explain.py (subprocess)<br/>detect → explain → persist"]
    end

    G["Groq LLM (llama-3.3-70b)<br/>templated fallback <b>[R5]</b>"]
    S[("anomalies store <b>[R4]</b><br/>data/anomalies/anomalies.parquet<br/>idempotent upsert on anomaly_id")]
    W["Webhook<br/>Slack / webhook.site"]

    A1 --> N
    A2 --> N
    A3 --> N
    N --> P
    P --> Q1
    P --> Q2
    P --> Q3
    Q2 --> D1
    Q1 --> D2
    Q3 --> J2
    J1 -->|runs| J2
    J2 <-->|explain| G
    J2 -->|persist| S
    S --> D3
    J1 -->|POST worst-first summary| W
```

A fuller walkthrough is in [`docs/architecture.md`](docs/architecture.md); the *why*
behind each choice is in [`docs/design-decisions.md`](docs/design-decisions.md).

---

## Quickstart (Windows · PowerShell)

```powershell
# 1. Clone and enter the repo
git clone <your-repo-url> focuslens
cd focuslens

# 2. Create and activate a virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1          # prompt should now show (.venv)

# 3. Install pinned dependencies
pip install -r requirements.txt

# 4. Generate synthetic billing data (seeded — byte-identical every run)
python ingest\generators.py           # writes native exports + ground truth into data\

# 5. Normalize to one FOCUS dataset + partitioned Parquet (runs the [R2] reconciliation)
python ingest\normalize.py            # expect: reconciliation PASS x3, Parquet written

# 6. (optional) Run the query modules directly to see the views print
python analytics\allocation.py        # spend-by-* + coverage %
python analytics\reporting.py         # trends, movers, period comparisons
python analytics\detection.py         # z-score anomalies, graded vs ground truth (PASS)

# 7. Launch the dashboard
streamlit run dashboard\app.py        # opens http://localhost:8501
```

`data/` is git-ignored and fully rebuildable — steps 4–5 regenerate it from scratch.

### The daily anomaly job

The job detects → explains → persists → delivers. It runs fine with **nothing
configured** (templated explanations, delivery skipped) — that's the offline demo path.

```powershell
python jobs\daily.py                  # detect → explain → persist to the store → (deliver)
```

Two optional environment variables enable the live paths (per session):

```powershell
$env:GROQ_API_KEY = "…"               # live LLM explanations (else: templated fallback [R5])
$env:WEBHOOK_URL  = "https://webhook.site/your-unique-id"   # Slack incoming webhook or webhook.site
```

### Schedule it at 08:00 (Task Scheduler)

Build the run-target as a variable first (robust against quote-parsing), then register:

```powershell
$repo = "C:\path\to\focuslens"
$tr   = '"' + "$repo\.venv\Scripts\python.exe" + '" "' + "$repo\jobs\daily.py" + '"'
schtasks /Create /TN "FocusLens Daily 0800" /TR $tr /SC DAILY /ST 08:00 /F

# verify without waiting until 8am:
schtasks /Run   /TN "FocusLens Daily 0800"
schtasks /Query /TN "FocusLens Daily 0800" /V /FO LIST | Select-String "Last Result","Next Run Time"
```

`Last Result: 0` means success. Every run also appends to `data\logs\daily.log`.

---

## FinOps principles → where the product shows them

| Principle | Where it appears in FocusLens |
|---|---|
| Teams need to collaborate | Alerts land in Slack in plain English — where engineers already are |
| Business value drives technology decisions | Drill-down + severity: not "spend rose" but *what drove it and whether it matters* |
| Everyone takes ownership of their usage | Tag-based allocation + the coverage % metric that names unowned spend |
| Data should be accessible, timely, accurate | Dashboard (accessible) · daily 08:00 job (timely) · validation vs ground truth (accurate) |
| FinOps enabled centrally | One FOCUS-normalized dataset serving every provider and every view |
| Take advantage of the variable cost model | The anomaly detector itself — variable spend is watched daily, not monthly |

---

## Scope

**In scope:** the *Understand Usage & Cost* domain, all four capabilities (Data
Ingestion, Allocation, Reporting & Analytics, Anomaly Management), on **FOCUS 1.2 core**
(12 columns).

**Deliberately out of scope (post-MVP):** real cloud billing accounts / live APIs; the
other three FinOps domains (Quantify / Optimize / Manage); multi-user auth, tenancy,
hosting; the full FOCUS column set and the 1.3 / 1.4 supplemental datasets. These are
named and deferred, not ignored — see [`docs/design-decisions.md`](docs/design-decisions.md).

---

## Repo layout

```
focuslens/
├─ ingest/
│  ├─ generators.py      # synthetic AWS/Azure/GCP native exports + ground truth (seeded) [R3]
│  └─ normalize.py       # → one FOCUS dataset → partitioned Parquet + reconciliation [R2]
├─ analytics/
│  ├─ allocation.py      # spend-by-provider/account/service/tag + coverage %
│  ├─ reporting.py       # daily trends · top movers · period comparisons
│  └─ detection.py       # z-score anomaly detector + grading vs ground truth
├─ dashboard/
│  └─ app.py             # Streamlit: overview + allocation + anomaly feed (no SQL)
├─ jobs/
│  ├─ explain.py         # detect → explain (Groq + templated fallback [R5]) → persist [R4]
│  └─ daily.py           # 08:00 orchestrator: runs explain.py, reads store, POSTs webhook
├─ tests/
│  └─ smoke.py           # toolchain smoke test
├─ docs/
│  ├─ schema.md          # FOCUS 1.2 declaration + the 12 columns (source of truth) [R1]
│  ├─ architecture.md    # this diagram + a component walkthrough
│  ├─ design-decisions.md# the defensible choices, one place
│  └─ demo.gif           # the running demo
├─ data/                 # git-ignored, rebuildable: focus/ · anomalies/ · logs/ + raw exports
├─ requirements.txt
└─ .gitignore
```

---

## Tech stack

Python · **DuckDB** (in-process analytical SQL) · **Parquet** (columnar, partitioned) ·
**Streamlit** (dashboard) · **Groq** (LLM explanations, free tier) · Windows Task
Scheduler (the 08:00 orchestrator). No cloud accounts, no server, no query billing.