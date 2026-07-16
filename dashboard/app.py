"""FocusLens - Streamlit dashboard v1 (Step 7).

Overview line chart (90-day daily Usage spend by provider) plus a provider filter
that also drives the headline metrics. Presentation only: every number comes from
analytics/reporting.py via DuckDB - there is no SQL in this file.
"""
import sys
from pathlib import Path

# app.py lives in <repo>/dashboard/. Put <repo>/analytics on the import path so
# `import reporting` resolves the same way it does when you run
# `python analytics\reporting.py` from the repo root (there, that script own
# folder is on sys.path). Reproducing that here is why no __init__.py is needed.
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "analytics"))

import streamlit as st
import reporting  # analytics/reporting.py - the Step 6 query layer

PROVIDERS = ["AWS", "Azure", "GCP"]

st.set_page_config(page_title="FocusLens", layout="wide")
st.title("FocusLens - multi-cloud spend")
st.caption("FOCUS-normalized Usage spend | AWS | Azure | GCP | 90-day window")

# reporting.py reads FROM 'data/focus/**/*.parquet', a path relative to where you
# LAUNCH streamlit - so this app must be started from the repo root. If the data
# is not visible from here, say so plainly instead of throwing a raw traceback.
if not Path("data/focus").exists():
    st.error(
        "Can't see data/focus/ from here.\n\n"
        "Launch from the repo root:  streamlit run dashboard\\app.py\n\n"
        "and make sure the data exists first:\n"
        "  python ingest\\generators.py\n"
        "  python ingest\\normalize.py"
    )
    st.stop()

# One wide DataFrame drives everything: index = day, one column per provider.
# Feeding a query-module DataFrame straight into Streamlit IS the design.
trend = reporting.daily_trend_by_provider()

selected = st.multiselect("Providers", PROVIDERS, default=PROVIDERS)
if not selected:
    st.info("Pick at least one provider.")
    st.stop()

view = trend[selected]  # subset columns -> filters the chart AND the metrics together

# Headline metrics, summed from the same frame the chart draws (so they can't disagree).
total = float(view.to_numpy().sum())
metric_cols = st.columns(len(selected) + 1)
metric_cols[0].metric("Total Usage spend", f"${total:,.2f}")
for i, provider in enumerate(selected, start=1):
    metric_cols[i].metric(provider, f"${float(view[provider].sum()):,.2f}")

st.subheader("Daily spend trend")
st.line_chart(view)  # wide frame -> one line per provider, date on the x-axis
