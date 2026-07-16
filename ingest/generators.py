"""FocusLens - synthetic billing generators (Step 3).

Emits three provider-NATIVE billing exports plus a ground-truth anomaly list:

    data/raw/aws_cur.csv        AWS CUR-like    (flattened tag columns; billed==amortized; no ServiceCategory)
    data/raw/azure_export.csv   Azure export    (Tags as a JSON object; actual vs amortized; ServiceFamily given)
    data/raw/gcp_billing.csv    GCP BigQuery    (labels as a JSON array; credits reduce net; timestamps)
    data/ground_truth_anomalies.csv             the answer key for the Step-9 detector

Design contract (see docs/schema.md + RUNBOOK [R3]):
  * SEEDED -> the cost *pattern* is byte-identical every run (deterministic demo).
  * GENUINELY different native shapes -> the Step-4 normalizer does real work,
    not just column renames: different column names, three different tag
    encodings, and three different cost quirks.
  * Every native row carries exactly the information of the 12 FOCUS columns
    declared in docs/schema.md - no extra dimensions invented.

This file is the deliverable that gets committed. The CSVs it writes live under
git-ignored data/ and are rebuilt on demand by re-running this script.
"""

from __future__ import annotations

import csv
import hashlib
import json
import random
from datetime import date, datetime, time, timedelta
from pathlib import Path

# --------------------------------------------------------------------------- #
# Config - the whole demo is pinned here.                                      #
# --------------------------------------------------------------------------- #
SEED = 42                              # nod to the smoke test; any int works
WINDOW_END = date(2026, 7, 15)         # inclusive last day of the 90-day window
WINDOW_DAYS = 90
WINDOW_START = WINDOW_END - timedelta(days=WINDOW_DAYS - 1)   # 2026-04-17
CURRENCY = "USD"
NOISE = 0.06                           # +/-6% daily wobble; small so only planted
                                       # spikes cross the z>3 line in Step 9

REPO = Path(__file__).resolve().parents[1]
RAW = REPO / "data" / "raw"
GROUND_TRUTH = REPO / "data" / "ground_truth_anomalies.csv"


def stable_rng(*parts) -> random.Random:
    """A reproducible RNG keyed by a series identifier.

    We deliberately do NOT use Python's built-in hash() for seeding: it is
    randomised per process (PYTHONHASHSEED), so it would break determinism
    across runs. hashlib is stable everywhere.
    """
    key = "|".join(str(p) for p in parts)
    digest = int(hashlib.sha256(key.encode()).hexdigest(), 16)
    return random.Random(SEED ^ (digest % (2**32)))


def window():
    for i in range(WINDOW_DAYS):
        yield i, WINDOW_START + timedelta(days=i)


# --------------------------------------------------------------------------- #
# Planted anomalies - the answer key. day_offset is the index into the window  #
# (0..89). Offsets are >=14 so each spiked series has a full baseline before    #
# it, which is what the Step-9 z-score detector needs.                          #
# --------------------------------------------------------------------------- #
ANOMALIES = [
    # provider, canonical ServiceName,               day_offset, multiplier, severity
    ("AWS",   "Amazon Elastic Compute Cloud",        72, 6.0, "high"),
    ("AWS",   "Amazon Simple Storage Service",       80, 4.0, "medium"),
    ("Azure", "Virtual Machines",                     65, 5.0, "high"),
    ("Azure", "Storage",                              78, 3.5, "medium"),
    ("GCP",   "BigQuery",                             60, 8.0, "high"),
    ("GCP",   "Compute Engine",                       85, 4.5, "medium"),
]


def spike_for(provider: str, service: str, offset: int) -> float:
    for p, s, off, mult, _sev in ANOMALIES:
        if p == provider and s == service and off == offset:
            return mult
    return 1.0


# --------------------------------------------------------------------------- #
# Provider catalogs                                                            #
# --------------------------------------------------------------------------- #
AWS_ACCOUNT = "111122223333"
AWS_SERVICES = [
    # product_code,  product_name(canonical ServiceName),      region,      base, resources
    ("AmazonEC2", "Amazon Elastic Compute Cloud",       "us-east-1", 320.0, ["i-0a1b2c3d", "i-0e4f5a6b"]),
    ("AmazonS3",  "Amazon Simple Storage Service",      "us-east-1",  45.0, ["s3-logs-bucket", "s3-data-bucket"]),
    ("AmazonRDS", "Amazon Relational Database Service", "us-west-2", 130.0, ["db-orders-1"]),
    ("AWSLambda", "AWS Lambda",                         "us-east-1",  12.0, ["fn-image-resize"]),
]

