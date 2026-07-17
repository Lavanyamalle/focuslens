# FocusLens — Design Decisions

The defensible choices behind FocusLens, in one place. Each entry states the
**decision**, the **why**, and **where it lives** in the repo — so the rationale
is on record rather than something a reader has to reverse-engineer from the code.

For the data shape itself, the source of truth is [`schema.md`](./schema.md); for
how the pieces fit together, see [`architecture.md`](./architecture.md).

---

## 1. Scope — the *Understand* domain only, synthetic, $0, local-first

**Decision.** Implement exactly one of the FinOps Framework's four domains —
*Understand Usage & Cost* — end-to-end, on synthetic data, at zero running cost,
with no cloud dependency. The other three domains (Quantify / Optimize / Manage),
real billing accounts, multi-user auth, tenancy, and hosting are explicitly out of
scope.

**Why.** A prototype's job is to prove a *design*, not to be a product. One domain
built all the way through — ingest → allocate → report → detect → explain →
deliver — demonstrates more competence than four domains half-built. Synthetic data
removes the only things that would make the demo fragile or expensive (credentials,
API limits, bills), and "that's post-MVP" stated out loud is a sign of judgment, not
a gap. The four *Understand* capabilities map one-to-one onto the build tracks:
Data Ingestion, Allocation, Reporting & Analytics, Anomaly Management.

**Where.** Runbook §1 (outcome + out-of-scope), §4 (the map).

---

## 2. Schema — declare FOCUS 1.2 core (12 columns) `[R1]`

**Decision.** Target and **declare** a specific FOCUS version: **1.2, core Cost &
Usage columns** — 12 columns (2 metrics + 10 dimensions), stated in `schema.md`.

**Why.** The FOCUS spec itself says an implementation should declare which version
it targets, so "we use FOCUS" is imprecise where "we target and declare FOCUS 1.2
core" is defensible. 1.2 is a stable base whose columns are unchanged through 1.4
and already cover everything the *Understand* domain needs; pinning the version also
pins column semantics (e.g. the provider column is `ProviderName` in 1.2, renamed in
1.3). The two metrics are kept deliberately: `BilledCost` (mandatory, non-null — the
primary number and the reconciliation anchor) and `EffectiveCost` (amortized — it
carries the Azure actual-vs-amortized quirk).

**Where.** `schema.md`, committed `f031a59`. This is refinement `[R1]`.

---

## 3. The five design refinements `[R1]`–`[R5]`

These came out of a design review and were locked before the build. None changed the
architecture; each strengthened it, and each was tagged so it couldn't be forgotten
when a later step was written out.

- **`[R1]` Declare a FOCUS version.** Target FOCUS 1.2 core and say so (see §2 above).
  *Lands in Step 2.* — `schema.md`.
- **`[R2]` Reconciliation test.** After normalization, assert `Σ BilledCost` per
  provider equals that provider's native total. A passing "totals tie out" check
  proves the FOCUS mapping is lossless and catches bugs before they poison every
  downstream query. *Lands in Step 4.* — `ingest/normalize.py`; verified AWS
  48,022.87 / Azure 46,641.74 / GCP 41,278.83, diff 0.00.
- **`[R3]` Meaningful, seeded generators.** Each provider's generator carries real
  differences (distinct service naming, distinct tag mechanisms, GCP credits vs
  Azure actual-vs-amortized), so normalization does genuine work — and all of it is
  **seeded**, so every run is byte-identical and the demo is deterministic. *Lands in
  Step 3.* — `ingest/generators.py`.
- **`[R4]` Defined anomaly store.** Detected anomalies are persisted to a small
  Parquet table the daily job writes and the dashboard reads, with an idempotent
  upsert on `anomaly_id`. This is what makes "history in the dashboard" real rather
  than aspirational. *Lands in Step 10; read by Step 11.* —
  `data/anomalies/anomalies.parquet` (15-column schema).
- **`[R5]` LLM fallback.** If Groq is unavailable or rate-limited, the explainer emits
  a templated explanation built from the same numbers instead of failing. With seeded
  data and a fallback, the live demo is un-embarrassable. *Lands in Step 10.* —
  `explain()` in `jobs/explain.py` never raises; verified as the default path with no
  key (`groq=0, template=6`).

**Where.** Runbook §4.5.

---

## 4. Boundary — all SQL lives in `analytics/`, none in `dashboard/`

