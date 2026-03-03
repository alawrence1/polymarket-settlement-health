#!/usr/bin/env python3
"""
Entry point: analyse collected trade lifecycle data.

Steps:
  1. Cross-reference WS-captured trades against the on-chain subgraph
  2. Compute per-market and aggregate metrics
  3. Print report and generate charts

Usage examples:
  python run_analysis.py --window 24h
  python run_analysis.py --window 7d
  python run_analysis.py --start 2026-02-20T00:00:00 --end 2026-02-24T00:00:00
  python run_analysis.py --window 24h --skip-verify
  python run_analysis.py --window 7d --reset           # re-verify from scratch
"""

import argparse
import asyncio
import logging
import time
from datetime import datetime, timezone

from analysis import (
    aggregate_by_tier,
    compute_market_metrics,
    load_trades,
    plot_charts,
    print_report,
)
from confirm import verify_trades


WINDOW_SECONDS = {
    "24h": 86400,
    "7d": 7 * 86400,
}


def parse_args():
    p = argparse.ArgumentParser(description="Polymarket trade lifecycle analysis")
    p.add_argument(
        "--window", choices=["24h", "7d"], default="24h",
        help="Predefined analysis window (default: 24h)",
    )
    p.add_argument("--start", type=str, help="Custom start time (ISO 8601, UTC assumed)")
    p.add_argument("--end", type=str, help="Custom end time (ISO 8601, UTC assumed)")
    p.add_argument("--output-prefix", default="polymarket", help="Filename prefix for chart PNGs")
    p.add_argument("--db", default=None, help="Path to SQLite database (default: config.DB_PATH)")
    p.add_argument(
        "--skip-verify", action="store_true",
        help="Skip on-chain verification (use WS-only confirmation)",
    )
    p.add_argument(
        "--reset", action="store_true",
        help="Clear prior verification data and re-verify from scratch",
    )
    return p.parse_args()


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)-8s  %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    args = parse_args()

    if args.start and args.end:
        start_ts = datetime.fromisoformat(args.start).timestamp()
        end_ts = datetime.fromisoformat(args.end).timestamp()
    else:
        end_ts = time.time()
        start_ts = end_ts - WINDOW_SECONDS[args.window]

    start_str = datetime.fromtimestamp(start_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    end_str = datetime.fromtimestamp(end_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    print(f"Analysing window: {start_str}  →  {end_str}")

    db_kwargs = {}
    if args.db:
        db_kwargs["db_path"] = args.db

    # Step 1: verify against on-chain subgraph
    if not args.skip_verify:
        print("\nStep 1: Verifying trades against on-chain subgraph …")
        stats = asyncio.run(verify_trades(
            start_ts, end_ts, reset=args.reset, **db_kwargs,
        ))
        if "error" not in stats:
            print(f"  Confirmed: {stats['confirmed']:,}")
            print(f"  Failed (no on-chain match): {stats['failed']:,}")
            print(f"  Already verified: {stats['already_verified']:,}")
        print()
    else:
        print("\nSkipping on-chain verification (--skip-verify)\n")

    # Step 2: load and analyse
    trades = load_trades(start_ts, end_ts, **db_kwargs)
    if not trades:
        print("No trades found in this window. Is the collector running?")
        return

    print(f"Loaded {len(trades):,} trades")

    metrics = compute_market_metrics(trades)
    sports_stats, non_sports_stats = aggregate_by_tier(metrics)
    print_report(sports_stats, non_sports_stats, metrics, start_ts, end_ts)
    plot_charts(metrics, args.output_prefix)


if __name__ == "__main__":
    main()
