"""FocusLens - anomaly detection (Step 9): z-score detector + validation vs ground truth."""
import sys
from pathlib import Path

import duckdb
import pandas as pd

# --- shared constants (identical to allocation.py / reporting.py) ---
FOCUS_GLOB = "data/focus/**/*.parquet"
USAGE = "ChargeCategory = 'Usage'"          # exclude Purchase / Tax / Credit
GROUND_TRUTH = "data/ground_truth_anomalies.csv"

BASELINE_DAYS = 14      # trailing window: the previous N days, excluding today
Z_THRESHOLD = 3.0       # flag a day sitting > this many stddevs above its baseline


def _require_data():
    """Fail fast with a helpful message if the Step-4 Parquet isn't present."""
    if not any(Path("data/focus").glob("**/*.parquet")):
        sys.exit(
            "No FOCUS Parquet found under data/focus/. "
            "Run `python ingest\\normalize.py` first (Steps 3-4), from the repo root."
        )


def detect_anomalies(z_threshold: float = Z_THRESHOLD) -> pd.DataFrame:
    """One provider-agnostic z-score query over the FOCUS Parquet.

    For each (provider, account, service) daily Usage series, compute the mean and
    sample stddev of the *previous* 14 days (excluding the day itself), then flag any
    day whose z-score exceeds `z_threshold`. Returns a DataFrame sorted by z desc.
    """
    sql = f"""
    WITH daily AS (
        SELECT
            ProviderName                      AS provider,
            BillingAccountId                  AS account,
            ServiceName                       AS service,
            CAST(ChargePeriodStart AS DATE)   AS day,
            SUM(BilledCost)                   AS cost
        FROM '{FOCUS_GLOB}'
        WHERE {USAGE}
        GROUP BY 1, 2, 3, 4
    ),
    scored AS (
        SELECT
            provider, account, service, day, cost,
            avg(cost)          OVER w AS baseline_mean,
            stddev_samp(cost)  OVER w AS baseline_std,
            count(*)           OVER w AS baseline_n
        FROM daily
        WINDOW w AS (
            PARTITION BY provider, account, service
            ORDER BY day
            ROWS BETWEEN {BASELINE_DAYS} PRECEDING AND 1 PRECEDING
        )
    )
    SELECT
        provider, account, service, day,
        round(cost, 2)                                    AS cost,
        round(baseline_mean, 2)                           AS baseline_mean,
        round(baseline_std, 2)                            AS baseline_std,
        round((cost - baseline_mean) / baseline_std, 2)   AS z
    FROM scored
    WHERE baseline_n = {BASELINE_DAYS}     -- require a full 14-day history (no start-of-series noise)
      AND baseline_std > 0                  -- guard divide-by-zero on a flat window
      AND (cost - baseline_mean) / baseline_std > {z_threshold}
    ORDER BY z DESC
    """
    return duckdb.sql(sql).df()


def load_ground_truth(path: str = GROUND_TRUTH) -> pd.DataFrame:
    """Read the planted-spike answer key and normalize its key columns.

    Column detection is keyword-based and case-insensitive, so a slightly different
    header (e.g. 'Service' vs 'service_name') doesn't silently break grading.
    """
    gt = pd.read_csv(path)
    cols = {c.lower().strip(): c for c in gt.columns}

    def pick(*keywords):
        for want in keywords:
            for low, orig in cols.items():
                if want in low:
                    return orig
        raise KeyError(
            f"ground_truth_anomalies.csv has no column matching {keywords}; "
            f"headers seen: {list(gt.columns)}"
        )

    return pd.DataFrame({
        "provider": gt[pick("provider")].astype(str).str.strip(),
        "service":  gt[pick("service")].astype(str).str.strip(),
        "date":     pd.to_datetime(
            gt[pick("charge_period_start", "period_start", "period", "date", "start")]
        ).dt.date.astype(str),
    }).drop_duplicates()


def grade(detected: pd.DataFrame, truth: pd.DataFrame) -> dict:
    """Compare detector flags to the answer key on (provider, service, date).

    The detector flags per (provider, account, service); the ground truth is not
    account-scoped, so we collapse detected flags up to (provider, service, day)
    before the set comparison. Returns matched / missed / false-positive sets, a
    per-row status report, and the raw key sets (for a provider+date diagnostic).
    """
    det = pd.DataFrame({
        "provider": detected["provider"].astype(str).str.strip(),
        "service":  detected["service"].astype(str).str.strip(),
        "date":     detected["day"].astype(str),
    })
    det_keys = set(map(tuple, det.drop_duplicates().to_numpy()))
    truth_keys = set(map(tuple, truth[["provider", "service", "date"]].to_numpy()))

    matched = truth_keys & det_keys
    missed = truth_keys - det_keys
    false_pos = det_keys - truth_keys

    rows = [(*k, "MATCH" if k in det_keys else "MISS (expected, not detected)")
            for k in sorted(truth_keys)]
    rows += [(*k, "FALSE POSITIVE (detected, not expected)") for k in sorted(false_pos)]
    report = pd.DataFrame(rows, columns=["provider", "service", "date", "status"])

    return {
        "matched": matched, "missed": missed, "false_positives": false_pos,
        "detected_keys": det_keys, "truth_keys": truth_keys,
        "report": report,
        "passed": len(matched) == len(truth_keys) and not missed and not false_pos,
    }


def main():
    _require_data()
    pd.set_option("display.width", 140)
    pd.set_option("display.max_columns", 20)

    hdr = duckdb.sql(f"""
        SELECT min(CAST(ChargePeriodStart AS DATE)) AS start_day,
               max(CAST(ChargePeriodStart AS DATE)) AS end_day,
               round(sum(BilledCost), 2)            AS usage_total
        FROM '{FOCUS_GLOB}' WHERE {USAGE}
    """).df().iloc[0]
    print(f"FocusLens detection - window {hdr['start_day']} -> {hdr['end_day']}, "
          f"Usage total {hdr['usage_total']:,.2f}\n")

    detected = detect_anomalies()
    print(f"Detected anomalies (z > {Z_THRESHOLD}):  {len(detected)} day(s)")
    print(detected.to_string(index=False))
    print()

    truth = load_ground_truth()
    result = grade(detected, truth)
    print("Validation vs ground truth (join on provider, service, date):")
    print(result["report"].to_string(index=False))
    print(f"\n  matched         : {len(result['matched'])} / {len(truth)}")
    print(f"  missed          : {len(result['missed'])}")
    print(f"  false positives : {len(result['false_positives'])}")

    if not result["passed"]:
        det_pd = {(p, d) for p, s, d in result["detected_keys"]}
        tru_pd = {(p, d) for p, s, d in result["truth_keys"]}
        print(f"  diagnostic      : provider+date overlap = {len(det_pd & tru_pd)} / "
              f"{len(tru_pd)}  (if this is 6 but matched < 6, the FOCUS ServiceName and "
              f"the ground-truth service string differ - see troubleshooting)")

    print("\nRESULT:", "PASS - found exactly the six planted spikes, no false positives"
          if result["passed"] else "FAIL - see the report above")


if __name__ == "__main__":
    main()