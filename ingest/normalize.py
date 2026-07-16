"""FocusLens - normalizer (Step 4).

Reads the three provider-NATIVE exports written by ingest/generators.py, maps
each onto the 12 FOCUS columns declared in docs/schema.md, unions them into ONE
dataset, and writes it as month-partitioned Parquet under data/focus/. Then it
validates the result - crucially the [R2] reconciliation test: normalized
sum(BilledCost) per provider must equal that provider's native total.

    data/raw/aws_cur.csv  +  azure_export.csv  +  gcp_billing.csv
        -> normalize (this file)
        -> data/focus/BillingMonth=YYYY-MM/*.parquet      (the engine's input)

The FOCUS boundary is here and only here: everything downstream (allocation,
reporting, detection) is written once against these 12 columns. pandas does the
messy per-provider parsing; DuckDB writes the partitioned Parquet and reads it
back to prove it is queryable.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import duckdb
import pandas as pd

REPO = Path(__file__).resolve().parents[1]
RAW = REPO / "data" / "raw"
FOCUS_DIR = REPO / "data" / "focus"

# The 12 declared FOCUS columns (13 physical: ChargePeriodStart/End is a pair).
FOCUS_COLS = [
    "ProviderName", "BillingAccountId", "ServiceName", "ServiceCategory",
    "RegionId", "ResourceId", "ChargePeriodStart", "ChargePeriodEnd",
    "ChargeCategory", "BilledCost", "EffectiveCost", "Tags", "BillingCurrency",
]
CHARGE_CATEGORIES = {"Usage", "Purchase", "Tax", "Credit", "Adjustment"}

# --- per-provider lookups the normalizer OWNS (AWS/GCP ship no category) ------
CAT_AWS = {"AmazonEC2": "Compute", "AmazonS3": "Storage",
           "AmazonRDS": "Databases", "AWSLambda": "Compute", "Tax": "Other"}
CAT_GCP = {"Compute Engine": "Compute", "Cloud Storage": "Storage",
           "BigQuery": "Analytics", "Cloud SQL": "Databases", "Tax": "Other"}
CC_AWS = {"Usage": "Usage", "Tax": "Tax"}
CC_AZURE = {"Usage": "Usage", "Purchase": "Purchase"}
CC_GCP = {"regular": "Usage", "tax": "Tax"}


def _tags(d: dict | None) -> str:
    """One canonical tag encoding for all providers: sorted JSON, or ''."""
    return json.dumps(d, sort_keys=True) if d else ""


# --------------------------------------------------------------------------- #
# One function per provider. Each returns (focus_dataframe, native_total).     #
# The native_total is that provider's own idea of "the bill" - the number the  #
# reconciliation test holds us to.                                             #
# --------------------------------------------------------------------------- #
def normalize_aws() -> tuple[pd.DataFrame, float]:
    df = pd.read_csv(RAW / "aws_cur.csv", dtype=str).fillna("")
    out = pd.DataFrame(index=df.index)
    out["ProviderName"] = "AWS"
    out["BillingAccountId"] = df["bill/PayerAccountId"]
    out["ServiceName"] = df["product/ProductName"]
    # AWS ships no category column -> look it up from the product code.
    out["ServiceCategory"] = df["lineItem/ProductCode"].map(CAT_AWS).fillna("Other")
    out["RegionId"] = df["product/region"]
    out["ResourceId"] = df["lineItem/ResourceId"]
    out["ChargePeriodStart"] = df["lineItem/UsageStartDate"]
    out["ChargePeriodEnd"] = df["lineItem/UsageEndDate"]
    out["ChargeCategory"] = df["lineItem/LineItemType"].map(CC_AWS).fillna("Adjustment")
    out["BilledCost"] = df["lineItem/UnblendedCost"].astype(float)
    out["EffectiveCost"] = df["lineItem/AmortizedCost"].astype(float)
    # AWS tags are flattened across columns -> gather them back into one map.
    tags = []
    for _, r in df.iterrows():
        d = {}
        if r["resourceTags/user:team"]:
            d["team"] = r["resourceTags/user:team"]
        if r["resourceTags/user:environment"]:
            d["env"] = r["resourceTags/user:environment"]
        tags.append(_tags(d))
    out["Tags"] = tags
    out["BillingCurrency"] = df["lineItem/CurrencyCode"]
    native = round(df["lineItem/UnblendedCost"].astype(float).sum(), 2)
    return out[FOCUS_COLS], native


def normalize_azure() -> tuple[pd.DataFrame, float]:
    df = pd.read_csv(RAW / "azure_export.csv", dtype=str).fillna("")
    out = pd.DataFrame(index=df.index)
    out["ProviderName"] = "Azure"
    out["BillingAccountId"] = df["BillingAccountId"]
    out["ServiceName"] = df["MeterCategory"]
    out["ServiceCategory"] = df["ServiceFamily"]          # Azure gives it for free
    out["RegionId"] = df["ResourceLocation"]
    out["ResourceId"] = df["ResourceId"]
    start = pd.to_datetime(df["Date"])                    # single date ->
    out["ChargePeriodStart"] = start.dt.strftime("%Y-%m-%d")
    out["ChargePeriodEnd"] = (start + pd.Timedelta(days=1)).dt.strftime("%Y-%m-%d")  # derive end
    out["ChargeCategory"] = df["ChargeType"].map(CC_AZURE).fillna("Adjustment")
    out["BilledCost"] = df["CostInBillingCurrency"].astype(float)              # actual
    out["EffectiveCost"] = df["AmortizedCostInBillingCurrency"].astype(float)  # amortized
    out["Tags"] = [_tags(json.loads(t)) if t else "" for t in df["Tags"]]      # JSON object
    out["BillingCurrency"] = df["BillingCurrency"]
    native = round(df["CostInBillingCurrency"].astype(float).sum(), 2)
    return out[FOCUS_COLS], native


def normalize_gcp() -> tuple[pd.DataFrame, float]:
    df = pd.read_csv(RAW / "gcp_billing.csv", dtype=str).fillna("")
    out = pd.DataFrame(index=df.index)
    out["ProviderName"] = "GCP"
    out["BillingAccountId"] = df["billing_account_id"]
    out["ServiceName"] = df["service_description"]
    out["ServiceCategory"] = df["service_description"].map(CAT_GCP).fillna("Other")
    out["RegionId"] = df["location_region"]
    out["ResourceId"] = df["resource_name"]
    out["ChargePeriodStart"] = pd.to_datetime(df["usage_start_time"]).dt.strftime("%Y-%m-%d")
    out["ChargePeriodEnd"] = pd.to_datetime(df["usage_end_time"]).dt.strftime("%Y-%m-%d")
    out["ChargeCategory"] = df["cost_type"].map(CC_GCP).fillna("Adjustment")

    def net(row) -> float:
        gross = float(row["cost"])
        credits = json.loads(row["credits"]) if row["credits"] else []
        return round(gross + sum(c["amount"] for c in credits), 2)   # credits are negative

    billed = df.apply(net, axis=1)
    out["BilledCost"] = billed
    out["EffectiveCost"] = billed                       # GCP: no amortization split

    def labels(s: str) -> str:                          # JSON array -> map
        arr = json.loads(s) if s else []
        return _tags({x["key"]: x["value"] for x in arr})

    out["Tags"] = df["labels"].map(labels)
    out["BillingCurrency"] = df["currency"]
    native = round(billed.sum(), 2)
    return out[FOCUS_COLS], native


# --------------------------------------------------------------------------- #
# Validation                                                                  #
# --------------------------------------------------------------------------- #
def validate(focus: pd.DataFrame, natives: dict[str, float]) -> bool:
    ok = True

    # structural checks
    assert list(focus.columns[:len(FOCUS_COLS)]) == FOCUS_COLS, "column set drifted"
    if focus["BilledCost"].isnull().any():
        print("  FAIL: BilledCost has nulls (it is Mandatory + non-null)"); ok = False
    bad_cc = set(focus["ChargeCategory"]) - CHARGE_CATEGORIES
    if bad_cc:
        print(f"  FAIL: unmapped ChargeCategory values {bad_cc}"); ok = False
    if (focus["ChargePeriodEnd"] <= focus["ChargePeriodStart"]).any():
        print("  FAIL: ChargePeriodEnd not strictly after Start"); ok = False

    # [R2] reconciliation: normalized sum(BilledCost) per provider == native total
    print("\n  Reconciliation [R2] - normalized BilledCost vs each provider's native total")
    print(f"  {'provider':8}{'native_total':>16}{'focus_BilledCost':>18}{'diff':>9}  status")
    for provider, native in natives.items():
        focus_total = round(
            focus.loc[focus["ProviderName"] == provider, "BilledCost"].sum(), 2)
        diff = round(abs(native - focus_total), 4)
        passed = diff < 0.01
        ok = ok and passed
        print(f"  {provider:8}{native:>16,.2f}{focus_total:>18,.2f}"
              f"{diff:>9.4f}  {'PASS' if passed else 'FAIL'}")
    return ok


# --------------------------------------------------------------------------- #
# Write + read-back                                                           #
# --------------------------------------------------------------------------- #
def write_parquet(focus: pd.DataFrame) -> None:
    """Partition by month via DuckDB. We clear the folder first so re-runs are
    idempotent (no stale partitions left behind)."""
    focus = focus.copy()
    focus["BillingMonth"] = focus["ChargePeriodStart"].str.slice(0, 7)
    shutil.rmtree(FOCUS_DIR, ignore_errors=True)
    FOCUS_DIR.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.register("focus_df", focus)
    con.execute(
        f"COPY focus_df TO '{FOCUS_DIR.as_posix()}' "
        f"(FORMAT PARQUET, PARTITION_BY (BillingMonth))"
    )
    con.close()


def readback() -> list[tuple]:
    """Prove the Parquet is queryable through DuckDB with hive partitioning."""
    con = duckdb.connect()
    rows = con.execute(
        f"SELECT ProviderName, round(sum(BilledCost), 2) AS billed_usage, count(*) AS rows "
        f"FROM read_parquet('{FOCUS_DIR.as_posix()}/**/*.parquet', hive_partitioning=true) "
        f"WHERE ChargeCategory = 'Usage' "
        f"GROUP BY ProviderName ORDER BY ProviderName"
    ).fetchall()
    con.close()
    return rows


def main() -> None:
    frames, natives = [], {}
    for fn in (normalize_aws, normalize_azure, normalize_gcp):
        f, native = fn()
        natives[f["ProviderName"].iloc[0]] = native
        frames.append(f)
    focus = pd.concat(frames, ignore_index=True)

    print(f"FocusLens normalizer - {len(focus):,} rows across {focus['ProviderName'].nunique()} "
          f"providers into {len(FOCUS_COLS)} FOCUS columns")
    print("  rows per provider:",
          focus.groupby("ProviderName").size().to_dict())

    ok = validate(focus, natives)
    if not ok:
        print("\n*** VALIDATION FAILED - not writing Parquet ***")
        sys.exit(1)

    write_parquet(focus)
    print(f"\n  Wrote month-partitioned Parquet -> {FOCUS_DIR.relative_to(REPO)}/BillingMonth=*/")

    print("\n  DuckDB read-back (Usage spend by provider, from Parquet):")
    print(f"  {'provider':8}{'billed_usage':>15}{'rows':>8}")
    for provider, billed, rows in readback():
        print(f"  {provider:8}{billed:>15,.2f}{rows:>8d}")

    print("\n  All checks PASS. FOCUS dataset is the single source of truth for Steps 5+.")


if __name__ == "__main__":
    main()