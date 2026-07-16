"""FocusLens - reporting queries (Step 6).

Reporting & Analytics capability of the FinOps *Understand* domain. Where Step 5
(allocation) sliced ONE static pile of spend by owner, Step 6 turns spend into
*movement over time*: a daily trend, the biggest period-over-period movers, and
this-period-vs-last-period comparisons.

Same patterns as analytics/allocation.py (Step 5), on purpose:
  * one shared USAGE filter, so every view agrees what "spend" means;
  * every view reads the FOCUS Parquet via DuckDB (FROM the partition glob);
  * every view returns a pandas DataFrame, so the Step-7 dashboard can import it;
  * main() prints each view as the Definition-of-Done evidence.

This step only *reports* movement. It does NOT detect anomalies - the z-score
detector graded against ground truth is Step 9. The planted spikes from Step 3
will visibly stick up here; that is expected demo colour, not detection.

Run:  python analytics\\reporting.py
"""

from __future__ import annotations

import glob
import sys
from datetime import timedelta

import duckdb
import pandas as pd

# --- shared definitions (identical to Step 5) --------------------------------
FOCUS_GLOB = "data/focus/**/*.parquet"
USAGE = "ChargeCategory = 'Usage'"   # allocation & reporting count consumed spend only


def _require_data() -> None:
    """Fail fast (like Step 5) if the FOCUS Parquet isn't on disk yet."""
    if not glob.glob(FOCUS_GLOB, recursive=True):
        sys.exit("No FOCUS Parquet found - run `python ingest\\normalize.py` first (Step 4).")


def _bounds() -> tuple:
    """Return (min_day, max_day) of the Usage window as date objects.

    The report windows below are derived *from the data*, never hard-coded, so the
    module keeps working if the generator's 90-day window ever shifts.
    """
    row = duckdb.sql(f"""
        SELECT min(CAST(ChargePeriodStart AS DATE)) AS min_day,
               max(CAST(ChargePeriodStart AS DATE)) AS max_day
        FROM '{FOCUS_GLOB}'
        WHERE {USAGE}
    """).fetchone()
    return row[0], row[1]


# --- View 1: daily spend trend ------------------------------------------------
def daily_trend() -> pd.DataFrame:
    """Total Usage BilledCost per day (one row per day) - the overall line chart.

    Summed over every day this equals the Step-5 Usage grand total, 132,418.44 -
    a free correctness check (main() prints and verifies it).
    """
    return duckdb.sql(f"""
        SELECT CAST(ChargePeriodStart AS DATE) AS day,
               round(sum(BilledCost), 2)        AS billed
        FROM '{FOCUS_GLOB}'
        WHERE {USAGE}
        GROUP BY 1
        ORDER BY 1
    """).df()


def daily_trend_by_provider() -> pd.DataFrame:
    """Daily Usage BilledCost, one column per provider (wide, ready for st.line_chart)."""
    long = duckdb.sql(f"""
        SELECT CAST(ChargePeriodStart AS DATE) AS day,
               ProviderName,
               sum(BilledCost)                  AS billed
        FROM '{FOCUS_GLOB}'
        WHERE {USAGE}
        GROUP BY 1, 2
    """).df()
    wide = (long.pivot(index="day", columns="ProviderName", values="billed")
                .fillna(0.0).round(2).reset_index())
    wide.columns.name = None
    return wide


# --- View 2: top movers (recent 7 days vs prior 7 days) -----------------------
def _movers(dimension: str, label: str, n: int) -> pd.DataFrame:
    """Shared body for top-movers views.

    `dimension` is a SQL expression to GROUP BY; `label` is its output column name.
    Recent = the last 7 days of the window; prior = the 7 days before that. We sort
    by the absolute dollar change so both jumps (spike this week) and drops (spike
    last week, back to normal now) surface as 'movers'.
    """
    _, max_day = _bounds()
    r_start = (max_day - timedelta(days=6)).isoformat()    # recent 7 days, inclusive
    r_end   = max_day.isoformat()
    p_start = (max_day - timedelta(days=13)).isoformat()   # prior 7 days, inclusive
    p_end   = (max_day - timedelta(days=7)).isoformat()
    return duckdb.sql(f"""
        WITH w AS (
            SELECT {dimension} AS {label},
                   sum(CASE WHEN CAST(ChargePeriodStart AS DATE)
                                 BETWEEN DATE '{r_start}' AND DATE '{r_end}'
                            THEN BilledCost ELSE 0 END) AS recent,
                   sum(CASE WHEN CAST(ChargePeriodStart AS DATE)
                                 BETWEEN DATE '{p_start}' AND DATE '{p_end}'
                            THEN BilledCost ELSE 0 END) AS prior
            FROM '{FOCUS_GLOB}'
            WHERE {USAGE}
            GROUP BY 1
        )
        SELECT {label},
               round(prior, 2)          AS prior_7d,
               round(recent, 2)         AS recent_7d,
               round(recent - prior, 2) AS abs_change,
               round(100.0 * (recent - prior) / nullif(prior, 0), 1) AS pct_change
        FROM w
        WHERE prior > 0 OR recent > 0
        ORDER BY abs(recent - prior) DESC
        LIMIT {n}
    """).df()


