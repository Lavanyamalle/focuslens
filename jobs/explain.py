"""FocusLens - anomaly explainer + persistence (Step 10): Groq explanation with a templated fallback [R5], persisted to the anomalies store [R4]."""

# ---------------------------------------------------------------------------
# Step 10 - Anomaly Management, the loop: EXPLAIN + PERSIST.
#
# Input : detect_anomalies() from analytics/detection.py (Step 9) - do NOT re-query.
# Output: for each detected anomaly, a plain-English explanation (Groq if a key is
#         present and the call succeeds, otherwise a TEMPLATED fallback built from the
#         same numbers [R5]), all appended IDEMPOTENTLY to a defined anomalies store
#         under data/ [R4] that Step 11's dashboard feed will read.
#
# Scope guard: explain + persist only. No scheduler, no Slack, no dashboard feed - Step 11.
# Secrets    : the Groq key comes from the GROQ_API_KEY env var - never hard-coded,
#              never printed, never committed. .env is git-ignored. No key => fallback.
# Deps       : uses `requests` (already pinned) - no new dependency, so the commit
#              stays code-only. The store writes Parquet (pyarrow, already pinned).
# ---------------------------------------------------------------------------

import os
import sys
import json
import hashlib
from pathlib import Path
from datetime import datetime, timezone

import pandas as pd
import requests

# analytics/ is a sibling of jobs/; put it on the path so we can import the Step-9
# detector (same trick the dashboard used in Step 7 to import analytics/reporting.py).
_REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_REPO_ROOT / "analytics"))

# --- store location (git-ignored: data/ is in .gitignore) ------------------
STORE_DIR = _REPO_ROOT / "data" / "anomalies"
STORE_PATH = STORE_DIR / "anomalies.parquet"

# --- Groq config (OpenAI-compatible REST; called with plain requests) ------
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODEL = "llama-3.3-70b-versatile"
GROQ_TIMEOUT_S = 20

# The exact column set the store guarantees to Step 11 (this IS the [R4] schema).
STORE_COLUMNS = [
    "anomaly_id",            # stable natural key: sha1(provider|account|service|day)
    "provider",
    "billing_account_id",
    "service_name",
    "charge_period_start",   # the anomaly day (YYYY-MM-DD)
    "observed_cost",         # that day's Usage spend
    "baseline_mean",         # 14-day trailing mean (today excluded)
    "baseline_std",          # 14-day trailing sample stddev
    "z_score",               # (observed - baseline_mean) / baseline_std
    "multiplier",            # observed_cost / baseline_mean  (the human "x over normal")
    "severity",              # banded from multiplier: low/medium/high/critical
    "explanation",           # LLM or templated text
    "explanation_source",    # "groq" | "template"  (so the demo can show which path ran)
    "model",                 # "llama-3.3-70b-versatile" | "template"
    "detected_at",           # UTC ISO-8601 timestamp of this run
]


# ---------------------------------------------------------------------------
# Column resolution - the detector's DataFrame may name its columns differently
# from the store. Look each field up BY KEYWORD and fail LOUDLY with the real
# headers if one is missing (the lesson of NOTES gotcha #15, applied on purpose).
# ---------------------------------------------------------------------------
def _pick(df, want, keywords, exclude=()):
    cols = list(df.columns)
    for c in cols:
        lc = c.lower()
        if any(k in lc for k in keywords) and not any(x in lc for x in exclude):
            return c
    raise KeyError(
        f"detect_anomalies() has no column matching {want} "
        f"(keywords={keywords}); headers seen: {cols}"
    )


def _resolve_columns(df):
    """Map the detector's columns onto the names Step 10 needs. Keyword-tolerant."""
    return {
        "provider": _pick(df, "provider", ["provider"]),
        "account": _pick(df, "account", ["account"]),
        "service": _pick(df, "service", ["service"]),
        "day": _pick(df, "day/date", ["day", "date", "charge_period_start", "period", "start"]),
        # observed spend for the day - avoid matching the baseline mean/std columns
        "observed": _pick(
            df, "observed cost", ["cost", "spend", "amount", "billed", "observed", "today"],
            exclude=["baseline", "mean", "avg", "std", "z"],
        ),
        "baseline_mean": _pick(df, "baseline mean", ["baseline", "mean", "avg"], exclude=["std"]),
        "z": _pick(df, "z-score", ["z"]),
    }