AZURE_ACCOUNT = "8f7e6d5c-azsub-0001"
AZURE_SERVICES = [
    # meter_category(ServiceName), service_family(ServiceCategory), location, base, resources
    ("Virtual Machines",   "Compute",    "eastus",  280.0, ["vm-web-01", "vm-web-02"]),
    ("Storage",            "Storage",    "eastus",   60.0, ["stgprodlogs"]),
    ("Azure SQL Database", "Databases",  "westus2", 110.0, ["sql-orders"]),
    ("Bandwidth",          "Networking", "eastus",   25.0, ["egress-eastus"]),
]

GCP_ACCOUNT = "01ABCD-234567-89EFGH"
GCP_SERVICES = [
    # service_description(ServiceName), region,        base, resources, credit_rate
    ("Compute Engine", "us-east1",    300.0, ["gce-node-a", "gce-node-b"], 0.20),  # 20% CUD
    ("Cloud Storage",  "us-east1",     50.0, ["gcs-archive"],              0.00),
    ("BigQuery",       "us-central1",  90.0, ["bq-analytics"],             0.10),
    ("Cloud SQL",      "us-west1",     70.0, ["csql-main"],                0.00),
]

# Tag/label pools. Some resources are deliberately left untagged so allocation
# coverage % (Steps 5/8) has something real to measure.
TEAMS = ["payments", "platform", "data", "web"]
ENVS = ["prod", "staging"]


def tags_for(provider: str, resource: str):
    """Deterministic tags; ~1 in 4 resources returns None (untagged)."""
    r = stable_rng(provider, "tags", resource)
    if r.random() < 0.25:
        return None
    return {"team": r.choice(TEAMS), "env": r.choice(ENVS)}


def daily_cost(provider: str, service: str, base: float, offset: int) -> float:
    r = stable_rng(provider, service, "day", offset)
    wobble = 1.0 + r.uniform(-NOISE, NOISE)
    return round(base * wobble * spike_for(provider, service, offset), 2)


# --------------------------------------------------------------------------- #
# Generators                                                                  #
# --------------------------------------------------------------------------- #
def generate_aws():
    """AWS CUR-like. Quirks: tags flattened into resourceTags/user:* columns;
    UnblendedCost == AmortizedCost (no amortization split); no ServiceCategory
    column (Step-4 must look it up); explicit UsageStart/UsageEnd dates."""
    rows = []
    cols = [
        "bill/PayerAccountId", "lineItem/UsageStartDate", "lineItem/UsageEndDate",
        "lineItem/ProductCode", "product/ProductName", "product/region",
        "lineItem/ResourceId", "lineItem/LineItemType",
        "lineItem/UnblendedCost", "lineItem/AmortizedCost",
        "resourceTags/user:team", "resourceTags/user:environment",
        "lineItem/CurrencyCode",
    ]
    for code, name, region, base, resources in AWS_SERVICES:
        for offset, day in window():
            cost = daily_cost("AWS", name, base, offset)
            resource = resources[offset % len(resources)]
            tags = tags_for("AWS", resource)
            rows.append({
                "bill/PayerAccountId": AWS_ACCOUNT,
                "lineItem/UsageStartDate": day.isoformat(),
                "lineItem/UsageEndDate": (day + timedelta(days=1)).isoformat(),
                "lineItem/ProductCode": code,
                "product/ProductName": name,
                "product/region": region,
                "lineItem/ResourceId": resource,
                "lineItem/LineItemType": "Usage",
                "lineItem/UnblendedCost": f"{cost:.2f}",
                "lineItem/AmortizedCost": f"{cost:.2f}",
                "resourceTags/user:team": (tags or {}).get("team", ""),
                "resourceTags/user:environment": (tags or {}).get("env", ""),
                "lineItem/CurrencyCode": CURRENCY,
            })
        # one monthly Tax row per service-month, to exercise ChargeCategory
    for month_start in _month_starts():
        rows.append({
            "bill/PayerAccountId": AWS_ACCOUNT,
            "lineItem/UsageStartDate": month_start.isoformat(),
            "lineItem/UsageEndDate": (month_start + timedelta(days=1)).isoformat(),
            "lineItem/ProductCode": "Tax",
            "product/ProductName": "Tax",
            "product/region": "global",
            "lineItem/ResourceId": "",
            "lineItem/LineItemType": "Tax",
            "lineItem/UnblendedCost": "180.00",
            "lineItem/AmortizedCost": "180.00",
            "resourceTags/user:team": "",
            "resourceTags/user:environment": "",
            "lineItem/CurrencyCode": CURRENCY,
        })
    _write_csv(RAW / "aws_cur.csv", cols, rows)
    return rows


