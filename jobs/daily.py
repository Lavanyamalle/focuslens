"""FocusLens - daily anomaly job (Step 11).

Orchestrator only: runs the Step-10 entry point (jobs/explain.py) as a subprocess with
THIS interpreter, then reads the persisted store and delivers a summary to a webhook.
Fallback-first: no WEBHOOK_URL -> skip cleanly; bad webhook -> warn and continue.
Path-independent: chdir to repo root (from __file__) so repo-relative globs resolve.
Leaves evidence: every log line is also appended to data/logs/daily.log.
"""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
os.chdir(REPO_ROOT)
sys.path.insert(0, str(REPO_ROOT / "jobs"))

EXPLAIN = REPO_ROOT / "jobs" / "explain.py"
LOG_PATH = REPO_ROOT / "data" / "logs" / "daily.log"

SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def log(msg: str) -> None:
    line = f"{datetime.now(timezone.utc).isoformat(timespec='seconds')}  {msg}"
    print(line, flush=True)
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def run_pipeline() -> int:
    log(f"pipeline: running {EXPLAIN.name} via {Path(sys.executable).name}")
    proc = subprocess.run(
        [sys.executable, str(EXPLAIN)],
        cwd=str(REPO_ROOT),
        env=os.environ.copy(),
        capture_output=True,
        text=True,
    )
    for ln in (proc.stdout or "").rstrip().splitlines():
        log(f"  explain| {ln}")
    if proc.returncode != 0:
        log(f"pipeline FAILED (exit {proc.returncode}): {(proc.stderr or '').strip()[:500]}")
    return proc.returncode


def compose_message(df) -> str:
    if df is None or len(df) == 0:
        return "FocusLens: no anomalies in the store."
    df = df.assign(_rank=df["severity"].map(lambda v: SEVERITY_ORDER.get(str(v), 9)))
    df = df.sort_values(["_rank", "z_score"], ascending=[True, False])
    lines = [f"*FocusLens anomaly report* - {len(df)} anomaly(ies):"]
    for _, r in df.iterrows():
        mult = r.get("multiplier")
        mult_s = f"{float(mult):.1f}x" if mult is not None and mult == mult else "?x"
        lines.append(
            f"- [{r.get('severity', '?')}] {r.get('provider', '?')} "
            f"{r.get('service_name', '?')} on {r.get('charge_period_start', '?')}: "
            f"{mult_s} over normal (z={r.get('z_score', '?')}, via {r.get('explanation_source', '?')})"
        )
    return "\n".join(lines)


def _mask(url: str) -> str:
    return url[:30] + "\u2026" if len(url) > 30 else url


def deliver(text: str) -> None:
    url = os.environ.get("WEBHOOK_URL", "").strip()
    if not url:
        log("delivery: skipped (no WEBHOOK_URL set) - pipeline still succeeded")
        return
    try:
        import requests
        resp = requests.post(url, json={"text": text}, timeout=10)
        if 200 <= resp.status_code < 300:
            log(f"delivery: posted OK (HTTP {resp.status_code}) to {_mask(url)}")
        else:
            log(f"delivery: webhook returned HTTP {resp.status_code} - continuing anyway")
    except Exception as exc:
        log(f"delivery: FAILED ({type(exc).__name__}: {exc}) - continuing anyway")


def main() -> int:
    log("=== FocusLens daily job start ===")
    rc = run_pipeline()
    if rc != 0:
        log("=== daily job end (pipeline error) ===")
        return rc
    from explain import load_store
    df = load_store()
    log(f"store: loaded {len(df)} row(s)")
    deliver(compose_message(df))
    log("=== daily job end (ok) ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
