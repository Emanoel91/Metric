"""
collect_daily_snapshot.py — records ONE snapshot of every Metric pool per UTC day.

Run it once at the end of each UTC day (the GitHub Action does this at 23:50 UTC):
    python collect_daily_snapshot.py

Writes / updates:
    data/metric_pools_daily.csv    one row per (date, chain, pool): TVL, 24h volume, fees, APR, flows, tier, ...
    data/metric_quotes_daily.csv   one row per (date, chain, pool): spread and order-book depth (top pools by TVL)

Re-running on the same day replaces that day's rows (safe to run twice).
A run that starts within the first hour after midnight UTC is filed under the PREVIOUS day, so a delayed
scheduler (GitHub cron can lag) still records the day that just ended.  Override with:  --date YYYY-MM-DD
"""
import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

import metric_common as mc

DATA = Path("data")
POOLS_CSV = DATA / "metric_pools_daily.csv"
QUOTES_CSV = DATA / "metric_quotes_daily.csv"
GRACE = timedelta(hours=1)


def merge_write(path: Path, new: pd.DataFrame, key_cols):
    """Append `new`, replacing any existing rows for the same date(s)."""
    if path.exists():
        old = pd.read_csv(path)
        old["date"] = pd.to_datetime(old["date"], errors="coerce")
        old = old[~old["date"].isin(new["date"].unique())]
        new = pd.concat([old, new], ignore_index=True)
    new = new.sort_values(["date"] + key_cols).reset_index(drop=True)
    new["date"] = pd.to_datetime(new["date"]).dt.strftime("%Y-%m-%d")
    path.parent.mkdir(parents=True, exist_ok=True)
    new.to_csv(path, index=False)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="override the snapshot date (YYYY-MM-DD)")
    ap.add_argument("--quote-top", type=int, default=100, help="pools per chain to quote for depth/spread")
    args = ap.parse_args()

    date = pd.Timestamp(args.date) if args.date else pd.Timestamp((datetime.now(timezone.utc) - GRACE).date())

    chains = mc.fetch_chains()
    print(f"Chains: {chains}")
    pools, _, errors = mc.build_pools(chains, min_tvl=0)
    for e in errors:
        print("WARNING:", e)
    if pools.empty:
        print("No pools fetched — nothing recorded.")
        sys.exit(1)

    snap = mc.snapshot_from_pools(pools, date)
    merge_write(POOLS_CSV, snap, ["chain_id", "pool"])
    print(f"{date.date()}: recorded {len(snap)} pools -> {POOLS_CSV}")

    quotes = mc.fetch_quotes(pools, top_per_chain=args.quote_top)
    if not quotes.empty:
        merge_write(QUOTES_CSV, mc.quotes_snapshot(quotes, date), ["chain_id", "pool"])
        print(f"{date.date()}: recorded {len(quotes)} quotes -> {QUOTES_CSV}")
    else:
        print("No quotes returned — quote history not updated.")


if __name__ == "__main__":
    main()