def generate_azure():
    """Azure export-like. Quirks: single Date column (Step-4 derives the
    exclusive end); ServiceFamily given (-> ServiceCategory, unlike AWS/GCP);
    Tags as a JSON OBJECT; and the actual-vs-amortized reservation quirk that
    is the whole reason EffectiveCost is in the schema."""
    rows = []
    cols = [
        "BillingAccountId", "Date", "MeterCategory", "ServiceFamily",
        "ResourceLocation", "ResourceId", "ChargeType",
        "CostInBillingCurrency", "AmortizedCostInBillingCurrency",
        "Tags", "BillingCurrency",
    ]
    for name, family, location, base, resources in AZURE_SERVICES:
        for offset, day in window():
            cost = daily_cost("Azure", name, base, offset)
            resource = resources[offset % len(resources)]
            tags = tags_for("Azure", resource)
            rows.append({
                "BillingAccountId": AZURE_ACCOUNT,
                "Date": day.isoformat(),
                "MeterCategory": name,
                "ServiceFamily": family,
                "ResourceLocation": location,
                "ResourceId": resource,
                "ChargeType": "Usage",
                "CostInBillingCurrency": f"{cost:.2f}",
                "AmortizedCostInBillingCurrency": f"{cost:.2f}",
                "Tags": json.dumps(tags, sort_keys=True) if tags else "",
                "BillingCurrency": CURRENCY,
            })

    # --- Reservation quirk: actual != amortized -------------------------------
    # Day 30: a 60-day VM reservation is PURCHASED. Actual cash goes out in one
    # lump on the purchase day (BilledCost); amortized spreads it evenly over the
    # 60 days it covers (EffectiveCost). Totals tie out; distribution differs.
    purchase_offset = 30
    purchase_day = WINDOW_START + timedelta(days=purchase_offset)
    reservation_total = 2700.00
    covered_days = 60
    per_day = round(reservation_total / covered_days, 2)
    rows.append({
        "BillingAccountId": AZURE_ACCOUNT,
        "Date": purchase_day.isoformat(),
        "MeterCategory": "Virtual Machines",
        "ServiceFamily": "Compute",
        "ResourceLocation": "eastus",
        "ResourceId": "vm-reserved-01",
        "ChargeType": "Purchase",                 # <- filtered out by the detector
        "CostInBillingCurrency": f"{reservation_total:.2f}",   # billed: full lump
        "AmortizedCostInBillingCurrency": "0.00",              # effective: nothing yet
        "Tags": json.dumps({"env": "prod", "team": "platform"}, sort_keys=True),
        "BillingCurrency": CURRENCY,
    })
    for d in range(covered_days):
        day = purchase_day + timedelta(days=d)
        if day > WINDOW_END:
            break
        rows.append({
            "BillingAccountId": AZURE_ACCOUNT,
            "Date": day.isoformat(),
            "MeterCategory": "Virtual Machines",
            "ServiceFamily": "Compute",
            "ResourceLocation": "eastus",
            "ResourceId": "vm-reserved-01",
            "ChargeType": "Usage",
            "CostInBillingCurrency": "0.00",       # billed: already paid on day 30
            "AmortizedCostInBillingCurrency": f"{per_day:.2f}",  # effective: spread
            "Tags": json.dumps({"env": "prod", "team": "platform"}, sort_keys=True),
            "BillingCurrency": CURRENCY,
        })
    _write_csv(RAW / "azure_export.csv", cols, rows)
    return rows


