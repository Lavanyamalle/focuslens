"""FocusLens - allocation queries (Step 5, provider-filter added Step 8).

Reads the normalized FOCUS Parquet (written by ingest/normalize.py in Step 4)
and returns allocation views as pandas DataFrames for the Step 7/8 dashboard:

  * spend by provider
  * spend by billing account
  * spend by service and by service category
  * spend by team tag and by environment tag
  * allocation coverage % per provider (share of Usage spend carrying a team tag)

Every view is the same shape - "sum a metric, sliced by dimensions" - restricted
to real consumption (ChargeCategory = 'Usage'). Purchase / Tax / Credit rows are
excluded, so allocation totals describe spend that a team can actually own.

The module imports cleanly (each view is a function returning a DataFrame); run
it directly (`python analytics/allocation.py`) to print every view.
"""

from pathlib import Path

import duckdb
import pandas as pd

# The FOCUS dataset written in Step 4. The ** glob walks every BillingMonth=*/
# partition folder; DuckDB reads Parquet directly - no import, no server.
FOCUS_GLOB = "data/focus/**/*.parquet"

# One shared definition of "spend": real usage only. Centralized so every view
# filters the same way and no view can silently disagree about what counts.
USAGE = "ChargeCategory = 'Usage'"


def _tag(key: str) -> str:
    """SQL that pulls one tag value out of the canonical Tags JSON.

    Tags is normalized to sorted JSON, or an empty string when untagged. NULLIF
    turns that empty-string marker into SQL NULL first, so json_extract_string is
    never handed a non-JSON input; a missing key also yields NULL.
    """
    return f"json_extract_string(NULLIF(Tags, ''), '$.{key}')"


def _provider_clause(providers=None) -> str:
    """Optional `AND ProviderName IN (...)` for views the dashboard filters.

    providers is either None (no filter - identical to Step 5) or a list drawn
    from the fixed {AWS, Azure, GCP} multiselect, so the values are a whitelist,
    not free user input. Applied BEFORE GROUP BY, so it also fixes the top-N case
    (spend_by_service LIMITs after this narrows the rows).
    """
    if not providers:
        return ""
    quoted = ", ".join(f"'{p}'" for p in providers)
    return f" AND ProviderName IN ({quoted})"


def _query(sql: str) -> pd.DataFrame:
    """Run one SQL statement against the FOCUS Parquet, return a DataFrame."""
    return duckdb.sql(sql).df()


def spend_by_provider() -> pd.DataFrame:
    return _query(f"""
        SELECT ProviderName AS provider,
               round(sum(BilledCost), 2) AS billed_usage,
               count(*)                  AS row_count
        FROM '{FOCUS_GLOB}'
        WHERE {USAGE}
        GROUP BY provider
        ORDER BY billed_usage DESC
    """)


def spend_by_account() -> pd.DataFrame:
    return _query(f"""
        SELECT ProviderName    AS provider,
               BillingAccountId AS account,
               round(sum(BilledCost), 2) AS billed_usage
        FROM '{FOCUS_GLOB}'
        WHERE {USAGE}
        GROUP BY provider, account
        ORDER BY billed_usage DESC
    """)


def spend_by_service(top: int = 15, providers=None) -> pd.DataFrame:
    return _query(f"""
        SELECT ProviderName AS provider,
               ServiceName  AS service,
               round(sum(BilledCost), 2) AS billed_usage
        FROM '{FOCUS_GLOB}'
        WHERE {USAGE}{_provider_clause(providers)}
        GROUP BY provider, service
        ORDER BY billed_usage DESC
        LIMIT {top}
    """)


def spend_by_category(providers=None) -> pd.DataFrame:
    return _query(f"""
        SELECT ServiceCategory AS category,
               round(sum(BilledCost), 2) AS billed_usage
        FROM '{FOCUS_GLOB}'
        WHERE {USAGE}{_provider_clause(providers)}
        GROUP BY category
        ORDER BY billed_usage DESC
    """)


def spend_by_tag(key: str = "team", providers=None) -> pd.DataFrame:
    tag = _tag(key)
    return _query(f"""
        SELECT coalesce({tag}, '(untagged)') AS {key},
               round(sum(BilledCost), 2) AS billed_usage
        FROM '{FOCUS_GLOB}'
        WHERE {USAGE}{_provider_clause(providers)}
        GROUP BY 1
        ORDER BY billed_usage DESC
    """)


def coverage_by_provider(key: str = "team") -> pd.DataFrame:
    """Allocation coverage %: share of Usage spend carrying the given tag key."""
    tag = _tag(key)
    return _query(f"""
        SELECT ProviderName AS provider,
               round(sum(BilledCost), 2) AS usage_spend,
               round(100.0 * sum(CASE WHEN {tag} IS NOT NULL
                                      THEN BilledCost ELSE 0 END)
                     / sum(BilledCost), 1) AS coverage_pct
        FROM '{FOCUS_GLOB}'
        WHERE {USAGE}
        GROUP BY provider
        ORDER BY provider
    """)


def main() -> None:
    if not list(Path("data/focus").glob("**/*.parquet")):
        raise SystemExit(
            "No FOCUS Parquet found under data/focus/. "
            "Run `python ingest\\normalize.py` (Step 4) first, from the repo root."
        )

    grand_total = duckdb.sql(
        f"SELECT round(sum(BilledCost), 2) FROM '{FOCUS_GLOB}' WHERE {USAGE}"
    ).fetchone()[0]

    print(f"\nFocusLens allocation views - Usage spend only "
          f"(ChargeCategory = 'Usage'), total ${grand_total:,.2f}\n")

    views = {
        "Spend by provider":                spend_by_provider(),
        "Spend by billing account":         spend_by_account(),
        "Spend by service (top 15)":        spend_by_service(),
        "Spend by service category":        spend_by_category(),
        "Spend by team tag":                spend_by_tag("team"),
        "Spend by environment tag":         spend_by_tag("env"),
        "Allocation coverage % (team tag)": coverage_by_provider("team"),
    }
    for title, df in views.items():
        print(f"--- {title} ---")
        print(df.to_string(index=False))
        print()


if __name__ == "__main__":
    main()