def _maybe(df, keywords, exclude=()):
    """Optional lookup: return the column name or None (no raise)."""
    for c in df.columns:
        lc = c.lower()
        if any(k in lc for k in keywords) and not any(x in lc for x in exclude):
            return c
    return None


# ---------------------------------------------------------------------------
# Severity + the compact fact bundle each explanation is built from.
# ---------------------------------------------------------------------------
def severity_from_multiplier(multiplier):
    if multiplier >= 5:
        return "critical"
    if multiplier >= 3:
        return "high"
    if multiplier >= 2:
        return "medium"
    return "low"


def anomaly_id(provider, account, service, day):
    key = f"{provider}|{account}|{service}|{day}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


def build_context(row, cols, std_col):
    """Pull the numbers an explanation needs out of one detector row."""
    provider = str(row[cols["provider"]])
    account = str(row[cols["account"]])
    service = str(row[cols["service"]])
    day = str(row[cols["day"]])[:10]
    observed = float(row[cols["observed"]])
    baseline = float(row[cols["baseline_mean"]])
    z = float(row[cols["z"]])
    std = float(row[std_col]) if std_col and pd.notna(row[std_col]) else float("nan")
    multiplier = observed / baseline if baseline else float("inf")
    return {
        "provider": provider,
        "account": account,
        "service": service,
        "day": day,
        "observed": observed,
        "baseline": baseline,
        "std": std,
        "z": z,
        "multiplier": multiplier,
        "severity": severity_from_multiplier(multiplier),
    }


# ---------------------------------------------------------------------------
# [R5] EXPLANATION - templated fallback FIRST, Groq second, never raises.
# ---------------------------------------------------------------------------
def template_explanation(ctx):
    """Deterministic plain-English explanation built from the numbers alone.
    This is the un-embarrassable path: it needs no network and no API key."""
    return (
        f"{ctx['service']} on {ctx['provider']} (account {ctx['account']}) billed "
        f"${ctx['observed']:,.2f} of usage on {ctx['day']}, about {ctx['multiplier']:.1f}x "
        f"its 14-day norm of ${ctx['baseline']:,.2f} (z={ctx['z']:.1f}) - a {ctx['severity']} "
        f"spike. Likely a usage surge or misconfiguration rather than a price change. "
        f"Check for newly launched or oversized resources, a runaway job or backfill, or "
        f"a tagging/account change that moved existing spend onto this service."
    )


def groq_explanation(ctx, api_key):
    """Ask Groq (llama-3.3-70b-versatile) for a short explanation. Raises on any
    problem (missing/blank content, non-200, timeout) so the caller can fall back."""
    system = (
        "You are a FinOps assistant. In 2-3 sentences, plainly explain a cloud cost "
        "anomaly to an engineer: what jumped, the most probable cause, its severity, "
        "and what to check first. Use the numbers given. No preamble, no markdown."
    )
    user = (
        f"Provider: {ctx['provider']}\nService: {ctx['service']}\n"
        f"Billing account: {ctx['account']}\nDate: {ctx['day']}\n"
        f"Observed usage cost: ${ctx['observed']:,.2f}\n"
        f"14-day baseline mean: ${ctx['baseline']:,.2f}\n"
        f"Multiplier over normal: {ctx['multiplier']:.1f}x\n"
        f"z-score: {ctx['z']:.1f}\nSeverity band: {ctx['severity']}"
    )
    resp = requests.post(
        GROQ_URL,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        data=json.dumps({
            "model": GROQ_MODEL,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0.2,
            "max_tokens": 200,
        }),
        timeout=GROQ_TIMEOUT_S,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"Groq returned HTTP {resp.status_code}")
    text = resp.json()["choices"][0]["message"]["content"].strip()
    if not text:
        raise RuntimeError("Groq returned empty content")
    return text


def explain(ctx):
    """Return (text, source, model). Fallback-first: no key => template immediately;
    with a key, try Groq and fall back to the template on ANY failure. Never raises."""
    api_key = os.environ.get("GROQ_API_KEY")
    if not api_key:
        return template_explanation(ctx), "template", "template"
    try:
        return groq_explanation(ctx, api_key), "groq", GROQ_MODEL
    except Exception as exc:  # network down, rate-limited, bad response - degrade, don't die
        print(f"  ! Groq call failed ({type(exc).__name__}: {exc}); using template fallback.")
        return template_explanation(ctx), "template", "template"