def generate_gcp():
    """GCP BigQuery-billing-like. Quirks: timestamps not dates; labels as a
    JSON ARRAY of {key,value}; credits as a JSON array of negative amounts, so
    net BilledCost = cost + sum(credits). No ServiceCategory (Step-4 looks up)."""
    rows = []
    cols = [
        "billing_account_id", "service_description", "location_region",
        "resource_name", "usage_start_time", "usage_end_time",
        "cost", "credits", "cost_type", "labels", "currency",
    ]
    for name, region, base, resources, credit_rate in GCP_SERVICES:
        for offset, day in window():
            gross = daily_cost("GCP", name, base, offset)
            resource = resources[offset % len(resources)]
            tags = tags_for("GCP", resource)
            labels = ([{"key": k, "value": v} for k, v in sorted(tags.items())]
                      if tags else [])
            credit_amt = round(-gross * credit_rate, 2)
            credits = ([{"name": "committed-use-discount", "amount": credit_amt}]
                       if credit_amt else [])
            start_ts = datetime.combine(day, time.min)
            rows.append({
                "billing_account_id": GCP_ACCOUNT,
                "service_description": name,
                "location_region": region,
                "resource_name": resource,
                "usage_start_time": start_ts.isoformat() + "Z",
                "usage_end_time": (start_ts + timedelta(days=1)).isoformat() + "Z",
                "cost": f"{gross:.2f}",
                "credits": json.dumps(credits),
                "cost_type": "regular",
                "labels": json.dumps(labels),
                "currency": CURRENCY,
            })
    for month_start in _month_starts():
        start_ts = datetime.combine(month_start, time.min)
        rows.append({
            "billing_account_id": GCP_ACCOUNT,
            "service_description": "Tax",
            "location_region": "global",
            "resource_name": "",
            "usage_start_time": start_ts.isoformat() + "Z",
            "usage_end_time": (start_ts + timedelta(days=1)).isoformat() + "Z",
            "cost": "95.00",
            "credits": json.dumps([]),
            "cost_type": "tax",
            "labels": json.dumps([]),
            "currency": CURRENCY,
        })
    _write_csv(RAW / "gcp_billing.csv", cols, rows)
    return rows


def _month_starts():
    """First-of-month dates that fall inside the window (for tax rows)."""
    seen = []
    for _, day in window():
        first = day.replace(day=1)
        if first >= WINDOW_START and first not in seen:
            seen.append(first)
    return seen


# --------------------------------------------------------------------------- #
# Ground truth - the answer key                                               #
# --------------------------------------------------------------------------- #
def write_ground_truth():
    base_lookup = {
        ("AWS", n): b for (_c, n, _r, b, _res) in AWS_SERVICES
    }
    base_lookup.update({("Azure", n): b for (n, _f, _l, b, _res) in AZURE_SERVICES})
    base_lookup.update({("GCP", n): b for (n, _r, b, _res, _cr) in GCP_SERVICES})
    credit_lookup = {n: cr for (n, _r, _b, _res, cr) in GCP_SERVICES}
    account = {"AWS": AWS_ACCOUNT, "Azure": AZURE_ACCOUNT, "GCP": GCP_ACCOUNT}

    cols = ["provider", "billing_account_id", "service_name",
            "charge_period_start", "baseline_daily", "spiked_billed_cost",
            "multiplier", "severity"]
    rows = []
    for provider, service, offset, mult, severity in ANOMALIES:
        day = WINDOW_START + timedelta(days=offset)
        base = base_lookup[(provider, service)]
        spiked = daily_cost(provider, service, base, offset)   # includes the spike
        if provider == "GCP":
            spiked = round(spiked * (1 - credit_lookup.get(service, 0.0)), 2)
        rows.append({
            "provider": provider,
            "billing_account_id": account[provider],
            "service_name": service,
            "charge_period_start": day.isoformat(),
            "baseline_daily": f"{base:.2f}",
            "spiked_billed_cost": f"{spiked:.2f}",
            "multiplier": f"{mult:g}",
            "severity": severity,
        })
    _write_csv(GROUND_TRUTH, cols, rows)
    return rows


# --------------------------------------------------------------------------- #
# Helpers + main                                                              #
# --------------------------------------------------------------------------- #
def _write_csv(path: Path, cols, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def main():
    aws = generate_aws()
    azure = generate_azure()
    gcp = generate_gcp()
    truth = write_ground_truth()

    print(f"FocusLens generators - window {WINDOW_START} -> {WINDOW_END} "
          f"({WINDOW_DAYS} days), seed {SEED}\n")
    for label, path, rows in [
        ("AWS   (aws_cur.csv)",    RAW / "aws_cur.csv",      aws),
        ("Azure (azure_export.csv)", RAW / "azure_export.csv", azure),
        ("GCP   (gcp_billing.csv)", RAW / "gcp_billing.csv",  gcp),
    ]:
        print(f"  {label:32} {len(rows):5d} rows   sha256:{_sha256(path)}")
    print(f"\n  ground_truth_anomalies.csv        {len(truth):5d} rows   "
          f"sha256:{_sha256(GROUND_TRUTH)}")
    print("\n  Planted anomalies:")
    for provider, service, offset, mult, sev in ANOMALIES:
        day = WINDOW_START + timedelta(days=offset)
        print(f"    {day}  {provider:5}  {service:36} x{mult:<4} ({sev})")
    print("\nDone. Re-run to confirm the sha256 values are identical.")


if __name__ == "__main__":
    main()