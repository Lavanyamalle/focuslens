# FocusLens — Architecture

A multi-cloud FinOps prototype built on the **FOCUS** open billing specification.
The whole *Understand Usage & Cost* domain runs end-to-end on synthetic data, $0,
local-first. Data flows left-to-right: three synthetic native exports are
normalized **once** into a single FOCUS dataset, stored as partitioned Parquet,
queried by DuckDB modules, and surfaced through a dashboard and a scheduled daily
job that delivers to a webhook.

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

## How to read it

1. **Ingest** — three generators emit *native-shaped* exports with genuine
   per-provider quirks (distinct service naming, distinct tag mechanisms, GCP
   credits vs Azure actual-vs-amortized), seeded so every run is byte-identical
   `[R3]`.
2. **Normalize** — `ingest/normalize.py` maps all three shapes onto **FOCUS 1.2
   core (12 columns)** `[R1]`. The reconciliation gate `[R2]` asserts
   `Σ BilledCost` per provider equals that provider's native total, proving the
   mapping is lossless before any downstream query trusts the data.
3. **Parquet** — one FOCUS dataset written as month-partitioned, columnar Parquet
   under `data/focus/BillingMonth=*` (`data/` is git-ignored and rebuildable).
4. **Query** — DuckDB modules in `analytics/` hold **all** the SQL: `allocation`
   (spend-by-provider/account/service/tag + coverage %), `reporting` (daily
   trends, top movers, period comparisons), `detection` (one provider-agnostic
   z-score query, flag `z > 3`).
5. **Dashboard** — `dashboard/app.py` *imports those functions* and renders their
   DataFrames. **No SQL lives in the dashboard** — a boundary locked at Step 7.
   Three surfaces: overview + provider filter, allocation + coverage meter, and
   the anomaly feed (which reads the store, not the query modules).
6. **Daily job** — Task Scheduler calls `daily.py` at 08:00. It `chdir`s to the
   repo root, runs `explain.py` **as a subprocess** (reuse of the shipped entry
   point, not a re-implementation), which detects → explains each anomaly (Groq,
   with a templated fallback `[R5]` so the demo works with no API key) → persists
   idempotently to the `anomalies` store `[R4]`. `daily.py` then reads the store
   back and POSTs a worst-first summary to the webhook — a delivery path that
   can never crash the job.

The store `[R4]` is the hinge of anomaly *management*: the job **writes** it and
both the dashboard feed and the webhook summary **read** it, so history is real
rather than aspirational.

See [`design-decisions.md`](./design-decisions.md) for *why* each of these choices
was made.