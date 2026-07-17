"""FocusLens - Streamlit dashboard v2 (Step 8).

Extends the Step-7 overview (daily trend + provider filter + headline metrics)
with the Allocation capability: spend by team tag, environment tag, service, and
service category, plus a per-provider coverage meter that names unowned spend.

Presentation only - every number comes from analytics/ via DuckDB; there is no SQL
in this file. One provider filter drives every panel:
  * the overview + coverage frames still carry a provider column -> filtered here
    (row/column subset, the Step-7 way);
  * the by-tag / by-service / by-category frames aggregate provider away -> the
    filter is pushed into SQL via each view's providers= argument.
"""
import sys
from pathlib import Path

# app.py lives in <repo>/dashboard/. Put <repo>/analytics on the import path so
# `import reporting` / `import allocation` resolve the same way they do when you
# run those modules from the repo root. Reproducing that is why no __init__.py is
# needed. (Step 7 mental model #2.)
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "analytics"))

import streamlit as st
import reporting    # analytics/reporting.py  - Step 6 query layer (overview)
import allocation   # analytics/allocation.py - Step 5 query layer (allocation)

PROVIDERS = ["AWS", "Azure", "GCP"]

st.set_page_config(page_title="FocusLens", layout="wide")
st.title("FocusLens - multi-cloud spend")
st.caption("FOCUS-normalized Usage spend | AWS | Azure | GCP | 90-day window")

# reporting/allocation read FROM 'data/focus/**/*.parquet', a path relative to
# where you LAUNCH streamlit - so this app must start from the repo root. If the
# data isn't visible from here, say so plainly instead of a raw traceback.
if not Path("data/focus").exists():
    st.error(
        "Can't see data/focus/ from here.\n\n"
        "Launch from the repo root:  streamlit run dashboard\\app.py\n\n"
        "and make sure the data exists first:\n"
        "  python ingest\\generators.py\n"
        "  python ingest\\normalize.py"
    )
    st.stop()

# One selection drives every panel below.
selected = st.multiselect("Providers", PROVIDERS, default=PROVIDERS)
if not selected:
    st.info("Pick at least one provider.")
    st.stop()

# ---------------------------------------------------------------------------
# Overview (Step 7): daily trend + headline totals. This frame is WIDE (one
# column per provider), so the filter is a column subset - the Step-7 way.
# ---------------------------------------------------------------------------
trend = reporting.daily_trend_by_provider()
view = trend[selected]

total = float(view.to_numpy().sum())
metric_cols = st.columns(len(selected) + 1)
metric_cols[0].metric("Total Usage spend", f"${total:,.2f}")
for i, provider in enumerate(selected, start=1):
    metric_cols[i].metric(provider, f"${float(view[provider].sum()):,.2f}")

st.subheader("Daily spend trend")
st.line_chart(view)

# ---------------------------------------------------------------------------
# Allocation (Step 8): who/what owns the spend, plus team-tag coverage.
# ---------------------------------------------------------------------------
st.header("Allocation")

# Coverage meter. coverage_by_provider() KEEPS a provider column, so filter it the
# Step-7 way (row subset). Unowned $ is read straight from the (untagged) row of
# the team-tag breakdown, so it always matches the filter exactly.
cov = allocation.coverage_by_provider("team")
cov = cov[cov["provider"].isin(selected)]

team = allocation.spend_by_tag("team", providers=selected)
untagged = float(team.loc[team["team"] == "(untagged)", "billed_usage"].sum())

st.subheader("Allocation coverage (team tag)")
cov_cols = st.columns(len(selected) + 1)
cov_cols[0].metric("Unowned (untagged) spend", f"${untagged:,.2f}")
for col, (_, r) in zip(cov_cols[1:], cov.iterrows()):
    pct = float(r["coverage_pct"])
    col.metric(f"{r['provider']} coverage", f"{pct:.1f}%")
    col.progress(min(int(round(pct)), 100))

# Breakdowns. These frames aggregate provider away (or LIMIT before filtering),
# so the filter is pushed into SQL via providers=selected.
env = allocation.spend_by_tag("env", providers=selected)
cat = allocation.spend_by_category(providers=selected)
svc = allocation.spend_by_service(providers=selected)

c1, c2 = st.columns(2)
with c1:
    st.subheader("Spend by team")
    st.bar_chart(team.set_index("team")["billed_usage"])
with c2:
    st.subheader("Spend by environment")
    st.bar_chart(env.set_index("env")["billed_usage"])

c3, c4 = st.columns(2)
with c3:
    st.subheader("Spend by service category")
    st.bar_chart(cat.set_index("category")["billed_usage"])
with c4:
    st.subheader("Spend by service (top 15)")
    svc_labeled = svc.assign(label=svc["provider"] + " - " + svc["service"])
    st.bar_chart(svc_labeled.set_index("label")["billed_usage"])

import sys as _sys
from pathlib import Path as _Path

_REPO = _Path(__file__).resolve().parents[1]
if str(_REPO / "jobs") not in _sys.path:
    _sys.path.insert(0, str(_REPO / "jobs"))
from explain import load_store

_SEV_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}

st.header("Anomaly feed")
st.caption(
    "Cost spikes found by the daily job (jobs/daily.py), explained and persisted to the "
    "anomalies store. Worst first."
)

_anoms = load_store()
if len(_anoms) == 0:
    st.info("No anomalies in the store yet. Run `python jobs\\daily.py` (or wait for the 08:00 job).")
else:
    _anoms = _anoms.assign(_rank=_anoms["severity"].map(lambda v: _SEV_RANK.get(str(v), 9)))
    _anoms = _anoms.sort_values(["_rank", "z_score"], ascending=[True, False])

    _c1, _c2 = st.columns(2)
    _c1.metric("Anomalies", len(_anoms))
    _c2.metric("High / critical", int((_anoms["_rank"] <= 1).sum()))

    for _, _r in _anoms.iterrows():
        _mult = float(_r["multiplier"])
        _title = (
            f"[{_r['severity']}] {_r['provider']} \u00b7 {_r['service_name']} "
            f"\u00b7 {_r['charge_period_start']}  \u2014  {_mult:.1f}\u00d7 over normal"
        )
        with st.expander(_title, expanded=False):
            _m1, _m2, _m3 = st.columns(3)
            _m1.metric("Observed", f"${float(_r['observed_cost']):,.2f}")
            _m2.metric("14-day baseline", f"${float(_r['baseline_mean']):,.2f}")
            _m3.metric("z-score", f"{float(_r['z_score']):.1f}")
            st.write(_r["explanation"])
            st.caption(
                f"source: {_r['explanation_source']}  \u00b7  model: {_r['model']}  "
                f"\u00b7  detected {_r['detected_at']}"
            )
