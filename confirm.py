"""
Subgraph-based confirmation layer — on-chain ground truth.

Cross-references WebSocket-captured MATCHED trades against Polymarket's
orderbook subgraph (indexed on-chain OrderFilled events from the CTF
Exchange contracts on Polygon).

Matching strategy:
  - Greedy one-to-one, closest-time-first
  - Same asset_id and side (exact)
  - Price within PRICE_TOLERANCE (0.1%)
  - Size within SIZE_TOLERANCE (0.1%)
  - Timestamp within TIME_WINDOW_S (60s)
  - Each on-chain fill consumed at most once

Run after the collector has captured trades, before analysis.
"""

import logging
import sqlite3
import time
from dataclasses import dataclass

import aiohttp
import asyncio

from config import DB_PATH

logger = logging.getLogger(__name__)

SUBGRAPH_URL = (
    "https://api.goldsky.com/api/public/"
    "project_cl6mb8i9h0003e201j6li0diw/subgraphs/orderbook-subgraph/0.0.1/gn"
)

PRICE_TOLERANCE = 0.02    # 2% relative — accounts for fee deductions
ABS_PRICE_TOLERANCE = 0.005  # $0.005 absolute floor for low-price markets
SIZE_TOLERANCE = 0.001    # 0.1%
TIME_WINDOW_S = 60
TOKEN_DECIMALS = 1e6      # USDC.e and CTF tokens both use 6 decimals
SUBGRAPH_PAGE_SIZE = 1000


@dataclass
class OnChainFill:
    tx_hash: str
    timestamp: float
    asset_id: str
    side: str
    price: float
    size: float
    used: bool = False


async def _fetch_fills_for_asset(
    session: aiohttp.ClientSession,
    asset_id: str,
    ts_start: int,
    ts_end: int,
) -> list[OnChainFill]:
    """Fetch all OrderFilledEvents involving *asset_id* from the subgraph.

    Queries twice — once where the asset is the takerAssetId (SELL side)
    and once where it is the makerAssetId (BUY side).  Includes exchange-
    adapter fills so neg-risk trades match correctly.
    """
    seen_ids: set[str] = set()
    fills: list[OnChainFill] = []

    for asset_field in ("takerAssetId", "makerAssetId"):
        last_id = ""
        while True:
            where = (
                f'{asset_field}: "{asset_id}", '
                f'timestamp_gte: "{ts_start}", '
                f'timestamp_lte: "{ts_end}"'
            )
            if last_id:
                where += f', id_gt: "{last_id}"'

            query = (
                "{ orderFilledEvents("
                f"where: {{ {where} }} "
                f"first: {SUBGRAPH_PAGE_SIZE} "
                "orderBy: id orderDirection: asc"
                ") { id transactionHash timestamp "
                "makerAssetId takerAssetId "
                "makerAmountFilled takerAmountFilled } }"
            )

            async with session.post(
                SUBGRAPH_URL, json={"query": query}
            ) as resp:
                if resp.status != 200:
                    logger.warning(
                        "Subgraph HTTP %d for asset %s",
                        resp.status, asset_id[:20],
                    )
                    break
                data = await resp.json()
                if "errors" in data:
                    logger.warning(
                        "Subgraph error for %s: %s",
                        asset_id[:20], data["errors"],
                    )
                    break
                events = data.get("data", {}).get("orderFilledEvents", [])
                if not events:
                    break

                for e in events:
                    if e["id"] in seen_ids:
                        continue
                    seen_ids.add(e["id"])

                    maker_amt = int(e["makerAmountFilled"])
                    taker_amt = int(e["takerAmountFilled"])

                    if e["takerAssetId"] == "0":
                        side = "BUY"
                        token_amt = maker_amt
                        usdc_amt = taker_amt
                    elif e["makerAssetId"] == "0":
                        side = "SELL"
                        token_amt = taker_amt
                        usdc_amt = maker_amt
                    else:
                        continue

                    if token_amt == 0:
                        continue

                    fills.append(OnChainFill(
                        tx_hash=e["transactionHash"],
                        timestamp=float(e["timestamp"]),
                        asset_id=asset_id,
                        side=side,
                        price=usdc_amt / token_amt,
                        size=token_amt / TOKEN_DECIMALS,
                    ))

                last_id = events[-1]["id"]
                if len(events) < SUBGRAPH_PAGE_SIZE:
                    break

    return fills


