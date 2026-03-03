"""
Offline analysis of collected trade lifecycle data.

Computes per-market and aggregate reliability metrics, prints a report,
and generates three charts (latency histogram, liquidity scatter, tier bar).
"""

import sqlite3
from datetime import datetime, timezone

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D

from config import (
    DB_PATH,
    HEALTHY_CONFIRM_RATE,
    HEALTHY_FAILED_RATE,
    HEALTHY_MEDIAN_LATENCY_S,
    MIN_TRADES_FOR_ANALYSIS,
)


# ── Data loading ───────────────────────────────────────────────────────────────

def load_trades(start_ts: float, end_ts: float, db_path: str = DB_PATH) -> list[dict]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    if "trades" not in tables or "markets" not in tables:
        conn.close()
        return []

    rows = conn.execute(
        """SELECT t.trade_id, t.asset_id, t.market_id, t.price, t.size,
                  t.side, t.status, t.matched_ts, t.confirmed_ts,
                  t.failed_ts, t.retry_count, t.tx_hash,
                  m.liquidity, m.tier, m.question
           FROM trades t
           JOIN markets m ON t.market_id = m.market_id
           WHERE t.matched_ts BETWEEN ? AND ?""",
        (start_ts, end_ts),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ── Per-market metrics ─────────────────────────────────────────────────────────

def compute_market_metrics(trades: list[dict]) -> list[dict]:
    by_market: dict[str, list[dict]] = {}
    for t in trades:
        by_market.setdefault(t["market_id"], []).append(t)

    results = []
    for mid, market_trades in by_market.items():
        first = market_trades[0]
        total_matched = len(market_trades)

        confirmed = [t for t in market_trades if t["status"] == "CONFIRMED"]
        failed = [t for t in market_trades if t["status"] == "FAILED"]
        retrying = [t for t in market_trades if (t["retry_count"] or 0) > 0]

        matched_notional = sum(t["price"] * t["size"] for t in market_trades)
        confirmed_notional = sum(t["price"] * t["size"] for t in confirmed)

        confirm_rate_count = len(confirmed) / total_matched if total_matched else 0
        confirm_rate_notional = confirmed_notional / matched_notional if matched_notional else 0

        latencies = []
        for t in confirmed:
            if t["confirmed_ts"] and t["matched_ts"]:
                lat = max(0.0, t["confirmed_ts"] - t["matched_ts"])
                latencies.append(lat)

        median_lat = float(np.median(latencies)) if latencies else None
        p95_lat = float(np.percentile(latencies, 95)) if latencies else None

        failed_rate = len(failed) / total_matched if total_matched else 0
        is_healthy = (
            confirm_rate_count >= HEALTHY_CONFIRM_RATE
            and failed_rate <= HEALTHY_FAILED_RATE
            and median_lat is not None
            and median_lat <= HEALTHY_MEDIAN_LATENCY_S
        )

        results.append({
            "market_id": mid,
            "question": (first.get("question") or "")[:80],
            "liquidity": first.get("liquidity", 0),
            "tier": first.get("tier", ""),
            "total_matched": total_matched,
            "total_confirmed": len(confirmed),
            "total_failed": len(failed),
            "total_retry": len(retrying),
            "confirm_rate_count": confirm_rate_count,
            "confirm_rate_notional": confirm_rate_notional,
            "median_latency": median_lat,
            "p95_latency": p95_lat,
            "is_healthy": is_healthy,
            "latencies": latencies,
        })

    return results


# ── Aggregate analysis ─────────────────────────────────────────────────────────

TIER_LABELS = {
    "sports": "Sports (Low Liquidity)",
    "non_sports": "Non-Sports (Low Liquidity)",
}


def _tier_stats(markets: list[dict], label: str) -> dict:
    if not markets:
        return {"label": label, "count": 0}

    rates = [m["confirm_rate_count"] for m in markets]
    all_latencies = []
    for m in markets:
        all_latencies.extend(m.get("latencies", []))

    healthy_count = sum(1 for m in markets if m["is_healthy"])

    return {
        "label": label,
        "count": len(markets),
        "avg_confirm_rate": float(np.mean(rates)),
        "std_confirm_rate": float(np.std(rates)),
        "min_confirm_rate": float(min(rates)),
        "max_confirm_rate": float(max(rates)),
        "median_latency": float(np.median(all_latencies)) if all_latencies else None,
        "p95_latency": float(np.percentile(all_latencies, 95)) if all_latencies else None,
        "healthy_count": healthy_count,
        "healthy_pct": healthy_count / len(markets) * 100,
        "total_matched": sum(m["total_matched"] for m in markets),
        "total_confirmed": sum(m["total_confirmed"] for m in markets),
        "total_failed": sum(m["total_failed"] for m in markets),
    }


def aggregate_by_tier(market_metrics: list[dict]) -> tuple[dict, dict]:
    qualified = [m for m in market_metrics if m["total_matched"] >= MIN_TRADES_FOR_ANALYSIS]
    sports = [m for m in qualified if m["tier"] == "sports"]
    non_sports = [m for m in qualified if m["tier"] == "non_sports"]
    return (
        _tier_stats(sports, TIER_LABELS["sports"]),
        _tier_stats(non_sports, TIER_LABELS["non_sports"]),
    )


# ── Report ─────────────────────────────────────────────────────────────────────

def print_report(
    sports_stats: dict,
    non_sports_stats: dict,
    market_metrics: list[dict],
    start_ts: float,
    end_ts: float,
):
    start_str = datetime.fromtimestamp(start_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    end_str = datetime.fromtimestamp(end_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    print()
    print("=" * 80)
    print("  POLYMARKET TRADE LIFECYCLE RELIABILITY REPORT")
    print(f"  Window: {start_str}  →  {end_str}")
    print("=" * 80)

    total_trades = sum(m["total_matched"] for m in market_metrics)
    total_markets = len(market_metrics)
    qualified = len([m for m in market_metrics if m["total_matched"] >= MIN_TRADES_FOR_ANALYSIS])
    print(f"\n  Total trades captured:   {total_trades:>10,}")
    print(f"  Markets with trades:     {total_markets:>10}")
    print(f"  Markets ≥ {MIN_TRADES_FOR_ANALYSIS} trades:     {qualified:>10}")

    for stats in (sports_stats, non_sports_stats):
        print(f"\n  {'─' * 60}")
        print(f"  {stats['label']}")
        print(f"  {'─' * 60}")
        if stats["count"] == 0:
            print("  No qualifying markets in this tier.")
            continue
        print(f"  Markets analyzed:          {stats['count']}")
        print(f"  Total matched:             {stats['total_matched']:>10,}")
        print(f"  Total confirmed:           {stats['total_confirmed']:>10,}")
        print(f"  Total failed:              {stats['total_failed']:>10,}")
        print(f"  Avg confirm rate:          {stats['avg_confirm_rate']:>10.4%}")
        print(f"  Confirm rate range:        [{stats['min_confirm_rate']:.4%}, {stats['max_confirm_rate']:.4%}]")
        if stats["median_latency"] is not None:
            print(f"  Median confirm latency:    {stats['median_latency']:>10.3f} s")
            print(f"  95th percentile latency:   {stats['p95_latency']:>10.3f} s")
        print(f"  Healthy markets:           {stats['healthy_count']}/{stats['count']} ({stats['healthy_pct']:.1f}%)")

    print("\n" + "=" * 80)
    print("  Health criteria: confirm ≥ 99%, failed ≤ 0.1%, median latency ≤ 5 s")
    print("=" * 80)

    # ── Per-market table ───────────────────────────────────────────────────
    ranked = sorted(market_metrics, key=lambda m: m["confirm_rate_count"])

    print("\n  INDIVIDUAL MARKET BREAKDOWN  (sorted by confirm rate, worst first)")
    print("  " + "─" * 110)
    print(
        f"  {'Tier':<11} {'Liquidity':>12} {'Matched':>8} {'Conf':>6} {'Fail':>6} "
        f"{'Rate':>8} {'Med Lat':>8} {'Health':>6}  Question"
    )
    print("  " + "─" * 110)

    for m in ranked:
        lat_str = f"{m['median_latency']:.2f}s" if m["median_latency"] is not None else "—"
        health_str = "OK" if m["is_healthy"] else "WARN"
        tier_label = "Sports" if m["tier"] == "sports" else "Non-Sp"
        question = (m["question"] or "")[:44]
        print(
            f"  {tier_label:<11} ${m['liquidity']:>10,.0f} {m['total_matched']:>8,} "
            f"{m['total_confirmed']:>6,} {m['total_failed']:>6,} "
            f"{m['confirm_rate_count']:>7.2%} {lat_str:>8} {health_str:>6}  {question}"
        )

    print("  " + "─" * 110)

    _print_outliers(market_metrics)
    print()


def _print_outliers(market_metrics: list[dict]):
    """Highlight individual markets that tell the most interesting stories."""
    if not market_metrics:
        return

    has_trades = [m for m in market_metrics if m["total_matched"] > 0]
    if not has_trades:
        return

    print("\n  NOTABLE MARKETS")
    print("  " + "─" * 80)

    worst = min(has_trades, key=lambda m: m["confirm_rate_count"])
    tier_label = "Sports" if worst["tier"] == "sports" else "Non-Sports"
    print(f"  Lowest confirm rate:   {worst['confirm_rate_count']:.2%}"
          f"  ({worst['total_confirmed']}/{worst['total_matched']} trades)")
    print(f"    → {worst['question']}")
    print(f"      Liquidity: ${worst['liquidity']:,.0f}  |  Tier: {tier_label}")

    best = max(has_trades, key=lambda m: m["confirm_rate_count"])
    if best["market_id"] != worst["market_id"]:
        tier_label = "Sports" if best["tier"] == "sports" else "Non-Sports"
        print(f"  Highest confirm rate:  {best['confirm_rate_count']:.2%}"
              f"  ({best['total_confirmed']}/{best['total_matched']} trades)")
        print(f"    → {best['question']}")
        print(f"      Liquidity: ${best['liquidity']:,.0f}  |  Tier: {tier_label}")

    most_failed = max(has_trades, key=lambda m: m["total_failed"])
    if most_failed["total_failed"] > 0:
        tier_label = "Sports" if most_failed["tier"] == "sports" else "Non-Sports"
        print(f"  Most failures:         {most_failed['total_failed']} failed"
              f"  ({most_failed['total_failed']}/{most_failed['total_matched']} trades)")
        print(f"    → {most_failed['question']}")
        print(f"      Liquidity: ${most_failed['liquidity']:,.0f}  |  Tier: {tier_label}")

    with_latency = [m for m in has_trades if m["median_latency"] is not None]
    if with_latency:
        slowest = max(with_latency, key=lambda m: m["median_latency"])
        tier_label = "Sports" if slowest["tier"] == "sports" else "Non-Sports"
        print(f"  Slowest confirmation:  {slowest['median_latency']:.3f}s median"
              f"  (p95: {slowest['p95_latency']:.3f}s)")
        print(f"    → {slowest['question']}")
        print(f"      Liquidity: ${slowest['liquidity']:,.0f}  |  Tier: {tier_label}")

    busiest = max(has_trades, key=lambda m: m["total_matched"])
    tier_label = "Sports" if busiest["tier"] == "sports" else "Non-Sports"
    print(f"  Most active:           {busiest['total_matched']:,} trades"
          f"  (confirm rate: {busiest['confirm_rate_count']:.2%})")
    print(f"    → {busiest['question']}")
    print(f"      Liquidity: ${busiest['liquidity']:,.0f}  |  Tier: {tier_label}")

    print("  " + "─" * 80)


# ── Charts ─────────────────────────────────────────────────────────────────────

def plot_charts(market_metrics: list[dict], output_prefix: str = "polymarket"):
    qualified = [m for m in market_metrics if m["total_matched"] >= MIN_TRADES_FOR_ANALYSIS]
    if not qualified:
        print("Not enough data for charts.")
        return

    _chart_latency_histogram(qualified, output_prefix)
    _chart_liquidity_scatter(qualified, output_prefix)
    _chart_tier_bar(qualified, output_prefix)


def _chart_latency_histogram(markets: list[dict], prefix: str):
    all_lat = []
    for m in markets:
        all_lat.extend(m.get("latencies", []))
    if not all_lat:
        return

    fig, ax = plt.subplots(figsize=(10, 6))
    ax.hist(all_lat, bins=50, edgecolor="black", alpha=0.7, color="#42A5F5")
    med = np.median(all_lat)
    ax.axvline(med, color="red", linestyle="--", linewidth=1.5, label=f"Median: {med:.2f} s")
    ax.set_xlabel("Confirmation Latency (seconds)")
    ax.set_ylabel("Trade Count")
    ax.set_title("Distribution of Trade Confirmation Latency")
    ax.legend()
    plt.tight_layout()
    path = f"{prefix}_latency_histogram.png"
    plt.savefig(path, dpi=150)
    plt.close()
    print(f"  Chart saved: {path}")


def _chart_liquidity_scatter(markets: list[dict], prefix: str):
    fig, ax = plt.subplots(figsize=(10, 6))

    for m in markets:
        color = "#2196F3" if m["tier"] == "sports" else "#FF9800"
        ax.scatter(m["liquidity"], m["confirm_rate_count"], color=color, alpha=0.6, s=40)

    ax.axhline(
        y=HEALTHY_CONFIRM_RATE, color="green", linestyle="--", alpha=0.5,
        label=f"Healthy threshold ({HEALTHY_CONFIRM_RATE:.0%})",
    )
    ax.set_xlabel("Liquidity ($)")
    ax.set_ylabel("Confirm Rate (count-based)")
    ax.set_title("Liquidity vs Confirmation Rate (Low-Liquidity Cohort)")
    ax.set_xscale("log")

    handles = [
        Line2D([0], [0], marker="o", color="w", markerfacecolor="#2196F3", markersize=8, label="Sports (Low Liq)"),
        Line2D([0], [0], marker="o", color="w", markerfacecolor="#FF9800", markersize=8, label="Non-Sports (Low Liq)"),
        Line2D([0], [0], color="green", linestyle="--", label="Healthy threshold"),
    ]
    ax.legend(handles=handles)
    plt.tight_layout()
    path = f"{prefix}_liquidity_vs_confirm.png"
    plt.savefig(path, dpi=150)
    plt.close()
    print(f"  Chart saved: {path}")


def _chart_tier_bar(markets: list[dict], prefix: str):
    sports = [m for m in markets if m["tier"] == "sports"]
    non_sports = [m for m in markets if m["tier"] == "non_sports"]
    sports_rate = float(np.mean([m["confirm_rate_count"] for m in sports])) if sports else 0
    non_sports_rate = float(np.mean([m["confirm_rate_count"] for m in non_sports])) if non_sports else 0

    fig, ax = plt.subplots(figsize=(8, 6))
    bars = ax.bar(
        ["Sports\n(Low Liq)", "Non-Sports\n(Low Liq)"],
        [sports_rate, non_sports_rate],
        color=["#2196F3", "#FF9800"],
        edgecolor="black",
    )
    for bar, val in zip(bars, [sports_rate, non_sports_rate]):
        ax.text(
            bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.005,
            f"{val:.2%}", ha="center", va="bottom", fontweight="bold",
        )
    ax.set_ylabel("Average Confirm Rate")
    ax.set_title("Confirmation Rate: Sports vs Non-Sports (Low Liquidity)")
    ax.set_ylim(0, 1.05)
    plt.tight_layout()
    path = f"{prefix}_tier_comparison.png"
    plt.savefig(path, dpi=150)
    plt.close()
    print(f"  Chart saved: {path}")