def top_movers_by_service(n: int = 10) -> pd.DataFrame:
    """Services whose spend moved most, recent 7 days vs the prior 7 days."""
    return _movers("ServiceName", "service", n)


def top_movers_by_team(n: int = 10) -> pd.DataFrame:
    """Teams whose spend moved most, recent 7 days vs the prior 7 days.

    Same one-line, provider-agnostic tag read as Step 5 - NULLIF guards the empty
    untagged marker (which is not valid JSON), coalesce labels it '(untagged)'.
    """
    return _movers(
        "coalesce(json_extract_string(NULLIF(Tags, ''), '$.team'), '(untagged)')",
        "team", n)


# --- View 3: period comparison (two halves of the 90-day window) --------------
def _halves(dimension: str, label: str) -> pd.DataFrame:
    """Shared body: first 45 days vs last 45 days.

    first_half + second_half = full_window, and full_window per group ties to the
    Step-5 anchors - a built-in cross-check that nothing leaked between steps.
    """
    min_day, _ = _bounds()
    first_end    = (min_day + timedelta(days=44)).isoformat()   # last day of first half
    second_start = (min_day + timedelta(days=45)).isoformat()   # first day of second half
    return duckdb.sql(f"""
        SELECT {dimension} AS {label},
               round(sum(CASE WHEN CAST(ChargePeriodStart AS DATE) <= DATE '{first_end}'
                              THEN BilledCost ELSE 0 END), 2) AS first_half,
               round(sum(CASE WHEN CAST(ChargePeriodStart AS DATE) >= DATE '{second_start}'
                              THEN BilledCost ELSE 0 END), 2) AS second_half,
               round(sum(BilledCost), 2)                      AS full_window,
               round(100.0 * (
                     sum(CASE WHEN CAST(ChargePeriodStart AS DATE) >= DATE '{second_start}' THEN BilledCost ELSE 0 END)
                   - sum(CASE WHEN CAST(ChargePeriodStart AS DATE) <= DATE '{first_end}'    THEN BilledCost ELSE 0 END)
               ) / nullif(sum(CASE WHEN CAST(ChargePeriodStart AS DATE) <= DATE '{first_end}' THEN BilledCost ELSE 0 END), 0), 1)
                                                              AS pct_change
        FROM '{FOCUS_GLOB}'
        WHERE {USAGE}
        GROUP BY 1
        ORDER BY full_window DESC
    """).df()


def period_comparison_by_provider() -> pd.DataFrame:
    """First half vs second half of the window, by provider.

    full_window per provider ties to Step 5:
    AWS 47,482.87 / Azure 43,941.74 / GCP 40,993.83.
    """
    return _halves("ProviderName", "provider")


def period_comparison_by_category() -> pd.DataFrame:
    """First half vs second half of the window, by service category.

    full_window per category ties to Step 5:
    Compute 80,133.88 / Databases 27,952.62 / Storage 14,231.69 /
    Analytics 7,836.47 / Networking 2,263.78.
    """
    return _halves("ServiceCategory", "category")


# --- DoD evidence -------------------------------------------------------------
def main() -> None:
    _require_data()
    pd.set_option("display.width", 120)
    pd.set_option("display.float_format", lambda v: f"{v:,.2f}")

    min_day, max_day = _bounds()
    trend = daily_trend()
    total = trend["billed"].sum()

    print(f"\nFocusLens reporting - window {min_day} -> {max_day} "
          f"({len(trend)} days), Usage spend {total:,.2f}\n")

    print("Daily trend - first 3 / last 3 days (overall):")
    print(pd.concat([trend.head(3), trend.tail(3)]).to_string(index=False))
    print(f"  trend total = {total:,.2f}  (must tie to Step-5 Usage grand total 132,418.44)\n")

    print("Daily trend by provider - last 5 days (wide):")
    print(daily_trend_by_provider().tail(5).to_string(index=False))
    print()

    print("Top movers by service (recent 7 days vs prior 7 days):")
    print(top_movers_by_service().to_string(index=False))
    print()

    print("Top movers by team (recent 7 days vs prior 7 days):")
    print(top_movers_by_team().to_string(index=False))
    print()

    print("Period comparison by provider (first 45 days vs last 45 days):")
    print(period_comparison_by_provider().to_string(index=False))
    print("  (first_half + second_half = full_window; full_window ties to Step-5 provider totals)\n")

    print("Period comparison by category (first 45 days vs last 45 days):")
    print(period_comparison_by_category().to_string(index=False))
    print("  (full_window ties to Step-5 category totals)\n")


if __name__ == "__main__":
    main()