# ---------------------------------------------------------------------------
# [R4] PERSIST - append to the store IDEMPOTENTLY (re-running never duplicates).
# ---------------------------------------------------------------------------
def persist(records):
    """Upsert `records` (list of dict rows) into the Parquet store, keyed on
    anomaly_id. Re-running the job rewrites matching rows instead of appending,
    so the store is idempotent by construction. Returns (path, total_rows)."""
    STORE_DIR.mkdir(parents=True, exist_ok=True)
    new = pd.DataFrame(records, columns=STORE_COLUMNS)
    if STORE_PATH.exists():
        old = pd.read_parquet(STORE_PATH)
        combined = pd.concat([old, new], ignore_index=True)
    else:
        combined = new
    # keep="last" => this run's fresh explanation/detected_at win for a repeated key
    combined = (
        combined.drop_duplicates(subset="anomaly_id", keep="last")
        .sort_values(["provider", "service_name", "charge_period_start"])
        .reset_index(drop=True)
    )
    combined.to_parquet(STORE_PATH, index=False)
    return STORE_PATH, len(combined)


# ---------------------------------------------------------------------------
def main():
    print("FocusLens - Step 10: explain detected anomalies + persist to the store")
    print(f"  GROQ_API_KEY present: {bool(os.environ.get('GROQ_API_KEY'))} "
          f"(no key => templated fallback [R5])")

    from detection import detect_anomalies  # imported here so the helpers stay testable
    df = detect_anomalies()
    if df is None or len(df) == 0:
        print("No anomalies detected - nothing to explain or persist.")
        return

    cols = _resolve_columns(df)
    std_col = _maybe(df, ["std", "stddev", "spread"])
    run_ts = datetime.now(timezone.utc).isoformat(timespec="seconds")

    records, src_counts = [], {"groq": 0, "template": 0}
    for _, row in df.iterrows():
        ctx = build_context(row, cols, std_col)
        text, source, model = explain(ctx)
        src_counts[source] = src_counts.get(source, 0) + 1
        records.append({
            "anomaly_id": anomaly_id(ctx["provider"], ctx["account"], ctx["service"], ctx["day"]),
            "provider": ctx["provider"],
            "billing_account_id": ctx["account"],
            "service_name": ctx["service"],
            "charge_period_start": ctx["day"],
            "observed_cost": round(ctx["observed"], 2),
            "baseline_mean": round(ctx["baseline"], 2),
            "baseline_std": None if pd.isna(ctx["std"]) else round(ctx["std"], 2),
            "z_score": round(ctx["z"], 2),
            "multiplier": round(ctx["multiplier"], 2),
            "severity": ctx["severity"],
            "explanation": text,
            "explanation_source": source,
            "model": model,
            "detected_at": run_ts,
        })

    path, total = persist(records)

    print(f"\nExplained {len(records)} anomalies "
          f"(groq={src_counts['groq']}, template={src_counts['template']}):\n")
    for r in sorted(records, key=lambda r: (r["provider"], r["service_name"], r["charge_period_start"])):
        print(f"  [{r['severity']:<8}] {r['provider']:<5} {r['service_name']:<32} "
              f"{r['charge_period_start']}  {r['multiplier']:.1f}x  z={r['z_score']:.1f}  "
              f"<{r['explanation_source']}>")
        print(f"             {r['explanation']}")

    print(f"\nStore [R4]: {path}  ({total} row(s) total)")
    print("Idempotent: re-run this file and the row count stays the same "
          "(anomaly_id keys are stable).")


if __name__ == "__main__":
    main()
def load_store():
    """Return the anomalies store [R4] as a DataFrame with STORE_COLUMNS.

    Empty (correctly-shaped) frame if the store does not exist yet, so callers never
    have to special-case 'file missing'. Presentation/consumers read THIS, they do not
    re-derive the schema.
    """
    import pandas as pd
    from pathlib import Path

    path = Path("data/anomalies/anomalies.parquet")
    if not path.exists():
        return pd.DataFrame(columns=STORE_COLUMNS)
    df = pd.read_parquet(path)
    for col in STORE_COLUMNS:
        if col not in df.columns:
            df[col] = None
    return df[STORE_COLUMNS]