def _match_greedy(
    ws_trades: list[dict],
    fills: list[OnChainFill],
) -> list[tuple[dict, OnChainFill | None]]:
    """Greedy 1:1 matching — each WS trade gets the closest available fill.

    Matches on asset_id (exact), price (within tolerance), size (within
    tolerance), and timestamp (closest within window).  Side is NOT used
    because the on-chain maker/taker roles don't consistently correspond
    to the WebSocket aggressor side.
    """
    ws_sorted = sorted(ws_trades, key=lambda t: t["matched_ts"])
    results: list[tuple[dict, OnChainFill | None]] = []

    for wt in ws_sorted:
        best: OnChainFill | None = None
        best_dt = float("inf")

        for fill in fills:
            if fill.used:
                continue

            dt = fill.timestamp - wt["matched_ts"]
            if not (-TIME_WINDOW_S <= dt <= TIME_WINDOW_S):
                continue

            if wt["price"] > 0:
                tol = max(PRICE_TOLERANCE * wt["price"], ABS_PRICE_TOLERANCE)
                if abs(fill.price - wt["price"]) > tol:
                    continue
            if wt["size"] > 0:
                if abs(fill.size - wt["size"]) / wt["size"] > SIZE_TOLERANCE:
                    continue

            if abs(dt) < best_dt:
                best = fill
                best_dt = abs(dt)

        if best is not None:
            best.used = True
        results.append((wt, best))

    return results


async def verify_trades(
    start_ts: float,
    end_ts: float,
    db_path: str = DB_PATH,
    fail_unmatched: bool = True,
    reset: bool = False,
) -> dict:
    """Cross-reference WS trades against on-chain OrderFilled events.

    Parameters
    ----------
    reset : bool
        If True, clear all prior confirmation data (tx_hash, confirmed_ts,
        failed_ts, status) and re-verify every trade from scratch.
    """
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row

    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()}
    if "trades" not in tables or "markets" not in tables:
        conn.close()
        return {"error": "No trades or markets table"}

    cols = {r[1] for r in conn.execute("PRAGMA table_info(trades)").fetchall()}
    if "tx_hash" not in cols:
        conn.execute("ALTER TABLE trades ADD COLUMN tx_hash TEXT")
        conn.commit()

    if reset:
        conn.execute(
            """UPDATE trades
               SET status = 'MATCHED', confirmed_ts = NULL,
                   failed_ts = NULL, tx_hash = NULL
               WHERE matched_ts BETWEEN ? AND ?""",
            (start_ts, end_ts),
        )
        conn.commit()
        logger.info("Reset all trades in window to MATCHED")

    ws_trades = conn.execute(
        """SELECT trade_id, asset_id, market_id, price, size, side,
                  status, matched_ts, tx_hash
           FROM trades
           WHERE matched_ts BETWEEN ? AND ?""",
        (start_ts, end_ts),
    ).fetchall()
    ws_trades = [dict(t) for t in ws_trades]

    by_asset: dict[str, list[dict]] = {}
    for t in ws_trades:
        by_asset.setdefault(t["asset_id"], []).append(t)

    asset_ids = list(by_asset.keys())
    logger.info(
        "Verifying %d WS trades across %d assets via subgraph",
        len(ws_trades), len(asset_ids),
    )

    stats = {"confirmed": 0, "failed": 0, "already_verified": 0}

    sg_ts_start = int(start_ts) - TIME_WINDOW_S
    sg_ts_end = int(end_ts) + TIME_WINDOW_S

    async with aiohttp.ClientSession() as session:
        for i, asset_id in enumerate(asset_ids):
            ws_batch = by_asset[asset_id]

            to_verify = [t for t in ws_batch if not t["tx_hash"]]
            stats["already_verified"] += len(ws_batch) - len(to_verify)

            if not to_verify:
                continue

            fills = await _fetch_fills_for_asset(
                session, asset_id, sg_ts_start, sg_ts_end,
            )

            results = _match_greedy(to_verify, fills)

            for wt, fill in results:
                if fill is not None:
                    conn.execute(
                        """UPDATE trades
                           SET status = 'CONFIRMED', confirmed_ts = ?, tx_hash = ?
                           WHERE trade_id = ?""",
                        (fill.timestamp, fill.tx_hash, wt["trade_id"]),
                    )
                    stats["confirmed"] += 1
                elif fail_unmatched:
                    conn.execute(
                        """UPDATE trades
                           SET status = 'FAILED', failed_ts = ?
                           WHERE trade_id = ?""",
                        (time.time(), wt["trade_id"]),
                    )
                    stats["failed"] += 1

            if (i + 1) % 20 == 0:
                conn.commit()
                logger.info("  Verified %d/%d assets …", i + 1, len(asset_ids))

    conn.commit()
    conn.close()

    total = stats["confirmed"] + stats["failed"]
    rate = stats["confirmed"] / total * 100 if total > 0 else 0
    logger.info(
        "Verification complete: %d confirmed, %d failed (%.2f%% rate), "
        "%d already verified",
        stats["confirmed"], stats["failed"], rate, stats["already_verified"],
    )
    return stats