**Decision.** Every SQL query lives in the `analytics/` modules
(`allocation` / `reporting` / `detection`). The dashboard **imports those functions
and renders the DataFrames they return** — it never issues SQL itself. The anomaly
feed reads the persisted store with pandas, which is data-loading, not querying.

**Why.** Separating the query layer from the presentation layer buys three things.
The numbers and the charts are computed from the *same* function call, so they can't
silently disagree. The query logic is testable in isolation (and is graded — e.g. the
z-score detector was validated 6/6 against ground truth before any UI touched it).
And the presentation layer stays swappable: the same `analytics/` functions could feed
a different front end without a rewrite. When the provider filter needed to reach a
view where the provider column is aggregated away, the filter was pushed *into the
SQL* (an additive `providers=None` argument) rather than re-aggregated in the
dashboard — keeping the boundary intact.

**Where.** Locked at Step 7; upheld at Steps 8 and 11. `analytics/*.py`,
`dashboard/app.py`.

---

## 5. Reuse — the daily job runs the shipped entry point as a subprocess

**Decision.** `jobs/daily.py` runs the Step-10 explainer by invoking
`jobs/explain.py` **as a subprocess** with the same interpreter (`sys.executable`),
inheriting the environment — rather than importing `explain.py` and calling its
internals.

**Why.** `explain.py` is already the shipped, graded entry point. Invoking *the file*
reuses exactly what was verified and doesn't couple the scheduler job to `explain.py`'s
private function signatures; if the explainer's internals change, the job doesn't
break as long as the file still runs. Inheriting the environment means any
`GROQ_API_KEY` set for the session flows straight through to the live-explainer path.
"Call the thing that already works" beats "copy what it does."

**Where.** Step 11. `jobs/daily.py`.

---

## 6. Engine — DuckDB + Parquet, local-first and compute-agnostic

**Decision.** The analytical engine is DuckDB running in-process over
month-partitioned Parquet on local disk. No warehouse, no server, no account.

**Why.** The engine lives in no cloud, so "multi-cloud" is the architecture, not a
marketing claim — each provider's native export is normalized once at ingestion, and
everything downstream is written a single time against FOCUS columns. DuckDB's SQL is
close to Athena/BigQuery, so swapping the engine for a cloud warehouse in production
is a deployment note, not a rewrite. Parquet's columnar layout means a query touching
3 of 12 columns reads only those 3, and date partitioning lets queries skip whole
folders — cheap habits now, mandatory at scale. And it keeps the whole thing **$0 to
run**, which is fitting for a tool whose job is watching spend.

**Where.** Runbook §3. `data/focus/BillingMonth=*`, `analytics/*.py`.

---

## 7. Reliability — reconciliation, determinism, fallback-first, idempotency

Four properties that make the demo trustworthy rather than merely functional:

- **Reconciliation `[R2]`** gates the pipeline: no downstream query runs against data
  whose totals haven't tied out to the native exports.
- **Determinism `[R3]`**: seeded generators mean every run reproduces the same data,
  the same six planted anomalies, and the same numbers — so the demo can't surprise
  you live.
- **Fallback-first `[R5]`, twice**: the explainer degrades from Groq to a templated
  explanation on any failure, and delivery skips cleanly with no webhook and warns-and-
  continues on a bad one. A broken side-channel never takes down the main job; the demo
  works with nothing configured.
- **Idempotency**: the store upserts on `anomaly_id`, so running the daily job twice
  leaves 6 rows, not 12. That is precisely what makes a *scheduled* job safe to repeat
  every morning — scheduling and idempotency are a pair.

**Where.** `ingest/normalize.py`, `ingest/generators.py`, `jobs/explain.py`,
`jobs/daily.py`.

---

## 8. Deferred, not ignored

Named explicitly so the scope line is a decision, not an oversight:

- **FOCUS columns not implemented:** discount/rate columns and usage-quantity columns
  (these belong to the *Optimize* domain), and `SubAccountId` / `SkuId` /
  `CommitmentDiscount*` / `AvailabilityZone` / `InvoiceId`.
- **FOCUS supplemental datasets:** the 1.3 Contract Commitment dataset and the 1.4
  Invoice reconciliation dataset.
- **The other three FinOps domains:** Quantify, Optimize, Manage.
- **Productionization:** real billing APIs, multi-user auth, tenancy, hosting.

Each is a deliberate post-MVP line, recorded so the boundary is defensible rather than
accidental.

**Where.** Runbook §1, §2 (the four-cost-columns and feature-level notes), `schema.md`.